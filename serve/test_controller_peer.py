"""Only disposable Unix sockets, between copies of this test process."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import controller_peer as peer


def expected(pid):
    return dict(pid=pid, uid=os.geteuid(), gid=os.getegid())


@contextmanager
def listening():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as server:
        address = str(Path(tmp) / "peer")
        server.settimeout(5)
        server.bind(address)
        server.listen(1)
        yield address, server


@contextmanager
def stream():
    with listening() as (address, server), socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(address)
        with server.accept()[0] as other:
            yield client, other, server


class Inputs(unittest.TestCase):
    def test_unsupported_platform(self):
        with stream() as (client, _, _), patch.object(sys, "platform", "linux"), self.assertRaises(peer.Refused):
            peer.verify(client, **expected(os.getpid()))

    def test_no_connection_not_a_peer(self):
        with socket.socket(socket.AF_UNIX) as sock, self.assertRaises(peer.Refused):
            peer.verify(sock, **expected(os.getpid()))
        with self.assertRaises(peer.Refused):
            peer.verify(sock, **expected(os.getpid()))


@unittest.skipUnless(sys.platform == "darwin", "requires Darwin peer credentials")
class Endpoint(unittest.TestCase):
    def test_direct_connection_to_another_process(self):
        program = """
import os, socket, sys
sys.path.insert(0, sys.argv[1])
import controller_peer as peer
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(5)
    client.connect(sys.argv[2])
    parent = dict(pid=os.getppid(), uid=os.geteuid(), gid=os.getegid())
    identity = peer.verify(client, **parent)
    client.sendall(b"A")
    if client.recv(1) != b"B" or peer.verify(client, **parent) != identity:
        sys.exit(1)
"""
        with listening() as (address, server):
            args = [sys.executable, "-IBS", "-c", program, str(Path(__file__).resolve().parent), address]
            with subprocess.Popen(args, stdin=subprocess.DEVNULL) as child:
                with server.accept()[0] as sock:
                    sock.settimeout(5)
                    self.assertEqual(sock.recv(1), b"A")
                    facts = expected(child.pid)
                    observed = peer.verify(sock, **facts)
                    self.assertEqual((observed.pid, observed.uid, observed.gid), tuple(facts.values()))
                    self.assertGreater(observed.pidversion, 0)
                    self.assertEqual(observed, peer.verify(sock, **facts))
                    for key, value in facts.items():
                        for bad in (value + 1, float(value), False, -1, 1 << 32, None):
                            with self.subTest(field=key, bad=bad), self.assertRaises(peer.Refused):
                                peer.verify(sock, **dict(facts, **{key: bad}))
                    sock.sendall(b"B")
                    self.assertEqual(child.wait(timeout=5), 0)
                    with self.assertRaises(peer.Refused):
                        peer.verify(sock, **facts)

    def test_reject_listening_inheritable_and_unnamed_channels(self):
        facts = expected(os.getpid())
        with stream() as (client, _, server):
            with self.assertRaises(peer.Refused):
                peer.verify(server, **facts)
            client.set_inheritable(True)
            with self.assertRaises(peer.Refused):
                peer.verify(client, **facts)
        left, right = socket.socketpair()
        with left, right, self.assertRaises(peer.Refused):
            peer.verify(left, **facts)

    def test_peer_half_close_and_pending_protocol_bytes(self):
        for how in (socket.SHUT_RD, socket.SHUT_WR):
            with self.subTest(how=how), stream() as (client, other, _):
                facts = expected(os.getpid())
                other.sendall(b"P")
                first = peer.verify(client, **facts)
                self.assertEqual(client.recv(1), b"P")
                self.assertEqual(first, peer.verify(client, **facts))
                other.shutdown(how)
                with self.assertRaises(peer.Refused):
                    peer.verify(client, **facts)

    def test_shutdown_even_with_unread_bytes(self):
        with stream() as (client, other, _):
            other.sendall(b"P")
            other.shutdown(socket.SHUT_WR)
            with self.assertRaises(peer.Refused):
                peer.verify(client, **expected(os.getpid()))
            self.assertEqual(client.recv(1), b"P")

    def test_no_fallback_on_inconsistent_audit_token(self):
        with stream() as (client, _, _):
            _, lib = peer._apis()
            with patch.object(lib, "audit_token_to_asid", return_value=42):
                facts = expected(os.getpid())
                self.assertEqual(peer.verify(client, audit_session=42, **facts), peer.verify(client, **facts))
                for session in (43, 42.0, True, 0, -1):
                    with self.subTest(session=session), self.assertRaises(peer.Refused):
                        peer.verify(client, audit_session=session, **facts)
            for field, invalid in (("pid", os.getpid() + 1), ("euid", os.geteuid() + 1),
                                   ("egid", os.getegid() + 1), ("pidversion", 0)):
                with self.subTest(field=field), patch.object(lib, "audit_token_to_" + field, return_value=invalid):
                    with self.assertRaises(peer.Refused):
                        peer.verify(client, **expected(os.getpid()))

    def test_no_fallback_on_missing_native_identity(self):
        peer._apis.cache_clear()
        with stream() as (client, _, _), patch.object(peer.ctypes, "CDLL", side_effect=OSError):
            with self.assertRaises(peer.Refused):
                peer.verify(client, **expected(os.getpid()))


if __name__ == "__main__":
    unittest.main()
