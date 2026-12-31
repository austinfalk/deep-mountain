"""Boundary checks for the protected supervisor. No launchd or routing operations."""
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from controller_link import Login, Link, deadline, stamp_ns
from controller_peer import Peer
from controller_protocol import Refused
from controller_supervisor import Endpoint, Phase, _Attempt, serve
import controller_health
import controller_supervisor as supervisor
import controller_route
import app_reservation
import service


HOST = "fixture.invalid"
WATCH = "a1" * 8
LOGIN = Login("a"*32, "b"*32, "c"*64, 71, Peer(11, 0, 0, 1),
              Peer(22, 23, 24, 2), Peer(31, 32, 32, 3), 9, True)


def active():
    proxy = {"Proxy": f"http://{service.HOST}:{app_reservation.PORT}"}
    return json.dumps({"Foreground": {WATCH: {"TCP": {"443": {"HTTPS": True}},
                       "Web": {HOST + ":443": {"Handlers": {"/": proxy}}}}}}).encode()


class Contradictions(unittest.TestCase):
    def test_system_clock_brackets_a_separately_started_interpreter(self):
        # In the system Python on macOS the origin for monotonic_ns is local
        # to each interpreter. Test the actual clock used for wire messages.
        script = ('import sys;sys.path.insert(0,sys.argv[1]);'
                  'from controller_link import stamp_ns;print(stamp_ns())')
        before = stamp_ns()
        child = subprocess.check_output([sys.executable, "-IBS", "-c", script,
                                         str(Path(__file__).resolve().parent)], timeout=10)
        self.assertLessEqual(before, int(child))
        self.assertLessEqual(int(child), stamp_ns())

    def test_login_is_specific_to_audit_session_boot_and_current_job_instances(self):
        for change in (dict(owner=LOGIN.issuer), dict(audit_session=False), dict(audit_session=0),
                       dict(issuer=LOGIN.issuer._replace(pidversion=0)), dict(rehearsal=1),
                       dict(holder=LOGIN.holder._replace(pid=LOGIN.owner.pid))):
            with self.subTest(change=change), self.assertRaises((Refused, ValueError)):
                replace(LOGIN, **change)
        g = LOGIN.grant("d"*32)
        for change in (dict(audit_session=45), dict(owner=LOGIN.owner._replace(pidversion=6)),
                       dict(holder=LOGIN.holder._replace(pidversion=7))):
            self.assertNotEqual(LOGIN.ticket(g), replace(LOGIN, **change).ticket(g))
        with self.assertRaises(Refused):
            replace(LOGIN, boot="e"*32).ticket(g)

    def test_mismatched_ticket_cannot_authorize_a_role(self):
        a, b = socket.socketpair()
        with a, b, patch("controller_peer.verify", return_value=LOGIN.owner):
            link = Link(a, LOGIN.owner, threading.Lock())
            b.sendall(LOGIN.ticket(LOGIN.grant("d"*32)))
            with self.assertRaises(Refused):
                link.receive_grant(replace(LOGIN, audit_session=77), deadline())

    def test_aliased_arguments_never_close_the_owner_listener(self):
        with ExitStack() as stack:
            tcp = stack.enter_context(socket.socket())
            tcp.bind((service.HOST, 0))
            tcp.listen()
            address = tcp.getsockname()
            for role in ("loan", "holder", "issuer"):
                args = {key: stack.enter_context(socket.socket(socket.AF_UNIX))
                        for key in ("loan", "holder", "issuer")}
                args[role] = tcp
                with self.subTest(role=role), self.assertRaises(Refused):
                    serve(None, LOGIN, None, None, listener=tcp, inspector=None,
                          spawn_lock=threading.Lock(), **args)
                self.assertEqual(tcp.getsockname(), address)

    def test_no_foreground_without_a_valid_session(self):
        for value in (True, "b", "", 1, "x"*16, None):
            with self.assertRaises(Refused):
                Endpoint(HOST, value, bytes, Mock(), Mock(), rehearsal=True)


class Publication(unittest.TestCase):
    def setUp(self):
        monitor = patch.object(controller_health, "probe", return_value=None)
        self.probe = monitor.start()
        self.addCleanup(monitor.stop)
        self.events = []
        self.data = b"{}"
        self.endpoint = Endpoint(HOST, WATCH, lambda: (self.data, True), self.publish, self.withdraw, rehearsal=True)
        self.grant = LOGIN.grant("d"*32)
        self.site = Mock()
        self.site.publishable.return_value = None
        self.site.target.return_value = None
        self.observer = Mock()
        self.observer.review.return_value = None
        self.observer.confirm_reader.return_value = None
        self.check = Mock(return_value=None)
        self.attempt = _Attempt(self.site, LOGIN, self.grant, self.observer, self.endpoint, self.check)
        self.issuer, self.holder = Mock(), Mock()

    def publish(self, session, end, authorized):
        authorized()
        self.assertLess(time.monotonic(), end)
        self.assertEqual(session, WATCH)
        self.events.append("publish")
        self.data = active()
        return supervisor.Publication.LIVE

    def withdraw(self, session):
        self.assertEqual(session, WATCH)
        self.events.append("withdraw")
        self.data = b"{}"

    def local(self):
        self.attempt.inspect(b"V", 62, 0, 0, 0, 0)
        self.attempt.inspect(b"F", 62, 0, 9, 12, 90)
        self.attempt.inspect(b"V", 62, 9101, 0, 0, 0)
        self.attempt.inspect(b"A", 62, 0, 0, 0, 0)
        self.assertEqual(self.attempt.phase, Phase.LOCAL)
        self.assertEqual(self.events, [])

    def evaluate(self):
        self.attempt._route(self.issuer, self.holder, deadline())

    def test_loopback_only_probes_and_drains_without_any_routing_authority(self):
        login = replace(LOGIN, rehearsal=False)
        grant = login.grant("d" * 32)
        self.site.local_ready.return_value = self.site.draining.return_value = None
        self.attempt = _Attempt(self.site, login, grant, self.observer, Endpoint.local(), self.check)
        self.local()
        self.site.local_ready.assert_not_called()
        self.evaluate()
        self.evaluate()
        self.probe.assert_called_once()
        self.site.local_ready.assert_called_once_with(grant, 62)
        self.site.target.assert_not_called()
        self.attempt.inspect(b"W", 62, 0, 0, 0, 0)
        self.site.draining.assert_called_once_with(62)
        with self.assertRaises(Refused):
            self.attempt.endpoint.check(False, active=True)

    def test_stop_and_restart_survive_failed_route_withdrawal(self):
        login = replace(LOGIN, rehearsal=False)
        for code in (b"W", b"R"):
            events = []
            def fail(_):
                events.append("withdraw")
                raise TimeoutError

            self.site.route_uncertain = False
            self.site.draining.side_effect = lambda pid: events.append(("drain", pid))
            self.site.restarting.side_effect = lambda pid: events.append(("restart", pid))
            endpoint = replace(self.endpoint, withdraw=fail, rehearsal=False)
            attempt = _Attempt(self.site, login, login.grant("d" * 32), self.observer, endpoint, self.check)
            attempt.worker, attempt.phase, attempt.publishing = 62, Phase.SERVING, True
            with self.assertRaises(TimeoutError):
                attempt.inspect(code, 62, 0, 0, 0, 0)
            expected = [("restart", 62)] if code == b"R" else []
            self.assertEqual(events, expected + [("drain", 62), "withdraw"])
            self.assertTrue(self.site.route_uncertain)

    def test_local_health_does_not_publish_and_withdrawal_is_terminal(self):
        self.local()
        self.evaluate()
        self.assertEqual(self.events, [])
        self.site.target.return_value = WATCH
        self.evaluate()
        self.evaluate()
        self.site.target.return_value = None
        self.evaluate()
        self.site.target.return_value = WATCH
        with self.assertRaises(Refused):
            self.evaluate()
        self.attempt.inspect(b"W", 62, 0, 0, 0, 0)
        self.assertEqual(self.events, ["publish", "withdraw"])

    @patch("time.monotonic", return_value=100.0)
    def test_only_an_already_published_worker_can_warm_for_a_bounded_time(self, clock):
        self.local()
        self.site.target.return_value = WATCH
        self.probe.side_effect = controller_health.Warming
        with self.assertRaises(Refused):
            self.evaluate()
        self.assertFalse(self.events)
        self.probe.side_effect = None
        self.evaluate()
        self.probe.side_effect = controller_health.Warming
        # Whole seconds keep the elapsed time exact at the refusal boundary.
        clock.return_value = self.attempt.next_probe
        self.evaluate()
        clock.return_value += controller_health.READY_TIMEOUT
        with self.assertRaises(Refused):
            self.evaluate()

    def test_mixed_rehearsal_and_production_target_is_rejected_before_publication(self):
        with self.assertRaises(Refused):
            self.endpoint.check(False)
        with self.assertRaises(Refused):
            replace(self.endpoint, rehearsal=None)
        self.assertFalse(self.events)

    def test_stale_publication_or_expired_deadline_never_calls_the_writer(self):
        self.local()
        self.site.target.return_value = WATCH
        with patch("time.monotonic", return_value=100) as now:
            self.site.publishable.side_effect = lambda *args: setattr(now, "return_value", 106)
            with self.assertRaises((TimeoutError, Refused)):
                self.evaluate()
        self.site.publishable.side_effect = None
        self.site.target.side_effect = [WATCH, None]
        with self.assertRaises(Refused):
            self.evaluate()
        self.assertFalse(self.events)

    def test_lost_roles_stop_publication(self):
        self.local()
        self.site.target.return_value = WATCH
        for role in (self.issuer, self.holder):
            with patch.object(role, "verify", side_effect=Refused), self.assertRaises(Refused):
                self.evaluate()
        self.assertFalse(self.events)

    def test_no_partial_readiness_or_reused_reader(self):
        for op in (b"A", b"W", b"?", b"D"):
            with self.assertRaises(Refused):
                self.attempt.inspect(op, 62, 0, 0, 0, 0)
        self.local()
        for cmd in ((b"F", 62, 0, 9, 12, 90), (b"A", 62, 0, 0, 0, 0),
                    (b"V", 63, 0, 0, 0, 0), (b"V", 62, 0, 99, 0, 0)):
            with self.assertRaises(Refused):
                self.attempt.inspect(*cmd)
        self.assertFalse(self.events)

    def test_unexpected_route_never_replaced(self):
        self.local()
        self.site.target.return_value = WATCH
        self.data = active()
        with self.assertRaises(controller_route.Refused):
            self.evaluate()
        self.assertFalse(self.events)


if __name__ == "__main__":
    unittest.main()
