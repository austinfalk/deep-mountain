"""One credential and one renewable authorization per protected worker.

An independent operator supplies each side the same decision after checking
the registered jobs, account identities, current boot and protected release.
Neither side derives its expected peer or policy from messages on the wire.
This module never reads a path supplied by a peer or chooses what to run.
"""
from contextlib import contextmanager, ExitStack, suppress
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
import re
import secrets
import select
import socket
import struct
import threading
import time

import app_lease
import app_reservation
import controller_credential as credential
import controller_peer
import controller_stream
import service


class Refused(RuntimeError):
    """End this attempt. Its connection and permit may never be reused."""


def require(condition):
    if not condition:
        raise Refused("controller authorization unavailable")


@dataclass(frozen=True)
class Identity:
    pid: int
    uid: int
    gid: int

    def __post_init__(self):
        require(type(self.pid) is int and 1 < self.pid < 2**31)
        require(all(type(n) is int and 0 < n < 2**31 for n in (self.uid, self.gid)))


@dataclass(frozen=True)
class Grant:
    """One independently reviewed decision. A different boot or attempt needs a new decision."""
    boot: str
    enrollment: str
    release: str
    nonce: str
    issuer: Identity
    holder: Identity
    listener: int
    port: int
    catalog_only: bool = False

    def __post_init__(self):
        for value, size in ((self.boot, 32), (self.enrollment, 32), (self.release, 64), (self.nonce, 32)):
            require(type(value) is str and re.fullmatch("[a-f0-9]{%d}" % size, value))
        require(type(self.issuer) is Identity and type(self.holder) is Identity)
        require(self.issuer.pid != self.holder.pid and self.issuer.uid != self.holder.uid)
        require(self.holder.uid == self.holder.gid and self.holder.gid != self.issuer.gid)
        require(type(self.listener) is int and 0 < self.listener < 2**64)
        require(type(self.port) is int and self.port in (app_reservation.PORT, service.PORT))
        require(type(self.catalog_only) is bool and not (self.catalog_only and self.port == service.PORT))

    def hello(self):
        # An equality check. Authentication comes from the kernel and the independent decision.
        body = json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode("ascii")
        return b"DM2" + hashlib.sha256(body).digest()


def _remaining(end):
    left = end - time.monotonic()
    require(math.isfinite(left) and left > 0)
    return left


def _idle(sock):
    require(not select.select([sock], [], [], 0)[0])


def _bytes(sock, size, end, spawn_lock):
    # Only the credential handoff and the dedicated listener channel
    # accept descriptors. Even withdrawal and EOF must reject rights.
    try:
        with controller_stream.receive(sock, size, end, spawn_lock) as (data, _):
            return data
    except controller_stream.Refused:
        raise Refused("unexpected control data") from None


def _read(sock, size, end, spawn_lock):
    """No partial frame, pipelined message, late success or reconnect."""
    data = bytearray()
    while len(data) < size:
        piece = _bytes(sock, size + 1 - len(data), end, spawn_lock)
        require(piece)
        data.extend(piece)
    require(len(data) == size)
    _idle(sock)
    _remaining(end)
    return bytes(data)


def _send(sock, data, end):
    sock.settimeout(_remaining(end))
    sock.sendall(data)
    _remaining(end)


def _self():
    require(os.getuid() == os.geteuid() and os.getgid() == os.getegid())
    return Identity(os.getpid(), os.geteuid(), os.getegid())


def _lookup(token, grant):
    try:
        return token(grant)
    except Exception:
        pass
    # Do not retain an exception context from a credential provider.
    raise Refused("credential unavailable")


class Attempt:
    """A single local use of a grant. The operator owns durable admission and replay prevention.

    check(grant, worker_pid) must return None promptly or raise. Before
    launch worker_pid is None. The issuer must independently corroborate the
    reported direct child before permitting disclosure. Do not call a blocking
    service or inspect an entire model pack in this callback.
    """
    __slots__ = ("_grant", "_check", "_lock", "_spent")

    def __init__(self, grant, check):
        require(type(grant) is Grant and callable(check))
        self._grant = grant
        self._check = check
        self._lock = threading.Lock()
        self._spent = False

    @property
    def grant(self):
        return self._grant

    @contextmanager
    def connect(self, sock, *, issuer):
        """Own this connected socket until exit. A refused start also consumes the decision."""
        with sock:
            with self._lock:
                require(not self._spent)
                self._spent = True
            grant, check = self.grant, self._check
            ours, theirs = grant.issuer, grant.holder
            if not issuer:
                ours, theirs = theirs, ours
            require(ours == _self())
            peer = controller_peer.verify(sock, **asdict(theirs))
            ended = threading.Event()

            def verify(pid):
                require(not ended.is_set() and self.grant is grant and self._check is check)
                require(check(grant, pid) is None and self.grant is grant and self._check is check)
                require(not ended.is_set() and controller_peer.verify(sock, **asdict(theirs)) == peer)

            try:
                verify(None)
                yield verify
            finally:
                ended.set()
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)


_WAITING = struct.Struct("!IIQQ")  # PID, reader FD, device, inode


def issue(sock, attempt, confirm_reader, token, armed, stop, *, spawn_lock, startup=1500, renewed=None):
    """Serving login. Deliver to a verified waiting child once. Never forward the source FD.

    The holder creates the empty file under the engine's own UID. The
    supervisor checks the waiting child's actual read-only descriptor
    against the issuer's write-only descriptor. token(grant) returns
    a canonical string. armed(pid) is a notification, not an HTTP health
    result. The caller must withdraw remote traffic before setting stop.
    """
    with attempt.connect(sock, issuer=True) as verify:
        start = time.monotonic()
        deadline = start + startup
        grant = attempt.grant
        hello = grant.hello()
        require(_read(sock, len(hello), min(deadline, start + 10), spawn_lock) == hello)
        verify(None)
        require(callable(confirm_reader) and not stop.is_set())
        _send(sock, b"C", deadline)
        transfer = min(deadline, time.monotonic() + 10)
        require(select.select([sock], [], [], _remaining(transfer))[0])
        with ExitStack() as files:
            # Darwin lacks atomic close-on-exec here. Exclude process
            # creation until all received descriptors are closed or sealed.
            # Never hold the lock across a review or the engine's startup.
            require(spawn_lock.acquire(timeout=_remaining(transfer)))
            try:
                sock.settimeout(_remaining(transfer))
                writer = files.enter_context(credential.receive_writer(sock, grant.holder.uid))
            finally:
                spawn_lock.release()
            verify(None)
            require(not stop.is_set())
            _send(sock, b"E", deadline)
            # The engine can take a long time to reach its first challenge.
            while not select.select([sock], [], [], min(0.25, _remaining(deadline)))[0]:
                require(not stop.is_set())
            first = _read(sock, 1 + _WAITING.size, min(deadline, time.monotonic() + app_lease.REPLY_WINDOW), spawn_lock)
            require(first[:1] == b"?")
            pid, reader, device, inode = _WAITING.unpack(first[1:])
            require(1 < pid < 2**31 and pid not in (grant.issuer.pid, grant.holder.pid))
            require(2 < reader < 2**31 and (device, inode) == writer.identity)
            end = min(deadline, time.monotonic() + app_lease.REPLY_WINDOW)
            verify(pid)
            require(confirm_reader(grant, pid, reader, writer.identity) is None)
            _remaining(end)
            require(not stop.is_set())
            value = _lookup(token, grant)
            try:
                verify(pid)
                _idle(sock)
                _remaining(end)
                require(not stop.is_set())
                writer.fill(value)
            finally:
                del value
        _send(sock, b"D", end)

        # Two lease decisions precede the opened notification. Later
        # challenges renew the same process only. A disconnect is terminal.
        expected = [b"N", b"N", b"O"]
        while not stop.is_set():
            if not select.select([sock], [], [], min(0.25, _remaining(deadline)))[0]:
                continue
            received = time.monotonic()
            end = min(deadline, received + app_lease.REPLY_WINDOW)
            request = _read(sock, 17, end, spawn_lock)
            require(request[:1] == (expected.pop(0) if expected else b"N"))
            verify(pid)
            require(not stop.is_set())
            _idle(sock)
            _send(sock, request, end)
            # Anchor to the request for the engine's arm or renewal, before
            # verification work. O confirms opening and cannot extend a lease.
            if request[:1] == b"N" and len(expected) <= 1:
                expires = received + app_lease.LIFETIME
                deadline = min(deadline, expires) if expected else expires
                if renewed is not None:
                    require(renewed(expires) is None)
            if request[:1] == b"O":
                deadline = expires
                require(not stop.is_set() and armed(pid) is None)
        # Only a deliberate withdrawal after arming can end normally.
        # A crashed controller or ambiguous in-flight renewal fences the holder.
        require(not expected)
        _idle(sock)
        _send(sock, b"W", time.monotonic() + 1)


class Admission:
    """Holder side of one attempt. Only the lease thread renews a running worker."""
    def __init__(self, sock, grant, verify, deadline, *, spawn_lock=None):
        self._spawn_lock = threading.Lock() if spawn_lock is None else spawn_lock
        self._sock = sock
        self._verify = verify
        self.grant = grant
        self.deadline = deadline
        self._worker = None
        self._reader = None
        self._requested = False
        self._opened = False
        self._lock = threading.Lock()

    @contextmanager
    def reader(self, directory):
        require(not self._requested)
        self._requested = True
        self._verify(None)
        _idle(self._sock)
        _send(self._sock, self.grant.hello(), self.deadline)
        end = min(self.deadline, time.monotonic() + 10)
        require(_read(self._sock, 1, end, self._spawn_lock) == b"C")
        with credential.pending(directory) as ticket:
            self._verify(None)
            self._sock.settimeout(_remaining(end))
            ticket.send_writer(self._sock)
            require(_read(self._sock, 1, end, self._spawn_lock) == b"E")
            self._verify(None)
            ticket.empty()
            self._reader = (ticket.reader, *ticket.identity)
            yield ticket.reader

    def deliver(self, pid, end):
        require(self._requested and self._worker is None and type(pid) is int and 1 < pid < 2**31)
        self._worker = pid
        self._verify(pid)
        _idle(self._sock)
        require(self._reader is not None)
        _send(self._sock, b"?" + _WAITING.pack(pid, *self._reader), end)
        require(_read(self._sock, 1, end, self._spawn_lock) == b"D")
        self._verify(pid)

    def confirm(self, *, opened=False):
        end = time.monotonic() + app_lease.REPLY_WINDOW
        with self._lock:
            require(self._worker is not None and not (opened and self._opened))
            self._verify(self._worker)
            _idle(self._sock)
            reply = (b"O" if opened else b"N") + secrets.token_bytes(16)
            _send(self._sock, reply, end)
            require(_read(self._sock, len(reply), end, self._spawn_lock) == reply)
            self._verify(self._worker)
            _remaining(end)
            if opened:
                self._opened = True

    def check(self):
        require(self._opened)
        self._verify(self._worker)

    def withdrawn(self, timeout):
        """Distinguish deliberate withdrawal from a lost issuer or stray data."""
        if not select.select([self._sock], [], [], timeout)[0]:
            return False
        # Do not race the lease thread or consume its reply. An unexpected
        # EOF also drains the worker, but cannot authorize a replacement.
        with self._lock:
            if not select.select([self._sock], [], [], 0)[0]:
                return False
            end = time.monotonic() + 1
            require(_bytes(self._sock, 2, end, self._spawn_lock) == b"W")
            require(_bytes(self._sock, 1, end, self._spawn_lock) == b"")
            return True
