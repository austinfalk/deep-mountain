"""Independent admission checks with fixtures only. No job, engine or saved key."""
import ctypes
from dataclasses import replace
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import app_reservation
import app_worker
import controller_observe as observe
from controller_protocol import Grant, Identity, Refused


GRANT = Grant("1"*32, "2"*32, "3"*64, "4"*32, Identity(11, 12, 13),
              Identity(21, 22, 22), (1 << 48) + 3, app_reservation.PORT)
PID, LISTENER, READER = 31, 7, 9
FILE = (16, (1 << 52) + 4)


class JobStart(unittest.TestCase):
    def test_only_a_verified_launcher_can_finish_exec_at_startup(self):
        inspector = observe.Inspector.__new__(observe.Inspector)
        inspector.lib = Mock()
        image, launcher = "/checked/interpreter", "/checked/launcher"
        job = (21, 22, 22, image)
        current = {launcher.encode(): 123}

        def started(pid, parent, uid, gid, path):
            self.assertEqual((pid, parent, uid, gid), (21, 1, 22, 22))
            return current.get(path, 0)

        inspector.lib.dm_started.side_effect = started
        with patch.object(observe.time, "sleep", side_effect=AssertionError):
            self.assertRaises(Refused, inspector.job_start, *job)
            self.assertRaises(Refused, inspector.job_start, *job, launcher="/other")
        with patch.object(observe.time, "sleep"), patch.object(observe.time, "monotonic", side_effect=[0, 2]):
            self.assertRaises(Refused, inspector.job_start, *job, launcher=launcher)

        def transition(stamp):
            current.clear()
            current[launcher.encode()] = 123

            def finish(_):
                current.clear()
                current[image.encode()] = stamp

            with patch.object(observe.time, "sleep", finish):
                return inspector.job_start(*job, launcher=launcher)

        self.assertRaises(Refused, transition, 124)
        self.assertEqual(transition(123), 123)
        self.assertEqual(inspector.job_start(*job), 123)

        # launchd may expose a PID before either pinned image is visible.
        current.clear()
        with patch.object(observe.time, "sleep", side_effect=lambda _: current.update({image.encode(): 123})):
            self.assertRaises(Refused, inspector.job_start, *job, launcher=launcher, registered=lambda: 99)
            self.assertEqual(inspector.job_start(*job, launcher=launcher, registered=lambda: job[0]), 123)


class Policy(unittest.TestCase):
    def setUp(self):
        self.native, self.sandbox = Mock(), Mock()
        self.native.dm_started.side_effect = lambda pid, *_: pid * 10
        self.native.dm_listener.return_value = GRANT.listener
        self.native.dm_connected.return_value = self.native.dm_empty_reader.return_value = 1
        self.sandbox.return_value = 1
        with patch.object(observe, "Inspector", return_value=Mock(lib=self.native)), \
                patch.object(ctypes, "CDLL", return_value=Mock(sandbox_check=self.sandbox)):
            self.observer = observe.Observer("fixture", GRANT, holder_executable="/checked/interpreter",
                                             worker_executable="/checked/engine", listener_fd=LISTENER)

    def test_probe_requires_a_child_and_one_confirmed_reader(self):
        o = self.observer
        o.review(GRANT, None)
        o.review(GRANT, PID)
        self.native.dm_started.assert_has_calls([call(21, 1, 22, 22, b"/checked/interpreter"),
                                                call(31, 21, 22, 22, b"/checked/engine")])
        for operation in (None, b"network-bind", b"network-outbound"):
            self.sandbox.assert_any_call(PID, operation, 0)
        for pid in (21, PID):
            self.native.dm_listener.assert_any_call(pid, LISTENER, GRANT.port)
        self.assertRaises(Refused, o.review, GRANT, PID, 34215)
        o.confirm_reader(GRANT, PID, READER, FILE)
        self.native.dm_empty_reader.assert_called_once_with(PID, READER, 22, *FILE)
        self.assertRaises(Refused, o.confirm_reader, GRANT, PID, READER, FILE)
        self.native.dm_connected.side_effect = [0, 1, -1]
        o.review(GRANT, PID, 34215)
        self.native.dm_connected.assert_called_with(PID, GRANT.port, 34215)
        self.assertRaises(Refused, o.review, GRANT, PID, 34215)
        for bad in (True, 1, GRANT.port, 2**16, 34215.0):
            self.assertRaises(Refused, o.review, GRANT, PID, bad)

    def test_wrong_grant_child_executable_generation_or_sandbox(self):
        self.assertRaises(Refused, self.observer.review, replace(GRANT, nonce="5"*32), PID)
        self.observer.review(GRANT, PID)
        for pid in (0, 1, True, 2**31, 11, 21, None, PID + 1):
            self.assertRaises(Refused, self.observer.review, GRANT, pid)
        for target in (21, PID):
            for name in ("dm_started", "dm_listener"):
                def changed(pid, *_):
                    value = pid * 10 if name == "dm_started" else GRANT.listener
                    return value + int(pid == target)
                with self.subTest(name=name, target=target), patch.object(self.native, name, changed):
                    self.assertRaises(Refused, self.observer.review, GRANT, PID)
        for result in (0, -1):
            self.sandbox.return_value = result
            self.assertRaises(Refused, self.observer.review, GRANT, PID)

    def test_reader_requires_exact_uint_widths_and_stable_process(self):
        o = self.observer
        self.assertRaises(Refused, o.confirm_reader, GRANT, PID, READER, FILE)
        o.review(GRANT, PID)
        for fd, facts in ((False, FILE), (LISTENER, FILE), (2**31, FILE), (9, (2**32, 1)),
                          (9, (True, 2)), (9, (1, 2**64)), (9, (0, 1)), (9, [1, 2])):
            self.assertRaises(Refused, o.confirm_reader, GRANT, PID, fd, facts)
        self.native.dm_empty_reader.assert_not_called()
        self.native.dm_empty_reader.return_value = 0
        self.assertRaises(Refused, o.confirm_reader, GRANT, PID, READER, FILE)

        def exited(*_):
            self.native.dm_started.side_effect = lambda *_: 0
            return 1
        self.native.dm_empty_reader.side_effect = exited
        self.assertRaises(Refused, o.confirm_reader, GRANT, PID, READER, FILE)


CHILD = """
import select, socket, sys
with socket.socket(fileno=int(sys.argv[1])) as listener:
    if not select.select([listener], [], [], 5)[0]:
        sys.exit(1)
    with listener.accept()[0]:
        sys.stdout.buffer.write(b'Y')
        sys.stdout.buffer.flush()
        sys.stdin.buffer.read(1)
"""


@unittest.skipUnless(sys.platform == "darwin" and os.getuid() and os.getgid(),
                     "requires unprivileged Darwin descriptor inspection")
class Native(unittest.TestCase):
    def test_direct_child_reader_inherited_listener_and_accepted_connection(self):
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp, app_worker.reservation() as listener:
            directory = Path(tmp).resolve()
            library = directory / "observer.dylib"
            subprocess.run(["/usr/bin/clang", "-Wall", "-Wextra", "-Werror", "-dynamiclib",
                            here / "app_identity.c", here / "controller_observe.c", "-o", library],
                           check=True, timeout=30)
            inspector = observe.Inspector(library)
            generation = inspector.generation(listener)
            lib = inspector.lib
            path = directory / "file"
            with path.open("x+b", buffering=0) as writer, path.open("rb", buffering=0) as reader:
                path.chmod(0o600)
                info = path.stat()
                uid = os.getuid()
                facts = uid, info.st_dev, info.st_ino
                self.assertEqual(lib.dm_empty_reader(os.getpid(), reader.fileno(), *facts), 0)
                path.unlink()
                fds = listener.fileno(), reader.fileno()
                with socket.socket() as client, subprocess.Popen(
                        [sys.executable, "-IBSu", "-c", CHILD, str(fds[0])], pass_fds=fds,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                    try:
                        client.settimeout(2)
                        client.connect(listener.getsockname())
                        self.assertTrue(select.select([child.stdout], [], [], 5)[0])
                        self.assertEqual(child.stdout.read(1), b"Y")
                        pid = child.pid
                        port = listener.getsockname()[1]
                        # Resolve this fixture's interpreter image. Framework Python
                        # can exec a different binary from sys.executable.
                        executable = ctypes.create_string_buffer(4096)
                        self.assertGreater(lib.proc_pidpath(pid, executable, len(executable)), 0)
                        process = (pid, os.getpid(), uid, os.getgid())
                        stamp = lib.dm_started(*process, executable.value)
                        self.assertGreater(stamp, 0)
                        self.assertEqual(lib.dm_started(*process, b"/wrong"), 0)
                        self.assertEqual(lib.dm_started(pid, 1, uid, os.getgid(), executable.value), 0)
                        self.assertEqual(lib.dm_listener(pid, fds[0], port), generation)
                        self.assertEqual(lib.dm_listener(pid, fds[1], port), 0)
                        self.assertEqual(lib.dm_connected(pid, port, client.getsockname()[1]), 1)
                        self.assertEqual(lib.dm_connected(pid, port, 1025), 0)
                        self.assertEqual(lib.dm_empty_reader(pid, fds[1], *facts), 1)
                        self.assertEqual(lib.dm_empty_reader(pid, fds[1], uid, info.st_dev, info.st_ino+1), 0)
                        self.assertEqual(lib.dm_empty_reader(os.getpid(), writer.fileno(), *facts), 0)
                        writer.write(b"x")
                        self.assertEqual(lib.dm_empty_reader(pid, fds[1], *facts), 0)
                        self.assertEqual(lib.dm_started(*process, executable.value), stamp)
                    finally:
                        child.stdin.close()
                self.assertEqual(child.returncode, 0)


if __name__ == "__main__":
    unittest.main()
