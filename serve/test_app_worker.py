"""Offline controller tests. No engine, native library, TCP listener or installed key."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import fcntl
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import app_lease
import app_worker as worker


class Prerequisites(unittest.TestCase):
    def test_refuses_root_and_mismatched_ids(self):
        for uid, euid, gid, egid in ((0, 0, 1, 1), (1, 2, 3, 3), (1, 1, 2, 3)):
            with self.subTest(ids=(uid, euid, gid, egid)), \
                    patch.object(os, "getuid", return_value=uid), patch.object(os, "geteuid", return_value=euid), \
                    patch.object(os, "getgid", return_value=gid), patch.object(os, "getegid", return_value=egid), \
                    patch.object(socket, "socket") as opening:
                with self.assertRaises(worker.Refused), worker.reservation():
                    self.fail("unsafe controller admitted")
                opening.assert_not_called()

    def test_private_nonblocking_reservation(self):
        with patch.object(worker, "unprivileged"), patch.object(socket, "socket") as opening:
            listener = opening.return_value.__enter__.return_value
            listener.getsockname.return_value = (worker.HOST, 52345)
            with worker.reservation() as reserved:
                self.assertIs(reserved, listener)
                opening.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
                listener.bind.assert_called_once_with((worker.HOST, 0))
                listener.listen.assert_called_once()
                listener.setblocking.assert_called_once_with(False)
            opening.return_value.__exit__.assert_called_once()
            listener.listen.reset_mock()
            for port in (1024, 8000):
                listener.getsockname.return_value = (worker.HOST, port)
                with self.subTest(port=port), self.assertRaises(worker.Refused), worker.reservation():
                    self.fail("reserved an unsafe port")
            listener.listen.assert_not_called()

    def test_key_is_private_unlinked_read_only_and_closed(self):
        with patch.object(worker, "unprivileged"), patch.object(worker.secrets, "token_hex", return_value="ab" * 32):
            with worker.trial_key() as (fd, token):
                st = os.fstat(fd)
                self.assertEqual((st.st_mode, st.st_uid, st.st_nlink), (stat.S_IFREG | 0o600, os.getuid(), 0))
                self.assertFalse(os.get_inheritable(fd))
                self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
                with self.assertRaises(OSError):
                    os.write(fd, b"x")
                self.assertTrue(os.read(fd, 66) == token.encode("ascii") + b"\n")
            with self.assertRaises(OSError):
                os.fstat(fd)


class NativeChecks(unittest.TestCase):
    def setUp(self):
        self.lib, sandbox = Mock(), Mock()
        with patch.object(worker, "unprivileged"), patch.object(ctypes, "CDLL", side_effect=[self.lib, sandbox]):
            self.inspector = worker.Inspector("fixture.dylib")
        self.sandbox = sandbox.sandbox_check
        self.sandbox.return_value = 1
        self.generation = (1 << 45) + 23
        self.lib.dm_listener.return_value = self.generation
        self.lib.dm_worker.return_value = 1
        self.listener = Mock()
        self.listener.getsockname.return_value = (worker.HOST, 52345)
        self.listener.fileno.return_value = 44
        self.listener.getsockopt.return_value = 0
        self.child = Mock(pid=101)
        self.child.poll.return_value = None

    def verify(self, flags=os.O_NONBLOCK):
        with patch.object(fcntl, "fcntl", return_value=flags):
            self.inspector.verify(self.child, "/fixture/engine", self.listener, self.generation, 45)

    def test_checks_direct_child_listener_and_sandbox(self):
        self.verify()
        self.assertIs(self.lib.dm_listener.restype, ctypes.c_uint64)
        self.lib.dm_worker.assert_called_once_with(101, 45, b"/fixture/engine")
        self.assertIn(call(101, 44, 52345), self.lib.dm_listener.call_args_list)
        self.assertEqual(self.sandbox.call_args_list,
                         [call(101, op, 0) for op in (None, b"network-outbound", b"network-bind")])

    def test_rejects_changed_or_unconfirmed_identity(self):
        with self.assertRaises(worker.Refused):
            self.verify(flags=0)
        self.listener.getsockopt.return_value = 1
        with self.assertRaises(worker.Refused):
            self.verify()
        self.listener.getsockopt.return_value = 0
        self.lib.dm_worker.return_value = 0
        with self.assertRaises(worker.Refused):
            self.verify()
        self.lib.dm_worker.return_value = 1
        for values in ([0], [self.generation + 1], [self.generation, self.generation + 1]):
            self.lib.dm_listener.side_effect = values
            with self.subTest(generations=values), self.assertRaises(worker.Refused):
                self.verify()

    def test_sandbox_failures_and_exit_during_inspection(self):
        for answers in ([0], [1, 0], [1, 1, 0], [1, 1, -1]):
            self.sandbox.side_effect = answers
            with self.subTest(answers=answers), self.assertRaises(worker.Refused):
                self.verify()
        self.sandbox.side_effect = None
        self.child.poll.side_effect = [None, 1]
        with self.assertRaises(worker.Refused):
            self.verify()


class WorkerLifetime(unittest.TestCase):
    """Popen duplicates only the control stream. The synthetic worker runs in a thread."""

    def setUp(self):
        for target in (patch.object(worker, "unprivileged"),
                       patch.object(worker.secrets, "token_hex", return_value="ab" * 32),
                       patch.dict(os.environ, {"CONTROLLER_ONLY": "private-fixture"}, clear=True)):
            target.start()
            self.addCleanup(target.stop)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        self.listener = Mock()
        self.listener.getsockname.return_value = (worker.HOST, 52345)
        placeholder = open(os.devnull, "rb")
        self.addCleanup(placeholder.close)
        self.listener.fileno.return_value = placeholder.fileno()
        self.inspector = Mock()
        self.inspector.generation.return_value = 123
        self.authorize = Mock(return_value=None)
        self.child = Mock(pid=101)
        self.exit_status = 0
        self.child.wait.side_effect = self.wait
        launcher = patch.object(subprocess, "Popen", side_effect=self.launch)
        self.spawn = launcher.start()
        self.addCleanup(launcher.stop)
        self.home = Path("/fixture/home")
        self.executable = "/fixture/engine"

    def command(self, port, listener, control, key):
        return [self.executable, "--port", str(port), "--reserved-fds", f"{listener},{control}",
                "--api-key-file", f"/dev/fd/{key}"]

    def trial(self, *, output=subprocess.DEVNULL, **options):
        return worker.trial(self.listener, self.inspector, self.command, self.home,
                            output, self.authorize, timeout=2, **options)

    def launch(self, args, *, pass_fds, **options):
        listener, control, key = pass_fds[:3]
        self.assertEqual(listener, self.listener.fileno())
        self.assertEqual(len(set(pass_fds)), len(pass_fds))
        self.assertEqual(args, self.command(52345, listener, control, key))
        self.assertEqual(options["env"], {"HOME": str(self.home), "TMPDIR": str(self.home) + "/",
                                          "PATH": "/usr/bin:/bin"})
        self.assertEqual(options["cwd"], self.home)
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertEqual(options["stderr"], subprocess.STDOUT)
        self.assertEqual(os.fstat(key).st_nlink, 0)
        self.peer = socket.socket(fileno=os.dup(control))
        self.addCleanup(self.peer.close)
        self.peer.settimeout(2)
        self.opened = self.pool.submit(self.handshake)
        return self.child

    def handshake(self):
        self.peer.sendall(b"?")
        first = self.peer.recv(1)
        if not first:
            return False
        self.assertEqual(first, b"S")
        self.peer.sendall(b"R")
        self.assertEqual(self.peer.recv(1), b"A")
        self.peer.sendall(b"O")
        return True

    def wait(self, timeout=None):
        self.assertIsNone(timeout, "the startup deadline must not abandon a draining child")
        self.opened.result(timeout=2)
        self.assertEqual(self.peer.recv(1), b"", "controller must close the control stream before waiting")
        return self.exit_status

    def test_private_launch_rechecks_identity_and_reaps(self):
        with self.trial() as (child, token, check):
            self.assertIs(child, self.child)
            self.assertTrue(self.opened.result(timeout=2))
            self.assertTrue(token not in repr(self.spawn.call_args))
            self.inspector.verify.reset_mock()
            check()
            self.assertEqual(len(self.spawn.call_args.kwargs["pass_fds"]), 3)
            control = self.spawn.call_args.kwargs["pass_fds"][1]
            self.inspector.verify.assert_called_once_with(child, self.executable, self.listener, 123, control)
        self.child.wait.assert_called_once()
        self.spawn.assert_called_once()

    def gate_metadata(self, fd, **overrides):
        # Only ownership and file metadata are synthetic. Keep the real access
        # mode, lock and all other descriptors, including the disposable key.
        values = dict(st_uid=0, st_gid=os.getegid(), st_mode=stat.S_IFREG | 0o640, st_nlink=1)
        info = SimpleNamespace(**{**values, **overrides})
        real = os.fstat
        return patch.object(os, "fstat", lambda n: info if n == fd else real(n))

    def test_borrows_the_locked_gate_only_in_pass_fds(self):
        with tempfile.TemporaryDirectory() as folder:
            gate = Path(folder) / "gate"
            gate.touch()
            with gate.open("rb") as owner, gate.open("rb") as other:
                fd = owner.fileno()
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.gate_metadata(fd), patch.object(fcntl, "flock") as change:
                    with self.trial(gate=fd):
                        self.assertEqual(self.spawn.call_args.kwargs["pass_fds"][3:], (fd,))
                    change.assert_not_called()
                self.child.wait.assert_called_once()
                self.assertFalse(os.get_inheritable(fd))
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_spawn_failure_leaves_gate_with_caller(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gate"
            path.touch()
            with path.open("rb") as gate, self.gate_metadata(gate.fileno()):
                fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.spawn.side_effect = OSError("fixture launch failed")
                with self.assertRaisesRegex(OSError, "fixture launch failed"), self.trial(gate=gate.fileno()):
                    self.fail("launch succeeded")
                self.assertFalse(os.get_inheritable(gate.fileno()))
                with path.open("rb") as other, self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_unsafe_gate_or_alias_never_reaches_the_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gate"
            with path.open("w+b") as writable, path.open("rb") as gate:
                for fd, metadata in ((gate.fileno(), {"st_uid": 1}), (gate.fileno(), {"st_gid": os.getegid() + 1}),
                                     (gate.fileno(), {"st_mode": stat.S_IFREG | 0o660}),
                                     (gate.fileno(), {"st_mode": stat.S_IFDIR | 0o640}),
                                     (gate.fileno(), {"st_nlink": 2}), (writable.fileno(), {}),
                                     (self.listener.fileno(), {}), (1, {})):
                    with self.subTest(fd=fd, metadata=metadata), self.gate_metadata(fd, **metadata), \
                            self.assertRaises(worker.Refused), self.trial(gate=fd):
                        self.fail("unsafe gate admitted")
                with self.gate_metadata(gate.fileno()), self.assertRaises(worker.Refused), \
                        self.trial(gate=gate.fileno(), output=gate):
                    self.fail("gate also used for output")
        with self.assertRaises(worker.Refused), self.trial(gate=2**40):
            self.fail("unavailable descriptor admitted")
        self.spawn.assert_not_called()

    def test_denial_before_launch_never_starts_a_worker(self):
        self.authorize.return_value = False
        with self.assertRaises(worker.Refused), self.trial():
            self.fail("denied trial started")
        self.spawn.assert_not_called()

    def test_loss_during_startup_closes_and_reaps(self):
        self.authorize.side_effect = [None, False]
        with self.assertRaises(app_lease.LeaseError), self.trial():
            self.fail("revoked worker opened")
        self.assertFalse(self.opened.result(timeout=2))
        self.child.wait.assert_called_once()

    def test_loss_on_renewal_closes_and_reaps(self):
        with self.assertRaises(app_lease.LeaseError), self.trial() as (_, _, check):
            self.authorize.return_value = False
            self.peer.sendall(b"N" + bytes(16))
            self.assertEqual(self.peer.recv(1), b"")
            check()
        self.child.wait.assert_called_once()

    def test_worker_closes_control_stream(self):
        with self.assertRaises(app_lease.LeaseError), self.trial() as (_, _, check):
            self.peer.shutdown(socket.SHUT_WR)
            self.assertEqual(self.peer.recv(1), b"")
            check()
        self.child.wait.assert_called_once()

    def test_rejects_unsuccessful_exit(self):
        self.exit_status = 1
        with self.assertRaises(worker.Refused), self.trial():
            self.assertTrue(self.opened.result(timeout=2))
        self.child.wait.assert_called_once()

    def test_rejects_replaced_reservation_at_exit(self):
        self.inspector.generation.side_effect = [123, 124]
        with self.assertRaises(worker.Refused), self.trial():
            self.assertTrue(self.opened.result(timeout=2))
        self.child.wait.assert_called_once()

    def test_lease_close_failure_still_reaps(self):
        close = worker.Lease.close

        def fail(lease):
            close(lease)
            raise RuntimeError("close failed")

        with patch.object(worker.Lease, "close", fail), self.assertRaisesRegex(RuntimeError, "close failed"), self.trial():
            self.assertTrue(self.opened.result(timeout=2))
        self.child.wait.assert_called_once()

    def test_caller_failure_still_closes_and_reaps(self):
        with self.assertRaisesRegex(RuntimeError, "fixture interrupted"), self.trial():
            raise RuntimeError("fixture interrupted")
        self.child.wait.assert_called_once()
        self.spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
