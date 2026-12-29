"""Synthetic, isolated LocalAPI responses. No daemon, credentials or sockets."""
from hashlib import sha256
import json
import threading
import time
import traceback
import unittest
from unittest.mock import patch

import app_reservation
from controller_foreground import endpoint
from controller_link import deadline
from controller_supervisor import Publication
from controller_protocol import Refused
import controller_route
import service


HOST = "model.example.test"
SESSION = "ab" * 8
OTHER = "cd" * 8
BUSY = b'{"Services":{"other":{}}}'


def digest(data):
    return sha256(data).hexdigest()


class Watch:
    """A conditional writer and an independently mutable daemon configuration."""
    session = SESSION
    data = b"null"
    authority = True
    closes = 0
    state = 200
    racing = False

    def __init__(self):
        self.posts = []
        self.reads = []

    def verify(self, host, session, end):
        if (not self.authority or host != HOST or session != (None if self.closes else self.session)
                or not time.monotonic() < end):
            raise OSError("private diagnostics")
        return True

    def get(self, end):
        self.reads.append(self.data)
        return 200, self.data, (digest(self.data),)

    def post(self, body, if_match, end):
        self.posts.append((body, if_match))
        if self.racing:
            self.data = BUSY
        if if_match != digest(self.data):
            return 412
        self.data = body
        return self.state

    def close(self):
        self.closes += 1
        if self.posts and self.data == self.posts[0][0]:
            self.data = b"{}"


class Foreground(unittest.TestCase):
    def test_only_the_owned_route_and_one_conditional_post(self):
        for trial, port in ((True, app_reservation.PORT), (False, service.PORT)):
            for initial in (b"null", b"{}"):
                watch = Watch()
                watch.data = initial
                with self.subTest(trial=trial, initial=initial), endpoint(HOST, watch, rehearsal=trial) as ep:
                    ep.check(trial)
                    with self.assertRaises(Refused):
                        ep.check(not trial)
                    ep.publish(SESSION, deadline(), lambda: None)
                    body, tag = watch.posts[0]
                    self.assertEqual(tag, digest(initial))
                    root = {"TCP": {"443": {"HTTPS": True}},
                            "Web": {HOST + ":443": {"Handlers": {"/": {
                                "Proxy": f"http://{service.HOST}:{port}"}}}}}
                    self.assertEqual(json.loads(body), {"Foreground": {SESSION: root}})
                    self.assertEqual(watch.reads[-1], body)
                    ep.check(trial, active=True)
                    with self.assertRaises(Refused):
                        ep.withdraw(OTHER)
                    self.assertEqual(watch.closes, 0)
                    ep.withdraw(SESSION)
                    self.assertEqual(watch.reads[-1], b"{}")
                    ep.check(trial)
                    with self.assertRaises(Refused):
                        ep.publish(SESSION, deadline(), lambda: None)
                self.assertEqual((len(watch.posts), watch.closes), (1, 1))
                with self.assertRaises(Refused):
                    ep.status()

    def test_invalid_watch_or_policy_cannot_publish(self):
        for session, trial in (("", True), (None, False), (SESSION, 1)):
            watch = Watch()
            watch.session = session
            with self.assertRaises(controller_route.Refused):
                with endpoint(HOST, watch, rehearsal=trial):
                    self.fail("unexpected endpoint")
            self.assertEqual((watch.posts, watch.closes), ([], 1))

    def test_wrong_session_expired_or_changed_owner_consumes_attempt(self):
        for requested, end in ((OTHER, deadline()), (SESSION, time.monotonic()),
                               (SESSION, True), (SESSION, float("inf")), (SESSION, float("nan")),
                               (SESSION, deadline())):
            watch = Watch()
            with endpoint(HOST, watch, rehearsal=True) as ep:
                if requested == SESSION and time.monotonic() < end < float("inf"):
                    watch.session = OTHER
                with self.assertRaises(Refused):
                    ep.publish(requested, end, lambda: None)
                watch.session = SESSION
                with self.assertRaises(Refused):
                    ep.publish(SESSION, deadline(), lambda: None)
            self.assertEqual((watch.posts, watch.closes), ([], 1))

    def test_reject_incomplete_stale_nonempty_or_ambiguous_get(self):
        tag = digest(b"{}")
        for reply in ((200, b"{}", ()), (200, b"{}", (tag, tag)), (200, b"{}", (tag.upper(),)),
                      (200, b"{}", ('"' + tag + '"',)), (200, b"{}", (digest(b"null"),)),
                      (200, b"{}", ("",)), (200, b"{}", tag), (200.0, b"{}", (tag,)),
                      (403, b"{}", (tag,)), (200, BUSY, (digest(BUSY),)), None):
            watch = Watch()
            watch.get = lambda end: reply
            with self.subTest(reply=reply), endpoint(HOST, watch, rehearsal=True) as ep:
                with self.assertRaises(Refused):
                    ep.publish(SESSION, deadline(), lambda: None)
            self.assertEqual((watch.posts, watch.closes), ([], 1))

    def test_preflight_time_or_authority_lost_during_read(self):
        for fault in ("stale", "late"):
            watch = Watch()
            with endpoint(HOST, watch, rehearsal=True) as ep, patch("time.monotonic", return_value=2) as now:
                def read(end):
                    if fault == "late":
                        now.return_value = end
                    else:
                        watch.authority = False
                    return Watch.get(watch, end)

                watch.get = read
                with self.assertRaises(Refused):
                    ep.publish(SESSION, deadline(), lambda: None)
            self.assertFalse(watch.posts)

    def test_login_loss_during_final_read_prevents_the_write(self):
        watch = Watch()

        def authorized():
            if watch.reads:
                raise Refused

        with endpoint(HOST, watch, rehearsal=True) as ep:
            with self.assertRaises(Refused):
                ep.publish(SESSION, deadline(), authorized)
        self.assertEqual((watch.posts, watch.closes), ([], 1))

    def test_concurrent_change_conflicts_once_and_survives_closure(self):
        watch = Watch()
        watch.racing = True
        with self.assertRaises(Refused):
            with endpoint(HOST, watch, rehearsal=True) as ep:
                with self.assertRaises(Refused):
                    ep.publish(SESSION, deadline(), lambda: None)
                with self.assertRaises(Refused):
                    ep.publish(SESSION, deadline(), lambda: None)
        self.assertEqual((len(watch.posts), watch.data, watch.closes), (1, BUSY, 1))

    def test_outage_during_authorization_or_confirmed_write(self):
        watch = Watch()
        online = True
        watch.verify = lambda *args: online

        def offline():
            nonlocal online
            online = False

        def post(body, tag, end):
            offline()
            return Watch.post(watch, body, tag, end)

        with endpoint(HOST, watch, rehearsal=True) as ep:
            self.assertIs(ep.publish(SESSION, deadline(), offline), Publication.DEFERRED)
            self.assertFalse(watch.posts)
            online = True
            watch.post = post
            self.assertIs(ep.publish(SESSION, deadline(), lambda: None), Publication.OFFLINE)
            ep.withdraw(SESSION)
            self.assertEqual((watch.closes, len(watch.posts), watch.data), (1, 1, b"{}"))

    def test_ambiguous_post_cannot_be_cleared_by_an_empty_sample(self):
        for fault in ("timeout", "late", "wrong-target", "wrong-status", "lost-watcher"):
            watch = Watch()
            with self.subTest(fault=fault), patch("time.monotonic", return_value=2) as now:
                def post(body, tag, end):
                    Watch.post(watch, body, tag, end)
                    if fault == "timeout":
                        raise TimeoutError("private diagnostics")
                    if fault == "late":
                        now.return_value = end
                    if fault == "wrong-target":
                        watch.data = b"{}"
                    if fault == "lost-watcher":
                        watch.authority = False
                    return 204 if fault == "wrong-status" else 200

                watch.post = post
                with self.assertRaises(Refused):
                    with endpoint(HOST, watch, rehearsal=True) as ep:
                        with self.assertRaises(Refused):
                            ep.publish(SESSION, deadline(), lambda: None)
                        with self.assertRaises(Refused):
                            ep.withdraw(SESSION)
                self.assertEqual((len(watch.posts), watch.data, watch.closes), (1, b"{}", 1))

    def test_unconfirmed_close_stays_fenced_even_if_caller_catches_failure(self):
        for fault in ("timeout", "stuck", "nil", "replaced", "changed-daemon"):
            watch = Watch()
            with self.subTest(fault=fault), patch("time.monotonic", return_value=2) as now:
                def close():
                    watch.closes += 1
                    if fault == "timeout":
                        raise TimeoutError("private diagnostics")
                    if fault == "changed-daemon":
                        watch.authority = False
                    if fault != "stuck":
                        watch.data = b"null" if fault == "nil" else BUSY

                watch.close = close
                with patch("time.sleep", side_effect=lambda _: setattr(now, "return_value", 100)):
                    with self.assertRaises(Refused):
                        with endpoint(HOST, watch, rehearsal=True) as ep:
                            ep.publish(SESSION, deadline(), lambda: None)
                            with self.assertRaises((Refused, controller_route.Refused)):
                                ep.withdraw(SESSION)
                            watch.data = b"{}"
                            with self.assertRaises(Refused):
                                ep.withdraw(SESSION)
                self.assertEqual((watch.closes, len(watch.posts)), (1, 1))

    def test_close_waits_for_removal_without_another_write(self):
        watch = Watch()
        with patch("time.sleep", side_effect=lambda _: setattr(watch, "data", b"{}")):
            with endpoint(HOST, watch, rehearsal=True) as ep:
                ep.publish(SESSION, deadline(), lambda: None)
                watch.close = lambda: setattr(watch, "closes", watch.closes + 1)
        self.assertEqual((watch.closes, watch.reads[-1], len(watch.posts)), (1, b"{}", 1))

    def test_new_configuration_after_close_blocks_the_supervisors_final_check(self):
        for new in (b"null", BUSY):
            watch = Watch()
            with self.subTest(new=new), endpoint(HOST, watch, rehearsal=True) as ep:
                ep.publish(SESSION, deadline(), lambda: None)
                ep.withdraw(SESSION)
                watch.data = new
                with self.assertRaises(Refused):
                    ep.check(True)
            self.assertEqual((watch.data, watch.closes, len(watch.posts)), (new, 1, 1))

    def test_outside_thread_cannot_take_over_or_close(self):
        watch = Watch()
        failures = []
        with endpoint(HOST, watch, rehearsal=True) as ep:
            def other():
                for operation in (lambda: ep.publish(SESSION, deadline(), lambda: None), lambda: ep.withdraw(SESSION)):
                    try:
                        operation()
                    except Refused:
                        failures.append(True)

            thread = threading.Thread(target=other)
            thread.start()
            thread.join(2)
            self.assertEqual(failures, [True, True])
            self.assertEqual((watch.posts, watch.closes), ([], 0))
        self.assertEqual(watch.closes, 1)

    def test_transport_diagnostics_stay_private(self):
        watch = Watch()
        watch.authority = False
        try:
            with endpoint(HOST, watch, rehearsal=True) as ep:
                ep.status()
        except Refused:
            self.assertNotIn("private diagnostics", traceback.format_exc())
        else:
            self.fail("failed verification accepted")


if __name__ == "__main__":
    unittest.main()
