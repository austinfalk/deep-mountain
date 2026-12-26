"""Offline comparisons against synthetic background agent settings and controller metadata."""
import os
import plistlib
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app_background as background
import app_reservation as reservation
import service


class Background(unittest.TestCase):
    def setUp(self):
        self.uid = 4100 if 4100 not in (os.getuid(), os.geteuid()) else 4101
        self.user = SimpleNamespace(pw_uid=self.uid, pw_gid=self.uid, pw_shell="/usr/bin/false",
                                    pw_dir="/private/var/db/fixture-service")
        self.tag = "app-0123456789abcdef"
        self.login = 4200
        self.holder = SimpleNamespace(st_uid=0, st_gid=self.uid, st_mode=stat.S_IFREG | 0o440, st_nlink=1)
        self.domain, self.raw = background.render(self.user, self.tag, login_uid=self.login)

    def check(self, domain, raw):
        background.verify(domain, raw, self.user, self.tag, login_uid=self.login, holder_stat=self.holder)

    def test_job_is_fixed_and_uses_one_trial_socket(self):
        self.check(self.domain, self.raw)
        self.assertEqual(self.domain, f"user/{self.uid}")
        root = "/private/var/db/deep-mountain/trials/" + self.tag
        expected = {
            "Label": service.LABEL + "-trial", "LimitLoadToSessionType": "Background",
            "ProgramArguments": ["/Library/Developer/CommandLineTools/usr/bin/python3", "-IBSu",
                                 root + "/holder.py", "run"],
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": self.user.pw_dir,
                                     "TMPDIR": root + "/private", "LC_ALL": "C"},
            "WorkingDirectory": root, "ProcessType": "Interactive", "ThrottleInterval": 15, "Umask": 63,
            "StandardErrorPath": "/dev/null", "StandardOutPath": root + "/events",
            "RunAtLoad": True, "KeepAlive": False,
            "Sockets": {"Trial": {"SockFamily": "IPv4", "SockType": "stream",
                                  "SockNodeName": service.HOST, "SockServiceName": reservation.PORT}},
        }
        self.assertEqual(self.raw, plistlib.dumps(expected))
        self.assertNotEqual(reservation.PORT, service.PORT)

    def test_refuses_other_domain_or_invalid_identity(self):
        for domain in ("system", f"gui/{self.uid}", f"user/{self.login}", "user/0", self.domain.encode()):
            with self.subTest(domain=domain), self.assertRaises(ValueError):
                self.check(domain, self.raw)
        for bad in (0, -1, False, True, 1.0, 2**31, "99", self.login):
            with self.subTest(uid=bad), patch.multiple(self.user, pw_uid=bad, pw_gid=bad), \
                    self.assertRaises(ValueError):
                background.render(self.user, self.tag, login_uid=self.login)
        for bad in (0, False, self.uid, str(self.login)):
            with self.subTest(login=bad), self.assertRaises(ValueError):
                background.render(self.user, self.tag, login_uid=bad)
        for field in ("getuid", "geteuid"):
            with patch.object(os, field, return_value=self.uid), self.assertRaises(ValueError):
                self.check(self.domain, self.raw)
        for field, bad in (("pw_gid", 0), ("pw_gid", self.uid + 1), ("pw_shell", "/bin/sh"),
                           ("pw_dir", "/private/var/db/Deep-Mountain"), ("pw_dir", "/private/var/db/../wrong"),
                           ("pw_dir", "/tmp"), ("pw_dir", None)):
            with self.subTest(field=field, bad=bad), patch.object(self.user, field, bad), self.assertRaises(ValueError):
                background.render(self.user, self.tag, login_uid=self.login)

    def test_refuses_other_slot_or_unsafe_holder(self):
        for bad in (None, 7, "", self.tag.upper(), "../" + self.tag, "/" + self.tag, self.tag + "/holder.py",
                    self.tag[:-1], self.tag + "f", self.tag + "\n"):
            with self.subTest(tag=bad), self.assertRaises(ValueError):
                background.render(self.user, bad, login_uid=self.login)
        _, other = background.render(self.user, "app-0000000000000000", login_uid=self.login)
        with self.assertRaises(ValueError):
            self.check(self.domain, other)
        for field, value in (("st_uid", self.uid), ("st_gid", 0), ("st_nlink", 2), ("st_uid", False),
                             ("st_gid", float(self.uid)), ("st_nlink", True),
                             ("st_mode", stat.S_IFLNK | 0o440), ("st_mode", stat.S_IFREG | 0o640),
                             ("st_mode", stat.S_IFREG | 0o444)):
            with self.subTest(field=field, value=value), patch.object(self.holder, field, value), \
                    self.assertRaises(ValueError):
                self.check(self.domain, self.raw)

    def test_refuses_altered_settings_and_type_confusion(self):
        for key, bad in (("Program", "/bin/sh"), ("KeepAlive", 0), ("RunAtLoad", 1), ("Umask", 63.0),
                         ("ThrottleInterval", 15.0), ("MachServices", {}), ("UserName", "fixture"),
                         ("LimitLoadToSessionType", "Aqua"), ("KeepAlive", True),
                         ("ProgramArguments", ["/usr/bin/python3", "holder.py"]), ("Label", service.LABEL)):
            job = plistlib.loads(self.raw)
            job[key] = bad
            with self.subTest(field=key, value=bad), self.assertRaises(ValueError):
                self.check(self.domain, plistlib.dumps(job))
        job = plistlib.loads(self.raw)
        del job["Sockets"]
        duplicate = self.raw.replace(b"<key>Umask</key>", b"<key>Umask</key><integer>0</integer><key>Umask</key>")
        self.assertEqual(plistlib.loads(duplicate), plistlib.loads(self.raw))
        for raw in (bytearray(self.raw), duplicate, plistlib.dumps(job), self.raw + b" ", b"broken"):
            with self.assertRaises(ValueError):
                self.check(self.domain, raw)

    def test_refuses_socket_or_environment_drift(self):
        for key, val in (("SockServiceName", service.PORT), ("SockFamily", "IPv6"),
                         ("SockNodeName", "*"), ("SockType", "dgram"), ("Bonjour", True)):
            job = plistlib.loads(self.raw)
            job["Sockets"]["Trial"][key] = val
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(self.domain, plistlib.dumps(job))
        for name, key, value in (("EnvironmentVariables", "PYTHONPATH", "/tmp"), ("Sockets", "Extra", {})):
            job = plistlib.loads(self.raw)
            job[name][key] = value
            with self.assertRaises(ValueError):
                self.check(self.domain, plistlib.dumps(job))
        with patch.object(reservation, "PORT", service.PORT), self.assertRaises(ValueError):
            background.render(self.user, self.tag, login_uid=self.login)
        with patch.object(reservation, "HOST", "*"), patch.object(service, "HOST", "*"), self.assertRaises(ValueError):
            background.render(self.user, self.tag, login_uid=self.login)


if __name__ == "__main__":
    unittest.main()
