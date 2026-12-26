"""Check boot and login admission without contacting launchd."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import controller_launch
import controller_startup as startup
from controller_protocol import Refused
from test_controller_supervisor import LOGIN


class Jobs(unittest.TestCase):
    def setUp(self):
        account = SimpleNamespace(pw_uid=LOGIN.holder.uid, pw_gid=LOGIN.holder.gid,
                                  pw_dir="/private/var/db/fixture", pw_shell="/usr/bin/false")
        with patch.object(startup.os, "getuid", return_value=0), patch.object(startup.os, "geteuid", return_value=0):
            jobs = controller_launch.supervised(account, LOGIN.issuer.uid, "app-" + "a"*16, rehearsal=True)
        self.site = Mock()
        self.site.installation = startup.Installation(
            account, LOGIN.issuer.uid, LOGIN.issuer.gid, "app-" + "a"*16, LOGIN.enrollment,
            LOGIN.release, True, jobs)
        self.site.jobs.return_value = jobs
        self.site.boot.return_value = LOGIN.boot
        self.site.aqua_session.return_value = LOGIN.audit_session
        self.site.rendezvous.return_value = self.site.current.return_value = LOGIN

    def role(self, role):
        process = LOGIN.owner if role == "supervisor" else getattr(LOGIN, role)
        return patch.object(startup, "os", SimpleNamespace(
            getuid=lambda: process.uid, geteuid=lambda: process.uid, getpid=lambda: process.pid,
            getgid=lambda: process.gid, getegid=lambda: process.gid, getppid=lambda: 1))

    def test_both_users_and_owner_require_the_same_verified_login(self):
        for role in ("supervisor", "issuer", "holder"):
            with self.subTest(role=role), self.role(role):
                self.assertEqual(startup._authorized(self.site, role), LOGIN)
                self.assertEqual(self.site.rendezvous.call_args.args[0], role)
                for changed in (replace(LOGIN, boot="2"*32), replace(LOGIN, audit_session=73),
                                replace(LOGIN, enrollment="5"*32), replace(LOGIN, release="2"*64),
                                replace(LOGIN, rehearsal=False), replace(LOGIN, issuer=LOGIN.issuer._replace(uid=72))):
                    self.site.rendezvous.return_value = self.site.current.return_value = changed
                    with self.assertRaises(Refused):
                        startup._authorized(self.site, role)
                self.site.rendezvous.return_value = self.site.current.return_value = LOGIN

    def test_late_or_unconfirmed_rendezvous_cannot_start_the_holder(self):
        with self.role("holder"), patch.object(startup.app_reservation, "open_gate", return_value=nullcontext()):
            with patch.object(startup.time, "monotonic", side_effect=[1, 62]), self.assertRaises(Refused):
                startup.holder(self.site)
            self.site.rendezvous.return_value = None
            with self.assertRaises(Refused):
                startup.holder(self.site)
        self.site.container.assert_not_called()

    def test_socket_demand_or_job_change_cannot_supply_a_grant(self):
        self.site.wait_login.side_effect = Refused
        with self.role("supervisor"), patch.object(controller_launch, "activate_system", return_value=nullcontext()):
            with self.assertRaises(Refused):
                startup.supervisor(self.site)
            self.site.rendezvous.assert_not_called()
            self.site.wait_login.side_effect = None
            self.site.wait_login.return_value = None
            self.site.jobs.return_value = self.site.jobs.return_value[:-1]
            with self.assertRaises(ValueError):
                startup.supervisor(self.site)
        self.site.owner_channels.assert_not_called()

    def test_issuer_checks_the_session_until_stop_without_reading_a_login_key_in_rehearsal(self):
        self.site.stop = threading.Event()
        self.site.issuer_channels.return_value = nullcontext((None, None))
        check = Mock()
        self.site.ready.side_effect = lambda pid: self.site.stop.set()
        with self.role("issuer"), patch.object(startup.controller_roles, "issue",
                                              return_value=nullcontext((63, check))) as issue:
            self.assertEqual(startup.issuer(self.site), 63)
        check.assert_called_once_with()
        self.assertIsInstance(issue.call_args.kwargs["source"], startup.controller_session.Rehearsal)


if __name__ == "__main__":
    unittest.main()
