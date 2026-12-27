"""Exercise the LocalAPI transport against an in-memory daemon only."""
from contextlib import ExitStack
from hashlib import sha256
import io
import json
import os
import socket
import stat
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import controller_foreground
from controller_link import deadline
from controller_peer import Peer
from controller_protocol import Refused
import controller_transport as transport


HOST = "model.example.test"
BINDING = sha256(b'["n1","model.example.test.",["model.example.test"]]').hexdigest()
VERSION = "1.106.7-t123-g456"


class Stream:
    def __init__(self, daemon):
        self.daemon = daemon
        self.cancel = threading.Event()
        self.bus = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def settimeout(self, timeout):
        if timeout is not None:
            self.daemon.assertGreater(timeout, 0)

    def connect(self, path):
        self.daemon.assertEqual(path, "/private/var/run/tailscaled.socket")

    def sendall(self, request):
        headers, body = request.split(b"\r\n\r\n")
        method, path, _ = headers.decode().split("\r\n")[0].split()
        d = self.daemon
        d.requests.append((method, path))
        extra = ""
        if path == "/localapi/v0/status?peers=false":
            data = json.dumps(d.status).encode()
        elif path == "/localapi/v0/profiles/current":
            data = b'{"ID":"p1","NodeID":"n1","ControlURL":"test"}'
        elif path == "/localapi/v0/watch-ipn-bus?mask=2":
            self.bus = True
            d.disconnect = self.cancel.set
            data = json.dumps(dict(Version=VERSION, State=6, SessionID="ab" * 8)).encode() + b"\n"
        else:
            d.assertEqual(path, "/localapi/v0/serve-config")
            tag = sha256(d.config).hexdigest()
            if method == "POST":
                d.assertIn(("If-Match: " + tag).encode(), headers.split(b"\r\n"))
                d.config = body
                data = b""
            else:
                extra = "ETag: " + tag + "\r\n" + d.extra
                data = d.config
        if not self.bus:
            extra += f"Content-Length: {len(data)}\r\n"
        self.data = io.BytesIO((f"HTTP/1.1 {d.code} Test\r\nTailscale-Version: {d.version}\r\n"
                                f"{extra}\r\n").encode() + data)

    def recv_into(self, dest):
        size = self.data.readinto(dest)
        if not size and self.bus:
            self.cancel.wait(2)
        return size

    def shutdown(self, how):
        self.cancel.set()
        if self.bus:
            if self.daemon.config.startswith(b'{"Foreground":'):
                self.daemon.config = b"{}"
            self.daemon.closed.set()

    def close(self):
        self.cancel.set()


class Transport(unittest.TestCase):
    def setUp(self):
        self.closed = threading.Event()
        self.requests = []
        self.status = dict(Version=VERSION, BackendState="Running", CertDomains=[HOST],
                           Self=dict(ID="n1", DNSName=HOST + ".", Online=True, InNetworkMap=True))
        self.config, self.code, self.version, self.extra = b"null", 200, VERSION, ""
        stack = ExitStack()
        self.addCleanup(stack.close)
        info = os.stat_result((stat.S_IFSOCK, 1, 2, 1, 0, 0, 0, 0, 0, 0))
        stack.enter_context(patch.object(transport, "os", SimpleNamespace(
            path=os.path, getuid=lambda: 0, geteuid=lambda: 0, lstat=lambda path: info)))
        stack.enter_context(patch.object(transport, "sys", SimpleNamespace(platform="darwin")))
        self.pid = stack.enter_context(patch.object(transport.controller_login, "_call", return_value=b"42\n"))
        self.peer = stack.enter_context(patch.object(transport.controller_peer, "verify",
                                                     return_value=Peer(42, 0, 0, 1)))
        self.connect = stack.enter_context(patch.object(socket, "socket", side_effect=lambda *args: Stream(self)))

    def test_discovery_only_reads_an_unused_configuration(self):
        self.assertEqual(transport.discover(), BINDING)
        self.pid.assert_called_with("/usr/bin/pgrep", "-x", "tailscaled")
        self.assertTrue(all(method == "GET" and "watch" not in path for method, path in self.requests))
        for call in self.connect.call_args_list:
            self.assertEqual(call.args, (socket.AF_UNIX, socket.SOCK_STREAM))
        for call in self.peer.call_args_list:
            self.assertEqual(call.kwargs, dict(pid=42, uid=0, gid=0))
        for self.config, self.extra in ((b'{"Services":{}}', ""), (b"{}", "ETag: duplicate\r\n")):
            with self.assertRaises(Refused):
                transport.discover()

    def test_ambiguous_pid_redirect_version_and_peer_change_are_refused(self):
        self.pid.return_value = b"42\n43\n"
        with self.assertRaises(Refused):
            transport.discover()
        self.connect.assert_not_called()
        for self.code, self.version in ((302, VERSION), (200, "1.106.8")):
            with self.assertRaises(Refused):
                transport.open_watch(BINDING, 42)
        self.version = VERSION
        self.peer.side_effect = [Peer(42, 0, 0, 1), Peer(42, 0, 0, 2)]
        with self.assertRaises(Refused):
            transport.open_watch(BINDING, 42)
        self.assertTrue(all(path.endswith("peers=false") for _, path in self.requests))

    def test_only_starting_is_retryable_and_node_mismatch_precedes_watch(self):
        self.status["BackendState"] = "Starting"
        with self.assertRaises(transport.Starting):
            transport.open_watch(BINDING, 42)
        self.status["BackendState"] = "Running"
        with self.assertRaises(Refused) as error:
            transport.open_watch("f" * 64, 42)
        self.assertNotIsInstance(error.exception, transport.Starting)
        self.assertTrue(all(path.endswith("peers=false") for _, path in self.requests))

    def test_oversized_and_ambiguous_responses_fail_discovery(self):
        self.extra = "Content-Length: 4\r\n"
        with self.assertRaises(Refused):
            transport.discover()
        self.extra = ""
        self.status["Warning"] = "x" * (1 << 20)
        with self.assertRaises(Refused):
            transport.discover()

    def test_lost_watcher_prevents_publication(self):
        watch = transport.open_watch(BINDING, 42)
        self.addCleanup(watch.close)
        with controller_foreground.endpoint(watch.host, watch, rehearsal=False) as endpoint:
            self.disconnect()
            self.assertTrue(self.closed.wait(1))
            with self.assertRaises(Refused):
                endpoint.publish(watch.session, deadline(), lambda: None)
        self.assertTrue(all(method == "GET" for method, _ in self.requests))

    def test_conditional_publication_and_watcher_close_through_endpoint(self):
        watch = transport.open_watch(BINDING, 42, rehearsal=True)
        self.addCleanup(watch.close)
        with controller_foreground.endpoint(watch.host, watch, rehearsal=True) as endpoint:
            endpoint.publish(watch.session, deadline(), lambda: None)
            endpoint.check(True, active=True)
            endpoint.withdraw(watch.session)
            endpoint.check(True)
        self.assertEqual(self.config, b"{}")
        self.assertEqual([path for method, path in self.requests if method == "POST"],
                         ["/localapi/v0/serve-config"])


if __name__ == "__main__":
    unittest.main()
