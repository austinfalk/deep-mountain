"""The login monitor with disposable state, fake Darwin tools, a fake HTTP connection and a logical clock."""
import os, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch

import health
import service
from test_credentials import TABLE, socket_row

LOST = (503, b'{"status":"gpu context lost"}')
OK = (200, b'{"status":"ok"}')


class InstalledGuard(unittest.TestCase):
    def test_exit_zero_without_the_expected_response_is_not_admission(self):
        with patch.object(subprocess, "run") as run:
            for output in (b"", b"legacy", b"other\n", b"legacy\nextra"):
                run.return_value = Mock(stdout=output, stderr=b"")
                with self.assertRaises(ValueError):
                    health.require_login(Path("marker"), "legacy")
            run.return_value = Mock(stdout=b"legacy\n", stderr=b"")
            health.require_login(Path("marker"), "legacy")


class Monitor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.lock = root / "window.lock"
        self.marker = root / "health-recovery"
        self.command = "/fixture/server --model example"
        self.job = f"gui/{os.getuid()}/{service.LABEL}"
        self.args = [str(root / "health.sh"), service.LABEL, str(service.PORT), str(self.lock),
                     str(service.HEALTH_EVERY_S), "legacy", self.command]
        guard = patch.object(health, "require_login")
        self.admit = guard.start()
        self.addCleanup(guard.stop)
        self.pid = 123
        self.uid = os.getuid()
        self.state = "running"
        self.server = self.command
        self.start = "Mon Jan  1 01:11:11 2024"
        self.extra = ""
        self.at_response = lambda: None
        self.restart_failure = False
        self.restarts = 0
        self.conn = Mock()
        self.conn.getresponse.side_effect = self.response
        for obj, name, options in [
            (health, "read", dict(side_effect=self.read)),
            (health.http.client, "HTTPConnection", dict(side_effect=self.connect)),
            (health.time, "clock_gettime_ns", dict(side_effect=lambda clock: self.now * 10**9)),
        ]:
            mock = patch.object(obj, name, **options)
            mock.start()
            self.addCleanup(mock.stop)

    def read(self, cmd, *args):
        if cmd == "/bin/launchctl":
            if args == ("print", self.job):
                return f"\tstate = {self.state}\n\tpid = {self.pid}\n"
            self.assertEqual(args, ("kickstart", "-k", self.job))
            self.assertTrue(self.lock.is_dir())
            self.assertTrue(self.marker.is_file())
            self.restarts += 1
            if self.restart_failure:
                raise subprocess.TimeoutExpired(cmd, 3)
            return ""
        if cmd == "/bin/ps":
            self.assertEqual(args[-2:], ("-p", str(self.pid)))
            return f"  {self.uid} {self.start} {self.server}\n"
        self.assertEqual((cmd, *args), ("/usr/sbin/netstat", "-anv", "-p", "tcp"))
        return TABLE + socket_row(pid=self.pid) + self.extra

    def connect(self, host, port, timeout):
        self.assertEqual((host, port, timeout), (service.HOST, service.PORT, 10))
        return self.conn

    def response(self):
        self.conn.request.assert_called_with("GET", "/health")
        self.at_response()
        status, body = self.reply
        result = Mock(status=status)
        result.read.side_effect = lambda n: body[:n]
        result.getheader.return_value = str(len(body))
        return result

    def tick(self, now=0, reply=LOST):
        self.now, self.reply = now, reply
        self.assertEqual(health.main(self.args), 0)

    def test_repeat_loss_requires_two_healthy_samples_of_one_process_a_minute_apart(self):
        self.tick()
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.tick(60)
        self.tick(120, OK)
        self.tick(179, OK)
        self.tick(180)
        self.tick(240, OK)
        self.tick(300, (503, b'{"status":"loading"}'))
        self.tick(360, OK)
        self.pid += 1
        self.tick(420, OK)
        self.tick(479, OK)
        self.assertTrue(self.marker.is_file())
        self.assertEqual(self.restarts, 1)
        self.tick(480, OK)
        self.assertFalse(self.marker.exists())
        self.tick(540)
        self.assertEqual(self.restarts, 2)
        self.assertFalse(self.lock.exists())

    def test_only_exact_status_and_json_qualify(self):
        for reply in (OK, (503, b'{"status":"loading"}'), (200, LOST[1]), (500, LOST[1]),
                      (503, b'bad "gpu context lost"'), (503, b'{"status":"ok","note":"gpu context lost"}'),
                      (503, b'{"status":"ok","status":"gpu context lost"}'),
                      (503, b'{"status":"gpu context lost","other":0}'), (503, LOST[1] + b" " * 513)):
            with self.subTest(reply=reply):
                self.tick(reply=reply)
                self.assertEqual(self.restarts, 0)
        self.conn.getresponse.side_effect = TimeoutError
        self.tick()
        self.assertFalse(self.marker.exists())

    def test_lock_before_or_during_poll_is_never_removed(self):
        self.lock.mkdir()
        self.tick()
        health.read.assert_not_called()
        self.lock.rmdir()
        self.at_response = self.lock.mkdir
        self.tick()
        self.assertTrue(self.lock.is_dir())
        self.assertEqual(self.restarts, 0)

    def test_recheck_running_job_owner_command_and_listener_under_lock(self):
        for name, value in (("state", "exited"), ("uid", self.uid + 1), ("server", "different"),
                            ("extra", socket_row(pid=456)), ("pid", 456), ("start", self.start.replace("11", "12"))):
            with self.subTest(field=name), patch.object(self, name, getattr(self, name)):
                self.at_response = lambda: setattr(self, name, value)
                self.tick()
                self.assertFalse(self.lock.exists())
                self.assertEqual(self.restarts, 0)
        self.conn.reset_mock()
        self.state = "exited"
        self.tick()
        self.conn.request.assert_not_called()

    def test_healthy_idle_poll_does_no_ownership_work(self):
        self.tick(reply=OK)
        self.admit.assert_not_called()

    def test_handoff_after_poll_or_under_lock_never_restarts_or_creates_a_marker(self):
        for allowed in (0, 1):
            self.admit.side_effect = [None] * allowed + [subprocess.CalledProcessError(1, "guard")]
            with self.assertRaises(subprocess.CalledProcessError):
                self.tick()
            self.admit.assert_called_with(self.marker, "legacy")
            self.assertFalse(self.lock.exists())
            self.assertFalse(self.marker.exists())
            self.assertEqual(self.restarts, 0)

    def test_failed_restart_keeps_the_hold_and_releases_the_lock(self):
        self.restart_failure = True
        with self.assertRaises(subprocess.TimeoutExpired):
            self.tick()
        self.tick(60)
        self.assertEqual(self.restarts, 1)
        self.assertFalse(self.lock.exists())

    def test_unsafe_recovery_marker_cannot_trigger_a_restart_or_block_the_window(self):
        os.mkfifo(self.marker)
        with self.assertRaises(ValueError):
            self.tick()
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.restarts, 0)

    def test_ready_checks_the_same_listener_across_a_healthy_poll_even_inside_a_window(self):
        self.lock.mkdir()
        self.reply = OK
        self.assertEqual(health.main(["--ready"]), 0)
        self.reply = LOST
        self.assertEqual(health.main(["--ready"]), 1)
        self.reply = OK
        self.at_response = lambda: setattr(self, "pid", 456)
        self.assertEqual(health.main(["--ready"]), 1)
        self.at_response = lambda: setattr(self, "server", "replacement")
        self.assertEqual(health.main(["--ready"]), 1)
        self.extra = socket_row()
        self.assertEqual(health.main(["--ready"]), 1)
        self.assertEqual(self.restarts, 0)
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.lock.is_dir())


if __name__ == "__main__":
    unittest.main()
