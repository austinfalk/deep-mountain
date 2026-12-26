#!/usr/bin/env python3
"""Synthetic credentials and simulated system jobs. No network, launchd or model."""
import contextlib, io, json, os, secrets, tempfile, unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import check_client as client
import service as svc


class LaunchFixture(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        default = patch.object(svc, "CLIENT_KEY", str(self.root / "default-key"))
        default.start()
        self.addCleanup(default.stop)
        self.key = self.root / "credential"
        self.value = secrets.token_hex(24)
        self.key.write_text(self.value)
        self.key.chmod(0o600)
        self.plan = {"build": str(self.root / "old" / "b" / "mlx-serve"), "version": "b", "ctx": 4096,
                     "models": {"first": {}, "other": {}}, "default": "first", "env": {},
                     "args": {"--ctx-size": "4096", "--kv-quant": "8", "--max-resident-models": "3",
                              "--prefill-chunk": "4096", "--prefix-cache-mem": "8GB", "--warmup-full": None}}

    def launch(self, **options):
        return svc.file_launch(self.plan, self.root / "release", self.key, **options)


class Credentials(LaunchFixture):
    def test_file_launch_is_separate_from_the_login_job(self):
        spec = self.launch()
        args = spec["argv"]
        self.assertEqual(args[0], str(self.root / "release/builds/b/mlx-serve"))
        self.assertEqual(args[args.index("--api-key-file") + 1], str(self.key))
        self.assertIn("--api-key-strict", args)
        self.assertIn("--no-plugins", args)
        self.assertNotIn("--api-key-env", args)
        self.assertNotIn(self.value, json.dumps(spec))
        self.assertNotIn(svc.KEY_ENV, json.dumps(spec))
        self.assertEqual(spec["listed"], "first:4096 other:4096")
        self.assertFalse(svc.paths(self.root)["plist"].exists())

    def test_key_inside_release_is_rejected_before_reading(self):
        release = self.root / "release"
        release.mkdir()
        self.key = self.key.rename(release / "key")
        with patch.object(svc, "private_key", side_effect=AssertionError), self.assertRaisesRegex(svc.Problems, "outside"):
            self.launch()

    def test_single_model_trial_needs_a_separate_port(self):
        with self.assertRaises(svc.Problems):
            self.launch(model="other")
        with patch.object(svc, "CLIENT_KEY", str(self.key)), self.assertRaises(svc.Problems):
            self.launch(port=18181)
        spec = self.launch(port=18181, model="other")
        self.assertEqual(spec["listed"], "other:4096")
        self.assertEqual(spec["argv"][spec["argv"].index("--model") + 1], str(self.root / "release/served/other"))
        self.assertNotIn("--model-dir", spec["argv"])

    def test_trial_refuses_an_alias_for_the_default_key(self):
        os.link(self.key, svc.CLIENT_KEY)
        with self.assertRaises(svc.Problems):
            svc.check_trial_key(18181, self.key)

    def test_untrusted_flags_cannot_replace_authentication(self):
        for flag, value in (("--api-key", "unexpected"), ("--port", "42"), ("--extra", "unknown"), ("--kv-quant", "--api-key-env")):
            with self.subTest(flag=flag), self.assertRaises(svc.Problems):
                self.plan["args"][flag] = value
                self.launch()
            del self.plan["args"][flag]

    def test_private_regular_file_owned_by_caller_only(self):
        with patch.object(svc.os, "geteuid", return_value=os.getuid() + 1), self.assertRaises(svc.Problems):
            self.launch()
        for mode in (0o644, 0o660, 0o400, 0o700):
            self.key.chmod(mode)
            with self.subTest(mode=mode), self.assertRaises(svc.Problems):
                self.launch()
        self.key.chmod(0o600)
        other = self.key.rename(self.root / "original")
        for kind in ("absent", "symlink", "hardlink", "fifo", "directory"):
            with self.subTest(kind=kind), self.assertRaises(svc.Problems):
                if kind == "symlink":
                    self.key.symlink_to(other)
                elif kind == "hardlink":
                    os.link(other, self.key)
                elif kind == "fifo":
                    os.mkfifo(self.key, 0o600)
                elif kind == "directory":
                    self.key.mkdir()
                self.launch()
            if not self.key.is_dir():
                self.key.unlink(missing_ok=True)

    def test_bounds_and_header_safety(self):
        for bad in (b"", b" \n", b"x" * 4096, b"x" * 4095 + b"\n", b"x\r\ny", b'x"y', b"x\\y", b"x\0y"):
            self.key.write_bytes(bad)
            with self.subTest(length=len(bad)), self.assertRaises(svc.Problems):
                self.launch()
        self.key.write_bytes(b"x" * 4095)
        self.launch()


TABLE = """Active Internet connections (including servers)
Proto Recv-Q Send-Q Local Address Foreign Address (state) rxbytes txbytes rhiwat shiwat process:pid state options gencnt flags flags1 usecnt rtncnt fltrs
"""


def socket_row(pid=123, port=svc.PORT, host=svc.HOST, proto="tcp4", state="LISTEN", name="fixture process"):
    peer = f"{host}.43210" if state == "ESTABLISHED" else "*.*"
    return f"{proto} 0 0 {host}.{port} {peer} {state} 0 0 1024 1024 {name}:{pid} 0 0 0 0 0 1 0 0\n"


class SocketEvidence(unittest.TestCase):
    def test_unbound_closed_socket_is_not_a_listener(self):
        good = socket_row()
        closed = ("tcp4 0 0 *.* *.* CLOSED 0 0 131072 131072 fixture:456 "
                  "00000 00000000 000000000000abcd 00000000 00000800 1 0 000000\n")
        self.assertTrue(client.sole_listener(TABLE + closed + good, "123", svc.PORT))
        self.assertTrue(client.sole_listener(TABLE + good + closed, "123", svc.PORT))
        self.assertFalse(client.sole_listener(TABLE + closed, "123", svc.PORT))
        for bad in (closed.replace("*.*", f"*.{svc.PORT}", 1), closed.replace("CLOSED", "LISTEN"),
                    closed.replace("CLOSED", "UNKNOWN"), closed.replace("456", "123"),
                    closed.replace("fixture:", ":"), closed.replace("fixture:", "two words:"),
                    closed.replace("456", "0"), closed.replace("0 0", "0 1", 1),
                    closed.replace("131072", "?"), closed.replace("abcd", "??"),
                    closed.rsplit(" ", 1)[0], closed + socket_row(pid=456, host="*")):
            with self.subTest(row=bad):
                self.assertFalse(client.sole_listener(TABLE + good + bad, "123", svc.PORT))

    def test_blank_process_name_only_on_an_unrelated_listener(self):
        good = socket_row()
        other = socket_row(pid=456, port=svc.PORT + 1, name="")
        self.assertTrue(client.sole_listener(TABLE + other + good, "123", svc.PORT))
        self.assertFalse(client.sole_listener(TABLE + socket_row(name=""), "123", svc.PORT))
        for bad in (socket_row(pid=456, name=""), socket_row(port=svc.PORT + 1, name=""),
                    other.replace(":456", ":0"), other.replace(":456", ":?"),
                    other.replace(":456", "extra :456"), socket_row(pid=456, port=65536, name="")):
            with self.subTest(row=bad):
                self.assertFalse(client.sole_listener(TABLE + good + bad, "123", svc.PORT))

    def test_exact_pid_and_unique_port(self):
        good = socket_row()
        other = socket_row(pid=1123, port=svc.PORT + 1)
        self.assertTrue(client.sole_listener(TABLE + good + other + socket_row(state="ESTABLISHED"), "123", svc.PORT))
        for bad in (good, socket_row(pid=1123), socket_row(port=svc.PORT + 1),
                    socket_row(host="*", pid=456), socket_row(proto="tcp6", host="*", pid=789),
                    socket_row(host="*", pid=456).replace("*.", "*:", 1), socket_row(pid=456, state="LISTENING"),
                    socket_row(pid=456, port=65536), socket_row(pid=456, state="UNKNOWN"),
                    socket_row(pid="?"), socket_row(pid=0), "tcp4 0 0 truncated\n"):
            with self.subTest(row=bad):
                self.assertFalse(client.sole_listener(TABLE + good + bad, "123", svc.PORT))

    def test_incomplete_or_unexpected_evidence(self):
        for bad in ("", TABLE, "unknown header\n" + socket_row(), TABLE + socket_row(pid=1123),
                    TABLE + socket_row(host="*"), TABLE + socket_row(proto="tcp6"),
                    TABLE + socket_row(state="ESTABLISHED"), TABLE.replace("process:pid", "pid") + socket_row()):
            self.assertFalse(client.sole_listener(bad, "123", svc.PORT))
        result = SimpleNamespace(stdout=TABLE + socket_row(), stderr="partial report")
        with patch.object(client.subprocess, "run", return_value=result), self.assertRaises(svc.Problems):
            client.read("/usr/sbin/netstat", "-anv", "-p", "tcp")


class Client(LaunchFixture):
    def setUp(self):
        super().setUp()
        self.spec = dict(self.launch(), uid=502)
        self.path = self.root / "spec"
        self.key = self.root / "client"
        self.key.write_text(self.value)
        self.key.chmod(0o600)
        self.host = "fixture.invalid"
        self.proxy = {"Proxy": f"http://{svc.HOST}:{svc.PORT}"}
        self.web = {self.host + ":443": {"Handlers": {"/": self.proxy}}}
        self.config = {"Web": self.web, "TCP": {"443": {"HTTPS": True}}}
        self.calls = []
        self.pid = 123
        self.restart = False
        self.sockets = TABLE + socket_row()
        self.competitor = False
        self.health = b'{"status":"ok"}'
        self.auth = 401
        self.listed = json.dumps({"data": [{"id": i, "context_length": 4096} for i in ("first", "other")]}).encode()

    def read(self, command, *args):
        if command == "/bin/launchctl":
            return f"pid = {self.pid}"
        if command == "/bin/ps":
            return "502" if "uid=" in args else " ".join(self.spec["argv"])
        if command == "/usr/sbin/netstat":
            self.assertEqual(args, ("-anv", "-p", "tcp"))
            return self.sockets
        if command == "tailscale":
            if args[0] == "status":
                return json.dumps({"Self": {"DNSName": self.host + "."}})
            return json.dumps(self.config)
        self.fail("unexpected command")

    def connection(self, host, port, timeout):
        def request(method, path, headers):
            value = headers.get("Authorization")
            kind = "none" if not value else "valid" if value == "Bearer " + self.value else "wrong"
            self.calls.append((method, path, kind))
        def response():
            _, path, kind = self.calls[-1]
            if path == "/health":
                return SimpleNamespace(status=200, read=lambda limit: self.health)
            if kind == "valid":
                return SimpleNamespace(status=200, read=lambda limit: self.listed)
            return SimpleNamespace(status=self.auth)
        def connect():
            if self.restart:
                self.pid += 1
                self.sockets = TABLE + socket_row(pid=self.pid)
            if self.competitor:
                self.sockets += socket_row(pid=456, host="*")
        return SimpleNamespace(request=request, getresponse=response, connect=connect, close=lambda: None)

    def run_client(self, mode, *, may_read=True):
        self.path.write_text(json.dumps(self.spec))
        out = io.StringIO()
        def checked_read(path):
            self.assertTrue(may_read, "premature credential read")
            self.assertEqual(path, self.key)
            return svc.private_key(path)
        with patch.object(client, "read", self.read), patch.object(client, "private_key", checked_read), \
                patch.object(client.http.client, "HTTPConnection", side_effect=self.connection) as http, \
                patch.object(client.http.client, "HTTPSConnection", side_effect=self.connection) as https, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = client.main([mode, str(self.path), str(self.key), "443"])
            if mode == "https":
                http.assert_not_called()
                for call in https.call_args_list:
                    self.assertEqual(call.args, (self.host, 443))
            else:
                https.assert_not_called()
                for call in http.call_args_list:
                    self.assertEqual(call.args, (svc.HOST, self.spec["port"]))
        self.assertFalse(self.value in out.getvalue(), "client exposed a credential")
        return code

    def test_local_and_https_send_only_one_authenticated_get_each(self):
        for mode in ("local", "https"):
            self.calls.clear()
            self.assertEqual(self.run_client(mode), 0)
            self.assertEqual(self.calls, [("GET", "/v1/models", "none"), ("GET", "/v1/models", "wrong"),
                                          ("GET", "/metrics", "none"), ("GET", "/health", "none"),
                                          ("GET", "/v1/models", "valid")])

    def test_ambiguous_route_and_missing_process_evidence_stop_before_key_access(self):
        self.config["AllowFunnel"] = {self.host + ":443": True}
        self.assertEqual(self.run_client("https", may_read=False), 1)
        del self.config["AllowFunnel"]
        self.web[self.host + ":443"]["Handlers"]["/v1"] = self.proxy
        self.assertEqual(self.run_client("https", may_read=False), 1)
        self.sockets = ""
        self.assertEqual(self.run_client("local", may_read=False), 1)
        self.assertEqual(self.calls, [])

    def test_restart_before_authenticated_request_stops_before_key_access(self):
        self.restart = True
        self.assertEqual(self.run_client("https", may_read=False), 1)

    def test_listener_conflict_after_connect_stops_before_key_access(self):
        self.competitor = True
        for mode in ("local", "https"):
            self.sockets = TABLE + socket_row()
            self.calls.clear()
            self.assertEqual(self.run_client(mode, may_read=False), 1)
            self.assertEqual(len(self.calls), 4)

    def test_probes_fail_closed_and_bad_responses_stay_private(self):
        self.auth = 302
        self.assertEqual(self.run_client("local", may_read=False), 1)
        self.auth = 401
        self.health = self.value.encode()
        self.assertEqual(self.run_client("local", may_read=False), 1)
        self.health = b'{"status":"ok"}'
        self.listed = self.value.encode()
        self.assertEqual(self.run_client("local"), 1)
        self.listed = b'{"data":[]}'
        self.assertEqual(self.run_client("local"), 1)

    def test_trial_refuses_https_and_default_client_key(self):
        self.spec["port"] = 18181
        self.spec["argv"][self.spec["argv"].index("--port") + 1] = "18181"
        self.sockets = TABLE + socket_row(port=18181)
        self.assertEqual(self.run_client("https", may_read=False), 1)
        with patch.object(svc, "CLIENT_KEY", str(self.key)):
            self.assertEqual(self.run_client("local", may_read=False), 1)
        self.assertEqual(self.run_client("local"), 0)


if __name__ == "__main__":
    unittest.main()
