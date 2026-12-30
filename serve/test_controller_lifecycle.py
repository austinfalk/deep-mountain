"""Exercise the three roles, gate, child, key and readiness together.

The worker is an unprivileged protocol fixture on an ephemeral port. The
three job identities, routing and launchd observations are synthetic. The
Darwin descriptor tests live next to their implementations.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
import fcntl
import http.client
import json
import os
from pathlib import Path
import select
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

import app_reservation
import app_worker
import controller_guard
import controller_peer
import controller_protocol as protocol
import controller_roles as roles
import controller_session as session
import controller_supervisor as supervisor
import controller_transition as transition
import controller_worker
from test_controller_guard import stamp as incident
from test_controller_health import PLAN, catalog
from test_controller_supervisor import HOST, LOGIN, WATCH, active
from test_controller_transition import Site


def child():
    """Minimal challenge, two queue drains, HTTP and lease exchange."""
    listen, control, reader = map(int, sys.argv[2:])
    before = os.fstat(reader)
    assert before.st_size == before.st_nlink == 0 and before.st_uid == os.getuid()
    Path("reader").write_text(f"{os.getpid()} {reader} {before.st_dev} {before.st_ino}")
    with socket.socket(fileno=listen) as tcp, socket.socket(fileno=control) as c:
        tcp.setblocking(False)
        c.settimeout(5)
        c.sendall(b"?")
        if c.recv(1) != b"S":
            return
        token = os.read(reader, 4096)
        os.close(reader)
        assert len(token) == 64
        for stage in (b"R", b"O"):
            for _ in range(128):
                try:
                    tcp.accept()[0].close()
                except BlockingIOError:
                    break
            else:
                return
            c.sendall(stage)
            if stage == b"R" and c.recv(1) != b"A":
                return
        while True:
            ready = select.select([c, tcp], [], [], .05)[0]
            if c in ready:
                assert c.recv(1) == b""
                break
            if Path("exit").exists():
                raise SystemExit(7)
            if Path("renew").exists():
                Path("renew").unlink()
                challenge = b"N" + os.urandom(16)
                c.sendall(challenge)
                if c.recv(17, socket.MSG_WAITALL) != challenge:
                    return
                c.sendall(b"K")
                Path("renewed").touch()
            if tcp not in ready:
                continue
            with tcp.accept()[0] as request:
                request.settimeout(4)
                raw = b""
                while b"\r\n\r\n" not in raw:
                    piece = request.recv(4096)
                    if not piece:
                        return
                    raw += piece
                    assert len(raw) < 8192
                lines = raw.split(b"\r\n")
                approved = b"Authorization: Bearer " + token in lines or b"X-Api-Key: " + token in lines
                if lines[0] == b"GET /health HTTP/1.1":
                    status, response = 200, {"status": "ok"}
                elif approved and lines[0] == b"GET /v1/models HTTP/1.1":
                    status, response = 200, catalog()
                else:
                    status, response = 401, {}
                payload = json.dumps(response).encode()
                headers = f"HTTP/1.1 {status} fixture\r\nContent-Length: {len(payload)}\r\n\r\n"
                request.sendall(headers.encode() + payload)
        Path("drained").touch()


class Installation(Site):
    """Adapter shared by the attended transition and startup controller."""
    def __init__(self, case):
        super().__init__(case)
        self.baseline = replace(self.baseline, session=WATCH)
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.gate = self.stack.enter_context((self.private / "gate").open("x+b"))
        fcntl.flock(self.gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.listener = self.stack.enter_context(app_worker.reservation())
        self.stack.enter_context(patch.object(app_reservation, "PORT", self.listener.getsockname()[1]))
        self.login = replace(LOGIN, holder=LOGIN.holder._replace(uid=os.getuid(), gid=os.getuid()))
        self.stack.enter_context(patch.object(controller_peer, "verify", self.peer))
        self.stack.enter_context(patch.object(protocol, "_self", self.identity))
        self.stack.enter_context(patch.object(os, "getppid", return_value=1))
        self.stack.enter_context(patch.object(app_worker, "_check_gate", self.check_gate))
        self.stack.enter_context(patch.object(controller_worker, "command", self.command))
        self.pool = self.stack.enter_context(ThreadPoolExecutor(max_workers=2))
        self.desired = None
        self.online = True
        self.source = session.Rehearsal()
        self.session = WATCH
        self.fail = None
        self.worker = None
        self.published = []
        self.received = []
        self.grants = set()

    def peer(self, channel, *, pid, uid, gid, audit_session=None):
        self.case.assertEqual(channel.family, socket.AF_UNIX)
        if audit_session is not None:
            self.case.assertEqual((pid, audit_session), (self.login.issuer.pid, self.login.audit_session))
        return next(p for p in (self.login.owner, self.login.holder, self.login.issuer) if p[:3] == (pid, uid, gid))

    def identity(self):
        holder = threading.get_ident() == self.holder_thread
        return protocol.Identity(*(self.login.holder if holder else self.login.issuer)[:3])

    def check_gate(self, fd, fds, output):
        self.case.assertEqual(self.gate.fileno(), fd)
        with (self.private / "gate").open("rb") as check, self.case.assertRaises(BlockingIOError):
            fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def command(self, app, plan, port, listener, control, reader, *, catalog_only):
        self.case.assertEqual((port, catalog_only), (app_reservation.PORT, False))
        return [sys.executable, "-IBS", "-c", "import runpy,sys;sys.path.insert(0,sys.argv[1]);"
                "sys.argv=sys.argv[2:];runpy.run_path(sys.argv[0],run_name='__main__')",
                str(Path(__file__).resolve().parent), str(Path(__file__).resolve()), "child",
                str(listener), str(control), str(reader)]

    def current(self):
        if self.fail == "logout":
            return replace(self.login, audit_session=self.login.audit_session + 1)
        return self.login

    def generation(self, listener=None):
        if listener is None:
            return super().generation()
        self.case.assertEqual(listener.getsockname(), self.listener.getsockname())
        return self.login.listener

    def idle(self, login):
        self.case.assertEqual(login, self.login)
        self.case.assertTrue(self.worker is None or self.worker.poll() is not None)

    def authorize(self, login):
        self.case.assertEqual(self.route.read_text(), "off")
        self.case.assertTrue((self.state / "active").is_file())

    def observer(self, grant, fd):
        self.case.assertNotIn(grant.nonce, self.grants)
        self.grants.add(grant.nonce)
        self.grant = grant
        self.holder_fd = fd
        return self

    def review(self, grant, pid, connected=None):
        if pid is not None:
            self.case.assertEqual(pid, self.worker.pid)
            self.case.assertIsNone(self.worker.poll())
        if connected:
            self.received.append(connected)

    def verify(self, child, exe, listener, generation, fd):
        self.case.assertEqual((listener.fileno(), generation), (self.holder_fd, self.login.listener))
        self.case.assertIsNone(child.poll())
        self.worker = child

    def confirm_reader(self, grant, pid, fd, identity):
        facts = (self.private / "reader").read_text().split()
        self.case.assertEqual(tuple(map(int, facts)), (pid, fd, *identity))
        if self.fail == "reader":
            raise protocol.Refused

    def retired(self, grant, pid):
        self.case.assertEqual(self.worker.pid, pid)
        self.case.assertEqual(self.worker.poll(), 0)
        self.case.assertTrue((self.private / "drained").is_file())
        self.case.assertIsNone(self.desired)

    def target(self, grant, pid):
        return self.desired

    def publishable(self, grant, pid, session):
        self.case.assertEqual((self.worker.pid, self.desired, session), (pid, self.session, self.session))
        self.case.assertEqual(self.checks, ["authenticated", "poll"] + (["endpoint"] if self.published else []))
        self.case.assertFalse(self.window.exists())

    def expose(self, session, deadline, authorized):
        authorized()
        self.case.assertGreater(deadline, time.monotonic())
        self.published.append(session)
        self.route.write_text(session)
        if self.fail == "publish":
            raise InterruptedError
        return supervisor.Publication.LIVE

    def remove(self, session):
        self.case.assertIn(self.route.read_text(), (session, "off"))
        self.published.append("off")
        self.route.write_text("off")

    def status(self):
        data = active().replace(WATCH.encode(), self.session.encode())
        return {"off": b"{}", self.session: data}[self.route.read_text()], self.online

    def confirm_quiet(self):
        self.case.assertEqual(self.route.read_text(), "off")
        if self.fail == "busy":
            raise protocol.Refused

    def reconnect(self, end):
        self.case.assertEqual(self.route.read_text(), "off")
        self.case.assertTrue(self.online)
        self.session = self.desired = f"{len(self.published):016x}"
        return supervisor.Endpoint(HOST, self.session, self.status, self.expose, self.remove, rehearsal=True)

    def pair(self):
        return tuple(self.stack.enter_context(sock) for sock in socket.socketpair())

    def admit(self, state):
        direct, partner = self.pair()
        a, b = self.pair()
        c, d = self.pair()
        e, f = self.pair()

        def background():
            self.holder_thread = threading.get_ident()
            return roles.hold(self.login, session.Decisions(), owner=b, direct=direct, loan=d, inspector=self,
                              gate=self.gate.fileno, settings=lambda: None, app=self.private / "Fixture.app",
                              plan=PLAN, home=self.private, directory=self.private, opened=lambda pid: None,
                              spawn_lock=threading.Lock(), startup=12)

        def owner():
            routing = supervisor.Endpoint(HOST, WATCH, self.status, self.expose, self.remove, rehearsal=True)
            return supervisor.serve(self, self.login, self.state, routing, listener=self.listener,
                                    inspector=self, loan=c, holder=a, issuer=e, spawn_lock=threading.Lock(), startup=12)

        def drain(pid, check):
            self.case.assertEqual(self.route.read_text(), "off")
            check()

        self.futures = [self.pool.submit(task) for task in (background, owner)]
        self.issued = ExitStack()
        self.stack.callback(self.abort)
        self.pid, self.check = self.issued.enter_context(roles.issue(
            self.login, session.Decisions(), owner=f, direct=partner, plan=PLAN,
            source=self.source, drain=drain, spawn_lock=threading.Lock(), startup=12))
        super().admit(state)
        self.case.assertIsNotNone(self.worker)
        self.case.assertEqual(self.route.read_text(), "off")

    def abort(self):
        # Always let a failed test propagate cancellation through the real
        # contexts. Do not convert a lost endpoint into an orderly stop.
        try:
            self.issued.__exit__(InterruptedError, InterruptedError(), None)
        except (RuntimeError, ValueError, OSError):
            pass

    def proof(self):
        if self.worker and self.worker.poll() is None:
            self.check()
            return transition.stamp_ns(), self.pid, 2**43, self.login.listener
        return super().proof()

    def publish(self, state, route, owner):
        if state.roles != transition.SIGNED:
            return super().publish(state, route, owner)
        self.case.assertEqual(owner, self.proof()[1:])
        self.desired = route
        self.check()
        self.case.assertEqual(self.route.read_text(), route)

    def withdraw_exact(self, state):
        if state.roles != transition.SIGNED:
            return super().withdraw_exact(state)
        self.desired = None
        if self.route.read_text() == self.session:
            self.check()
        self.case.assertEqual(self.route.read_text(), "off")

    def retire(self, state):
        self.issued.close()
        for task in self.futures:
            self.case.assertEqual(task.result(5), self.pid)
        super().retire(state)


@unittest.skipIf(os.getuid() == 0 or os.getgid() == 0, "requires an unprivileged file owner")
class Lifecycle(unittest.TestCase):
    def interrupted(self, when):
        site = Installation(self)
        if when in ("reader", "publish"):
            site.fail = when
            with self.assertRaises((RuntimeError, ValueError, OSError)):
                transition.adopt(site, site.baseline)
        else:
            transition.adopt(site, site.baseline)
            if when == "logout":
                site.fail = when
            elif when == "busy":
                site.fail = when
                site.online = False
            elif when == "worker":
                (site.private / "exit").touch()
                self.assertEqual(site.worker.wait(4), 7)
            elif when == "issuer":
                site.abort()
            else:
                self.fail("unsupported failure")
            # All three paths must be observable without a clean retirement.
            if when != "issuer":
                with self.assertRaises((RuntimeError, AssertionError, ValueError, OSError)):
                    site.check()
        site.abort()
        for task in site.futures:
            self.assertIsNotNone(task.exception(6))
        self.assertEqual(site.route.read_text(), "off")
        self.assertEqual(site.published, [] if when == "reader" else [WATCH, "off"])
        self.assertIsNotNone(site.worker.poll())
        with socket.socket() as other, self.assertRaises(OSError):
            other.bind(site.listener.getsockname())
        marker = site.state / "active"
        self.assertTrue(marker.is_file())
        with self.assertRaises(FileExistsError), controller_guard.claim(site.state, LOGIN.boot, lambda: None):
            self.fail("restarted after interrupted service")
        controller_guard.reconcile(site.state, LOGIN.boot, incident(marker), lambda: site.idle(site.login))
        self.assertFalse(marker.exists())
        self.assertEqual(len(site.grants), 1)

    def test_publication_effect_then_error_withdraws(self):
        self.interrupted("publish")

    def test_reader_failure_never_publishes(self):
        self.interrupted("reader")

    def test_login_session_changed(self):
        self.interrupted("logout")

    def test_worker_lost(self):
        self.interrupted("worker")

    def test_issuer_lost(self):
        self.interrupted("issuer")

    def test_unconfirmed_backend_drain_fences_the_worker(self):
        self.interrupted("busy")

    def test_repeated_outages_preserve_one_authenticated_worker_through_drain(self):
        site = Installation(self)
        transition.adopt(site, site.baseline)
        worker = site.worker
        for _ in range(2):
            previous = site.session
            site.online = False
            site.check()
            self.assertEqual(site.route.read_text(), "off")
            self.assertTrue((site.state / "active").is_file())
            for status, headers in ((401, {}), (200, {"X-Api-Key": site.source(site.grant)})):
                with closing(http.client.HTTPConnection(*site.listener.getsockname(), timeout=3)) as client:
                    client.request("GET", "/v1/models", headers=headers)
                    with client.getresponse() as response:
                        self.assertEqual(response.status, status)
                        if status == 200:
                            self.assertEqual(json.loads(response.read()), catalog())
            (site.private / "renew").touch()
            end = time.monotonic() + 4
            while not (site.private / "renewed").exists():
                self.assertLess(time.monotonic(), end)
                time.sleep(.01)
            (site.private / "renewed").unlink()
            site.check()
            self.assertEqual(site.route.read_text(), "off")
            site.online = True
            site.check()
            self.assertNotEqual(site.session, previous)
            self.assertEqual(site.route.read_text(), site.session)
            self.assertIs(site.worker, worker)
            self.assertIsNone(worker.poll())
            self.assertEqual(len(site.grants), 1)
        site.desired = None
        site.check()
        site.retire(site.observe())
        self.assertFalse((site.state / "active").exists())
        self.assertEqual(site.published[1::2], ["off"] * 3)

    def test_adopt_renew_rollback(self):
        site = Installation(self)
        before = site.listener.getsockname()
        transition.adopt(site, site.baseline)
        self.assertEqual(len({p for p in site.received if type(p) is int}), 10)
        self.assertEqual(sum(isinstance(s, socket.socket) for s in site.received), 1)
        self.assertEqual(site.published, [WATCH])
        (site.private / "renew").touch()
        end = time.monotonic() + 4
        while not (site.private / "renewed").is_file():
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)
        site.reacquire()
        transition.rollback(site, site.baseline)
        self.assertEqual(site.published, [WATCH, "off"])
        self.assertFalse((site.state / "active").exists())
        self.assertEqual(site.listener.getsockname(), before)
        self.assertEqual(site.route.read_text(), "original")


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "child":
        child()
    else:
        unittest.main()
