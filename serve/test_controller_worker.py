"""Run a real local descriptor exchange and child without starting launchd or an engine.

The fixture substitutes the deployment, kernel identity and protected gate
metadata. Tests for the Darwin identities and gate live beside those modules.
"""
from array import array
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import app_lease
import app_plan
import app_reservation
import app_worker
import controller_peer as peer
import controller_protocol as protocol
import controller_session as session
import controller_worker as runner
import service


# Only synthetic bytes enter the fixture. Observe the cursor and empty
# descriptor before requesting authorization, then require actual EOF on revoke.
CHILD = r"""
import os, sys, socket, select, time, stat, fcntl
from pathlib import Path
listen, ctrl, key, gate = map(int, sys.argv[1:])
c = socket.socket(fileno=ctrl)
c.settimeout(5)
def expect(want):
    got = c.recv(1)
    if not got:
        Path("refused").touch()
        sys.exit(0)
    assert got == want
os.fstat(listen)
os.fstat(gate)
entry = os.fstat(key)
assert entry.st_uid == os.getuid() and entry.st_mode == stat.S_IFREG | 0o600
assert entry.st_nlink == entry.st_size == 0
assert fcntl.fcntl(key, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
Path("identity").write_text(f"{os.getpid()} {key} {entry.st_dev} {entry.st_ino}")
assert os.lseek(key, 0, os.SEEK_CUR) == 0
assert not any("fixture-value" in v for v in os.environ.values())
assert not any(v == "fixture-value" for v in sys.argv)
Path("entered").touch()
c.sendall(b"??" if Path("malformed").exists() else b"?")
expect(b"S")
with open("/dev/fd/" + str(key), "rb") as incoming:
    assert incoming.read() == b"fixture-value"
Path("accepted").touch()
c.sendall(b"R")
expect(b"A")
c.sendall(b"O")
while True:
    if select.select([c], [], [], .01)[0]:
        assert c.recv(1) == b""
        Path("drained").touch()
        break
    if Path("leave").exists():
        sys.exit(7)
    if Path("renew").exists():
        Path("renew").unlink()
        challenge = b"N" + bytes(range(16))
        c.sendall(challenge)
        reply = c.recv(17)
        if not reply:
            Path("drained").touch()
            break
        while len(reply) < 17:
            more = c.recv(17 - len(reply))
            assert more
            reply += more
        assert reply == challenge
        if not Path("skip").exists():
            c.sendall(b"K")
        Path("renewed").touch()
"""


def wait_until(condition, timeout=6):
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("fixture timeout")
        time.sleep(.005)


class Fixture:
    def __init__(self, grant):
        self.grant = grant
        self.generation_id = grant.listener
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.deny = threading.Event()
        self.disclosures = 0
        self.worker = None
        self.version = 1
        self.error = None
        self.inspected = set()
        self.confirmed = False

    def generation(self, listener):
        return self.generation_id

    def verify(self, child, exe, listener, generation, fd):
        protocol.require(child.poll() is None and self.generation_id == generation)
        self.inspected.add(child.pid)

    def decision(self, grant, pid):
        protocol.require(not self.deny.is_set())
        if pid is not None:
            protocol.require(pid in self.inspected)
            if self.worker is not None:
                protocol.require(pid == self.worker)
            self.worker = pid

    def token(self, grant):
        protocol.require(self.confirmed and self.worker in self.inspected)
        self.disclosures += 1
        return "fixture-value"

    def armed(self, pid):
        protocol.require(pid == self.worker and not self.ready.is_set())
        self.ready.set()

    def corroborate(self, grant, pid, fd, identity):
        actual = tuple(map(int, (self.directory / "identity").read_text().split()))
        protocol.require(grant == self.grant and actual == (pid, fd, *identity))
        self.confirmed = True

    def issue(self, sock):
        try:
            protocol.issue(sock, protocol.Attempt(self.grant, self.decision),
                           self.corroborate, self.token, self.armed, self.stop, spawn_lock=threading.Lock(), startup=8)
        except Exception as exc:
            self.error = type(exc)


@unittest.skipIf(os.getuid() == 0 or os.getgid() == 0, "a real unprivileged reader owner is required")
class Flow(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.gate = self.stack.enter_context((self.home / "gate").open("x+b"))
        fcntl.flock(self.gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.listener = self.stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        self.listener.bind((service.HOST, 0))
        self.listener.listen()
        self.listener.setblocking(False)
        self.port = self.listener.getsockname()[1]
        self.assertNotEqual(self.port, service.PORT)
        self.stack.enter_context(patch.object(app_reservation, "PORT", self.port))
        # The pinned engine requires the credential owner to match its UID.
        # Make only the holder the real file owner. An issuer UID check
        # instead of a worker UID check would reject a correct transfer.
        other = max(os.getuid(), os.getgid()) + 1
        self.sender = protocol.Identity(os.getpid(), other, other)
        self.holder = protocol.Identity(120001, os.getuid(), os.getuid())
        self.grant = protocol.Grant("1"*32, "2"*32, "3"*64, secrets.token_hex(16),
                                    self.sender, self.holder, 19, self.port)
        self.stack.enter_context(patch.object(protocol, "_self", side_effect=lambda:
                                              self.holder if threading.current_thread() is threading.main_thread()
                                              else self.sender))
        self.stack.enter_context(patch.object(app_worker, "_check_gate", side_effect=self.require_gate))
        self.stack.enter_context(patch.object(runner, "command", side_effect=self.command))

    def require_gate(self, fd, fds, output):
        self.assertEqual(fd, self.gate.fileno())
        self.assertNotIn(fd, fds)

    def command(self, app, plan, port, listener, control, reader, **kwargs):
        return [sys.executable, "-IBS", "-c", CHILD, str(listener), str(control), str(reader),
                str(self.gate.fileno())]

    @contextmanager
    def session(self, fixture, attempt=None):
        def observed(sock, *, pid, uid, gid):
            return peer.Peer(pid, uid, gid, fixture.version)

        left, right = socket.socketpair()
        with left, right, patch.object(peer, "verify", side_effect=observed):
            fixture.directory = self.home
            issuer = threading.Thread(target=fixture.issue, args=(left,), daemon=True)
            issuer.start()
            try:
                if attempt is None:
                    attempt = protocol.Attempt(fixture.grant, fixture.decision)
                with runner.worker(right, attempt, listener=self.listener, inspector=fixture,
                                   gate=self.gate.fileno, settings=lambda: None, home=self.home,
                                   app=self.home / "Test.app", plan={}, directory=self.home, startup=8) as current:
                    yield current
            finally:
                fixture.stop.set()
                right.close()
                issuer.join(10)
                self.assertFalse(issuer.is_alive())

    def test_two_fresh_generations_share_gate_and_listener_and_read_from_zero(self):
        pids = set()
        for _ in range(2):
            fixture = Fixture(replace(self.grant, nonce=secrets.token_hex(16)))
            with self.session(fixture) as (child, check, withdrawn):
                self.assertTrue(fixture.ready.wait(2))
                pids.add(child.pid)
                check()
                self.assertTrue((self.home / "accepted").exists())
                (self.home / "renew").touch()
                wait_until((self.home / "renewed").exists)
                check()
                self.assertEqual(fixture.disclosures, 1)
                with (self.home / "gate").open("rb") as another, self.assertRaises(BlockingIOError):
                    fcntl.flock(another, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fixture.stop.set()
                self.assertTrue(withdrawn(3))
            self.assertIsNone(fixture.error)
            self.assertEqual(child.returncode, 0)
            for n in ("entered", "accepted", "renewed", "drained"):
                (self.home / n).unlink()
        self.assertEqual(len(pids), 2)

    def test_bad_engine_challenge_gets_no_bytes(self):
        (self.home / "malformed").touch()
        fixture = Fixture(self.grant)
        with self.assertRaises(protocol.Refused), self.session(fixture):
            self.fail("bad handshake opened")
        self.assertTrue((self.home / "entered").exists())
        self.assertFalse((self.home / "accepted").exists())
        self.assertEqual(fixture.disclosures, 0)

    def test_wrong_child_file_never_queries_source(self):
        for field in ("pid", "fd", "inode"):
            fixture = Fixture(self.grant)
            corroborate = fixture.corroborate

            def changed(grant, pid, fd, identity):
                corroborate(grant, pid + (field == "pid"), fd + (field == "fd"),
                            (identity[0], identity[1] + (field == "inode")))

            fixture.corroborate = changed
            with self.subTest(field=field), self.assertRaises((protocol.Refused, OSError)), self.session(fixture):
                self.fail("a different credential file was authorized")
            self.assertEqual(fixture.disclosures, 0)
            self.assertFalse((self.home / "accepted").exists())

    def test_missing_engine_receipt_fences_an_orderly_withdrawal(self):
        fixture = Fixture(self.grant)
        (self.home / "skip").touch()
        with self.assertRaises(protocol.Refused), self.session(fixture) as (child, _, withdrawn):
            self.assertTrue(fixture.ready.wait(2))
            (self.home / "renew").touch()
            wait_until((self.home / "renewed").exists)
            fixture.stop.set()
            withdrawn(3)
        self.assertIsNone(fixture.error)
        self.assertEqual(child.returncode, 0)

    def test_mismatched_or_replayed_decision(self):
        fixture = Fixture(self.grant)
        attempt = protocol.Attempt(replace(self.grant, nonce="4"*32), fixture.decision)
        for _ in range(2):
            with self.assertRaises((ValueError, protocol.Refused, OSError)), self.session(fixture, attempt):
                self.fail("wrong grant opened")
        self.assertEqual(fixture.disclosures, 0)
        self.assertFalse((self.home / "entered").exists())

    def test_signed_launch_purpose_and_grant_cannot_change(self):
        fixture = Fixture(self.grant)
        attempt = protocol.Attempt(replace(self.grant, catalog_only=True), fixture.decision)
        with self.assertRaises(AttributeError):
            attempt.grant = fixture.grant
        with self.assertRaises((ValueError, protocol.Refused, OSError)), self.session(fixture, attempt):
            self.fail("catalog-only authorization was used for a full launch")
        self.assertEqual(fixture.disclosures, 0)
        self.assertFalse((self.home / "entered").exists())

    def test_check_failure_during_lookup_never_fills(self):
        fixture = Fixture(self.grant)
        def interrupted(grant):
            fixture.deny.set()
            return "fixture-value"
        fixture.token = interrupted
        with self.assertRaises((protocol.Refused, OSError)), self.session(fixture):
            self.fail("denial delivered a token")
        self.assertFalse((self.home / "accepted").exists())
        self.assertFalse(fixture.ready.is_set())

    def test_peer_generation_change_before_delivery(self):
        fixture = Fixture(self.grant)
        original = fixture.verify
        def changed(*args):
            original(*args)
            fixture.version += 1
        fixture.verify = changed
        with self.assertRaises(protocol.Refused), self.session(fixture):
            self.fail("identity drift")
        self.assertEqual(fixture.disclosures, 0)

    def test_authority_withdrawal_at_renewal_drains_and_reaps(self):
        fixture = Fixture(self.grant)
        with self.session(fixture) as (child, check, _):
            self.assertTrue(fixture.ready.wait(2))
            fixture.deny.set()
            (self.home / "renew").touch()
            self.assertEqual(child.wait(timeout=4), 0)
            with self.assertRaises((protocol.Refused, app_lease.LeaseError)):
                check()
        self.assertEqual(fixture.disclosures, 1)
        self.assertFalse((self.home / "renewed").exists())

    def test_engine_loss_is_terminal_even_if_inspector_said_ready(self):
        fixture = Fixture(self.grant)
        with self.assertRaises(runner.WorkerExited):
            with self.session(fixture) as (child, check, _):
                self.assertTrue(fixture.ready.wait(2))
                (self.home / "leave").touch()
                self.assertEqual(child.wait(timeout=4), 7)
        self.assertEqual(fixture.disclosures, 1)

    def test_gate_or_listener_change_during_teardown(self):
        fixture = Fixture(self.grant)
        with self.assertRaises(protocol.Refused):
            with self.session(fixture) as (child, _, __):
                fixture.generation_id += 1
        self.assertEqual(child.returncode, 0)

    def test_failed_first_invocation_consumes_the_decision(self):
        fixture = Fixture(self.grant)
        fixture.deny.set()
        attempt = protocol.Attempt(self.grant, fixture.decision)
        with self.assertRaises(protocol.Refused), self.session(fixture, attempt):
            self.fail("denied")
        fixture.deny.clear()
        with self.assertRaises(protocol.Refused), self.session(fixture, attempt):
            self.fail("replay")
        self.assertEqual(fixture.disclosures, 0)

    def test_issuer_can_renew_while_http_check_runs_and_holds_through_replacement(self):
        self._exercise_pair(fail_health=False)

    def test_failed_health_after_arming_fences_both_decisions(self):
        self._exercise_pair(fail_health=True)

    def test_reviewed_login_file_reaches_two_workers_only_after_reader_confirmation(self):
        # Exercise the login-key path with a separate synthetic home and
        # the existing ephemeral test listener. Never bind a service port.
        with tempfile.TemporaryDirectory() as scratch, patch.object(Path, "home", return_value=Path(scratch).resolve()):
            key = session.LoginKey.path()
            key.parent.parent.mkdir(mode=0o700)
            key.parent.mkdir(mode=0o700)
            key.write_bytes(b"fixture-value\n")
            key.chmod(0o600)
            info = key.stat()
            if sys.platform != "darwin":
                self.stack.enter_context(patch.object(session.controller_volume, "volume_uuid", return_value="a" * 32))
            volume = session.controller_volume.volume_uuid(key, info)
            source = session.LoginKey((volume, info.st_ino, info.st_mtime_ns, info.st_size, 0o600))
            with patch.object(app_reservation, "PORT", service.PORT), \
                    patch.object(service, "PORT", self.port):
                self._exercise_pair(fail_health=False, source=source)
            self.assertTrue(os.path.samestat(key.stat(), info))
            self.assertEqual(key.read_bytes(), b"fixture-value\n")

    def _exercise_pair(self, fail_health, source=None):
        login, background = session.Decisions(), session.Decisions()
        if source is None:
            with patch.object(secrets, "token_hex", return_value="fixture-value"):
                source = session.Rehearsal()
        else:
            checked = source._checked

            def reviewed(path):
                self.assertTrue(fixture.confirmed)
                self.assertIn(fixture.worker, fixture.inspected)
                return checked(path)

            self.stack.enter_context(patch.object(source, "_checked", side_effect=reviewed))

        for _ in range(2):
            grant = replace(self.grant, nonce=secrets.token_hex(16))
            fixture = Fixture(grant)
            fixture.directory = self.home
            done = []

            def observe(sock, *, pid, uid, gid):
                return peer.Peer(pid, uid, gid, 1)

            def health(value, plan, check, token):
                self.assertEqual(value, grant)
                check(value, None)
                self.assertEqual(token(value), "fixture-value")
                (self.home / "renew").touch()
                wait_until((self.home / "renewed").exists)
                check(value, None)
                if fail_health:
                    raise ValueError("fixture health failed")

            spawn_lock = threading.Lock()
            receive = protocol.credential.receive_writer

            @contextmanager
            def guarded(*args):
                self.assertTrue(spawn_lock.locked())
                with receive(*args) as handle:
                    yield handle
                    self.assertFalse(spawn_lock.locked())

            def verify(value, pid, sock):
                self.assertFalse(spawn_lock.locked())
                fixture.decision(value, pid)

            def owner():
                try:
                    with session.login(left, login, grant, {}, fixture.corroborate, source, verify,
                                       spawn_lock=spawn_lock, startup=8) as (pid, check):
                        check()
                        self.assertTrue(fixture.ready.wait(3))
                        self.assertEqual(pid, fixture.worker)
                    done.append(True)
                except BaseException as exc:
                    done.append(type(exc))

            left, right = socket.socketpair()
            with left, right, patch.object(peer, "verify", side_effect=observe), \
                    patch.object(protocol.credential, "receive_writer", side_effect=guarded), \
                    patch.object(session.controller_health, "verify", side_effect=health), \
                    patch.object(session.os, "getppid", return_value=1):
                thread = threading.Thread(target=owner, daemon=True)
                thread.start()
                try:
                    pid = session.hold(right, background, grant, fixture.decision,
                                       inspector=fixture, gate=self.gate.fileno, listener=self.listener,
                                       settings=lambda: None, app=self.home / "Test.app", home=self.home,
                                       plan={}, opened=fixture.armed, directory=self.home, startup=8)
                except protocol.Refused:
                    if not fail_health:
                        raise
                    thread.join(10)
                    self.assertEqual(done, [ValueError])
                    self.assertTrue((self.home / "drained").exists())
                    for decision in (login, background):
                        with self.assertRaises(protocol.Refused), decision.consume(
                                replace(grant, nonce=secrets.token_hex(16))):
                            self.fail("attempt following ambiguous exit")
                    return
                finally:
                    thread.join(10)
                self.assertFalse(fail_health)
                self.assertEqual(done, [True])
                self.assertEqual(pid, fixture.worker)
            for n in ("entered", "accepted", "renewed", "drained"):
                (self.home / n).unlink()


class Contract(unittest.TestCase):
    def test_withdrawal_never_accepts_a_descriptor(self):
        first, second = socket.socketpair()
        with first, second, tempfile.TemporaryFile() as unexpected:
            control = protocol.Admission(first, None, None, 0)
            second.sendmsg([b"W"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [unexpected.fileno()]))])
            second.shutdown(socket.SHUT_WR)
            with self.assertRaises(protocol.Refused):
                control.withdrawn(1)

    def test_lost_issuer_cannot_pose_as_a_clean_withdrawal(self):
        for reply in (b"", b"X", b"WW"):
            first, second = socket.socketpair()
            with first, second:
                control = protocol.Admission(first, None, None, 0)
                second.sendall(reply)
                second.shutdown(socket.SHUT_WR)
                with self.assertRaises(protocol.Refused):
                    control.withdrawn(1)

    def test_provider_error_is_not_attached_to_the_reported_exception(self):
        def sensitive(_):
            raise RuntimeError("private fixture")
        with self.assertRaises(protocol.Refused) as error:
            protocol._lookup(sensitive, None)
        self.assertIsNone(error.exception.__context__)

    def test_command_keeps_production_out_of_the_trial(self):
        plan = app_plan.plan()
        app = Path("/protected/Service.app")
        with self.assertRaises(ValueError):
            app_plan.render(app, plan, service.PORT, 7, 8, 9)
        args = runner.command(app, plan, service.PORT, 7, 8, 9)
        self.assertEqual(args[args.index("--api-key-file")+1], "/dev/fd/9")
        self.assertIn("--api-key-strict", args)
        self.assertIn("--no-plugins", args)
        self.assertIn(plan["default"], args[args.index("--model")+1])
        self.assertEqual(args[-3:], ["--serve", "--reserved-fds", "7,8"])
        with self.assertRaises(protocol.Refused):
            runner.command(app, plan, service.PORT, 7, 8, 9, catalog_only=True)
        with self.assertRaises(protocol.Refused):
            runner.command(app, plan, service.PORT, 7, 7, 9)

    def test_grant_requires_distinct_roles_and_exact_boundaries(self):
        a = protocol.Identity(11, 12, 13)
        b = protocol.Identity(21, 22, 22)
        grant = protocol.Grant("1"*32, "2"*32, "3"*64, "4"*32, a, b, 19, service.PORT)
        for bad in (dict(holder=a), dict(issuer=b), dict(enrollment="stale"), dict(release="x"*64),
                    dict(listener=True), dict(port=0), dict(listener=1<<64), dict(nonce="old"),
                    dict(catalog_only=1), dict(catalog_only=True)):
            with self.assertRaises(protocol.Refused):
                replace(grant, **bad)
        self.assertNotEqual(grant.hello(), replace(grant, listener=20).hello())


if __name__ == "__main__":
    unittest.main()
