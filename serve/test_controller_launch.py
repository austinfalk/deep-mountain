"""Offline launchd contract checks. No account lookup, bootstrap or network binding."""
from contextlib import ExitStack
import errno
import os
import plistlib
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import app_background
import app_reservation as reservation
import controller_launch as launch
import service


class Jobs(unittest.TestCase):
    def setUp(self):
        uid = max(4100, os.getuid() + 1, os.geteuid() + 1)
        self.user = SimpleNamespace(pw_uid=uid, pw_gid=uid, pw_dir="/private/var/db/fixture",
                                    pw_shell="/usr/bin/false")
        self.login = uid + 1
        self.tag = "app-0123456789abcdef"

    def pair(self, rehearsal):
        return launch.render(self.user, self.login, self.tag, rehearsal=rehearsal)

    def test_background_holds_only_one_socket_and_aqua_issues_after_login(self):
        for trial in (True, False):
            with self.subTest(rehearsal=trial):
                pair = self.pair(trial)
                launch.verify(pair, self.user, self.login, self.tag, rehearsal=trial)
                user, holder_bytes, gui, issuer_bytes = pair
                self.assertEqual((user, gui), (f"user/{self.user.pw_uid}", f"gui/{self.login}"))
                holder = plistlib.loads(holder_bytes)
                issuer = plistlib.loads(issuer_bytes)
                suffix = "-rehearsal" if trial else ""
                slot = ("/trials/" if trial else "/releases/") + self.tag
                base = "/private/var/db/deep-mountain"
                for role, job, script, path, kind in (
                        ("controller", holder, "holder", base + slot, "Background"),
                        ("issuer", issuer, "issuer", base + ("-rehearsal" if trial else "-control") + slot, "Aqua")):
                    self.assertEqual(job["Label"], service.LABEL + "-" + role + suffix)
                    self.assertEqual(job["ProgramArguments"], [app_background.INTERPRETER, "-IBSu",
                                                               path + "/" + script + ".py", "run"])
                    self.assertEqual(job["WorkingDirectory"], path)
                    self.assertEqual(job["LimitLoadToSessionType"], kind)
                    self.assertIs(job["KeepAlive"], False)
                    self.assertIs(job["RunAtLoad"], True)
                    self.assertEqual(job["Umask"], 0o077)
                    self.assertEqual(job["StandardErrorPath"], "/dev/null")
                    self.assertFalse({"UserName", "GroupName", "Program", "MachServices"} & job.keys())
                self.assertIs(holder["AbandonProcessGroup"], True)
                self.assertEqual(holder["EnvironmentVariables"]["HOME"], self.user.pw_dir)
                self.assertEqual(holder["EnvironmentVariables"]["TMPDIR"], base + slot + "/private")
                self.assertEqual(holder["StandardOutPath"], base + slot + "/events")
                self.assertEqual(holder["Sockets"], {"Trial": {
                    "SockFamily": "IPv4", "SockNodeName": service.HOST, "SockType": "stream",
                    "SockServiceName": reservation.PORT if trial else service.PORT}})
                self.assertNotIn("Sockets", issuer)
                self.assertFalse({"HOME", "TMPDIR"} & issuer["EnvironmentVariables"].keys())
                if trial:
                    # Creating even the parent would enroll the legacy service.
                    self.assertNotIn(b"deep-mountain-control", issuer_bytes + holder_bytes)

    def test_invalid_roles_homes_and_slots(self):
        for value in (0, -1, self.user.pw_uid, True, float(self.login), 2**31, None):
            with self.subTest(login=value), self.assertRaises(ValueError):
                launch.render(self.user, value, self.tag, rehearsal=False)
        for field, value in (("pw_uid", 0), ("pw_gid", self.login), ("pw_shell", "/bin/sh"),
                             ("pw_dir", "/private/var/db/deep-mountain"),
                             ("pw_dir", "/private/var/db/Deep-Mountain-Control"),
                             ("pw_dir", "/private/var/db/Deep-Mountain-Rehearsal")):
            with self.subTest(field=field, value=value), patch.object(self.user, field, value), \
                    self.assertRaises(ValueError):
                self.pair(True)
        for value in ("../" + self.tag, self.tag.upper(), self.tag + "/child", "", None):
            with self.subTest(tag=value), self.assertRaises(ValueError):
                launch.render(self.user, self.login, value, rehearsal=True)

    def test_wrong_domain_and_noncanonical_or_mixed_jobs_fail(self):
        trial = self.pair(True)
        current = self.pair(False)
        changed = plistlib.loads(current[3])
        changed["KeepAlive"] = 0
        for index, value in [(0, "system"), (1, trial[1]), (2, current[0]), (3, trial[3]),
                             (3, bytearray(current[3])), (3, plistlib.dumps(changed))]:
            pair = current[:index] + (value,) + current[index+1:]
            with self.subTest(index=index), self.assertRaises(ValueError):
                launch.verify(pair, self.user, self.login, self.tag, rehearsal=False)

    def test_independent_owner_is_the_only_tcp_job(self):
        for trial in (True, False):
            jobs = launch.supervised(self.user, self.login, self.tag, rehearsal=trial)
            launch.verify_supervised(jobs, self.user, self.login, self.tag, rehearsal=trial)
            system, owner, user, holder, gui, issuer = jobs
            self.assertEqual((system, user, gui), ("system", f"user/{self.user.pw_uid}", f"gui/{self.login}"))
            owner, holder, issuer = map(plistlib.loads, (owner, holder, issuer))
            expected = self.pair(trial)
            self.assertEqual(owner["Sockets"], plistlib.loads(expected[1])["Sockets"])
            self.assertNotIn("Sockets", holder)
            self.assertNotIn("Sockets", issuer)
            self.assertEqual(issuer, plistlib.loads(expected[3]))
            self.assertEqual(holder["LimitLoadToSessionType"], "Background")
            self.assertEqual(issuer["LimitLoadToSessionType"], "Aqua")
            self.assertNotIn("LimitLoadToSessionType", owner)
            self.assertEqual(owner["ProgramArguments"], [app_background.INTERPRETER, "-IBSu",
                                                         owner["WorkingDirectory"] + "/supervisor.py", "run"])
            self.assertEqual(len({j["Label"] for j in (owner, holder, issuer)}), 3)
            self.assertTrue(all(j["KeepAlive"] is False for j in (owner, holder, issuer)))
            self.assertFalse({"HOME", "TMPDIR"} & owner["EnvironmentVariables"].keys())
            if trial:
                for xml in jobs[1::2]:
                    self.assertNotIn(b"deep-mountain-control", xml)
            else:
                import ownership
                self.assertIn(owner["Label"], ownership.LABELS)
            for index, change in [(0, gui), (1, expected[1]), (3, expected[1]),
                                  (5, bytearray(jobs[5])), (5, jobs[5] + b" ")]:
                with self.subTest(index=index), self.assertRaises(ValueError):
                    launch.verify_supervised(jobs[:index] + (change,) + jobs[index + 1:],
                                             self.user, self.login, self.tag, rehearsal=trial)
            with self.assertRaises(ValueError):
                launch.verify_supervised(jobs, self.user, self.login, self.tag, rehearsal=not trial)

    def test_mode_and_listener_constants_checked_before_activation(self):
        for mode in (1, 0, None, "False"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.pair(mode)
        for field, value in (("PORT", True), ("PORT", reservation.PORT), ("PORT", 65536), ("HOST", "*")):
            with self.subTest(field=field, value=value), patch.object(service, field, value), \
                    self.assertRaises(ValueError):
                self.pair(False)
        with patch.object(reservation, "_system") as system, self.assertRaises(ValueError), \
                launch.activate(Mock(), rehearsal=1):
            self.fail("accepted an ambiguous target")
        system.assert_not_called()


class Activated(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(reservation, "_system"))
        self.raw = stack.enter_context(patch.object(reservation, "_descriptors", return_value=(0, (12,))))
        self.close = stack.enter_context(patch.object(os, "close"))
        self.wrap = stack.enter_context(patch.object(socket, "socket"))
        self.listener = self.wrap.return_value
        self.listener.family = socket.AF_INET
        self.listener.type = socket.SOCK_STREAM
        self.listener.getsockname.return_value = (service.HOST, service.PORT)
        self.listener.getsockopt.return_value = 0
        self.inspector = Mock()
        self.inspector.generation.return_value = 17

    def test_both_roles_borrow_only_their_own_listener(self):
        for trial, port in ((True, reservation.PORT), (False, service.PORT)):
            self.listener.getsockname.return_value = (service.HOST, port)
            with launch.activate(self.inspector, rehearsal=trial) as listener:
                self.assertIs(listener, self.listener)
                listener.bind.assert_not_called()
                listener.setblocking.assert_called_with(False)
                listener.set_inheritable.assert_called_with(False)
                self.inspector.generation.assert_called_with(listener)
            with self.assertRaises(reservation.Refused), launch.activate(self.inspector, rehearsal=not trial):
                self.fail("wrong port")
        self.assertEqual(self.listener.__exit__.call_count, 4)
        self.close.assert_not_called()

    def test_system_activation_has_a_separate_identity_check(self):
        from types import SimpleNamespace
        for name, value in (("getuid", 13), ("geteuid", 13), ("getgid", 42), ("getegid", 42),
                            ("getppid", 2), ("getpid", 1), ("platform", "linux")):
            observed = dict(getuid=0, geteuid=0, getgid=0, getegid=0, getpid=87, getppid=1, platform="darwin")
            observed[name] = value
            with self.subTest(name=name), patch.object(launch, "sys", SimpleNamespace(platform=observed.pop("platform"))), \
                    patch.object(launch, "os", SimpleNamespace(**{k: Mock(return_value=v) for k, v in observed.items()})), \
                    self.assertRaises(reservation.Refused), launch.activate_system(self.inspector, rehearsal=True):
                self.fail("eligibility uncertain")
        self.raw.assert_not_called()
        with patch.object(launch, "os") as system, patch.object(launch.sys, "platform", "darwin"), \
                patch.object(launch.ctypes, "CDLL") as lib:
            for check in (system.getuid, system.geteuid, system.getgid, system.getegid):
                check.return_value = 0
            system.getppid.return_value = 1
            system.getpid.return_value = 87
            with launch.activate_system(self.inspector, rehearsal=False) as listener:
                self.assertIs(listener, self.listener)
                self.raw.assert_called_once_with(lib.return_value)

    def test_bad_descriptors_close_once(self):
        for fds in ((), (2,), (-1,), (13, 14), (12, 12)):
            self.close.reset_mock()
            self.raw.return_value = (0, fds)
            with self.subTest(fds=fds), self.assertRaises(reservation.Refused), \
                    launch.activate(self.inspector, rehearsal=False):
                self.fail("unexpected launchd socket")
            self.assertCountEqual(self.close.call_args_list, [call(fd) for fd in set(fds) if fd >= 0])
        self.wrap.assert_not_called()

    def test_activation_and_wrap_errors_close_the_descriptor(self):
        for failure in (True, False):
            self.raw.return_value = (errno.EALREADY if failure else 0, (12,))
            self.wrap.side_effect = OSError(errno.ENOTSOCK, "expected")
            self.close.reset_mock()
            with self.assertRaises(OSError), launch.activate(self.inspector, rehearsal=False):
                self.fail("bad socket")
            self.close.assert_called_once_with(12)

    def test_invalid_socket_facts(self):
        for obj, name, value in ((self.listener, "family", socket.AF_INET6),
                                 (self.listener, "type", socket.SOCK_DGRAM),
                                 (self.listener, "getsockopt", Mock(return_value=1)),
                                 (self.listener, "getsockname", Mock(return_value=("*", service.PORT))),
                                 (self.inspector, "generation", Mock(return_value=0))):
            self.listener.__exit__.reset_mock()
            with self.subTest(name=name), patch.object(obj, name, value), self.assertRaises(reservation.Refused), \
                    launch.activate(self.inspector, rehearsal=False):
                self.fail("ambiguous listener")
            self.listener.__exit__.assert_called_once()
            self.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
