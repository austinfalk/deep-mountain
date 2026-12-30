"""One conditional foreground publication. No discovery or network client.

Pinned Tailscale v1.106.7 protocol
https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/localapi/serve.go
https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/ipnlocal/serve.go
https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/ipnlocal/local.go
"""
from contextlib import contextmanager
from enum import Enum, auto
import hashlib
import math
import os
import threading
import time

from controller_link import deadline
from controller_protocol import Refused, _remaining, require
import controller_route
from controller_supervisor import Disconnected, Endpoint, Publication


class _Phase(Enum):
    READY = auto()
    CHECKING = auto()
    WRITING = auto()
    LIVE = auto()
    CLOSING = auto()
    OFF = auto()
    DONE = auto()


def _call(fn, *args):
    try:
        return fn(*args)
    except Disconnected:
        raise Disconnected from None
    except Exception:
        # Transport diagnostics can include private headers and notifications.
        raise Refused("foreground transport unavailable") from None


@contextmanager
def endpoint(host, watch, *, rehearsal):
    """Consume an exclusively owned watcher on the supervisor thread.

    The trusted site drains GET /localapi/v0/watch-ipn-bus?mask=2 and pins
    watch.session from the initial notification. verify(host, session, end)
    must recheck the same running daemon, profile, node and live watcher.
    With session=None it checks the same authority after local closure.
    verify returns the verified online flag. close() cancels only this
    stream, promptly and even on errors. Never clear a global configuration.

    get(end) returns (status, raw bytes, tuple of all ETag strings) from a
    fresh GET /localapi/v0/serve-config. post(body, if_match, end) submits
    exactly once to that path and returns the HTTP status. Require bounded
    operations through the local monotonic end. No redirects or retries.
    Keep the reservation and fence on any uncertainty, including failed
    closure. A configuration readback cannot prove old connections drained.
    """
    owner = os.getpid(), threading.current_thread()
    phase = _Phase.READY

    def owned():
        require((os.getpid(), threading.current_thread()) == owner)

    def verify(end, active):
        _remaining(end)
        online = _call(watch.verify, host, session if active else None, end)
        require(type(online) is bool)
        _remaining(end)
        return online

    def read(end, active=True):
        before = verify(end, active)
        reply = _call(watch.get, end)
        require(type(reply) is tuple and len(reply) == 3)
        code, data, tags = reply
        # The daemon hashes the same json.Marshal bytes it emits, even for null.
        require(type(code) is int and code == 200 and type(data) is bytes and 1 <= len(data) <= 65536
                and type(tags) is tuple and len(tags) == 1 and type(tags[0]) is str
                and tags[0] == hashlib.sha256(data).hexdigest())
        try:
            after = verify(end, active)
        except Disconnected:
            # A concurrent EOF must not hide a conflicting GET. Cancellation
            # can leave either our exact live route or the empty object.
            if data != b"{}":
                if phase is _Phase.LIVE:
                    controller_route.expect(data, host, "foreground", session, rehearsal=rehearsal)
                else:
                    require(phase is _Phase.READY and data == b"null")
            raise
        _remaining(end)
        return data, tags[0], before and after

    def status():
        nonlocal phase
        owned()
        require(phase in (_Phase.READY, _Phase.LIVE, _Phase.OFF))
        try:
            data, _, online = read(deadline(), phase is not _Phase.OFF)
        except Disconnected:
            phase = _Phase.CLOSING
            require(_call(watch.close) is None)
            phase = _Phase.DONE
            raise
        if phase is _Phase.OFF:
            require(data == b"{}")
        return data, online

    def publish(requested, end, authorized):
        nonlocal phase
        owned()
        require(phase is _Phase.READY)
        phase = _Phase.CHECKING
        require(type(requested) is str and requested == session)
        require(type(end) in (float, int) and 0 < end < math.inf)
        end = min(end, deadline())
        data, tag, online = read(end)
        require(data in (b"null", b"{}"))
        if online:
            require(authorized() is None)
        require(phase is _Phase.CHECKING)
        if not online or not verify(end, True):
            phase = _Phase.READY
            return Publication.DEFERRED
        _remaining(end)
        phase = _Phase.WRITING
        code = _call(watch.post, body, tag, end)
        require(type(code) is int and code == 200)
        current, _, online = read(end)
        controller_route.expect(current, host, "foreground", session, rehearsal=rehearsal)
        _remaining(end)
        require(phase is _Phase.WRITING)
        phase = _Phase.LIVE
        return Publication.LIVE if online else Publication.OFFLINE

    def withdraw(requested):
        nonlocal phase
        owned()
        require(type(requested) is str and requested == session)
        require(phase in (_Phase.READY, _Phase.CHECKING, _Phase.WRITING, _Phase.LIVE))
        previous, phase = phase, _Phase.CLOSING
        end = deadline()
        require(_call(watch.close) is None)
        # A lost POST response can race cancellation. Even an empty sample
        # cannot resolve such a write. Keep this attempt fenced.
        while True:
            data, _, _ = read(end, False)
            require(previous is not _Phase.WRITING)
            if data == b"{}":
                phase = _Phase.OFF
                return
            # After removing the sole route, a healthy daemon retains an
            # empty object. A nil view could signal lost profile or storage.
            controller_route.expect(data, host, "foreground", session, rehearsal=rehearsal)
            time.sleep(min(0.05, _remaining(end)))

    try:
        session = _call(lambda: watch.session)
        body = controller_route.foreground(host, session, rehearsal=rehearsal)
        yield Endpoint(host, session, status, publish, withdraw, rehearsal=rehearsal)
    finally:
        owned()
        if phase in (_Phase.READY, _Phase.CHECKING):
            phase = _Phase.DONE
            require(_call(watch.close) is None)
        elif phase in (_Phase.WRITING, _Phase.LIVE):
            withdraw(session)
        require(phase is not _Phase.CLOSING)
        phase = _Phase.DONE
