"""Run the boot/attempt state machine in a disposable tree with no launchd services."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import controller_attempt as attempts
from controller_protocol import Refused


BOOT, SEAL = "a" * 32, "c" * 64


class Attempts(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for name, mode in (("run", 0o711), ("state", 0o700)):
            (self.base / name).mkdir()
            (self.base / name).chmod(mode)
        stack.enter_context(patch.object(attempts.site, "CONTROL", self.base))
        # Only the owner/group of these private fixtures differs from production.
        stack.enter_context(patch.object(attempts, "_ROOT", (os.getuid(), os.getgid())))
        put = attempts.site.put
        def publish(path, value):
            put(path, value)
            path.chmod(0o444)
        stack.enter_context(patch.object(attempts.site, "put", publish))
        self.boot = self.base / "run" / BOOT

    def reserve(self):
        return attempts.reserve(BOOT, SEAL, os.getuid(), os.getgid())

    def test_operator_request_is_consumed_once_and_demand_never_rearms(self):
        with attempts.administrative_lock():
            self.assertTrue(attempts.admitted(BOOT, SEAL, "1"))
            self.assertFalse(attempts.admitted(BOOT, SEAL, "2"))
            with self.assertRaises(BlockingIOError), attempts.administrative_lock():
                self.fail("parallel management acquired the same lock")
            first = self.reserve()
            self.assertEqual(attempts.current(BOOT), first)
            self.assertEqual(json.loads((first / "reserved").read_bytes()), [os.getpid(), SEAL])
            self.assertFalse(attempts.admitted(BOOT, SEAL, "1"))
            attempts.request(BOOT, SEAL)
            attempts.request(BOOT, SEAL)
            with self.assertRaises(Refused):
                attempts.admitted(BOOT, "b" * 64, "2")
            self.assertTrue(attempts.admitted(BOOT, SEAL, "2"))
            second = self.reserve()
            self.assertNotEqual(first, second)
            self.assertEqual(attempts.current(BOOT), second)
            self.assertTrue((first / "requested").is_file())
            self.assertFalse(attempts.admitted(BOOT, SEAL, "3"))
            installed = Path("/private/var/db/deep-mountain-control") / second.relative_to(self.base)
            self.assertLess(len(os.fsencode(installed / "pair/direct")), 104)

    def test_no_rotation_during_active_loan_or_partial_publication(self):
        first = self.reserve()
        guard = self.base / "state/active"
        guard.touch()
        for action in (self.reserve, lambda: attempts.request(BOOT, SEAL)):
            with self.assertRaises(Refused):
                action()
        self.assertEqual(attempts.current(BOOT), first)
        guard.unlink()
        attempts.request(BOOT, SEAL)
        with patch.object(Path, "replace", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.reserve()
        self.assertEqual(attempts.current(BOOT), first)
        self.assertTrue(attempts.admitted(BOOT, SEAL, "7"))
        self.assertNotEqual(self.reserve(), first)

    def test_bad_or_redirected_pointer_never_falls_back_to_legacy(self):
        self.reserve()
        path = self.boot / "current"
        path.unlink()
        path.symlink_to("missing")
        with self.assertRaises(Refused):
            attempts.current(BOOT)
        path.unlink()
        for bad in ("../escape", "00000000", [], None):
            path.write_text(json.dumps(bad))
            path.chmod(0o444)
            with self.assertRaises((OSError, Refused)):
                attempts.current(BOOT)
            path.unlink()

    def exercise(self, actions, *, runs=1):
        """Replace the macOS jobs only. Use real admissions, requests, locks and retry records."""
        sessions = []
        listener = Mock()
        listener.accept.side_effect = BlockingIOError
        owner_job = Mock()
        owner_job.pid.return_value = os.getpid()
        steps = iter(actions)

        def factory(role, config, stack):
            self.assertEqual(role, "supervisor")
            owner = Mock(nonce=BOOT, seal=SEAL, state=self.base / "state", exchange=attempts.current(BOOT),
                         stage="verification", route_uncertain=False, lost_worker=False)
            owner.restart.is_set.return_value = False
            owner.live.jobs = {"supervisor": owner_job}
            owner.reconcile.return_value = {"holder": "43", "issuer": "43"}
            return owner

        def serve(owner, actual):
            self.assertIs(actual, listener)
            owner.exchange = self.reserve()
            sessions.append(owner.exchange)
            action = next(steps)
            if action in ("stop", "restart"):
                owner.restart.is_set.return_value = action == "restart"
                attempts.site.put(owner.exchange / "retired", 123)
                return 123
            if action == "timeout":
                raise TimeoutError
            if action == "setup":
                owner.reconcile.return_value["holder"] = "75"
            if action in ("loss", "busy", "drain", "route"):
                owner.stage = "drain" if action == "drain" else "serving"
                owner.ready_since = attempts.time.monotonic()
                owner.route_uncertain = action == "route"
                owner.lost_worker = True
                if action == "busy":
                    owner.reconcile.side_effect = Refused
            raise Refused

        with patch.object(attempts.site, "Site", side_effect=factory), \
                patch.object(attempts.site.controller_observe, "Inspector"), \
                patch.object(attempts.controller_login, "_print", return_value=f"runs = {runs}"), \
                patch.object(attempts.controller_login, "release_companions"), \
                patch.object(attempts.site, "engines", return_value=set()), \
                patch.object(attempts.site.startup, "supervisor", side_effect=serve), \
                patch.object(attempts.controller_launch, "activate_system") as activate, \
                patch.object(attempts.time, "sleep") as pause:
            activate.return_value.__enter__.return_value = listener
            try:
                attempts.run({})
            finally:
                activate.assert_called_once()
                self.sessions = sessions
                self.pauses = [call.args[0] for call in pause.call_args_list]

    def test_replacement_on_same_listener_after_loss_setup_timeout_and_deliberate_restart(self):
        self.exercise(["loss", "timeout", "setup", "restart", "stop"])
        self.assertEqual(len(set(self.sessions)), 5)
        self.assertEqual(self.pauses, [5, 20, 60])
        restart, stopped = self.sessions[-2:]
        self.assertTrue((restart / "requested").exists())
        self.assertFalse((stopped / "requested").exists())
        self.assertEqual(attempts.current(BOOT), stopped)
        self.exercise([], runs=2)
        self.assertEqual(self.sessions, [])
        attempts.request(BOOT, SEAL)
        self.exercise(["stop"], runs=3)
        self.assertNotEqual(attempts.current(BOOT), stopped)

    def test_retry_exhaustion_is_durable_until_explicit_start(self):
        with self.assertRaises(Refused):
            self.exercise(["loss"] * 4)
        self.assertEqual(len(self.sessions), 4)
        self.assertEqual(self.pauses, [5, 20, 60])
        self.assertEqual(json.loads((attempts.current(BOOT) / "failed").read_text()), ["serving"])
        self.exercise([], runs=2)
        self.assertFalse(self.sessions)

    def test_uncertainty_and_drain_never_trigger_replacement(self):
        for action, result in (("busy", "blocked"), ("drain", "blocked"), ("route", "blocked"),
                               ("unrecognized", "failed")):
            with self.subTest(action=action):
                if self.boot.exists():
                    self.boot.rename(self.base / action)
                with self.assertRaises(Refused):
                    self.exercise([action])
                self.assertFalse(self.pauses)
                self.assertTrue((attempts.current(BOOT) / result).exists())
                self.assertFalse(attempts.admitted(BOOT, SEAL, "2"))


if __name__ == "__main__":
    unittest.main()
