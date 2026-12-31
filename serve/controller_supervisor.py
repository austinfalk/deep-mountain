"""One after-login admission under a separately protected system supervisor.

The system job keeps the listening socket open outside serve(), even on
failure. The operator supplies verified jobs, a private state directory,
a fixed observer and an independently owned foreground session. No socket
event calls serve() by itself. See controller.md for site obligations.
"""
from dataclasses import dataclass
from enum import Enum, auto
import re
import secrets
import select
import socket
import struct
import time
from typing import Callable, Optional

import app_lease
import controller_guard
import controller_health
from controller_link import Link, Login, REQUEST, deadline, stamp_ns
import controller_listener
from controller_protocol import Refused, _bytes, _remaining, require
import controller_route


class Disconnected(Refused):
    """An established watcher reached EOF or its daemon exited."""


class Publication(Enum):
    DEFERRED = auto()  # Offline before the write.
    LIVE = auto()
    OFFLINE = auto()  # Exact write confirmed, but connectivity was lost.


class Phase(Enum):
    STARTING = auto()
    PROBING = auto()
    LOCAL = auto()
    SERVING = auto()
    WITHDRAWN = auto()
    DRAINING = auto()


@dataclass(frozen=True)
class Endpoint:
    """A verified foreground watcher, or local-only when session is None.

    status returns the entire configuration and verified online flag.
    The site checks the watcher ID and uses conditional writes. Closing
    a watcher must never remove a different operator's configuration.
    """
    host: Optional[str]
    session: Optional[str]
    status: Optional[Callable]
    publish: Optional[Callable] = None
    withdraw: Optional[Callable] = None
    rehearsal: Optional[bool] = None

    @classmethod
    def local(cls):
        """No routing authority. Only the verified loopback listener is in use."""
        return cls(None, None, None, rehearsal=False)

    def __post_init__(self):
        if self.host is None:
            require(self.session is self.status is self.publish is self.withdraw is None
                    and self.rehearsal is False)
            return
        require(callable(self.status) and (self.rehearsal is None or type(self.rehearsal) is bool))
        if self.session is None:
            require(self.publish is None and self.withdraw is None)
        else:
            require(type(self.rehearsal) is bool and type(self.session) is str
                    and re.fullmatch("[0-9a-f]{16}", self.session)
                    and callable(self.publish) and callable(self.withdraw))

    def check(self, rehearsal, *, active=False):
        require(type(rehearsal) is bool and (self.rehearsal is None or self.rehearsal is rehearsal))
        if self.host is None:
            require(not active)
            return True
        session = self.session if active else None
        data, online = self.status()
        require(type(online) is bool)
        controller_route.expect(data, self.host, "off" if session is None else "foreground",
                                session, rehearsal=rehearsal)
        return online


class _Attempt:
    def __init__(self, site, login, grant, observer, endpoint, check):
        self.site = site
        self.login = login
        self.grant = grant
        self.observer = observer
        self.endpoint = endpoint
        self.check = check
        self.phase = Phase.STARTING
        self.worker = None
        self.connected = False
        self.publishing = False
        self.reopen = False
        self.next_probe = 0
        self.warming_since = None

    def _monitor(self, end, *, fresh=False):
        # Probe before the conditional write and during service. Multiple
        # authorization checks share one five-second reply budget.
        now = time.monotonic()
        if not fresh and self.phase is Phase.SERVING and now < self.next_probe:
            return
        try:
            controller_health.probe(self.grant, self.worker, self.observer, timeout=min(2, _remaining(end)))
            self.warming_since = None
        except controller_health.Warming:
            # A model switch may briefly report warming on an already
            # authorized worker. It cannot qualify a new publication.
            require(self.phase is Phase.SERVING)
            if self.warming_since is None:
                self.warming_since = now
            require(time.monotonic() - self.warming_since < controller_health.READY_TIMEOUT)
        self.next_probe = now + app_lease.REPLY_WINDOW

    def withdraw(self):
        # A publish call can take effect and then raise. Never infer
        # withdrawal from the return code of a stop command.
        if self.publishing:
            try:
                require(self.endpoint.withdraw(self.endpoint.session) is None)
                self.endpoint.check(self.login.rehearsal)
            except BaseException:
                self.site.route_uncertain = True
                raise
            self.publishing = False

    def _check_route(self):
        try:
            online = self.endpoint.check(self.login.rehearsal, active=self.publishing)
        except Disconnected:
            # Only a stable, read-only observation can detach. Never replay
            # a write or infer that watcher closure alone stopped the proxy.
            require(self.phase in (Phase.LOCAL, Phase.SERVING))
            self.endpoint = self.site.detached()
            require(self.endpoint.session is None and self.endpoint.host is not None)
            self.publishing = False
            self.reopen = True
            self.endpoint.check(self.login.rehearsal)
            return False
        if not online and self.publishing:
            self._disconnect()
        return online

    def _disconnect(self):
        self.withdraw()
        # Closing the watcher removes the route but may leave an active
        # backend connection. Never keep serving through an uncertain drain.
        require(self.site.confirm_quiet() is None)
        self.reopen = True

    def _route(self, issuer, holder, end):
        online = self._check_route()
        if self.reopen and online:
            old = self.endpoint
            self.endpoint = self.site.reconnect(end)
            require(type(self.endpoint) is Endpoint and self.endpoint.host == old.host
                    and self.endpoint.session and self.endpoint.session != old.session)
            self.reopen = False
            online = self.endpoint.check(self.login.rehearsal)

        session = self.endpoint.session if online else None
        if session is not None:
            target = self.site.target(self.grant, self.worker)
            if target is None:
                if self.publishing:
                    self.withdraw()
                    self.phase = Phase.WITHDRAWN
                return
            require(type(target) is str and target == session)
        require(self.phase in (Phase.LOCAL, Phase.SERVING))
        self._monitor(end, fresh=session is not None and not self.publishing)
        if self.phase is Phase.LOCAL:
            self.check()
            issuer.verify()
            holder.verify()
            if not self.login.rehearsal:
                require(self.site.local_ready(self.grant, self.worker) is None)
            _remaining(end)
            self.phase = Phase.SERVING
        if session is None or self.publishing or self.warming_since is not None:
            return
        require(self.site.publishable(self.grant, self.worker, session) is None)
        if not self._check_route():
            return

        def authorized():
            self.check()
            require(self.observer.review(self.grant, self.worker) is None)
            require(self.site.target(self.grant, self.worker) == session)
            issuer.verify()
            holder.verify()
            _remaining(end)

        authorized()
        self.publishing = True
        # Recheck after the adapter's conditional read, at the actual write.
        try:
            posted = self.endpoint.publish(session, end, authorized)
            require(type(posted) is Publication)
        except BaseException:
            self.site.route_uncertain = True
            raise
        if posted is Publication.DEFERRED:
            self.publishing = False
        elif posted is Publication.OFFLINE:
            self._disconnect()
        else:
            require(posted is Publication.LIVE)
            if self._check_route():
                authorized()

    def inspect(self, code, pid, port, fd, device, inode):
        # Only the independently identified login may ask. The PID and FD
        # are lookup hints. Corroborate them before every positive reply.
        require(self.worker is None or self.worker == pid)
        require(code == b"V" or not port)
        require(code == b"F" or not (fd or device or inode))
        require(code in (b"V", b"F", b"A", b"W", b"R"))
        if port:
            require(self.phase is Phase.PROBING and pid and 1024 < port <= 65535)
        if pid:
            require(1 < pid < 2**31 and pid not in (
                self.login.owner.pid, self.login.holder.pid, self.login.issuer.pid))
        else:
            require(code == b"V" and self.phase is Phase.STARTING)
        if code in (b"W", b"R"):
            require(self.phase in (Phase.LOCAL, Phase.SERVING, Phase.WITHDRAWN))
            if not self.login.rehearsal:
                # Once a verified issuer has asked to stop, a failed check or
                # withdrawal must never turn that request into a crash retry.
                if code == b"R":
                    require(self.site.restarting(pid) is None)
                require(self.site.draining(pid) is None)
        require(self.observer.review(self.grant, pid or None, port or None) is None)
        if pid:
            self.worker = pid
        if code == b"F":
            require(self.phase is Phase.STARTING and fd > 2 and device and inode)
            require(self.observer.confirm_reader(self.grant, pid, fd, (device, inode)) is None)
            self.phase = Phase.PROBING
        elif code == b"A":
            # The trusted issuer sends A only after controller_session.login
            # has completed its authenticated checks on the selected models.
            require(self.phase is Phase.PROBING and self.connected)
            self.phase = Phase.LOCAL
        elif code in (b"W", b"R"):
            self.withdraw()
            self.phase = Phase.DRAINING
        elif port:
            self.connected = True
        self.check()

    def run(self, issuer, holder, started, startup):
        until = started + startup
        last = 0
        finished = {}
        while len(finished) < 2:
            self.check()
            require(time.monotonic() < until)
            self._check_route()
            peers = [p for p in (issuer, holder) if p not in finished]
            for peer in peers:
                peer.verify()
            # Keep a lost login observable during slow model initialization.
            readable = select.select([p.stream for p in peers], [], [], 1)[0]
            if not readable:
                continue
            peer = next(p for p in peers if p.stream in readable)
            end = min(until, deadline())
            frame = peer.read(REQUEST.size, end)
            code, stamp, pid, port, fd, dev, ino = REQUEST.unpack(frame)
            local = time.monotonic()
            age = (stamp_ns() - stamp) / 10**9
            require(0 <= age < app_lease.REPLY_WINDOW)
            issued = local - age
            end = min(end, issued + app_lease.REPLY_WINDOW)
            if code == b"D":
                require(self.phase is Phase.DRAINING and self.worker == pid and not (port or fd or dev or ino))
                finished[peer] = frame
                continue
            require(peer is issuer and stamp > last and not finished)
            last = stamp
            self.inspect(code, pid, port, fd, dev, ino)
            if code == b"V" and self.phase in (Phase.LOCAL, Phase.SERVING):
                self._route(issuer, holder, end)
            peer.send(frame, end)
            if self.phase in (Phase.LOCAL, Phase.SERVING, Phase.WITHDRAWN):
                until = issued + app_lease.LIFETIME
            elif code in (b"W", b"R"):
                until = time.monotonic() + startup  # wait for actual drain and retirement
        self.endpoint.check(self.login.rehearsal)
        self.check()
        require(self.site.retired(self.grant, self.worker) is None)
        self.check()
        return self.worker, finished


def serve(site, login, directory, endpoint, *, listener, inspector, loan, holder, issuer, spawn_lock, startup=1500):
    """Admit one approved worker. Consume three dedicated, connected streams.

    site.current() rechecks the protected release, account domains, enrollment,
    job instances, login session and gate. It returns the same Login or raises.
    All observations and route operations must be bounded. Keep the system
    reservation and fence on uncertainty. There is no implicit retry.
    """
    sockets = (listener, loan, holder, issuer)
    require(all(type(s) is socket.socket and s.fileno() >= 3 for s in sockets))
    require(len({s.fileno() for s in sockets}) == len(sockets))
    with loan, holder, issuer:
        require(type(login) is Login and type(endpoint) is Endpoint)
        require(type(startup) in (int, float) and 0 < startup <= 3600)
        operator = Link(issuer, login.issuer, spawn_lock, audit_session=login.audit_session)
        background = Link(holder, login.holder, spawn_lock)

        def witnessed():
            current = site.current()
            require(type(current) is Login and current == login)
            require(inspector.generation(listener) == login.listener)

        attempt = None

        def empty():
            witnessed()
            current = endpoint if attempt is None else attempt.endpoint
            current.check(login.rehearsal)
            require(site.idle(login) is None)
            witnessed()

        empty()
        identity = None if login.rehearsal else site.exchange.name
        with controller_guard.claim(directory, login.boot, empty, attempt=identity) as sealed:
            def check():
                sealed()
                witnessed()

            check()
            require(site.authorize(login) is None)
            empty()
            controller_listener.send(loan, listener, inspector, peer=login.holder, generation=login.listener,
                                     rehearsal=login.rehearsal, spawn_lock=spawn_lock)
            holder_fd, = struct.unpack("!I", background.read(4, deadline()))
            require(2 < holder_fd < 2**31)
            grant = login.grant(secrets.token_hex(16))
            observer = site.observer(grant, holder_fd)
            require(observer.review(grant, None) is None)
            check()
            ticket = login.ticket(grant)
            end = deadline()
            background.send(ticket, end)
            operator.send(ticket, end)
            attempt = _Attempt(site, login, grant, observer, endpoint, check)
            try:
                pid, finished = attempt.run(operator, background, time.monotonic(), startup)
            except Exception:
                if not login.rehearsal and attempt.worker is not None:
                    site.observe_loss(attempt.worker)
                raise
            finally:
                attempt.withdraw()
        # Both roles have retired and the guard is clear. Leave both
        # connections open until peers have acknowledged the final echo.
        end = deadline()
        for peer, frame in finished.items():
            peer.send(frame, end)
        for peer in finished:
            require(_bytes(peer.stream, 1, end, spawn_lock) == b"")
        return pid
