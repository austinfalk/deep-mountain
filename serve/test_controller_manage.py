"""Simulated enrollment. No launchd, process inspection or credential access."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import controller_launch
import controller_manage as manage


class Manage(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))

        site = manage.site
        for name in ("getuid", "geteuid", "getgid", "getegid"):
            mock(os, name, return_value=101)
        tag, boot, enrollment = "app-" + "a" * 16, "b" * 32, "c" * 32
        account = SimpleNamespace(pw_uid=123, pw_gid=123, pw_dir=str(site.HOME), pw_shell="/usr/bin/false")
        image = "/fixture/python"
        config = dict(tag=tag, login_uid=101, login_gid=101, service_uid=123, enrollment=enrollment,
                      release="d" * 64, key_metadata=[], image=image, files={"controller_attempt.py": "pin"},
                      receipt={"plan": {"default": "demo"}})
        raw = json.dumps(config).encode()
        seal = hashlib.sha256(raw).hexdigest()
        root = site.CONTROL / "releases" / tag
        definitions = controller_launch.supervised(account, 101, tag, rehearsal=False)
        self.files = {manage.DAEMON: definitions[1], root / "pinned.json": raw,
                      site.CONTROL / "mode": f"1 hold {enrollment}\n".encode()}
        self.files.update({root / (role + ".plist"): xml for role, xml in zip(site.ROLES, definitions[1::2])})
        self.x = site.CONTROL / "run" / boot
        self.files[self.x / "reserved"] = json.dumps([11, seal]).encode()
        facts = dict(boot=boot, seal=seal, asid=42, pids=dict(supervisor=11, issuer=12, holder=13))
        self.files[self.x / "attested"] = json.dumps(facts).encode()
        self.files[self.x / "identities"] = b'[[11,0,0,1],[12,101,101,2],[13,123,123,3],17]'
        self.files[self.x / "ready"] = b'[14,17]'
        mock(site, "boot", return_value=boot)
        self.owner = "system/" + manage.service.LABEL + "-controller"
        self.current = mock(manage.controller_attempt, "current", return_value=self.x)
        mock(site, "read", side_effect=self.files.__getitem__)
        mock(site, "account", return_value=account)
        mock(manage, "_present", side_effect=lambda p: p in self.files or any(f.parent == p for f in self.files))
        mock(Path, "lstat", return_value=SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o711))
        mock(manage.asset_copy, "_no_acl")
        mock(manage.launch._Job, "verify")
        mock(site, "engines", return_value={14})
        worker = site.BASE / "releases" / tag / "DeepMountain.app" / manage.app_protected.MAIN
        self.rows = {"11": "0 0 1 " + image, "12": "101 101 1 " + image, "13": "123 123 1 " + image,
                     "14": "123 123 13 " + str(worker)}
        mock(site, "text", side_effect=lambda *a: self.rows[a[3]])
        self.issuer = "gui/101/" + manage.service.LABEL + "-issuer"
        self.jobs = {"system/" + manage.service.LABEL + "-controller": f"path = {manage.DAEMON}\nruns = 1\npid = 11",
                     self.issuer: f"path = {root}/issuer.plist\nruns = 1\npid = 12\nasid = 42"}
        mock(manage.launch, "_print", side_effect=self.jobs.__getitem__)
        self.call = mock(manage.launch, "_call")
        self.key = mock(manage.controller_session, "LoginKey")
        self.out = stack.enter_context(patch("builtins.print"))

    def attempt(self, name="0123abcd"):
        folder = self.x / name
        self.files.update({folder / p.name: data for p, data in self.files.items() if p.parent == self.x})
        self.jobs[self.owner] = self.jobs[self.owner].replace("runs = 1", "runs = 3")
        self.current.return_value = folder
        return folder

    def test_legacy_failure_points_to_upgrade_only_with_confirmed_dead_jobs_and_identity(self):
        del self.files[self.x / "ready"]
        self.jobs[self.owner] = self.jobs[self.owner].replace("pid = 11", "last exit code = 43")
        self.jobs[self.issuer] = self.jobs[self.issuer].replace("pid = 12", "last exit code = 43")
        with patch.object(manage.site, "engines", return_value=set()):
            with self.assertRaisesRegex(ValueError, "upgrade"):
                manage.status()
            for name in ("attested", "identities", "reserved"):
                with patch.dict(self.files, {self.x / name: b'[]'}), self.assertRaises(ValueError):
                    manage._state()
            with patch.dict(self.jobs, {self.issuer: self.jobs[self.issuer] + "\npid = 89"}), self.assertRaises(ValueError):
                manage._state()
            for name in ("draining", "retired", "ready.writing"):
                with patch.dict(self.files, {self.x / name: b'14'}), self.assertRaises(ValueError):
                    manage._state()
        with self.assertRaises(ValueError):
            manage._state()
        self.key.assert_not_called()
        self.call.assert_not_called()

    def test_legacy_restart_never_sends_an_unhandled_signal(self):
        with self.assertRaisesRegex(ValueError, "upgrade"):
            manage.start(restart=True)
        self.call.assert_not_called()

    def test_new_attempt_with_identical_pids_still_invalidates_session(self):
        self.attempt()
        *_, live = manage.session()
        live()
        self.attempt("abcd1234")
        with self.assertRaises(ValueError):
            live()

    def test_restart_waits_for_new_verified_attempt_and_repeated_start_is_safe(self):
        folder = self.attempt()
        manage.start()
        self.call.assert_not_called()
        def advance(_):
            if folder / "restart" not in self.files:
                self.files[folder / "restart"] = self.files[folder / "draining"] = b'14'
                self.files[folder / "retired"] = b'14'
            else:
                self.attempt("abcd1234")
        with patch.object(manage.time, "sleep", side_effect=advance):
            manage.start(restart=True)
        self.assertNotEqual(manage._state().exchange, folder)
        self.call.assert_called_once_with("/bin/launchctl", "kill", "SIGUSR2", self.issuer)
        self.key.assert_not_called()

    def test_stopped_does_not_start_without_operator_request(self):
        folder = self.attempt()
        self.files[folder / "draining"] = self.files[folder / "retired"] = b'14'
        with patch("controller_upgrade.request_start", create=True) as request:
            manage.drain()
            manage.drain()
            request.assert_not_called()
            request.side_effect = lambda: self.attempt("abcd1234")
            manage.start()
            request.assert_called_once()
        self.key.assert_not_called()

    def test_failure_and_retry_never_expose_stale_ready_or_untrusted_text(self):
        folder = self.attempt()
        self.files[folder / "retry"] = b'["serving",1,5]'
        self.assertEqual(manage._state().stage, "retrying")
        with self.assertRaises(ValueError):
            manage.session()
        self.files[folder / "failed"] = b'["serving"]'
        with self.assertRaisesRegex(ValueError, "serving"):
            manage.wait_ready()
        self.files[folder / "blocked"] = b'["route"]'
        with self.assertRaisesRegex(ValueError, "route"):
            manage.start()
        self.files[folder / "blocked"] = b'["private text"]'
        with self.assertRaisesRegex(ValueError, "Cannot verify") as refused:
            manage.status()
        self.assertNotIn("private text", str(refused.exception))
        self.key.assert_not_called()
        self.call.assert_not_called()

    def test_interrupted_backoff_and_retired_restart_allow_attended_start(self):
        folder = self.attempt()
        self.jobs[self.owner] = self.jobs[self.owner].replace("pid = 11", "last exit code = 43")
        self.files[folder / "retry"] = b'["serving",2,20]'
        self.assertEqual(manage._state().stage, "failed")
        del self.files[folder / "retry"]
        for name in ("retired", "restart", "draining"):
            self.files[folder / name] = b'14'
        self.assertEqual(manage._state().stage, "retired")
        seal = json.loads(self.files[folder / "reserved"])[1]
        self.files[folder / "requested"] = json.dumps([self.x.name, seal]).encode()
        self.assertEqual(manage._state().stage, "requested")
        with patch.object(manage.time, "monotonic", return_value=0) as now, \
                patch.object(manage.time, "sleep", side_effect=lambda _: setattr(now, "return_value", 23)):
            with self.assertRaisesRegex(ValueError, "start to resume"):
                manage.wait_ready()
        self.key.assert_not_called()
        self.call.assert_not_called()

    def test_wait_can_observe_late_failure_after_job_exit_but_sessions_never_retry(self):
        folder = self.attempt()
        self.jobs[self.issuer] = "last exit code = 43"
        def close(_):
            self.files[folder / "blocked"] = b'["recovery"]'
        with patch.object(manage.time, "sleep", side_effect=close) as pause:
            with self.assertRaises(ValueError):
                manage.session()
            pause.assert_not_called()
            with self.assertRaisesRegex(ValueError, "blocked during recovery"):
                manage.wait_ready()
        self.key.assert_not_called()

    def test_start_joins_existing_startup_and_signal_refuses_a_rotated_attempt(self):
        folder = self.attempt()
        del self.files[folder / "ready"]
        def complete(_):
            self.files[folder / "ready"] = b'[14,17]'
        with patch.object(manage.time, "sleep", side_effect=complete):
            manage.start()
        self.call.assert_not_called()
        change = self.attempt("abcd1234")
        self.current.side_effect = [folder, folder, change, change]
        with self.assertRaises(ValueError):
            manage.start(restart=True)
        self.call.assert_not_called()

    def test_activation_requires_matching_proof_and_request(self):
        folder = self.attempt()
        pinned = next(p for p in self.files if p.name == "pinned.json")
        seal = hashlib.sha256(self.files[pinned]).hexdigest()
        self.files[folder / "draining"] = self.files[folder / "retired"] = b'14'
        self.files[pinned] = json.dumps(dict(json.loads(self.files[pinned]), previous=seal)).encode()
        chosen = hashlib.sha256(self.files[pinned]).hexdigest()
        self.files[folder / "requested"] = json.dumps([self.x.name, chosen]).encode()
        with self.assertRaises(ValueError):
            manage._state()
        self.files[folder / ("upgrade-" + chosen)] = json.dumps([seal, chosen]).encode()
        self.assertEqual(manage._state().stage, "starting")
        self.files[folder / "requested"] = json.dumps([self.x.name, seal]).encode()
        with self.assertRaises(ValueError):
            manage._state()
        self.key.assert_not_called()

    def test_uncertain_installation_is_never_absent(self):
        with patch.object(manage, "_present", side_effect=PermissionError), self.assertRaises(ValueError):
            manage.installed()
        self.files.clear()
        with self.assertRaisesRegex(ValueError, "Start the local server"):
            manage.session()
        self.files[manage.site.HOME] = None
        with self.assertRaisesRegex(ValueError, "incomplete"):
            manage.status()
        self.key.assert_not_called()

    def test_failed_start_before_reservation_points_to_recovery_without_granting_access(self):
        owner = "system/" + manage.service.LABEL + "-controller"
        for path in list(self.files):
            if path.parent == self.x:
                del self.files[path]
        for job in ("runs = 1", "runs = 2\npid = 19"):
            with self.subTest(job=job):
                self.jobs[owner] = f"path = {manage.DAEMON}\n{job}\nlast exit code = 43"
                with self.assertRaisesRegex(ValueError, r"stopped.*\./deep-mountain recover"):
                    manage.status()
                with self.assertRaises(ValueError):
                    manage.session()
                with self.assertRaises(ValueError):
                    manage.drain()
        self.key.assert_not_called()
        self.call.assert_not_called()

    def test_prior_boot_recovery_only_reports_pending_restart(self):
        _, seal = json.loads(self.files[self.x / "reserved"])
        for path in list(self.files):
            if path.parent == self.x:
                del self.files[path]
        self.files[self.x / "recovered"] = json.dumps(["a" * 32, seal]).encode()
        self.assertEqual(manage._state().stage, "pending restart")
        with self.assertRaises(ValueError):
            manage.session()
        self.key.assert_not_called()
        self.files[self.x / "reserved"] = json.dumps([11, seal]).encode()
        with self.assertRaises(ValueError):
            manage.status()

    def test_relaunch_after_reservation_does_not_suggest_prior_boot_recovery(self):
        owner = "system/" + manage.service.LABEL + "-controller"
        self.jobs[owner] = f"path = {manage.DAEMON}\nruns = 2\npid = 19\nlast exit code = 43"
        with self.assertRaisesRegex(ValueError, "Cannot verify"):
            manage.status()
        self.key.assert_not_called()

    def test_session_requires_listener_and_worker_proof_before_read(self):
        self.files[self.x / "ready"] = b'[14,18]'
        with self.assertRaises(ValueError):
            manage.session()
        self.files[self.x / "ready"] = b'[14,17]'
        self.rows["14"] = "123 123 1 /other"
        with self.assertRaises(ValueError):
            manage.session()
        self.key.assert_not_called()

    def test_session_and_drain_are_bound_to_one_worker(self):
        port, token, model, live = manage.session()
        self.assertEqual((port, model), (manage.service.PORT, "demo"))
        self.assertIs(token, self.key.return_value.read.return_value)
        live()

        def retire(_):
            self.files[self.x / "draining"] = self.files[self.x / "retired"] = b'14'
            self.jobs.clear()

        with patch.object(manage.time, "sleep", retire):
            manage.drain()
        self.call.assert_called_once_with("/bin/launchctl", "kill", "SIGUSR1", self.issuer)
        with self.assertRaises(ValueError):
            live()
        manage.status()
        self.assertIn("retired", self.out.call_args.args[0])

    def test_selection_after_retirement_needs_proof_and_never_grants_a_session(self):
        pinned = next(p for p in self.files if p.name == "pinned.json")
        previous = hashlib.sha256(self.files[pinned]).hexdigest()
        self.files[pinned] = json.dumps(dict(json.loads(self.files[pinned]), previous=previous)).encode()
        seal = hashlib.sha256(self.files[pinned]).hexdigest()
        self.files[self.x / "draining"] = self.files[self.x / "retired"] = b'14'
        proof = manage.site.CONTROL / ("upgrade-" + self.x.name + "-" + seal)
        with self.assertRaises(ValueError):
            manage.status()
        self.files[proof] = json.dumps([previous, seal]).encode()
        self.assertEqual(manage._state().stage, "pending restart")
        with self.assertRaises(ValueError):
            manage.session()
        self.files[self.x / "retired"] = b'15'
        with self.assertRaises(ValueError):
            manage.status()
        self.key.assert_not_called()

    def test_drain_refuses_changed_issuer_or_retirement_for_another_worker(self):
        original = self.jobs[self.issuer]
        self.jobs[self.issuer] = original.replace("pid = 12", "pid = 42")
        with self.assertRaises(ValueError):
            manage.drain()
        self.call.assert_not_called()
        self.jobs[self.issuer] = original
        self.files[self.x / "draining"] = b'14'
        self.files[self.x / "retired"] = b'15'
        with self.assertRaises(ValueError):
            manage.status()

    def test_wait_stops_on_job_failure_without_credentials(self):
        del self.files[self.x / "ready"]
        self.jobs[self.issuer] = "last exit code = 43"
        with self.assertRaises(ValueError), patch.object(manage.time, "sleep", side_effect=AssertionError):
            manage.wait_ready()
        self.key.assert_not_called()
        self.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
