"""Exercise the controller against a synthetic engine on a private socket pair."""

import socket
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import app_lease


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.threads = set(threading.enumerate())
        self.control, self.peer = socket.socketpair()
        self.peer.settimeout(2)
        self.verify = Mock(return_value=None)
        self.lease = app_lease.Lease(self.control, self.verify)
        self.caller = ThreadPoolExecutor(max_workers=1)

    def tearDown(self):
        self.lease.close()
        self.peer.close()
        self.caller.shutdown()
        self.assertEqual(self.control.fileno(), -1)
        self.assertFalse(set(threading.enumerate()) - self.threads)

    def read(self, size=1):
        result = b""
        while len(result) < size:
            block = self.peer.recv(size - len(result))
            if not block:
                break
            result += block
        return result

    def arm(self):
        startup = self.caller.submit(self.lease.start, timeout=1500)
        self.peer.sendall(b"?")
        self.assertEqual(self.read(), b"S")
        self.peer.sendall(b"R")
        self.assertEqual(self.read(), b"A")
        self.assertFalse(startup.done())
        with self.assertRaises(app_lease.LeaseError):
            self.lease.check()
        self.peer.sendall(b"O")
        startup.result(timeout=2)
        self.lease.check()

    def assert_lost(self):
        self.assertTrue(self.lease.wait(timeout=2))
        with self.assertRaises(app_lease.LeaseError):
            self.lease.check()
        # Some systems reset the stream if a rejected frame is still queued.
        try:
            self.assertEqual(self.read(), b"")
        except ConnectionResetError:
            pass

    def test_renews_while_caller_is_blocked(self):
        with patch.object(app_lease, "LIFETIME", 0.3):
            self.arm()
        waiting = self.caller.submit(self.lease.wait, timeout=3)
        for nonce in (bytes(range(16)), bytes(reversed(range(16)))):
            challenge = b"N" + nonce
            self.peer.sendall(challenge[:5])
            self.assertFalse(self.lease.wait(timeout=0.03))
            self.peer.sendall(challenge[5:])
            self.assertEqual(self.read(17), challenge)
            self.peer.sendall(b"K")
            # Wait past the original grant, then issue the next challenge.
            self.assertFalse(self.lease.wait(timeout=0.35))
            self.lease.check()
        self.assertEqual(self.verify.call_count, 4)
        self.lease.close()
        self.assertTrue(waiting.result(timeout=2))
        self.assert_lost()

    def test_startup_timeout_during_load(self):
        self.peer.sendall(b"?")
        with self.assertRaises(app_lease.LeaseError):
            self.lease.start(timeout=0.1)
        self.assertEqual(self.read(), b"S")
        self.assert_lost()

    def test_refuses_out_of_order_startup(self):
        self.peer.sendall(b"R")
        with self.assertRaises(app_lease.LeaseError):
            self.lease.start(timeout=1)
        self.assert_lost()

    def test_no_permission_after_failed_verification(self):
        self.verify.side_effect = [None, False]
        startup = self.caller.submit(self.lease.start, timeout=2)
        self.peer.sendall(b"?")
        self.assertEqual(self.read(), b"S")
        self.peer.sendall(b"R")
        with self.assertRaises(app_lease.LeaseError):
            startup.result(timeout=2)
        self.assert_lost()

    def test_verification_exception_is_private(self):
        self.arm()
        self.verify.side_effect = RuntimeError("private diagnostic")
        with patch("threading.excepthook") as hook:
            self.peer.sendall(b"N" + bytes(16))
            self.assert_lost()
            self.lease.close()
            hook.assert_not_called()
        with self.assertRaises(app_lease.LeaseError) as failure:
            self.lease.check()
        self.assertNotIn("private diagnostic", str(failure.exception))

    def challenge(self):
        message = b"N" + bytes(16)
        self.peer.sendall(message)
        self.assertEqual(self.read(17), message)

    def test_no_renewal_without_receipt(self):
        self.arm()
        with patch.object(app_lease, "REPLY_WINDOW", 0.1):
            self.challenge()
            self.assertTrue(self.lease.wait(timeout=0.5))
            self.assert_lost()

    def test_receipt_cannot_outlive_the_previous_grant(self):
        with patch.object(app_lease, "LIFETIME", 0.2):
            self.arm()
        self.challenge()
        self.assertTrue(self.lease.wait(timeout=0.5))
        self.assert_lost()

    def test_no_second_challenge_in_place_of_receipt(self):
        self.arm()
        self.challenge()
        self.peer.sendall(b"N" + bytes(16))
        self.assertTrue(self.lease.wait(timeout=0.5))
        self.assert_lost()

    def test_stuck_verifier_does_not_block_retirement(self):
        self.arm()
        entered = threading.Event()
        release = threading.Event()

        def stall():
            entered.set()
            release.wait(timeout=3)

        self.verify.side_effect = stall
        self.peer.sendall(b"N" + bytes(16))
        self.assertTrue(entered.wait(timeout=1))
        closing = self.caller.submit(self.lease.close)
        try:
            closing.result(timeout=1.5)
            self.assert_lost()
        finally:
            release.set()

    def test_invalid_challenge(self):
        self.arm()
        self.peer.sendall(b"?" + bytes(16))
        self.assert_lost()

    def test_unsolicited_bytes_during_verification(self):
        self.arm()
        self.verify.side_effect = lambda: self.peer.sendall(b"N")
        self.peer.sendall(b"N" + bytes(16))
        self.assert_lost()

    def test_late_verification_cannot_renew(self):
        self.arm()
        with patch.object(app_lease, "REPLY_WINDOW", 0.05):
            self.verify.side_effect = lambda: time.sleep(0.1)
            self.peer.sendall(b"N" + bytes(16))
            self.assert_lost()

    def test_truncated_challenge(self):
        self.arm()
        self.peer.sendall(b"N" + bytes(15))
        self.peer.shutdown(socket.SHUT_WR)
        self.assert_lost()

    def test_timeout_in_partial_challenge(self):
        self.arm()
        with patch.object(app_lease, "REPLY_WINDOW", 0.1):
            self.peer.sendall(b"N")
            self.assert_lost()

    def test_silent_peer(self):
        with patch.object(app_lease, "LIFETIME", 0.2):
            self.arm()
            self.assert_lost()

    def test_cannot_reuse_closed_generation(self):
        self.lease.close()
        with self.assertRaises(app_lease.LeaseError):
            self.lease.start(timeout=1)
        self.assert_lost()

    def test_engine_closes_after_startup(self):
        self.arm()
        self.peer.close()
        self.assertTrue(self.lease.wait(timeout=2))
        with self.assertRaises(app_lease.LeaseError):
            self.lease.check()

    def test_shutdown_interrupts_cold_start(self):
        startup = self.caller.submit(self.lease.start, timeout=1500)
        self.peer.sendall(b"?")
        self.assertEqual(self.read(), b"S")
        self.lease.close()
        with self.assertRaises(app_lease.LeaseError):
            startup.result(timeout=2)
        self.assert_lost()


if __name__ == "__main__":
    unittest.main()
