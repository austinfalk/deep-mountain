"""Check boot and login admission without contacting launchd."""
from contextlib import nullcontext
from dataclasses import replace
import os
from pathlib import Path
import plistlib
import tempfile
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import controller_launch
import controller_login
import controller_site as site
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

    def test_missing_domain_waits_but_permission_error_or_different_login_refuses(self):
        plan = self.site.installation
        missing = f"Bad request.\nCould not find domain for user gui: {plan.login_uid}\n".encode()
        with patch.object(controller_login.subprocess, "run") as run:
            run.return_value = SimpleNamespace(stdout=b"", stderr=missing, returncode=112)
            self.assertIsNone(controller_login.session(plan))
            run.return_value = SimpleNamespace(stdout=b"", stderr=b"Operation not permitted", returncode=1)
            with self.assertRaises(Refused):
                controller_login.session(plan)
        gui = f"uid = {plan.login_uid}\nsession = Aqua\nasid = 42\n"
        background = f"user/{plan.account.pw_uid} = {{\n"
        row = {"kCGSSessionUserIDKey": plan.login_uid, "kCGSessionLoginDoneKey": True,
               "kCGSSessionAuditIDKey": 42, "CGSSessionScreenIsLocked": True}
        for audit in (42, 43):
            row["kCGSSessionAuditIDKey"] = audit
            data = plistlib.dumps({"IOConsoleUsers": [row]})
            with patch.object(controller_login, "_print", side_effect=[gui, None, background]), \
                    patch.object(controller_login, "_call", return_value=data):
                if audit == 42:
                    self.assertEqual(controller_login.session(plan), audit)
                else:
                    with self.assertRaises(Refused):
                        controller_login.session(plan)

    def test_supervisor_waits_for_both_domains_and_starts_only_reviewed_jobs_once(self):
        plan = self.site.installation
        inspector = Mock()
        inspector.job_start.return_value = 42
        owner = LOGIN.owner.pid
        issued = []
        def observe(name, missing=None):
            role, = (role for role, job in jobs.jobs.items() if job.name == name)
            if role != "supervisor" and role not in issued:
                return None
            n = {"supervisor": owner, "issuer": LOGIN.issuer.pid, "holder": LOGIN.holder.pid}[role]
            return f"path = {jobs.jobs[role].path}\npid = {n}\nasid = {registered}"

        def call(program, *args):
            if program == "/bin/launchctl":
                verb, domain, path = args
                role = path.split("/")[-1].split(".")[0]
                self.assertEqual((verb, domain), ("bootstrap", jobs.jobs[role].name.rsplit("/", 1)[0]))
                issued.append(role)
                return b""
            self.assertEqual(program, "/bin/ps")
            path = jobs.jobs[issued[-1]].path.with_suffix(".py")
            return f"python -IBSu {path} run".encode()

        def pause(_):
            self.assertEqual(issued, [])
            logged_in.side_effect = None
            logged_in.return_value = LOGIN.audit_session

        with self.role("supervisor"), patch.object(controller_login.sys, "platform", "darwin"), \
                patch.object(controller_login, "os", startup.os), patch.object(controller_login._Job, "verify"), \
                patch.object(controller_login, "_print", side_effect=observe), \
                patch.object(controller_login, "_call", side_effect=call), \
                patch.object(controller_login, "session", return_value=None) as logged_in, \
                patch.object(controller_login.time, "sleep", side_effect=pause), \
                patch.object(controller_login.Path, "resolve", return_value="/launcher"):
            registered = LOGIN.audit_session
            jobs = controller_login.Jobs(plan, inspector, "/interpreter")
            reserve = Mock(return_value=None)
            session, pids = jobs.start(reserve, lambda: None)
            self.assertEqual((session, pids["holder"]), (LOGIN.audit_session, LOGIN.holder.pid))
            self.assertEqual(issued, ["issuer", "holder"])
            with self.assertRaises(Refused):
                jobs.start(reserve, lambda: None)
            reserve.assert_called_once_with()
            registered += 1
            with self.assertRaises(Refused):
                jobs.verify()
            registered = LOGIN.audit_session
            inspector.job_start.return_value = 43
            with self.assertRaises(Refused):
                jobs.verify()
            logged_in.return_value = None
            with self.assertRaises(Refused):
                jobs.verify()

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

    def test_only_initialization_can_replace_the_marker_for_the_same_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            container = home / "Library/Containers" / site.app_bundle.APP_ID
            data = container / "Data"
            for folder in (container.parent.parent, container.parent, container, data):
                folder.mkdir(mode=0o700)
            marker = container / ".com.apple.containermanagerd.metadata.plist"
            metadata = dict(MCMMetadataIdentifier=site.app_bundle.APP_ID,
                            MCMMetadataUUID="01234567-89AB-CDEF-0123-456789ABCDEF")

            def initialize(app):
                replacement = home / "new.plist"
                replacement.touch(mode=0o600)
                replacement.write_bytes(plistlib.dumps(metadata))
                replacement.replace(marker)
                return data

            self.site.private, self.site.uid = home, os.getuid()
            self.site.config = dict(groups=os.getgroups(), receipt={}, signer=[])
            with patch.multiple(site, HOME=home, CONTAINER=container), patch.object(Path, "home", return_value=home), \
                    patch.object(site.asset_copy, "_no_acl"), patch.object(site.app_protected, "verify"), \
                    patch.object(site, "AppMetadata") as app, patch.object(site.app_plan, "settings", return_value={}), \
                    patch.object(site.app_trial, "initialize", initialize):
                app.return_value.snapshot.return_value = app.return_value.before
                initialize(self.site.app)
                with site.Site.container(self.site, LOGIN) as (_, verify):
                    verify()
                    initialize(self.site.app)
                    with self.assertRaises(Refused):
                        verify()
                metadata["MCMMetadataUUID"] = "11234567-89AB-CDEF-0123-456789ABCDEF"
                with self.assertRaises(Refused), site.Site.container(self.site, LOGIN):
                    self.fail("accepted a different container UUID")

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

    def test_socket_demand_parks_on_a_guard_or_consumed_boot_without_rearming(self):
        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp)
            self.site.state = control / "state"
            self.site.exchange = control / "run" / LOGIN.boot
            self.site.pair = self.site.exchange / "pair"
            self.site.seal = LOGIN.release
            protected = {control: 0o755, self.site.state: 0o700, self.site.exchange.parent: 0o711}
            for path, mode in protected.items():
                path.mkdir(exist_ok=True)
                path.chmod(mode)
            self.site.live.jobs = {"supervisor": Mock()}
            original = Path.lstat

            def owned(path):
                st = original(path)
                if path in protected:
                    return SimpleNamespace(st_uid=0, st_gid=0, st_mode=st.st_mode)
                return st

            guard = self.site.state / "active"
            with patch.object(site, "CONTROL", control), patch.object(Path, "lstat", owned), \
                    patch.object(site.asset_copy, "_no_acl"), patch.object(os, "chown"), \
                    patch.object(controller_login, "_print", return_value="runs = 2") as job, \
                    patch.object(site.signal, "pause", create=True) as pause:
                guard.write_bytes(b"unfinished")
                pause.side_effect = [None, InterruptedError]
                with self.assertRaises(InterruptedError):
                    site.Site.reserve(self.site)
                self.assertEqual(guard.read_bytes(), b"unfinished")
                self.assertFalse(self.site.exchange.exists())
                job.return_value = "runs = 1"
                with self.assertRaises(Refused):
                    site.Site.reserve(self.site)
                guard.unlink()
                site.Site.reserve(self.site)
                with self.assertRaises(FileExistsError):
                    site.Site.reserve(self.site)
                job.return_value = "runs = 317"
                record = self.site.exchange / "reserved"
                stamp = record.stat()
                pause.side_effect = [None, InterruptedError]
                with self.assertRaises(InterruptedError):
                    site.Site.reserve(self.site)
                self.assertEqual(record.stat(), stamp)

    def test_listener_owners_are_checked_even_when_mounts_stall(self):
        self.site.login = LOGIN
        self.site.observed.review.return_value = None
        grant = SimpleNamespace(holder=LOGIN.holder, port=site.service.PORT)
        owners = {LOGIN.owner.pid, LOGIN.holder.pid, 62}

        def scan(*args):
            if "-b" not in args:
                raise TimeoutError("filesystem lookup")
            self.assertIn("-iTCP:" + str(grant.port), args)
            self.assertIn("-sTCP:LISTEN", args)
            return owners

        with patch.object(site.os, "getpid", return_value=LOGIN.owner.pid), \
                patch.object(site, "engines", return_value={62}), patch.object(site, "processes", scan):
            site.Site._serving(self.site, grant, 62)
            owners.add(1)
            site.Site._serving(self.site, grant, 62)
            owners.add(99)
            with self.assertRaises(Refused):
                site.Site._serving(self.site, grant, 62)
            owners.difference_update({99, LOGIN.holder.pid})
            with self.assertRaises(Refused):
                site.Site._serving(self.site, grant, 62)

    def test_withdrawal_requires_two_matching_non_proxy_snapshots(self):
        from test_credentials import TABLE, socket_row

        owner = site.Site.__new__(site.Site)
        owner.watch = SimpleNamespace(pid=87)
        owner.spawn_lock = threading.Lock()
        idle = TABLE + socket_row()
        accepted = socket_row(state="ESTABLISHED")
        parts = accepted.split()
        parts[3], parts[4] = parts[4], parts[3]
        client = " ".join(parts) + "\n"
        direct = idle + accepted + client
        with patch.object(site.time, "sleep"), patch.object(site, "text") as table:
            table.side_effect = [idle + accepted.replace("ESTABLISHED", "CLOSE_WAIT"), direct, direct]
            owner.confirm_quiet()
            table.side_effect = [direct.replace(":123", ":88"), direct, direct]
            with self.assertRaises(Refused):
                owner.confirm_quiet(88)
            table.side_effect = None
            for bad in (idle + accepted, idle + client, direct.replace(":123", ":87"),
                        direct.replace(":123", ":0"), direct + client, direct.replace("process:pid", "pid")):
                table.return_value = bad
                with self.assertRaises(Refused):
                    owner.confirm_quiet()
            table.return_value = direct
            self.assertFalse(owner._quiet())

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
