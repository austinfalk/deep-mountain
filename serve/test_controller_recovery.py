"""Exercise recovery with disposable boot records. No live jobs or credentials."""
from contextlib import ExitStack
import fcntl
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

    def record(self, name, value):
        path = self.old / name
        path.unlink(missing_ok=True)
        path.write_text(json.dumps(value))
        path.chmod(0o444)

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
