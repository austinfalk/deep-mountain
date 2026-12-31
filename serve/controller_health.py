"""Local admission and supervisor probes with independent ownership checks.

Only anonymous health can repeat. Use a new socket for each request, require
the live grant again on that connection, and never follow a redirect.
"""
import http.client
import io
import json
import math
import re
import socket
import time

import service
from controller_protocol import Grant

READY_TIMEOUT = 90
_OK = 200, {"status": "ok"}
_WARMING = 503, {"status": "warming"}


class Refused(RuntimeError):
    """The authenticated service has not demonstrated readiness."""


class Warming(Refused):
    """A verified worker is loading a model and has not reported readiness."""


def _require(ok):
    if not ok:
        raise Refused


def _remaining(end):
    left = end - time.monotonic()
    _require(left > 0)
    return min(5, left)


class _Reader(io.RawIOBase):
    """HTTPResponse reads from this adapter. Bound each recv, even mid-header."""
    def __init__(self, sock, end, limit):
        self.sock = sock
        self.end = end
        self.left = limit + 32768  # include status, headers and any chunk framing

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        _require(self.left > 0)
        self.sock.settimeout(_remaining(self.end))
        n = self.sock.recv_into(buffer, min(len(buffer), self.left))
        self.left -= n
        return n


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _invalid_number(_):
    raise Refused


def _requests(grant, check, timeout, token=None):
    _require(type(grant) is Grant and grant.catalog_only is False)
    port = grant.port
    _require(type(port) is int and 1024 < port <= 65535)
    endpoint = service.HOST, port
    _require(type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0)
    end = time.monotonic() + timeout

    def current(sock=None):
        _remaining(end)
        _require(check(grant, sock) is None)
        _remaining(end)

    def request(path, *, header="", valid=False, denied=False):
        limit = 512 if path == "/health" else 1048576
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(_remaining(end))
            sock.connect(endpoint)
            _require(sock.getpeername() == endpoint)
            current(sock)
            auth = ""
            if header:
                value = token(grant) if valid else "wrong"
                _require(type(value) is str and 0 < len(value) < 4096 and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value))
                auth = header + value + "\r\n"
                if valid:
                    current(sock)
            raw = f"GET {path} HTTP/1.1\r\nHost: {service.HOST}:{port}\r\nConnection: close\r\n{auth}\r\n"
            _require(sock.getpeername() == endpoint)
            sock.settimeout(_remaining(end))
            sock.sendall(raw.encode("ascii"))
            with http.client.HTTPResponse(_Reader(sock, end, limit)) as reply:
                reply.begin()
                length = reply.getheader("Content-Length")
                transfer = reply.getheader("Transfer-Encoding")
                _require(transfer is None or (transfer.lower() == "chunked" and length is None))
                body = reply.read(limit + 1)
                _require(len(body) <= limit and (length is None or length == str(len(body))))
                # The peer can close immediately after its response. Check
                # the job and listener again without requiring a retired FD.
                current()
                if denied:
                    _require(reply.status == 401)
                    return
                return reply.status, json.loads(body.decode("utf-8"), object_pairs_hook=_unique,
                                                parse_constant=_invalid_number)

    return end, current, request


def probe(grant, pid, observer, *, timeout=2):
    """Check one accepted connection without a credential. Never retry or follow redirects.

    Warming is distinct from success. Only an already serving worker may
    be given a bounded interval to finish a model switch by the caller.
    """
    def review(approved, sock):
        if sock is None:
            return observer.review(approved, pid)
        return observer.review(approved, pid, sock)

    try:
        _require(type(pid) is int and pid > 1)
        end, _, request = _requests(grant, review, timeout)
        response = request("/health")
        _remaining(end)
    except Exception:
        pass
    else:
        if response == _OK:
            return
        if response == _WARMING:
            raise Warming("worker warming")
    raise Refused("worker health unconfirmed")


def _verify(grant, plan, check, token, timeout):
    end, current, request = _requests(grant, check, timeout, token)
    models, first, context = plan["models"], plan["default"], plan["ctx"]
    _require(type(models) is dict and first in models
             and all(service.ID.fullmatch(name) for name in models) and type(context) is int and context > 0)
    ids = set(models)
    current()
    consecutive = 0
    while consecutive < 2:
        response = request("/health")
        if response == _OK:
            consecutive += 1
        else:
            _require(response == _WARMING)
            consecutive = 0
        if consecutive < 2:
            if end - time.monotonic() <= 0.5:
                raise Warming
            time.sleep(0.5)

    headers = ("Authorization: Bearer ", "X-Api-Key: ")
    for path in ("/v1/models", "/metrics"):
        for header in ("", *headers):
            request(path, header=header, denied=True)
    for header in headers:
        status, result = request("/v1/models", header=header, valid=True)
        rows = result["data"]
        _require(status == 200 and type(rows) is list and len(rows) == len(ids)
                 and rows[0]["id"] == first and rows[0]["loaded"] is True
                 and {row["id"] for row in rows} == ids
                 and all(type(row["context_length"]) is int and row["context_length"] == context for row in rows))
    current()


def verify(grant, plan, check, token, *, timeout=READY_TIMEOUT):
    """Require exactly the planned routes and the loaded default within one budget.

    The caller supplies bounded local callbacks. check(grant, sock) verifies
    the live worker and reservation independently, returning None or raising.
    Only the pre-send checks pass a socket. The peer address alone never establishes
    its owner. token(grant) returns a canonical bearer string on each of two
    verified connections. A late callback or response cannot qualify.
    """
    try:
        return _verify(grant, plan, check, token, timeout)
    except Warming:
        failure = Warming("anonymous health did not become ready in time")
    except Exception:
        failure = Refused("local service readiness unconfirmed")
    # Never attach an exception containing an address, response or credential.
    raise failure
