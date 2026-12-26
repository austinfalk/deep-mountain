"""Synthetic launchd and gate fixtures. No system job, protected path or network access."""
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import os
import socket
import stat
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import app_reservation as r


class Gate(unittest.TestCase):
    def test_requires_darwin_and_unprivileged_job_before_native_access(self):
        for platform, uid, gid, parent in (("linux", 1, 1, 1), ("darwin", 0, 1, 1),
                                            ("darwin", 1, 0, 1), ("darwin", 1, 1, 2)):
            with self.subTest(case=(platform, uid, gid, parent)), patch.object(r.sys, "platform", platform), \
                    patch.object(os, "getuid", return_value=uid), patch.object(os, "geteuid", return_value=uid), \
                    patch.object(os, "getgid", return_value=gid), patch.object(os, "getegid", return_value=gid), \
                    patch.object(os, "getppid", return_value=parent), patch.object(ctypes, "CDLL") as library:
                with self.assertRaises(r.Refused), r.activate(Mock()):
                    self.fail("unexpected socket")
                with self.assertRaises(r.Refused), r.open_gate(r.GATE):
                    self.fail("unexpected lock")
                library.assert_not_called()
        with self.assertRaises(r.Refused), r.open_gate("/var/db/deep-mountain/gate"):
            self.fail("accepted an alias")

    def test_descriptor_pins_and_validates_physical_ancestry(self):
        def entry(i, uid=0, links=1, mode=None):
            expected = (stat.S_IFDIR | 0o755,)*4 + (stat.S_IFDIR | 0o750, stat.S_IFREG | 0o640)
            return os.stat_result((mode or expected[i], i + 1, 33, links, uid, 0 if i < 4 else 77, 0, 0, 0, 0))

        entries = [entry(i) for i in range(6)]

        def lookup(name, *, dir_fd, follow_symlinks):
            i = r.GATE.parts.index(name)
            self.assertFalse(follow_symlinks)
            self.assertEqual(dir_fd, 9 + i if i else None)
            return entries[i]

        def opened(name, flags, *, dir_fd):
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertEqual(flags & os.O_ACCMODE, os.O_RDONLY)
            return 10 + r.GATE.parts.index(name)

        with patch.object(os, "stat", side_effect=lookup), patch.object(os, "open", side_effect=opened), \
                patch.object(os, "fstat", side_effect=lambda fd: entries[fd - 10]), \
                patch.object(os, "close") as close, patch.object(os, "getgid", return_value=77), \
                patch.object(r, "_no_acl") as acl:
            with r._walk(None) as (fd, chain):
                self.assertEqual((fd, len(chain), acl.call_count), (15, 6, 6))
            self.assertCountEqual(close.call_args_list, [call(i) for i in range(10, 16)])
            for i, bad in ((1, entry(1, uid=77)), (2, entry(2, mode=stat.S_IFLNK | 0o755)),
                           (4, entry(4, mode=stat.S_IFDIR | 0o770)), (5, entry(5, links=2)),
                           (5, entry(5, mode=stat.S_IFREG | 0o660))):
                entries[i] = bad
                with self.subTest(index=i), self.assertRaises(r.Refused), r._walk(None):
                    self.fail("invalid gate metadata")
                entries[i] = entry(i)

    def test_acl_or_unreadable_metadata_refused(self):
        lib = Mock()
        for result, err in ((17, 0), (None, errno.EACCES), (None, 0)):
            lib.acl_get_fd_np.side_effect = lambda *_: (ctypes.set_errno(err), result)[1]
            with self.assertRaises(r.Refused):
                r._no_acl(lib, 11)
        lib.acl_free.assert_called_once_with(17)
        lib.acl_get_fd_np.side_effect = lambda *_: (ctypes.set_errno(errno.ENOENT), None)[1]
        r._no_acl(lib, 11)

    def test_shared_lock_survives_parent_close_and_detects_path_drift(self):
        chain = [(2, 3)]

        @contextmanager
        def fixture(_):
            with open(tmp.name, "rb") as f:
                yield f.fileno(), list(chain)

        with tempfile.NamedTemporaryFile() as tmp, patch.object(r, "_system"), patch.object(r, "_walk", fixture):
            with r.open_gate(r.GATE) as verify:
                fd = verify()
                with self.assertRaises(BlockingIOError), r.open_gate(r.GATE):
                    self.fail("contended lock acquired")
                chain[0] = (2, 4)
                with self.assertRaises(r.Refused):
                    verify()
                child = os.dup(fd)
            try:
                with self.assertRaises(r.Refused):
                    verify()
                with self.assertRaises(BlockingIOError), r.open_gate(r.GATE):
                    self.fail("lock released while the worker holds its copy")
            finally:
                os.close(child)
            with r.open_gate(r.GATE) as verify_again:
                self.assertGreater(verify_again(), 2)


class Activation(unittest.TestCase):
    def setUp(self):
        self.lib = Mock()
        self.inspector = Mock()
        self.inspector.generation.return_value = 45
        self.fds = [14]
        self.status = 0

        def activate(name, out, size):
            self.assertEqual(name, b"Trial")
            self.array = (ctypes.c_int * len(self.fds))(*self.fds)
            pointer = ctypes.POINTER(ctypes.c_int)
            ctypes.cast(out, ctypes.POINTER(pointer))[0] = ctypes.cast(self.array, pointer)
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))[0] = len(self.fds)
            return self.status

        self.lib.launch_activate_socket.side_effect = activate
        def replace(obj, name, **options):
            p = patch.object(obj, name, **options)
            self.addCleanup(p.stop)
            return p.start()
        replace(r, "_system", return_value=self.lib)
        self.close = replace(os, "close")
        self.wrap = replace(socket, "socket")
        self.s = self.wrap.return_value
        self.s.family, self.s.type = socket.AF_INET, socket.SOCK_STREAM
        self.s.getsockname.return_value = (r.HOST, 19876)
        self.s.getsockopt.return_value = 0

    def test_borrows_only_the_activated_listener(self):
        with r.activate(self.inspector) as sock:
            self.assertIs(sock, self.s)
            self.wrap.assert_called_once_with(fileno=14)
            sock.set_inheritable.assert_called_once_with(False)
            sock.setblocking.assert_called_once_with(False)
            sock.bind.assert_not_called()
            self.inspector.generation.assert_called_once_with(sock)
        self.s.__exit__.assert_called_once()
        self.lib.free.assert_called_once()
        self.close.assert_not_called()

    def test_rejects_missing_extra_and_duplicate_descriptors(self):
        for self.fds in ([], [14, 15], [14, 14], [-1], [2]):
            self.close.reset_mock()
            self.lib.free.reset_mock()
            with self.subTest(fds=self.fds), self.assertRaises(r.Refused), r.activate(self.inspector):
                self.fail("wrong descriptor count or value")
            self.lib.free.assert_called_once()
            self.assertCountEqual(self.close.call_args_list, [call(fd) for fd in set(self.fds) if fd >= 0])
        self.wrap.assert_not_called()

    def test_activation_error_and_failed_wrap_close_raw_descriptor_once(self):
        self.status = errno.EALREADY
        with self.assertRaises(OSError), r.activate(self.inspector):
            self.fail("reused socket")
        self.wrap.assert_not_called()
        self.close.assert_called_once_with(14)
        self.status = 0
        self.close.reset_mock()
        self.wrap.side_effect = OSError(errno.ENOTSOCK, "not a socket")
        with self.assertRaises(OSError), r.activate(self.inspector):
            self.fail("invalid socket")
        self.close.assert_called_once_with(14)

    def test_wrong_endpoint_or_missing_listener_evidence_closes_socket_once(self):
        cases = [(self.s, "family", socket.AF_INET6), (self.s, "type", socket.SOCK_DGRAM),
                 (self.s, "getsockname", Mock(return_value=(r.HOST, 8000))),
                 (self.s, "getsockname", Mock(return_value=("other", 19876))),
                 (self.s, "getsockopt", Mock(return_value=1)), (self.inspector, "generation", Mock(return_value=0))]
        for obj, field, value in cases:
            self.s.__exit__.reset_mock()
            with self.subTest(field=field, value=value), patch.object(obj, field, value), \
                    self.assertRaises(r.Refused), r.activate(self.inspector):
                self.fail("wrong listener admitted")
            self.s.__exit__.assert_called_once()
            self.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
