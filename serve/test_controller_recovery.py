"""Exercise recovery with disposable boot records. No live jobs or credentials."""
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

import controller_recovery as recovery
from controller_protocol import Refused


OLD, NOW, SEAL = "a" * 32, "b" * 32, "d" * 64


class InstalledSettings(unittest.TestCase):
    def test_cleanup_uses_only_installed_selection_as_restricted_user(self):
        plan = SimpleNamespace(tag="app-" + "1" * 16, release="d" * 64, account=SimpleNamespace(pw_uid=401))
        models = {"first": {"settings": {}}, "second": {"settings": {"max_ops_per_buffer": 100}}}
        raw = json.dumps(dict(tag=plan.tag, release=plan.release, service_uid=401,
                              receipt={"plan": {"models": models}})).encode()
        source = Path(__file__).with_name("controller_settings.py").read_bytes()
        pin = recovery.site.CONTROL / "releases" / plan.tag / "pinned.json"
        with patch.object(recovery.site, "read", side_effect=lambda p: raw if p == pin else source), \
                patch.object(recovery.subprocess, "run") as child:
            with self.assertRaises(Refused):
                recovery.clear_settings(plan, "0" * 64)
            child.assert_not_called()
            recovery.clear_settings(plan, hashlib.sha256(raw).hexdigest())
            args, options = child.call_args
            self.assertEqual(args[0][1:], ["-IBS", "-c", source, recovery.site.HOME, "401"])
            self.assertEqual((options["user"], options["group"], options["extra_groups"]), (401, 401, []))
            served = recovery.site.BASE / "releases" / plan.tag / "DeepMountain.app/Contents/Resources/Assets/served"
            self.assertEqual(json.loads(options["input"]),
                             {str(served / "first"): {}, str(served / "second"): {"max_ops_per_buffer": 100}})


class Recovery(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.plan = Mock(account=SimpleNamespace(pw_uid=os.getgid()), enrollment="d" * 32, release="c" * 64)
        self.old = base / "run" / OLD
        self.old.mkdir(parents=True, mode=0o711)
        self.old.chmod(0o711)
        self.old.parent.chmod(0o711)
        self.state = base / "state"
        self.state.mkdir(mode=0o700)
        self.active = self.state / "active"
        self.active.write_text(f"1 {OLD}\n")
        self.active.chmod(0o600)
        self.gate = base / "gate"
        self.gate.touch(mode=0o640)
        self.gate.chmod(0o640)
        (self.state / "enabled").write_text(SEAL + "\n")
        (self.state / "enabled").chmod(0o600)
        self.record("reserved", [12, SEAL])
        self.record("attested", dict(boot=OLD, seal=SEAL, asid=55, pids=dict(supervisor=12, issuer=13, holder=14)))
        self.record("identities", [[12, 0, 0, 1], [13, 101, 20, 2], [14, 451, 451, 3], 7])
        self.record("ready", [15, 7])
        stack.enter_context(patch.object(recovery.site, "CONTROL", base))
        stack.enter_context(patch.object(recovery.app_reservation, "GATE", self.gate))
        stack.enter_context(patch.object(recovery.site, "boot", return_value=NOW))
        self.engines = stack.enter_context(patch.object(recovery.site, "engines", return_value=set()))
        self.check = Mock(return_value=None)
        self.cleanup = stack.enter_context(patch.object(recovery, "clear_settings", return_value=None))

    def record(self, name, value):
        path = self.old / name
        path.unlink(missing_ok=True)
        path.write_text(json.dumps(value))
        path.chmod(0o444)

    def attempt(self, *, ready=True):
        root = self.old
        self.old = root / "1234abcd"
        self.old.mkdir(mode=0o711)
        self.old.chmod(0o711)
        for path in ("reserved", "attested", "identities", "ready"):
            (root / path).rename(self.old / path)
        if not ready:
            (self.old / "ready").unlink()
        self.active.write_bytes(f"2 {OLD} 1234abcd\n".encode())
        ownership = patch.object(recovery.controller_attempt, "_ROOT", (os.getuid(), os.getgid()))
        self.addCleanup(ownership.stop)
        ownership.start()
        pointer = root / "current"
        pointer.write_text(json.dumps(self.old.name))
        pointer.chmod(0o444)
        return pointer

    def test_supervised_recovery_requires_the_exact_current_attempt(self):
        with self.assertRaises(Refused):
            recovery.incident(OLD, SEAL, self.plan, same_boot=True)
        current = self.attempt()
        with self.assertRaises(Refused):
            recovery.incident(OLD, SEAL, self.plan)
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan, same_boot=True)
        self.assertEqual(recovery.incident(NOW, SEAL, self.plan).worker, 15)
        before = recovery.incident(OLD, SEAL, self.plan, same_boot=True)
        self.assertEqual((before.attempt, before.worker, before.generation), ("1234abcd", 15, 7))
        with patch.object(recovery.site, "boot", return_value=OLD):
            with self.assertRaises(Refused):
                recovery.recover(before, OLD, SEAL, self.plan, self.check)

            def rotate(*args):
                other = self.old.parent / "abcdef12"
                other.mkdir(mode=0o711)
                other.chmod(0o711)
                current.rename(current.with_name("prior"))
                current.write_text(json.dumps(other.name))
                current.chmod(0o444)

            self.cleanup.side_effect = rotate
            with self.assertRaises(Refused):
                recovery.recover(before, OLD, SEAL, self.plan, self.check, same_boot=True)
            self.assertTrue(self.active.exists())
            current.with_name("prior").replace(current)
            self.cleanup.side_effect = None
            recovery.recover(before, OLD, SEAL, self.plan, self.check, same_boot=True)
            self.assertFalse(self.active.exists())

    def test_marker_version_and_identity_must_match_the_recorded_attempt(self):
        self.attempt()
        for marker in (f"1 {OLD} 1234abcd", f"2 {OLD}", f"1 {OLD}", f"2 {OLD} abcd1234"):
            self.active.write_text(marker + "\n")
            with self.subTest(marker=marker), self.assertRaises(Refused):
                recovery.incident(NOW, SEAL, self.plan)
        self.active.write_bytes(f"2 {OLD} 1234abcd\n".encode())
        for supervisor in (12.0, 13):
            self.record("reserved", [supervisor, SEAL])
            with self.assertRaises(Refused):
                recovery.incident(NOW, SEAL, self.plan)
        self.record("reserved", [12, SEAL])
        self.record("attested", dict(boot=OLD, seal=SEAL, asid=55, pids=dict(supervisor=12, issuer=13.0, holder=14)))
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)
        self.assertTrue(self.active.exists())

    def test_late_block_during_final_observation_keeps_the_marker(self):
        self.attempt()
        expected = recovery.incident(OLD, SEAL, self.plan, same_boot=True)

        def after_cleanup(*args):
            self.check.side_effect = lambda: self.record("blocked", ["route"])

        self.cleanup.side_effect = after_cleanup
        with patch.object(recovery.site, "boot", return_value=OLD), self.assertRaises(Refused):
            recovery.recover(expected, OLD, SEAL, self.plan, self.check, same_boot=True)
        self.assertTrue(self.active.exists())

    def test_attempt_before_readiness_recovers_only_with_complete_job_evidence(self):
        self.attempt(ready=False)
        before = recovery.incident(NOW, SEAL, self.plan)
        self.assertIsNone(before.worker)
        self.assertEqual(recovery.incident(OLD, SEAL, self.plan, same_boot=True), before)
        self.record("identities", [[12, 0, 0, 1], [13, 101, 20, 3], [14, 451, 451, 3], 7])
        with self.assertRaises(Refused):
            recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.assertTrue(self.active.exists())
        self.cleanup.assert_not_called()
        self.record("identities", [[12, 0, 0, 1], [13, 101, 20, 2], [14, 451, 451, 3], 7])
        self.record("draining", 15)
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)
        (self.old / "draining").unlink()
        recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.assertFalse(self.active.exists())

    def test_failed_or_interrupted_stop_does_not_grant_a_retry(self):
        self.attempt()
        for name in ("blocked", "draining", "retired", "restart", "draining.writing"):
            self.record(name, 15)
            with self.subTest(name=name), self.assertRaises(Refused):
                recovery.incident(OLD, SEAL, self.plan, same_boot=True)
            (self.old / name).unlink()
        self.record("draining", 16)
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)
        self.record("draining", 15)
        incident = recovery.incident(NOW, SEAL, self.plan)
        self.record("retired", 15)
        with self.assertRaises(Refused):
            recovery.recover(incident, NOW, SEAL, self.plan, self.check)
        self.assertTrue(self.active.exists())
        (self.old / "retired").unlink()
        recovery.recover(incident, NOW, SEAL, self.plan, self.check)
        self.assertFalse(self.active.exists())

    def test_prior_boot_only_after_readiness(self):
        self.assertIsNotNone(recovery.incident(NOW, SEAL, self.plan))
        for boot, seal in ((OLD, SEAL), (NOW, "e" * 64)):
            with self.assertRaises(Refused):
                recovery.incident(boot, seal, self.plan)
        for name in ("draining", "retired"):
            self.record(name, 15)
            with self.assertRaises(Refused):
                recovery.incident(NOW, SEAL, self.plan)
            (self.old / name).unlink()
        (self.old / "ready").unlink()
        with self.assertRaises(OSError):
            recovery.incident(NOW, SEAL, self.plan)
        self.record("ready", [15, 8])
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)

    def test_incomplete_identity_or_audit_evidence_cannot_retire(self):
        self.record("identities", [[12], [13], [14], 7])
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)
        self.record("identities", [[12, 0, 0, 1], [13, 101, 20, 2], [14, 451, 451, 3], 7])
        self.record("attested", dict(boot=OLD, seal=SEAL, pids=dict(supervisor=12, issuer=13, holder=14)))
        with self.assertRaises(Refused):
            recovery.incident(NOW, SEAL, self.plan)

    def test_interrupted_or_changed_marker_never_clears(self):
        before = recovery.incident(NOW, SEAL, self.plan)
        for value in ("", "1 ../\n", "1 " + NOW + "\n", "1 " + OLD + "\n"):
            self.active.rename(self.state / "previous")
            self.active.write_text(value)
            self.active.chmod(0o600)
            with self.assertRaises(Refused):
                recovery.recover(before, NOW, SEAL, self.plan, self.check)
            self.assertEqual(self.active.read_text(), value)

    def test_gate_worker_and_second_route_observation_block_recovery(self):
        before = recovery.incident(NOW, SEAL, self.plan)
        with self.gate.open() as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.engines.return_value = {91}
        with self.assertRaises(Refused):
            recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.engines.return_value = set()
        self.check.side_effect = [None, Refused()]
        with self.assertRaises(Refused):
            recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.assertEqual(recovery.incident(NOW, SEAL, self.plan), before)

    def test_settings_cleanup_precedes_both_guard_removal_and_manual_reservation(self):
        before = recovery.incident(NOW, SEAL, self.plan)

        def cleanup(*args):
            self.assertTrue(self.active.exists())
            for target in (self.active, self.gate):
                with target.open() as contender, self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise ValueError("unexpected settings")

        self.cleanup.side_effect = cleanup
        reserve = Mock(return_value=None)
        for action in (None, reserve):
            with self.assertRaises(ValueError):
                recovery.recover(before, NOW, SEAL, self.plan, self.check, reserve=action)
            self.assertEqual(recovery.incident(NOW, SEAL, self.plan), before)
            reserve.assert_not_called()

    def test_recheck_after_cleanup_preserves_marker_on_changed_route(self):
        before = recovery.incident(NOW, SEAL, self.plan)
        self.cleanup.side_effect = lambda *args: setattr(self.check, "side_effect", Refused())
        with self.assertRaises(Refused):
            recovery.recover(before, NOW, SEAL, self.plan, self.check)
        self.assertEqual(recovery.incident(NOW, SEAL, self.plan), before)

    def test_manual_reservation_failure_leaves_the_guard(self):
        before = recovery.incident(NOW, SEAL, self.plan)

        def fail():
            self.assertTrue(self.active.exists())
            with self.gate.open() as contender, self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise OSError("cannot reserve")

        with self.assertRaises(OSError):
            recovery.recover(before, NOW, SEAL, self.plan, self.check, reserve=fail)
        self.assertEqual(recovery.incident(NOW, SEAL, self.plan), before)

    def test_success_requires_exclusion_and_never_grants_a_start(self):
        def check():
            with self.gate.open() as contender, self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

        before = recovery.incident(NOW, SEAL, self.plan)
        recovery.recover(before, NOW, SEAL, self.plan, check)
        self.assertIsNone(recovery.incident(NOW, SEAL, self.plan))
        self.assertFalse((self.old.parent / NOW).exists())
        self.assertTrue((self.old / "ready").exists())


if __name__ == "__main__":
    unittest.main()
