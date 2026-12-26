"""Disposable listener loans. No installed job, fixed bind or client key."""
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import app_reservation
import app_worker
import controller_listener as handoff
from controller_peer import Peer, verify
import controller_stream
from test_controller_stream import descriptors


GENERATION = 1234
OWNER = Peer(os.getpid() + 1, 0, 0, 1)
HOLDER = Peer(os.getpid() + 2, 51, 51, 2)


def options(peer):
    return dict(peer=peer, generation=GENERATION, rehearsal=True, spawn_lock=threading.Lock())


def transfer(channel, files, marker=b"L"):
    rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", files))] if files else []
    channel.sendmsg([marker], rights)


class Handoff(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tcp = stack.enter_context(socket.socket())
        self.tcp.bind((app_worker.HOST, 0))
        self.tcp.listen()
        self.tcp.setblocking(False)
        self.address = self.tcp.getsockname()
        stack.enter_context(patch.object(app_reservation, "PORT", self.address[1]))
        self.inspector = Mock()
        self.inspector.generation.return_value = GENERATION
        # Portable tests exercise real rights but substitute endpoint identities
        # and the native generation helper. A separate Darwin test uses real peers.
        self.identify = stack.enter_context(patch.object(handoff.controller_peer, "verify"))
        self.identify.side_effect = lambda conn, **kw: HOLDER if kw["pid"] == HOLDER.pid else OWNER
        stack.enter_context(patch.object(app_worker, "unprivileged", return_value=None))
        self.lock = threading.Lock()

    def send(self, conn, **changes):
        return handoff.send(conn, self.tcp, self.inspector, **dict(options(HOLDER), **changes))

    def borrow(self, conn, **changes):
        return handoff.borrow(conn, self.inspector, **dict(options(OWNER), **changes))

    def test_owner_retains_same_listener_across_exception_and_replacement(self):
        before = descriptors()
        for attempt in range(2):
            owner, holder = socket.socketpair()
            with ThreadPoolExecutor(1) as pool:
                sender = pool.submit(self.send, owner)
                with self.assertRaises(InterruptedError), self.borrow(holder, spawn_lock=self.lock) as loan:
                    self.assertIsNone(sender.result(5))
                    self.assertEqual((owner.fileno(), holder.fileno()), (-1, -1))
                    self.assertFalse(self.lock.locked())
                    self.assertFalse(loan.get_inheritable())
                    self.assertFalse(loan.getblocking())
                    self.assertFalse(os.get_blocking(loan.fileno()))
                    self.assertNotEqual(loan.fileno(), self.tcp.fileno())
                    with socket.socket() as client:
                        client.settimeout(2)
                        client.connect(self.address)
                        self.assertEqual(select.select([loan], [], [], 2)[0], [loan])
                        with loan.accept()[0] as accepted:
                            accepted.sendall(b"Y")
                        self.assertEqual(client.recv(1), b"Y")
                    raise InterruptedError
            self.assertEqual(loan.fileno(), -1)
            self.assertEqual(descriptors(), before)
            with socket.socket() as other, self.assertRaises(OSError) as outcome:
                other.bind(self.address)
            self.assertEqual(outcome.exception.errno, errno.EADDRINUSE)

    def test_refuse_wrong_descriptor_count_or_marker_and_close_every_copy(self):
        before = descriptors()
        fd = self.tcp.fileno()
        for marker, files in ((b"L", []), (b"L", [fd] * 4), (b"LL", [fd]), (b"F", [fd])):
            left, right = socket.socketpair()
            with left:
                transfer(left, files, marker)
                with self.assertRaises(handoff.Refused), self.borrow(right):
                    self.fail("unexpected loan")
            self.assertEqual(descriptors(), before)

    def test_wrong_socket_or_unconfirmed_generation_cannot_be_borrowed(self):
        with socket.socket() as wrong, tempfile.TemporaryFile() as file:
            wrong.bind((app_worker.HOST, 0))
            wrong.listen()
            wrong.setblocking(False)
            before = descriptors()
            for sock, generation in ((wrong, GENERATION), (file, GENERATION), (self.tcp, GENERATION + 1),
                                     (self.tcp, True), (self.tcp, 0)):
                with self.subTest(generation=generation):
                    left, right = socket.socketpair()
                    with left:
                        transfer(left, [sock.fileno()])
                        with self.assertRaises(handoff.Refused), self.borrow(right, generation=generation):
                            self.fail("unsafe listener")
                    self.assertEqual(descriptors(), before)

    def test_blocking_socket_is_rejected_without_repairing_it(self):
        os.set_blocking(self.tcp.fileno(), True)  # Leave the Python wrapper's mode stale.
        left, right = socket.socketpair()
        with left:
            transfer(left, [self.tcp.fileno()])
            with self.assertRaises(handoff.Refused), self.borrow(right):
                self.fail("blocking socket")
        self.assertTrue(os.get_blocking(self.tcp.fileno()))
        left, right = socket.socketpair()
        with right, self.assertRaises(handoff.Refused):
            self.send(left)

    def test_owner_never_consumes_the_reservation_as_a_transfer_channel(self):
        with self.assertRaises(handoff.Refused):
            self.send(self.tcp)
        self.assertEqual(self.tcp.getsockname(), self.address)

    def test_holder_rechecks_generation_after_confirmation(self):
        before = descriptors()
        self.inspector.generation.side_effect = [GENERATION, GENERATION + 1]
        left, right = socket.socketpair()
        with ThreadPoolExecutor(1) as pool:
            inspector = Mock()
            inspector.generation.return_value = GENERATION
            worker = pool.submit(handoff.send, left, self.tcp, inspector, **options(HOLDER))
            with self.assertRaises(handoff.Refused), self.borrow(right):
                self.fail("generation no longer matches")
            self.assertIsNone(worker.result(3))
        self.assertEqual(descriptors(), before)

    def test_sender_rejects_wrong_peer_listener_generation_or_reuse(self):
        for peer in (OWNER, HOLDER._replace(pidversion=3), HOLDER._replace(pidversion=True),
                     HOLDER._replace(pid=os.getpid())):
            left, right = socket.socketpair()
            with right, self.assertRaises(handoff.Refused):
                self.send(left, peer=peer)
            self.assertEqual(left.fileno(), -1)
        for change in (dict(rehearsal=False), dict(generation=0), dict(generation=GENERATION + 1)):
            left, right = socket.socketpair()
            with right, self.assertRaises(handoff.Refused):
                self.send(left, **change)
        self.tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        left, right = socket.socketpair()
        with right, self.assertRaises(handoff.Refused):
            self.send(left)

    def test_changed_holder_or_unexpected_return_rights_abort_the_sender(self):
        before = descriptors()
        for rights in ([], [self.tcp.fileno()]):
            left, right = socket.socketpair()
            self.identify.side_effect = [HOLDER, HOLDER._replace(pidversion=77)]
            with ThreadPoolExecutor(1) as pool, right:
                sender = pool.submit(self.send, left)
                with controller_stream.receive(right, 2, time.monotonic() + 2, self.lock, descriptor=True):
                    transfer(right, rights, b"B")
                    with self.assertRaises(handoff.Refused):
                        sender.result(3)
            self.assertEqual(descriptors(), before)

    def test_owner_must_remain_identical_and_confirm_exactly_once(self):
        before = descriptors()
        for changed, reply in ((True, b""), (False, b""), (False, b"Cx"), (False, b"X")):
            left, right = socket.socketpair()
            self.identify.side_effect = [OWNER, OWNER._replace(pidversion=4) if changed else OWNER]
            with ThreadPoolExecutor(1) as pool, left:
                transfer(left, [self.tcp.fileno()])

                def finish():
                    with left:
                        left.settimeout(2)
                        if left.recv(2) == b"B":
                            left.sendall(reply)

                sender = pool.submit(finish)
                with self.assertRaises(handoff.Refused), self.borrow(right):
                    self.fail("admitted without confirmation")
                sender.result(3)
            self.assertEqual(descriptors(), before)

    def test_either_side_can_stall_without_losing_the_reservation(self):
        with patch.object(handoff, "_WINDOW", 0.03):
            left, right = socket.socketpair()
            with left, self.assertRaises(TimeoutError), self.borrow(right):
                self.fail("stalled owner")
            left, right = socket.socketpair()
            with right, self.assertRaises(TimeoutError):
                self.send(left)
        self.assertEqual(self.tcp.getsockname(), self.address)


@unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0, "Darwin unprivileged peers only")
class NativePeers(unittest.TestCase):
    def test_named_stream_to_disposable_child(self):
        program = """
import os, socket, sys, threading
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import app_reservation, controller_peer, controller_listener
app_reservation.PORT = int(sys.argv[3])
inspector = SimpleNamespace(generation=lambda listener: 9)
with socket.socket(socket.AF_UNIX) as conn:
    conn.settimeout(5)
    conn.connect(sys.argv[2])
    peer = controller_peer.verify(conn, pid=os.getppid(), uid=os.geteuid(), gid=os.getegid())
    with controller_listener.borrow(conn, inspector, peer=peer, generation=9,
                                    rehearsal=True, spawn_lock=threading.Lock()) as loan:
        if loan.getsockname()[1] != app_reservation.PORT or loan.get_inheritable():
            sys.exit(1)
"""
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as server, \
                app_worker.reservation() as tcp:
            path = str(Path(tmp) / "socket")
            server.settimeout(5)
            server.bind(path)
            server.listen(1)
            port = tcp.getsockname()[1]
            args = [sys.executable, "-IBS", "-c", program, str(Path(__file__).resolve().parent), path, str(port)]
            inspector = Mock()
            inspector.generation.return_value = 9
            with patch.object(app_reservation, "PORT", port), subprocess.Popen(args, stdin=subprocess.DEVNULL) as child:
                with server.accept()[0] as conn:
                    peer = verify(conn, pid=child.pid, uid=os.geteuid(), gid=os.getegid())
                    handoff.send(conn, tcp, inspector, peer=peer, generation=9,
                                 rehearsal=True, spawn_lock=threading.Lock())
                self.assertEqual(child.wait(5), 0)
            self.assertEqual(tcp.getsockname()[1], port)


if __name__ == "__main__":
    unittest.main()
