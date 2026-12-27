"""Synthetic Tailscale Serve status snapshots. These tests never open a connection."""
import json
import unittest
from unittest.mock import patch

import app_reservation as reservation
import controller_route as route
import service


HOST = "model.example.test"
WEB = HOST + ":443"
SESSION = "1234567890abcdef"
OTHER = "0123456789abcdef"


def proxy(port):
    return f"http://{service.HOST}:{port}"


def config(port=service.PORT):
    return {"TCP": {"443": {"HTTPS": True}},
            "Web": {WEB: {"Handlers": {"/": {"Proxy": proxy(port)}}}}}


def foreground(root, session=SESSION):
    return {"Foreground": {session: root}}


def raw(value):
    return json.dumps(value, indent=2).encode() + b"\n"


class Route(unittest.TestCase):
    def refused(self, data):
        for mode, session, trial in (("off", None, False), ("original", None, False),
                                     ("foreground", SESSION, False), ("foreground", SESSION, True)):
            with self.subTest(mode=mode, rehearsal=trial), self.assertRaises(route.Refused):
                route.expect(data, HOST, mode, session, rehearsal=trial)

    def test_only_the_requested_state_and_target(self):
        for value, expected in ((None, "off"), ({}, "off"), (config(), "original"),
                                (foreground(config()), "foreground"),
                                (foreground(config(reservation.PORT)), "trial")):
            for mode, session, trial in (("off", None, False), ("off", None, True),
                                         ("original", None, False), ("foreground", SESSION, False),
                                         ("foreground", SESSION, True)):
                with self.subTest(expected=expected, mode=mode, rehearsal=trial):
                    state = "trial" if trial and mode == "foreground" else mode
                    if expected == state:
                        self.assertIsNone(route.expect(raw(value), HOST, mode, session, rehearsal=trial))
                    else:
                        with self.assertRaises(route.Refused):
                            route.expect(raw(value), HOST, mode, session, rehearsal=trial)
        self.refused(raw(config(reservation.PORT)))
        with self.assertRaises(route.Refused):
            route.expect(raw(config()), HOST, "original", rehearsal=True)

    def test_requires_independent_host_and_watcher(self):
        with self.assertRaises(route.Refused):
            route.expect(raw(config()), "other.example.test", "original")
        for host in ("", ".", HOST + ".", WEB, "-a.b", "a..b", HOST.upper(),
                     "a" * 64 + ".test", "a." * 127 + "test", service.HOST, None, 42):
            with self.subTest(host=host), self.assertRaises(route.Refused):
                route.expect(raw(config()), host, "original")
            with self.subTest(host=host), self.assertRaises(route.Refused):
                route.expect(b"{}", host, "off")
        for session in (None, "", SESSION[:-1], SESSION + "a", SESSION.upper(), "g" * 16, 1):
            with self.subTest(session=session), self.assertRaises(route.Refused):
                route.expect(raw(foreground(config(), session)), HOST, "foreground", session)
        with self.assertRaises(route.Refused):
            route.expect(raw(foreground(config())), HOST, "foreground", OTHER)
        for value, mode in ((config(), "original"), ({}, "off")):
            with self.assertRaises(route.Refused):
                route.expect(raw(value), HOST, mode, SESSION)

    def test_extra_services_funnel_and_noncanonical_types(self):
        for addition in ({"AllowFunnel": {WEB: True}}, {"AllowFunnel": {WEB: False}},
                         {"Services": {"other": {}}}, {"Foreground": {}},
                         {"TCP": {"443": {"HTTPS": True, "TCPForward": "other"}}},
                         {"TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}}},
                         {"Web": {**config()["Web"], "other.example.test:443": config()["Web"][WEB]}},
                         *({"TCP": {"443": {"HTTPS": bad}}} for bad in (False, 1, 1.0, "true", None))):
            with self.subTest(addition=addition):
                changed = {**config(), **addition}
                self.refused(raw(changed))
                self.refused(raw(foreground(changed)))
        self.refused(raw({**config(), **foreground(config())}))
        self.refused(raw({"Foreground": {SESSION: config(), OTHER: config()}}))
        self.refused(raw({**foreground(config()), "AllowFunnel": {WEB: True}}))

    def test_root_only_and_exact_proxy(self):
        url = proxy(service.PORT)
        for handlers in ({"/": {"Proxy": url}, "/other": {"Text": "other"}},
                         {"/": {"Proxy": url, "Path": "/other"}}, {"/other": {"Proxy": url}},
                         *({"/": {"Proxy": bad}} for bad in (url + "/", url + "?a", url + "#p",
                                                              "unix:/other", f"http://localhost:{service.PORT}"))):
            with self.subTest(handlers=handlers):
                changed = config()
                changed["Web"][WEB]["Handlers"] = handlers
                self.refused(raw(changed))
                self.refused(raw(foreground(changed)))

    def test_duplicate_decoded_keys_and_invalid_input(self):
        for data in (raw(config()).replace(b'"HTTPS": true', br'"HTT\u0050S": false, "HTTPS": true'),
                     raw(foreground(config())).replace(b'"TCP":', b'"TCP": {}, "TCP":'),
                     b"{} {}", b"", b"[" * 1100, b"\xff", b"\0{}", b" " * 65535 + b"{}", b"NaN",
                     b"Infinity", b"[]", b"false", b"0", b'"null"', "{}", bytearray(b"{}"), None):
            self.refused(data)

    def test_invalid_policy_and_overlapping_targets(self):
        for rehearsal in (1, 0, None):
            with self.assertRaises(route.Refused):
                route.expect(b"{}", HOST, "off", rehearsal=rehearsal)
        for state in ("", "unknown", None, []):
            with self.assertRaises(route.Refused):
                route.expect(raw(config()), HOST, state)
        with patch.object(reservation, "PORT", service.PORT), self.assertRaises(route.Refused):
            route.expect(raw(foreground(config())), HOST, "foreground", SESSION, rehearsal=True)


if __name__ == "__main__":
    unittest.main()
