"""Only local socketpairs and disposable descriptors."""
from array import array
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch

import controller_stream as stream


def descriptors():
    live = set()
    for name in os.listdir("/dev/fd"):
        try:
            os.fstat(int(name))
        except (OSError, ValueError):
            continue
        live.add(int(name))
    return live


class Receive(unittest.TestCase):
    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.lock = threading.Lock()

    def send(self, count):
        rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [self.a.fileno()] * count))]
        self.assertEqual(self.a.sendmsg([b"B"], rights), 1)

    def read(self, *, descriptor=False, timeout=2):
        return stream.receive(self.b, 2, time.monotonic() + timeout, self.lock, descriptor=descriptor)

    def test_data_and_eof(self):
        self.a.sendall(b"abc")
        self.a.close()
        for expected in (b"ab", b"c", b""):
            with self.read() as result:
                self.assertEqual(result, (expected, None))
                self.assertFalse(self.lock.locked())

    def test_unsolicited_rights_on_an_ordinary_byte_leave_no_open_files(self):
        before = descriptors()
        for count in (1, 8, 32):
            self.send(count)
            with self.assertRaises(stream.Refused), self.read():
                self.fail("accepted ancillary data")
            self.assertEqual(descriptors(), before)
            self.assertFalse(self.lock.locked())

    def test_exactly_one_when_requested(self):
        before = descriptors()
        self.a.sendall(b"B")
        with self.assertRaises(stream.Refused), self.read(descriptor=True):
            self.fail("missing descriptor")
        self.send(2)
        with self.assertRaises(stream.Refused), self.read(descriptor=True):
            self.fail("extra descriptor")
        self.assertEqual(descriptors(), before)
        self.send(1)
        with self.assertRaises(KeyboardInterrupt), self.read(descriptor=True) as (data, fd):
            self.assertEqual(data, b"B")
            self.assertEqual(descriptors(), before | {fd})
            self.assertFalse(os.get_inheritable(fd))
            self.assertFalse(self.lock.locked())
            raise KeyboardInterrupt
        self.assertEqual(descriptors(), before)

    def test_reported_truncation_rejects_and_closes_visible_rights(self):
        # Avoid actually truncating the buffer. On Darwin, invisible
        # descriptors could otherwise remain installed in the test runner.
        read = socket.socket.recvmsg
        before = descriptors()
        for flag in (socket.MSG_CTRUNC, socket.MSG_TRUNC):
            def truncated(*args):
                data, messages, flags, address = read(*args)
                return data, messages, flags | flag, address

            self.send(1)
            with patch.object(socket.socket, "recvmsg", truncated), self.assertRaises(stream.Refused), \
                    self.read(descriptor=True):
                self.fail("truncated transfer")
            self.assertEqual(descriptors(), before)

    def test_sealing_failure_closes_under_lock(self):
        before = descriptors()
        self.send(1)
        close = os.close
        closed = []

        def observe(fd):
            closed.append(self.lock.locked())
            close(fd)

        with patch.object(stream.os, "close", observe), patch.object(stream.os, "set_inheritable", side_effect=OSError):
            with self.assertRaises(OSError), self.read(descriptor=True):
                self.fail("unsealed descriptor")
        self.assertEqual(closed, [True])
        self.assertFalse(self.lock.locked())
        self.assertEqual(descriptors(), before)

    def test_bounded_wait_for_data_and_process_creation(self):
        with self.assertRaises(TimeoutError), self.read(timeout=0.01):
            self.fail("no data")
        self.a.sendall(b"A")
        with self.lock, self.assertRaises(TimeoutError), self.read(timeout=0.01):
            self.fail("received under another owner's lock")
        with self.assertRaises(TimeoutError), self.read(timeout=-1):
            self.fail("expired")
        with self.read() as result:
            self.assertEqual(result, (b"A", None))


if __name__ == "__main__":
    unittest.main()
