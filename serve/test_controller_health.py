"""Run the admission checks against disposable local HTTP fixtures only."""
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app_reservation
import controller_health as health
from controller_protocol import Grant, Identity

PLAN = dict(default="four", models={n: {} for n in ("one", "two", "three", "four")}, ctx=4096)
FIXTURE = "disposable"
REAL_SLEEP = time.sleep


def decision(port):
    return Grant("a" * 32, "b" * 32, "c" * 64, "d" * 32, Identity(120, 600, 601),
                 Identity(121, 602, 602), 55, port)


def catalog():
    return {"data": [{"id": name, "context_length": PLAN["ctx"], "loaded": name == PLAN["default"]}
                     for name in ("four", "two", "three", "one")]}


@contextmanager
def endpoint(change=lambda request, status, body: (status, body)):
    observations = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            header, valid = None, False
            if "Authorization" in self.headers:
                header, valid = "bearer", self.headers["Authorization"] == "Bearer " + FIXTURE
            if "X-Api-Key" in self.headers:
                header = "both" if header else "alternate"
                valid = self.headers["X-Api-Key"] == FIXTURE
            request = self.path, header, valid
            observations.append((time.monotonic(), request))
            if self.path == "/health":
                status, body = 200, {"status": "ok"}
            elif self.path == "/v1/models" and valid:
                status, body = 200, catalog()
            else:
                status, body = 401, {}
            reply = change(request, status, body)
            if callable(reply):
                reply(self.connection)
                return
            status, body = reply
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer((health.service.HOST, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            with patch.object(app_reservation, "PORT", server.server_port):
                yield decision(server.server_port), observations
        finally:
            server.shutdown()
            thread.join(timeout=2)


class Admission(unittest.TestCase):
    def setUp(self):
        self.token = Mock(return_value=FIXTURE)
        self.check = Mock(return_value=None)

    def refused(self, grant, plan=PLAN, timeout=3):
        with self.assertRaises(health.Refused) as result:
            health.verify(grant, plan, self.check, self.token, timeout=timeout)
        self.assertIsNone(result.exception.__context__)
        self.assertNotIn(FIXTURE, str(result.exception))

    def test_supervisor_probes_only_the_verified_worker_without_credentials(self):
        observer = Mock()
        reviews = []

        def review(approved, pid, sock=None):
            reviews.append((approved, pid, sock is not None, len(seen)))

        observer.review.side_effect = review
        with endpoint() as (grant, seen):
            self.assertIsNone(health.probe(grant, 123, observer))
            self.assertEqual(reviews, [(grant, 123, True, 0), (grant, 123, False, 1)])
            self.assertEqual([r for _, r in seen], [("/health", None, False)])
            observer.review.side_effect = ValueError(FIXTURE)
            with self.assertRaises(health.Refused) as result:
                health.probe(grant, 123, observer)
            self.assertIsNone(result.exception.__context__)
            self.assertEqual(len(seen), 1)

        observer.review.side_effect = review
        with endpoint(lambda *args: (503, {"status": "warming"})) as (grant, seen):
            with self.assertRaises(health.Warming):
                health.probe(grant, 123, observer)
            self.assertEqual(len(seen), 1)

    def test_complete_protocol(self):
        connections = {}

        def confirm(approved, sock):
            self.assertIs(approved, grant)
            if sock is not None:
                self.assertGreaterEqual(sock.fileno(), 0)
                connections.setdefault(sock, []).append(len(seen))

        self.check.side_effect = confirm
        with endpoint() as (grant, seen):
            self.assertIsNone(health.verify(grant, PLAN, self.check, self.token))
        self.assertEqual(self.check.call_args.args, (grant, None))
        self.assertEqual(len(connections), len(seen))
        for n, history in enumerate(connections.values()):
            self.assertEqual(history, [n, n] if n >= 8 else [n])
        self.assertGreaterEqual(seen[1][0] - seen[0][0], 0.49)
        self.assertEqual([r for _, r in seen],
                         [("/health", None, False)] * 2 +
                         [(path, header, False) for path in ("/v1/models", "/metrics")
                          for header in (None, "bearer", "alternate")] +
                         [("/v1/models", header, True) for header in ("bearer", "alternate")])
        self.assertEqual(self.token.call_count, 2)
        self.assertTrue(all(call.args == (grant,) for call in self.token.call_args_list))

    @patch.object(health.time, "sleep", return_value=None)
    def test_only_consecutive_healthy_samples_count(self, _):
        replies = iter([(503, {"status": "warming"}), (200, {"status": "ok"}), (503, {"status": "warming"})])
        with endpoint(lambda req, s, b: next(replies, (s, b))) as (grant, seen):
            health.verify(grant, PLAN, self.check, self.token)
            self.assertEqual([r[0] for _, r in seen[:6]], ["/health"] * 5 + ["/v1/models"])

    def test_warming_deadline_is_distinct_from_failed_authentication(self):
        with endpoint(lambda *args: (503, {"status": "warming"})) as (grant, seen):
            with self.assertRaises(health.Warming) as error:
                health.verify(grant, PLAN, self.check, self.token, timeout=.4)
            self.assertIsNone(error.exception.__context__)
            self.token.assert_not_called()
            self.assertEqual([item for _, item in seen], [("/health", None, False)])

    def test_ambiguous_failed_or_redirected_health_stops(self):
        for bad in ((200, b'{"status":"ok","status":"ok"}'), (200, {"status": "ok", "other": 1}),
                    (200, [["status", "ok"]]), (503, {"status": "gpu context lost"}), (302, {}),
                    (503, {"status": "ok"}), (200, {"status": "warming"}), (200, b" " * 530 + b'{"status":"ok"}')):
            with self.subTest(status=bad[0]), endpoint(lambda *args: bad) as (grant, seen):
                self.refused(grant)
                self.assertEqual(len(seen), 1)
        self.token.assert_not_called()

    def test_malformed_or_truncated_framing_never_qualifies(self):
        for framing in (b"Content-Length: 60", b"Content-Length: 15\r\nContent-Length: 15",
                        b"Transfer-Encoding: chunked\r\nContent-Length: 15", b"Transfer-Encoding: unknown"):
            data = b"HTTP/1.1 200 OK\r\n" + framing + b'\r\n\r\n{"status":"ok"}'
            with endpoint(lambda *args: lambda conn: conn.sendall(data)) as (grant, seen):
                self.refused(grant)
                self.assertEqual(len(seen), 1)
        self.token.assert_not_called()

    def test_fragmented_headers_and_body_cannot_extend_deadline(self):
        for prefix in (b"HTTP/1.1 200 OK\r\nX-Header: ", b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n"):
            def trickle(conn):
                try:
                    conn.sendall(prefix)
                    for _ in range(30):
                        REAL_SLEEP(0.03)
                        conn.sendall(b" ")
                except OSError:
                    pass

            with endpoint(lambda *args: trickle) as (grant, seen):
                then = time.monotonic()
                self.refused(grant, timeout=0.16)
                self.assertLess(time.monotonic() - then, 0.7)
                self.assertEqual(len(seen), 1)
        self.token.assert_not_called()

    @patch.object(health.time, "sleep", return_value=None)
    def test_authentication_negative_checks_first(self, _):
        for path in ("/metrics", "/v1/models"):
            for header in (None, "alternate", "bearer"):
                bad = (path, header, False)
                with endpoint(lambda req, s, b: (200, {}) if req == bad else (s, b)) as (grant, seen):
                    self.refused(grant)
                    self.assertEqual(seen[-1][1], bad)
        self.token.assert_not_called()

    @patch.object(health.time, "sleep", return_value=None)
    def test_readiness_requires_exactly_the_selected_routes(self, _):
        for names in (("four",), ("four", "two")):
            plan = dict(PLAN, models={name: {} for name in names})

            def selected(req, status, body):
                if req[2]:
                    body["data"] = [row for row in body["data"] if row["id"] in names]
                return status, body

            with self.subTest(names=names), endpoint(selected) as (grant, seen):
                self.assertIsNone(health.verify(grant, plan, self.check, self.token))
                self.assertEqual([req[1] for _, req in seen if req[2]], ["bearer", "alternate"])
            with endpoint() as (grant, _):
                self.refused(grant, plan)

    @patch.object(health.time, "sleep", return_value=None)
    def test_each_catalog_must_match(self, _):
        for header in ("bearer", "alternate"):
            for change in (lambda rows: rows.pop(), lambda rows: rows.reverse(),
                           lambda rows: rows[2].update(id="two"), lambda rows: rows[3].update(id="unknown"),
                           lambda rows: rows[0].update(loaded=1), lambda rows: rows[0].update(loaded=False),
                           lambda rows: rows[1].update(context_length=4096.0),
                           lambda rows: rows[2].update(context_length=512)):
                def alter(req, status, body):
                    if req == ("/v1/models", header, True):
                        change(body["data"])
                    return status, body

                with endpoint(alter) as (grant, seen):
                    self.refused(grant)
                    self.assertEqual(seen[-1][1], ("/v1/models", header, True))

    @patch.object(health.time, "sleep", return_value=None)
    def test_wrong_connected_peer_gets_no_request(self, _):
        with endpoint() as (other, diverted), endpoint() as (grant, seen):
            class WrongPeer(socket.socket):
                def connect(self, address):
                    if len(seen) == 8:
                        address = health.service.HOST, other.port
                    super().connect(address)

            tracked = SimpleNamespace(socket=WrongPeer, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM)
            with patch.object(health, "socket", tracked):
                self.refused(grant)
            self.assertEqual(len(seen), 8)
            self.assertEqual(diverted, [])
            self.token.assert_not_called()

    @patch.object(health.time, "sleep", return_value=None)
    def test_same_port_lost_listener_grant_while_retrieving_token(self, _):
        with endpoint() as (grant, seen):
            active = grant

            def verify(approved, sock):
                if sock is not None and approved.listener != active.listener:
                    raise ValueError("listener replaced")

            def changed(approved):
                nonlocal active
                active = replace(approved, listener=approved.listener + 1)
                return FIXTURE

            self.token.side_effect = changed
            self.check.side_effect = verify
            self.refused(grant)
            self.assertEqual(len(seen), 8)
            self.token.assert_called_once_with(grant)

    @patch.object(health.time, "sleep", return_value=None)
    def test_connected_check_precedes_credential_and_send(self, _):
        connections = []

        class Client(socket.socket):
            def connect(self, address):
                super().connect(address)
                connections.append(self.getpeername())

        tracked = SimpleNamespace(socket=Client, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM)
        with endpoint() as (grant, seen), patch.object(health, "socket", tracked):
            self.check.side_effect = lambda approved, sock: False if len(connections) > 8 else None
            self.refused(grant)
            self.assertEqual(len(connections), 9)
            self.assertEqual(len(seen), 8)
            self.token.assert_not_called()

        with endpoint() as (grant, seen):
            self.check.side_effect = lambda approved, sock: False if self.token.called else None
            self.refused(grant)
            self.assertEqual(len(seen), 8)
            self.token.assert_called_once_with(grant)

    def test_late_token_callback_does_not_send(self):
        clock = Mock()
        clock.monotonic.return_value = 0

        def late(approved):
            self.assertIs(approved, grant)
            clock.monotonic.return_value = 4
            return FIXTURE

        self.token.side_effect = late
        with endpoint() as (grant, seen), patch.object(health, "time", clock):
            self.refused(grant)
            self.assertEqual(len(seen), 8)
            self.token.assert_called_once_with(grant)

    @patch.object(health.time, "sleep", return_value=None)
    def test_revoke_after_last_authenticated_response(self, _):
        with endpoint() as (grant, seen):
            self.check.side_effect = lambda approved, sock: False if len(seen) == 10 else None
            self.refused(grant)
            self.assertEqual(len(seen), 10)

    @patch.object(health.time, "sleep", return_value=None)
    def test_no_redirect_or_retry_after_credentials(self, _):
        for status in (302, 401, 503):
            with endpoint(lambda req, s, b: (status, {"private": FIXTURE}) if req[2] else (s, b)) as (grant, seen):
                self.refused(grant)
                self.assertEqual(sum(r[2] for _, r in seen), 1)
        with endpoint(lambda req, s, b: (lambda conn: None) if req[2] else (s, b)) as (grant, seen):
            self.refused(grant)
            self.assertEqual(sum(r[2] for _, r in seen), 1)

    @patch.object(health.time, "sleep", return_value=None)
    def test_credential_rejection_does_not_disclose_input(self, _):
        for bad in ("", "a" * 4096, FIXTURE + "\r\nOther: value", ValueError(FIXTURE)):
            with endpoint() as (grant, seen):
                self.token.side_effect = [bad]
                self.refused(grant)
                self.assertFalse(any(req[2] for _, req in seen))

    def test_input_errors_before_network(self):
        with patch.object(socket, "socket", side_effect=AssertionError) as connect:
            approved = decision(app_reservation.PORT)
            for grant in (False, approved.port, SimpleNamespace(port=approved.port, catalog_only=False),
                          replace(approved, catalog_only=True)):
                self.refused(grant)
            for timeout in (True, -1, 0, float("inf"), float("nan")):
                self.refused(approved, timeout=timeout)
            for plan in ({}, dict(PLAN, default="absent"), dict(PLAN, models={}), dict(PLAN, ctx=True)):
                self.refused(approved, plan)
            connect.assert_not_called()
            self.token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
