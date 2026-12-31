"""Exercise the release exchange in a disposable directory with no service, credentials or sudo."""
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import controller_upgrade as change
from controller_protocol import Refused


class Admission(unittest.TestCase):
    def setUp(self):
        self.stack = stack = ExitStack()
        self.addCleanup(stack.close)
        self.control = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.boot = "a" * 32
        self.seal = "b" * 64
        self.directory = self.control / "run" / self.boot
        self.directory.mkdir(parents=True)
        account = SimpleNamespace(pw_uid=451, pw_gid=451, pw_dir="/private/var/db/fixture", pw_shell="/usr/bin/false")
        tag = "app-" + "c" * 16
        definitions = change.controller_launch.supervised(account, 101, tag, rehearsal=False)
        self.plan = change.site.startup.Installation(account, 101, 20, tag, "e" * 32, "d" * 64, False, definitions)
        stack.enter_context(patch.object(change.site, "CONTROL", self.control))
        stack.enter_context(patch.object(change, "_directory"))
        stack.enter_context(patch.object(change, "_read", lambda p, **kw: p.read_bytes()))
        stack.enter_context(patch.object(change.asset_copy, "_no_acl"))
        stack.enter_context(patch.object(change.launch, "session", return_value=27))
        self.where = stack.enter_context(patch.object(change.controller_attempt, "current", return_value=self.directory))
        self.jobs = {role: change.launch._Job(role, self.control / role, b"") for role in change.site.ROLES}
        stack.enter_context(patch.object(change.launch, "definitions", return_value=self.jobs))
        stack.enter_context(patch.object(change.launch._Job, "verify"))
        self.rows = {role: f"path = {job.path}\nruns = 1\nlast exit code = 43" for role, job in self.jobs.items()}
        stack.enter_context(patch.object(change.launch, "_print", side_effect=lambda role, *args: self.rows.get(role)))
        self.record("reserved", [11, self.seal])
        self.record("attested", dict(boot=self.boot, seal=self.seal, asid=27,
                                     pids=dict(supervisor=11, issuer=12, holder=13)))
        self.record("identities", [[11, 0, 0, 1], [12, 101, 20, 2], [13, 451, 451, 3], 7])

    def record(self, name, value):
        (self.directory / name).write_text(json.dumps(value))

    def outcome(self):
        result = change._outcome(self.plan, self.boot)
        change._inactive(self.plan, result)
        return result

    def test_legacy_failure_requires_all_three_matching_inactive_jobs_and_complete_evidence(self):
        self.assertEqual(self.outcome().seal, self.seal)
        for role, original in self.rows.copy().items():
            for row in (None, original + "\npid = 55", original.replace("43", "0"),
                        original.replace("runs = 1", "runs = 2"), original.replace("path = ", "path = /other")):
                self.rows[role] = row
                with self.subTest(role=role, row=row), self.assertRaises(Refused):
                    self.outcome()
            self.rows[role] = original
        for marker in ("ready", "draining", "retired", "blocked"):
            self.record(marker, [14, 7] if marker == "ready" else 14)
            with self.assertRaises((Refused, FileNotFoundError)):
                self.outcome()
            (self.directory / marker).unlink()
        self.record("reserved", [11, "0" * 64])
        with self.assertRaises(Refused):
            self.outcome()
        self.record("reserved", [11, self.seal])
        self.record("identities", [[11, 0, 0, 1], [12, 102, 20, 2], [13, 451, 451, 3], 7])
        with self.assertRaises(Refused):
            self.outcome()
        (self.directory / "identities").unlink()
        with self.assertRaises(FileNotFoundError):
            self.outcome()

    def test_retired_attempt_after_several_starts_and_failed_attempt_after_cleanup(self):
        self.record("ready", [14, 7])
        self.record("draining", 14)
        self.record("retired", 14)
        self.rows = {role: row.replace("code = 43", "code = 0") for role, row in self.rows.items()}
        self.assertEqual(self.outcome().seal, self.seal)
        later = self.directory / "abc12345"
        later.mkdir()
        for path in self.directory.iterdir():
            if path.is_file():
                path.rename(later / path.name)
        self.directory = self.where.return_value = later
        self.rows["supervisor"] = self.rows["supervisor"].replace("runs = 1", "runs = 6")
        self.assertEqual(self.outcome().seal, self.seal)
        self.rows.pop("issuer")
        with self.assertRaises(Refused):
            self.outcome()
        for name in ("ready", "draining", "retired", "attested", "identities"):
            (later / name).unlink()
        with self.assertRaises((Refused, FileNotFoundError)):
            self.outcome()
        self.record("retry", ["jobs", 1, 5])
        self.rows["supervisor"] = self.rows["supervisor"].replace("last exit code = 0", "last terminating signal = 9")
        self.assertEqual(self.outcome().kind, "failed")
        self.record("retry", ["jobs", 5, 0])
        with self.assertRaises(Refused):
            self.outcome()
        (later / "retry").unlink()
        self.record("failed", ["jobs"])
        self.assertEqual(self.outcome().seal, self.seal)
        for marker in ("blocked", "draining", "retired"):
            self.record(marker, 14)
            with self.assertRaises(Refused):
                self.outcome()
            (later / marker).unlink()

    def test_interrupted_migration_can_only_resume_after_the_exact_approved_handoff(self):
        result = self.outcome()
        target = "7" * 64
        self.rows.pop("holder")
        self.rows["supervisor"] = self.rows["supervisor"].replace("runs = 1", "runs = 2")
        with self.assertRaises(Refused):
            change._inactive(self.plan, result, resume=target)
        self.record("requested", [self.boot, target])
        with self.assertRaises(FileNotFoundError):
            change._inactive(self.plan, result, resume=target)
        path = self.control / ("upgrade-" + self.boot + "-" + target)
        path.write_text(json.dumps([self.seal, target], separators=(",", ":")))
        change._inactive(self.plan, result, resume=target)
        for seal in (None, self.seal, "6" * 64):
            with self.assertRaises(Refused):
                change._inactive(self.plan, result, resume=seal)

    def test_migration_rechecks_offline_before_start_and_preserves_recovery_on_interruption(self):
        state = self.control / "state"
        state.mkdir()
        (state / "enabled").write_text(self.seal + "\n")
        old = dict(tag=self.plan.tag, service_uid=451, signer=["signer", "team"],
                   receipt=dict(plan=dict(models={"demo": {}}, build="v"), sha256={}, links={}))
        new = dict(old, previous=self.seal, files={"controller_attempt.py": "pinned"})
        raw = json.dumps(new).encode()
        target = change.install.digest(raw)
        (state / ("upgrade-" + target)).mkdir()
        folder = self.control / "staging"
        folder.mkdir()
        lock = False
        selected = old, self.seal

        @contextmanager
        def exclusive(login, *, resume=False):
            nonlocal lock
            lock = True
            try:
                yield (*selected, self.plan, self.boot, 42, self.outcome())
            finally:
                lock = False

        def switch(pairs, previous, chosen, *, rollback):
            nonlocal selected
            self.assertTrue(lock)
            selected = (old, self.seal) if rollback else (new, target)
            (state / "enabled").write_text(selected[1] + "\n")

        def kick(*args):
            self.assertFalse(lock)
            self.assertEqual(args, ("/bin/launchctl", "kickstart", "supervisor"))
            self.assertEqual(json.loads((self.directory / "requested").read_bytes()), [self.boot, target])

        stack = self.stack
        stack.enter_context(patch("builtins.print"))
        stack.enter_context(patch.object(change, "sys", SimpleNamespace(platform="darwin")))
        stack.enter_context(patch.object(change, "os", SimpleNamespace(
            getuid=int, geteuid=int, getgid=int, getegid=int, path=change.os.path)))
        stack.enter_context(patch.object(change.site, "BASE", self.control / "base"))
        stack.enter_context(patch.object(change, "STATE", state))
        stack.enter_context(patch.object(change, "_exclusive", exclusive))
        stack.enter_context(patch.object(change, "_current", side_effect=lambda: selected))
        stack.enter_context(patch.object(change, "_check_pair", return_value=(old, new)))
        stack.enter_context(patch.object(change, "_release", return_value=new))
        stack.enter_context(patch.object(change, "_container"))
        stack.enter_context(patch.object(change, "_switch", switch))
        stack.enter_context(patch.object(change.app_protected, "inventory"))
        stack.enter_context(patch.object(change.install, "observer"))
        stack.enter_context(patch.object(change.install, "release", return_value={"pinned.json": raw}))
        stack.enter_context(patch.object(change.stage, "put", lambda p, data, *args: p.write_bytes(data)))
        stack.enter_context(patch.object(change.controller_attempt, "_directory"))
        stack.enter_context(patch.object(change.controller_attempt, "_record", lambda p: json.loads(p.read_bytes())))
        calls = stack.enter_context(patch.object(change.launch, "_call", side_effect=kick))
        auth = dict(boot=self.boot, attempt=self.boot, previous=self.seal)
        request = dict(auth, upgrade="activate", receipt=old["receipt"], signer=old["signer"],
                       controller="d" * 64, prepared="e" * 64)
        login = (101, 20)
        with patch.object(change, "_offline", side_effect=[self.outcome(), Refused()]), self.assertRaises(Refused):
            change.apply(folder, login, request)
        self.assertEqual(selected, (new, target))
        self.assertFalse((self.directory / "requested").exists())
        calls.assert_not_called()
        stack.enter_context(patch.object(change, "_offline", return_value=self.outcome()))
        start = dict(start=self.boot, seal=target, attempt=self.boot)
        with self.assertRaises(Refused):
            change.start(login, dict(start, attempt="12345678"))
        calls.assert_not_called()
        change.start(login, start)
        change.start(login, start)
        self.assertEqual(calls.call_count, 2)
        change.apply(folder, login, dict(auth, upgrade="rollback", target=target))
        self.assertEqual(selected, (old, self.seal))
        self.assertFalse((self.directory / "requested").exists())
        self.assertEqual(calls.call_count, 2)
        change.apply(folder, login, request)
        self.assertEqual(selected, (new, target))
        self.assertEqual(calls.call_count, 3)


class Upgrade(unittest.TestCase):
    def test_selection_preserves_order_arguments_drafter_and_identity(self):
        plan = dict(models={"default": {}, "other": {}}, build="old", args={"ctx": 3})
        receipt = dict(plan=plan, sha256={"pack": "digest"}, links={"drafter": "shared"})
        old = dict(receipt=receipt, identity="one", key_metadata=[1], signer=["signer", "team"])
        new = dict(old, previous="seal", receipt=dict(receipt, plan=dict(plan, build="new")))
        change._matching(old, new, "seal")
        for edited in (dict(identity="other"), dict(signer=[]), dict(key_metadata=[2]),
                       dict(receipt=dict(receipt, sha256={})), dict(receipt=dict(receipt, links={})),
                       dict(receipt=dict(receipt, plan=dict(plan, args={}))),
                       dict(receipt=dict(receipt, plan=dict(plan, models={"other": {}, "default": {}})))):
            with self.assertRaises(Refused):
                change._matching(old, dict(new, **edited), "seal")
        previous = "a" * 64
        self.assertNotEqual(change.install.upgrade_id(previous, b"one"), change.install.upgrade_id(previous, b"two"))

    def test_parked_owner_cannot_share_the_listener_or_have_started_jobs(self):
        jobs = {role: change.launch._Job(role, Path("/fixture") / role, b"") for role in change.site.ROLES}
        data = "path = /fixture/supervisor\nruns = 2\npid = 77\nlast exit code = 43"
        with tempfile.TemporaryDirectory() as tmp, patch.object(change.site, "CONTROL", Path(tmp)), \
                patch.object(change.launch, "_print") as lookup, patch.object(change.site, "processes") as owners:
            active = {"supervisor": data}
            lookup.side_effect = lambda name, *a: active.get(name)
            for owners.return_value in ({77}, {1, 77}):
                change._parked(jobs, "boot")
            for owners.return_value in (set(), {1}, {1, 77, 99}):
                with self.assertRaises(Refused):
                    change._parked(jobs, "boot")
            owners.return_value = {77}
            active["issuer"] = "running"
            with self.assertRaises(Refused):
                change._parked(jobs, "boot")
            del active["issuer"]
            active["supervisor"] = data.replace("runs = 2", "runs = 1")
            with self.assertRaises(Refused):
                change._parked(jobs, "boot")
            active["supervisor"] = data
            (Path(tmp) / "run" / "boot").mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                change._parked(jobs, "boot")

    def test_listener_refuses_a_pending_connection(self):
        address = change.service.HOST + "." + str(change.service.PORT)
        listing = "Active connections\nProto process:pid\n" + f"tcp4 0 0 {address} *.* LISTEN" + " 0" * 14
        queue = f"0/0/128 {address}"
        with patch.object(change.site, "processes", return_value={1}), patch.object(change.site, "text") as rows:
            rows.side_effect = [listing, queue]
            change._listener()
            active = listing + "\n" + listing.splitlines()[2].replace("LISTEN", "ESTABLISHED")
            for traffic in ([listing, f"1/0/128 {address}"], [active, queue]):
                rows.side_effect = traffic
                with self.assertRaises(Refused):
                    change._listener()

    @unittest.skipUnless(sys.platform == "darwin", "Darwin atomic directory exchange")
    def test_rollback_after_each_possible_interruption(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
            old, new = (change.install.digest(data) for data in (b"old", b"new"))
            pairs = tuple((root / "live" / name, root / "bank" / name) for name in ("control", "holder", "enabled"))
            for i, (data, seal) in enumerate(((b"old", old), (b"new", new))):
                for pair in pairs[:2]:
                    pair[i].mkdir(parents=True)
                    (pair[i] / "pinned.json").write_bytes(data)
                pairs[2][i].write_text(seal + "\n")
            # Only the fixture ownership differs. Exercise real renames, reads and directory syncs.
            stack.enter_context(patch.object(change.site, "read", Path.read_bytes))
            stack.enter_context(patch.object(change, "_read", lambda p, mode: p.read_bytes()))
            identities = [p.stat().st_ino for pair in pairs for p in pair]
            swap = change._swap
            for cut in range(1, 4):
                def interrupt(live, saved):
                    swap(live, saved)
                    if saved == pairs[cut - 1][1]:
                        raise InterruptedError

                with patch.object(change, "_swap", interrupt), self.assertRaises(InterruptedError):
                    change._switch(pairs, old, new, rollback=False)
                self.assertEqual(change._position(pairs, old, new), cut)
                change._switch(pairs, old, new, rollback=True)
                self.assertEqual([p.stat().st_ino for pair in pairs for p in pair], identities)
            swap(*pairs[1])
            with self.assertRaises(Refused):
                change._switch(pairs, old, new, rollback=True)


if __name__ == "__main__":
    unittest.main()
