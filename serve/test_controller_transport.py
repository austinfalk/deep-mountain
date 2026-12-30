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
from unittest.mock import Mock, patch

import controller_foreground
import controller_site
from controller_supervisor import Phase, Publication, _Attempt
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
            data = json.dumps(d.profile).encode()
        elif path == "/localapi/v0/watch-ipn-bus?mask=2":
            self.bus = True
            d.disconnect = self.cancel.set
            data = json.dumps(dict(Version=VERSION, State=6, SessionID=d.session)).encode() + b"\n"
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
        self.profile = dict(ID="p1", NodeID="n1", ControlURL="test")
        self.session = "ab" * 8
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
        with patch.object(Stream, "connect", side_effect=ConnectionRefusedError), self.assertRaises(transport.Starting):
            transport.open_watch(BINDING, 42)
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

    def test_startup_waits_through_a_long_outage_then_rotates_the_session(self):
        site = controller_site.Site.__new__(controller_site.Site)
        site.config = {"identity": BINDING}
        site.live = SimpleNamespace(asid=11)
        site.installation = object()
        site.prelaunch = Mock()
        with ExitStack() as site.stack, patch.object(controller_site, "processes", return_value={42}), \
                patch.object(transport.controller_login, "session", return_value=11), \
                patch.object(controller_site.time, "sleep") as sleep:
            self.status["BackendState"] = "Starting"

            def advance(seconds):
                self.assertLessEqual(seconds, 30)
                if sleep.call_count == 12:
                    self.status["BackendState"] = "Running"
                    self.status.update(Self=dict(ID="", DNSName="", Online=False, InNetworkMap=False),
                                       CertDomains=None)
                if sleep.call_count == 13:
                    self.status.update(Self=dict(ID="n1", DNSName=HOST + ".", Online=False, InNetworkMap=True),
                                       CertDomains=[HOST])

            sleep.side_effect = advance
            site.route = site.wait_route()
            self.assertGreater(sum(call.args[0] for call in sleep.call_args_list), 180)
            self.assertFalse(site.route.check(False))
            self.status["Self"]["Online"] = True
            self.assertIs(site.route.publish(self.session, deadline(), lambda: None), Publication.LIVE)
            self.status["Self"]["Online"] = False
            site.route.withdraw(self.session)
            self.session = "cd" * 8
            self.status["Self"]["Online"] = True
            current = site.reconnect(deadline())
            self.assertIs(current, site.route)
            self.assertEqual(current.session, self.session)
            self.assertIs(current.publish(self.session, deadline(), lambda: None), Publication.LIVE)
        self.assertEqual(self.config, b"{}")

    def test_offline_can_withdraw_but_cannot_enroll_or_publish(self):
        self.status["Self"]["Online"] = False
        with self.assertRaises(Refused):
            transport.discover()
        watch = transport.open_watch(BINDING, 42)
        with controller_foreground.endpoint(HOST, watch, rehearsal=False) as ep:
            self.assertFalse(ep.check(False))
            self.assertIs(ep.publish(watch.session, deadline(), self.fail), Publication.DEFERRED)
            self.assertFalse(any(method == "POST" for method, path in self.requests))
            self.status["Self"]["Online"] = True
            ep.publish(watch.session, deadline(), lambda: None)
            self.status["Self"]["Online"] = False
            self.assertFalse(ep.check(False, active=True))
            ep.withdraw(watch.session)
            self.assertEqual(self.config, b"{}")
            self.assertFalse(ep.check(False))
            self.status["Self"]["Online"] = True
            self.assertTrue(ep.check(False))
        with self.assertRaises(Refused):
            watch.reopen(deadline())  # reused session
        self.session = "cd" * 8
        self.profile["ID"] = "different"
        with self.assertRaises(Refused):
            watch.reopen(deadline())
        self.profile["ID"] = "p1"
        new = watch.reopen(deadline())
        with controller_foreground.endpoint(HOST, new, rehearsal=False) as ep:
            self.assertTrue(ep.check(False))
            ep.publish(new.session, deadline(), lambda: None)
            self.assertTrue(ep.check(False, active=True))
        self.assertEqual(self.config, b"{}")
        self.assertEqual(sum(method == "POST" for method, path in self.requests), 2)

    def serving(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        site = controller_site.Site.__new__(controller_site.Site)
        site.publication = stack.enter_context(ExitStack())
        site.route = site._watch(transport.open_watch(BINDING, 42))
        self.daemons = stack.enter_context(patch.object(controller_site, "processes", return_value={42}))
        self.signals = stack.enter_context(patch.object(transport.os, "kill", create=True))
        site.confirm_quiet = Mock(return_value=None)
        site.target = lambda *_: site.route.session
        site.publishable = Mock(return_value=None)
        stack.enter_context(patch("controller_health.probe"))
        grant, login = object(), SimpleNamespace(rehearsal=False)
        attempt = _Attempt(site, login, grant, Mock(review=Mock(return_value=None)), site.route, lambda: None)
        attempt.phase, attempt.worker = Phase.SERVING, 73
        self.renew = lambda: attempt._route(Mock(), Mock(), deadline())
        self.renew()
        self.assertTrue(attempt.publishing)
        return attempt

    def test_clean_watcher_eof_and_map_loss_reauthorize_the_same_worker(self):
        attempt = self.serving()
        self.disconnect()
        self.assertTrue(self.closed.wait(1))
        self.session = "cd" * 8
        self.renew()
        self.renew()
        self.assertTrue(attempt.publishing)
        with patch.dict(self.status, Self=dict(ID="", DNSName="", Online=False, InNetworkMap=False),
                        CertDomains=None):
            self.renew()
            self.assertEqual(self.config, b"{}")
            with patch.dict(self.profile, NodeID="n2"), self.assertRaises(Refused):
                self.renew()
        self.session = "de" * 8
        self.renew()
        self.assertEqual(attempt.worker, 73)
        self.assertEqual(attempt.endpoint.session, self.session)
        self.assertEqual(sum(method == "POST" for method, path in self.requests), 3)

    def test_confirmed_daemon_exit_then_pinned_successor(self):
        attempt = self.serving()
        self.signals.side_effect = ProcessLookupError
        self.daemons.return_value = set()
        with patch.object(transport.os, "lstat", side_effect=FileNotFoundError):
            for _ in range(3):
                self.renew()
                self.assertFalse(attempt.publishing)
        self.daemons.return_value = {84}
        self.peer.return_value = Peer(84, 0, 0, 2)
        self.session = "bc" * 8
        with patch.dict(self.status, BackendState="Starting", Self=None, CertDomains=None):
            # The process can become visible before its socket.
            def bind(*args):
                self.connect.side_effect = lambda *args: Stream(self)
                raise ConnectionRefusedError
            self.connect.side_effect = bind
            self.renew()
        self.assertFalse(attempt.publishing)
        with patch.dict(self.status, Self=dict(ID="", DNSName="", Online=False, InNetworkMap=False),
                        CertDomains=None):
            self.renew()
        self.assertFalse(attempt.publishing)
        self.renew()
        self.assertEqual(attempt.worker, 73)
        self.assertTrue(attempt.publishing)
        self.assertEqual(attempt.site.watch.peer, Peer(84, 0, 0, 2))
        attempt.site.confirm_quiet.assert_any_call(None, 84)
        self.assertEqual(sum(method == "POST" for method, path in self.requests), 2)

    def test_eof_does_not_erase_an_unexpected_route(self):
        attempt = self.serving()
        watch = attempt.site.watch

        def read(end):
            data = b'{"Services":{}}'
            self.disconnect()
            self.assertTrue(self.closed.wait(1))
            return 200, data, (sha256(data).hexdigest(),)

        with patch.object(watch, "get", read), self.assertRaises(transport.controller_route.Refused):
            self.renew()
        self.assertEqual(sum(method == "POST" for method, path in self.requests), 1)

    def test_disappearance_requires_confirmed_exit_profile_and_empty_readback(self):
        self.serving()
        self.disconnect()
        self.assertTrue(self.closed.wait(1))
        self.daemons.return_value = {84}
        self.peer.return_value = Peer(84, 0, 0, 2)
        self.session = "bc" * 8
        with self.assertRaises(Refused):
            self.renew()  # pgrep alone cannot establish that the old process exited
        self.signals.side_effect = ProcessLookupError
        self.status["BackendState"] = "Starting"
        for change in (dict(NodeID="n2"), dict(ControlURL="other"), dict(ID="other")):
            with patch.dict(self.profile, change), self.assertRaises(Refused):
                self.renew()
        self.config = b"null"
        with self.assertRaises(Refused):
            self.renew()
        self.assertEqual(sum(method == "POST" for method, path in self.requests), 1)

    def test_offline_flag_cannot_hide_an_authority_failure(self):
        watch = transport.open_watch(BINDING, 42)
        with controller_foreground.endpoint(HOST, watch, rehearsal=False) as ep:
            self.status["Self"]["Online"] = False
            for record, changes in (
                (self.status["Self"], dict(Online=0)), (self.status["Self"], dict(Expired=True)),
                (self.status["Self"], dict(InNetworkMap=0)), (self.status["Self"], dict(ID="n2")),
                (self.status, dict(BackendState="Starting")), (self.status, dict(BackendState="NeedsLogin")),
                (self.profile, dict(ID="other")), (self.profile, dict(ControlURL="other")),
            ):
                with self.subTest(changes=changes), patch.dict(record, changes), self.assertRaises(Refused):
                    ep.check(False)
            self.peer.return_value = Peer(42, 0, 0, 2)
            with self.assertRaises(Refused):
                ep.check(False)
        self.assertFalse(any(method == "POST" for method, path in self.requests))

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
