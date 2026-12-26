"""Disposable, offline transfer checks. No installed credentials or listener."""
from array import array
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import select
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import controller_credential as handoff


def descriptors():
    # listdir may count its own temporary handle. Closed handles do not count.
    opened = set()
    for name in os.listdir("/dev/fd"):
        try:
            os.fstat(int(name))
        except (OSError, ValueError):
            continue
        opened.add(int(name))
    return opened


class Credential(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name).resolve()
        self.uid = os.getuid()
        self.left, self.right = socket.socketpair()
        self.addCleanup(self.left.close)
        self.addCleanup(self.right.close)

    @contextmanager
    def pair(self):
        with handoff.pending(self.path) as ticket:
            ticket.send_writer(self.left)
            with handoff.receive_writer(self.right, self.uid) as writer:
                yield ticket, writer

    def test_authorize_after_child_start_across_two_generations(self):
        # Darwin /dev/fd shares the cursor. Match the engine's flags and owner check.
        child = """
import os, stat, sys
fd = int(sys.argv[1])
assert os.read(fd, 1) == b""
os.write(1, b"?")
assert os.read(0, 1) == b"S"
flags = os.O_RDONLY | os.O_NONBLOCK
if sys.platform == "darwin":
    flags |= os.O_NOFOLLOW
with os.fdopen(os.open("/dev/fd/" + str(fd), flags), "rb") as f:
    st = os.fstat(f.fileno())
    assert st.st_uid == os.getuid() and st.st_mode == stat.S_IFREG | 0o600 and st.st_nlink == 0
    assert f.read() == b"x" * 64
"""
        with self.pair() as first, self.pair() as second:
            self.assertNotEqual(first[0].identity, second[0].identity)
            for ticket, writer in (first, second):
                fd = ticket.reader
                self.assertEqual(writer.identity, ticket.identity)
                self.assertIsNone(ticket.empty())
                self.assertFalse(os.get_inheritable(fd))
                self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
                with self.assertRaises(OSError):
                    os.write(fd, b"x")
                with subprocess.Popen([sys.executable, "-IBS", "-c", child, str(fd)], pass_fds=(fd,),
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
                    self.assertTrue(select.select([p.stdout], [], [], 5)[0])
                    self.assertEqual(p.stdout.read(1), b"?")
                    ticket.empty()
                    self.assertEqual(list(self.path.iterdir()), [])
                    writer.fill("x" * 64)
                    self.assertEqual(list(self.path.iterdir()), [])
                    self.assertEqual(p.communicate(input=b"S", timeout=5)[0], b"")
                    self.assertEqual(p.returncode, 0)

    def test_only_writer_crosses_and_both_ends_consume_it_once(self):
        before = descriptors()
        with handoff.pending(self.path) as ticket:
            self.assertEqual(len(descriptors() - before), 2)
            ticket.send_writer(self.left)
            self.assertEqual(descriptors() - before, {ticket.reader})
            with self.assertRaises(handoff.Refused):
                ticket.send_writer(self.left)
            with handoff.receive_writer(self.right, self.uid) as writer:
                fd, = descriptors() - before - {ticket.reader}
                self.assertFalse(os.get_inheritable(fd))
                self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_WRONLY)
                self.assertEqual((os.fstat(fd).st_dev, os.fstat(fd).st_ino), ticket.identity)
                for obj in (ticket, writer):
                    with self.assertRaises(AttributeError):
                        obj.identity = (0, 0)
                with self.assertRaises(OSError):
                    os.read(fd, 1)
                value = "x" * (4095 - 9) + "._~+/-x=="
                writer.fill(value)
                self.assertEqual(descriptors() - before, {ticket.reader})
                with self.assertRaises(handoff.Refused):
                    ticket.empty()
                with self.assertRaises(handoff.Refused):
                    writer.fill("changed")
                self.assertEqual(os.read(ticket.reader, 4096), value.encode("ascii"))
        self.assertEqual(descriptors(), before)

    def test_refused_fills_do_not_disclose_or_retry(self):
        for token in (None, b"x", "", " ", "=x", "x=y", "x\n", "é", "x " * 8, "x" * 4096):
            with self.pair() as (ticket, writer):
                with self.assertRaises(handoff.Refused) as error:
                    writer.fill(token)
                self.assertEqual(str(error.exception), "invalid bearer value")
                with self.assertRaises(handoff.Refused):
                    writer.fill("later")
                ticket.empty()

    def test_short_write_error_and_cursor_tamper_clear_partial_bytes(self):
        write = os.write

        def interrupted(fd, data):
            write(fd, data[:1])
            raise InterruptedError

        def shifted(fd, data):
            count = write(fd, data)
            os.lseek(fd, 0, os.SEEK_SET)
            return count

        for operation in (lambda fd, data: write(fd, data[:1]), interrupted, shifted):
            with self.pair() as (ticket, writer), patch.object(os, "write", side_effect=operation):
                with self.assertRaises((handoff.Refused, InterruptedError)):
                    writer.fill("xxx")
                self.assertEqual(os.fstat(ticket.reader).st_size, 0)
                with self.assertRaises(handoff.Refused):
                    writer.fill("later")

    def test_tamper_after_receipt_refuses_before_write(self):
        before = descriptors()
        for change in (lambda fd: os.lseek(fd, 1, os.SEEK_SET), lambda fd: os.fchmod(fd, 0o640),
                       lambda fd: os.set_blocking(fd, False), lambda fd: os.set_inheritable(fd, True)):
            with self.pair() as (ticket, writer):
                fd, = descriptors() - before - {ticket.reader}
                change(fd)
                with self.assertRaises(handoff.Refused):
                    writer.fill("x")
                self.assertEqual(os.fstat(ticket.reader).st_size, 0)
                self.assertEqual(descriptors() - before, {ticket.reader})

    def test_unsafe_location_rejected(self):
        alias = self.path / "link"
        alias.symlink_to(self.path)
        with self.assertRaises(handoff.Refused), handoff.pending(alias):
            self.fail("accepted an alias")
        with patch.object(handoff.asset_copy, "_no_acl", side_effect=ValueError) as acl, \
                self.assertRaises(ValueError), handoff.pending(self.path):
            self.fail("accepted extra ACLs")
        acl.assert_called_once_with([self.path])
        self.path.chmod(0o750)
        with self.assertRaises(handoff.Refused), handoff.pending(self.path):
            self.fail("accepted a shared folder")

    def test_failed_second_open_removes_empty_file_and_closes_writer(self):
        before = descriptors()
        real_open = os.open

        def fail_reader(name, flags, *args, **kwargs):
            if kwargs.get("dir_fd") is not None and flags & os.O_ACCMODE == os.O_RDONLY:
                raise PermissionError
            return real_open(name, flags, *args, **kwargs)

        with patch.object(os, "open", side_effect=fail_reader), self.assertRaises(PermissionError), \
                handoff.pending(self.path):
            self.fail("missing reader accepted")
        self.assertEqual(descriptors(), before)
        self.assertEqual(list(self.path.iterdir()), [])

    def test_receive_failure_and_interruption_close_borrowed_writer(self):
        before = descriptors()
        with handoff.pending(self.path) as ticket:
            ticket.send_writer(self.left)
            with self.assertRaises(InterruptedError), handoff.receive_writer(self.right, self.uid) as writer:
                raise InterruptedError
            with self.assertRaises(handoff.Refused):
                writer.fill("late")
            ticket.empty()
            self.assertEqual(descriptors() - before, {ticket.reader})
            self.left.shutdown(socket.SHUT_WR)
            with self.assertRaises(handoff.Refused), handoff.receive_writer(self.right, self.uid):
                self.fail("accepted EOF")
        self.assertEqual(descriptors(), before)

    def test_truncation_invalidates_an_otherwise_valid_writer(self):
        # Deliberately truncating a real transfer can leak unseen descriptors
        # on Darwin. Recreate the kernel's flags and the visible descriptor.
        path = self.path / "fixture"
        with path.open("xb") as out:
            path.chmod(0o600)
            path.unlink()
            before = descriptors()
            for flag in (socket.MSG_CTRUNC, socket.MSG_TRUNC):
                conn = Mock(family=socket.AF_UNIX, type=socket.SOCK_STREAM)
                rights = array("i", [os.dup(out.fileno())]).tobytes()
                conn.recvmsg.return_value = (b"F", [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)], flag, None)
                with self.assertRaises(handoff.Refused), handoff.receive_writer(conn, self.uid):
                    self.fail("accepted truncated descriptor transfer")
                self.assertEqual(descriptors(), before)

    def reject(self, fds, marker=b"F", uid=None):
        left, right = socket.socketpair()
        with left, right:
            before = descriptors()
            rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", fds))] if fds else []
            left.sendmsg([marker], rights)
            with self.assertRaises(handoff.Refused), handoff.receive_writer(right, self.uid if uid is None else uid):
                self.fail("accepted unexpected message")
            self.assertEqual(descriptors(), before)

    def test_bad_envelopes_close_all_received_descriptors(self):
        with self.pair() as (ticket, writer):
            fd = writer._writer.fileno()
            self.reject([])
            self.reject([fd] * 2)
            self.reject([fd] * 32)
            self.reject([fd], b"?")
            self.reject([fd], b"FF")
            self.reject([fd], uid=self.uid + 1)
            self.reject([fd], uid=False)
            self.reject([ticket.reader])

    def test_wrong_kind_mode_flags_size_and_cursor(self):
        path = self.path / "fixture"
        with path.open("xb") as out, path.open("r+b") as both, path.open("ab") as append:
            path.chmod(0o600)
            fd = out.fileno()
            self.reject([fd])
            path.unlink()
            self.reject([both.fileno()])
            self.reject([append.fileno()])
            os.fchmod(fd, 0o640)
            self.reject([fd])
            os.fchmod(fd, 0o600)
            os.set_blocking(fd, False)
            self.reject([fd])
            os.set_blocking(fd, True)
            os.lseek(fd, 1, os.SEEK_SET)
            self.reject([fd])
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 1)
            self.reject([fd])

    def test_sender_refuses_seeked_reader_and_cannot_retry(self):
        before = descriptors()
        with handoff.pending(self.path) as ticket:
            os.lseek(ticket.reader, 1, os.SEEK_SET)
            with self.assertRaises(handoff.Refused):
                ticket.send_writer(self.left)
            self.assertEqual(descriptors() - before, {ticket.reader})
            os.lseek(ticket.reader, 0, os.SEEK_SET)
            with self.assertRaises(handoff.Refused):
                ticket.send_writer(self.left)
            self.assertFalse(select.select([self.right], [], [], 0)[0])


if __name__ == "__main__":
    unittest.main()
