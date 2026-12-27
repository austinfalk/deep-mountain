"""Run both attended sequences in private directories. No jobs, credentials or network."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import controller_transition as transition
import ownership


def stamp(path):
    st = path.lstat()
    return st.st_dev, st.st_ino


def step(action):
    """Interrupt after the simulated effect, including a successful publication."""
    def run(site, state, *args):
        if action.__name__ != "withdraw_exact":
            site.case.assertEqual(site.observe(), state)
        result = action(site, state, *args)
        site.steps.append(action.__name__)
        if len(site.steps) == site.interrupt:
            raise InterruptedError
        return result
    return run


class Site:
    def __init__(self, case):
        self.case = case
        self.stack = ExitStack()
        case.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root.chmod(0o755)
        self.control = self.root / ownership.DIRECTORY
        self.mode = self.control / "mode"
        self.admin = self.root / "admin"
        self.window = self.root / "window.lock"
        self.jobs = self.root / "jobs"
        self.key = self.root / "metadata-only"
        self.route = self.root / "handler"
        self.key.write_bytes(bytes(48))
        self.key.chmod(0o600)
        self.jobs.mkdir()
        self.admin.mkdir()
        self.window.mkdir()
        self.route.write_text("original")
        self.roles("legacy", transition.LOGIN)
        self.interrupt = None
        self.steps = []
        self.checks = []
        self.inputs = "a" * 64
        self.baseline = transition.Baseline(self.observe(), "b" * 16)
        self.pin_locks()

    def pin_locks(self):
        for path in (self.admin, self.window):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            self.stack.callback(os.close, fd)

    def roles(self, mode, roles):
        for name in roles:
            (self.jobs / name).write_text(mode)

    def generation(self):
        if self.control.is_dir() and not self.mode.exists():
            return "hold"
        # Verify the actual login reader against this directory, independently
        # of the writer. No launchctl invocation or system paths.
        def parent(stack, _):
            return ownership.directory(stack, None, str(self.root))
        with patch.object(ownership, "parent_dir", parent), \
                patch.object(ownership, "ROOT", (os.getuid(), os.getgid())):
            return ownership.snapshot()[0]

    def observe(self):
        mode = self.generation()
        roles = frozenset(p.name for p in self.jobs.iterdir())
        if any((self.jobs / role).read_text() != mode for role in roles):
            raise transition.Refused
        key = self.key.stat()
        meta = ("c" * 32, key.st_ino, key.st_mtime_ns, key.st_size, key.st_mode & 0o777)
        return transition.State(stamp(self.admin), stamp(self.window) if self.window.exists() else (),
                                meta, self.inputs, mode, roles, self.route.read_text())

    def reacquire(self):
        self.window.mkdir()
        self.pin_locks()
        original = replace(self.baseline.original, window=stamp(self.window))
        self.baseline = replace(self.baseline, original=original)

    @step
    def preflight(self, state):
        self.case.assertTrue(state.window)

    @step
    def withdraw_exact(self, state):
        if stamp(self.admin) != state.admin or self.route.read_text() not in (state.route, "off"):
            raise transition.Refused
        self.route.write_text("off")

    @step
    def drain(self, state):
        self.case.assertEqual(state.route, "off")
        self.case.assertTrue(state.window)

    @step
    def stop_monitor(self, state):
        (self.jobs / "monitor").unlink()

    @step
    def stop_server(self, state):
        self.case.assertFalse((self.jobs / "monitor").exists())
        for name in transition.SERVER:
            (self.jobs / name).unlink()

    @step
    def enroll_hold(self, state):
        self.case.assertFalse(state.roles)
        if state.mode == "legacy":
            self.control.mkdir()
            self.control.chmod(0o755)
        else:
            self.mode.rename(self.control / "retired")

    @step
    def reserve(self, state):
        self.case.assertEqual(state.mode, "hold")
        self.roles(state.mode, transition.RESERVED)

    @step
    def admit(self, state):
        self.case.assertEqual((state.roles, state.route), (transition.RESERVED, "off"))
        self.roles(state.mode, ("worker",))

    @step
    def release_window(self, state):
        self.case.assertEqual(state.window, self.baseline.original.window)
        self.window.rmdir()

    @step
    def retire(self, state):
        self.case.assertEqual(state.route, "off")
        (self.jobs / "worker").unlink()

    @step
    def unregister(self, state):
        self.case.assertFalse((self.jobs / "worker").exists())
        for name in transition.RESERVED:
            (self.jobs / name).unlink()

    @step
    def restore_mode(self, state, generation):
        self.case.assertEqual((state.roles, state.route), (transition.EMPTY, "off"))
        tmp = self.control / "new"
        tmp.write_text(f"1 login {generation}\n")
        tmp.chmod(0o444)
        tmp.replace(self.mode)

    @step
    def install_login(self, state):
        self.case.assertFalse(state.window)
        self.window.mkdir()
        self.roles(state.mode, transition.LOGIN)
        self.window.rmdir()

    def proof(self):
        return transition.stamp_ns(), 42, 2**43, 133

    @step
    def verify_local(self, state):
        self.case.assertIn(state.roles, (transition.LOGIN, transition.SIGNED))
        self.case.assertEqual((state.route, state.window), ("off", ()))
        self.checks = ["authenticated"]
        return self.proof()

    @step
    def verify_monitor(self, state):
        self.case.assertFalse(self.window.exists())
        self.checks.append("poll")
        return self.proof()

    @step
    def publish(self, state, route, owner):
        self.case.assertEqual(owner, self.proof()[1:])
        self.case.assertEqual(self.checks, ["authenticated", "poll"])
        self.case.assertEqual(state.route, "off")
        self.route.write_text(route)

    @step
    def verify_endpoint(self, state):
        self.case.assertNotEqual(state.route, "off")
        self.checks.append("endpoint")
        return self.proof()


class Transfer(unittest.TestCase):
    def signed(self):
        site = Site(self)
        live = transition.adopt(site, site.baseline)
        self.assertEqual(live, replace(site.baseline.original, roles=transition.SIGNED, mode="hold",
                                       route=site.baseline.session, window=()))
        self.assertEqual(site.checks[-1], "endpoint")
        site.reacquire()
        site.steps.clear()
        site.checks.clear()
        return site

    def test_round_trip_preserves_enrollment_and_original_inputs(self):
        site = self.signed()
        control = stamp(site.control)
        for attempt in range(2):
            previous = site.baseline.original
            restored = transition.rollback(site, site.baseline)
            self.assertEqual(restored, replace(previous, mode=site.generation(), window=()))
            self.assertNotEqual(restored.mode, previous.mode)
            self.assertEqual(site.checks[-1], "endpoint")
            self.assertEqual(stamp(site.control), control)
            if not attempt:
                site.reacquire()
                site.baseline = replace(site.baseline, original=site.observe())
                transition.adopt(site, site.baseline)
                site.reacquire()

    def test_interrupt_every_step_keeps_existing_owner_or_closed_route(self):
        for fn, setup in ((transition.adopt, lambda: Site(self)), (transition.rollback, self.signed)):
            sample = setup()
            fn(sample, sample.baseline)
            for index, name in enumerate(sample.steps, 1):
                with self.subTest(function=fn.__name__, after=name, index=index):
                    site = setup()
                    site.interrupt = index
                    with self.assertRaises(InterruptedError):
                        fn(site, site.baseline)
                    state = site.observe()
                    if "withdraw_exact" not in site.steps:
                        self.assertEqual(state, site.baseline.original)
                    else:
                        self.assertEqual(state.route, "off")
                    if name in ("publish", "verify_endpoint"):
                        self.assertEqual(site.steps[-1], "withdraw_exact")
                    if fn == transition.rollback or "enroll_hold" in site.steps:
                        self.assertTrue(site.control.is_dir())
                    self.assertEqual(state.admin, site.baseline.original.admin)

    def test_reconcile_recognized_interrupted_holds_only(self):
        for roles in (transition.EMPTY, transition.RESERVED, transition.SIGNED):
            site = self.signed()
            site.route.write_text("off")
            for job in site.jobs.iterdir():
                if job.name not in roles:
                    job.unlink()
            self.assertEqual(transition.rollback(site, site.baseline).roles, transition.LOGIN)

    def test_zero_exit_no_jobs_and_partial_monitor_failure_stay_offline(self):
        for roles in (transition.EMPTY, transition.SERVER):
            site = self.signed()
            site.install_login = lambda state: site.roles(state.mode, roles)
            with self.assertRaises(transition.Refused):
                transition.rollback(site, site.baseline)
            self.assertEqual(site.route.read_text(), "off")
            self.assertEqual(site.observe().roles, roles)
            self.assertFalse(site.window.exists())
            self.assertNotIn("publish", site.steps)
            with self.assertRaises(transition.Refused):
                transition.rollback(site, site.baseline)

    def test_foreign_lock_key_input_or_unexpected_registration_stops_before_mutation(self):
        for name in ("window", "admin", "key", "inputs", "competing"):
            site = self.signed()
            if name in ("window", "admin"):
                path = getattr(site, name)
                path.rename(site.root / "owned")
                path.mkdir()
            elif name == "key":
                site.key.write_bytes(bytes(40))
            elif name == "inputs":
                site.inputs = "c" * 64
            else:
                site.roles("hold", ("competing",))
            before = site.observe()
            with self.assertRaises(transition.Refused):
                transition.rollback(site, site.baseline)
            self.assertEqual(site.observe(), before)
            self.assertEqual(site.steps, [])

    def test_stale_generation_and_unreadable_observations_are_never_absence(self):
        site = self.signed()
        (site.jobs / "holder").write_text("legacy")
        with self.assertRaises(transition.Refused):
            transition.rollback(site, site.baseline)
        site.mode.write_text("unexpected")
        with self.assertRaises(ownership.Hold):
            transition.rollback(site, site.baseline)
        self.assertFalse(site.steps)

    def test_drift_between_release_and_install_does_not_run_the_installer(self):
        site = self.signed()

        def lose_window(state):
            site.window.rename(site.root / "ours")
            site.window.mkdir()

        site.release_window = lose_window
        with self.assertRaises(transition.Refused):
            transition.rollback(site, site.baseline)
        self.assertNotIn("install_login", site.steps)
        self.assertTrue(site.window.exists())

    def test_missing_empty_or_replaced_key_between_locks_blocks_reinstall(self):
        for drift in ("empty", "absent", "replaced"):
            site = self.signed()
            release = site.release_window

            def change(state):
                release(state)
                if drift == "empty":
                    site.key.write_bytes(b"")
                else:
                    site.key.rename(site.root / "saved")
                    if drift == "replaced":
                        site.key.write_bytes(bytes(48))
                        site.key.chmod(0o600)

            site.release_window = change
            with self.subTest(drift=drift), self.assertRaises((transition.Refused, FileNotFoundError)):
                transition.rollback(site, site.baseline)
            self.assertTrue(site.control.is_dir())
            self.assertEqual(site.route.read_text(), "off")
            self.assertNotIn("install_login", site.steps)
            self.assertNotIn("publish", site.steps)

    def test_drift_during_installation_cannot_reopen_the_route(self):
        for drift in ("key", "clients"):
            site = self.signed()
            install = site.install_login

            def change(state):
                install(state)
                if drift == "key":
                    site.key.rename(site.root / "original")
                    site.key.write_bytes(bytes(48))
                    site.key.chmod(0o600)
                else:
                    site.inputs = "9" * 64

            site.install_login = change
            with self.subTest(drift=drift), self.assertRaises(transition.Refused):
                transition.rollback(site, site.baseline)
            self.assertIn("install_login", site.steps)
            self.assertNotIn("publish", site.steps)
            self.assertEqual(site.route.read_text(), "off")
            self.assertTrue(site.control.is_dir())

    def test_authentication_or_skipped_monitor_proof_prevents_publication(self):
        for check in ("verify_local", "verify_monitor"):
            site = Site(self)
            setattr(site, check, lambda state: False)
            with self.assertRaises(transition.Refused):
                transition.adopt(site, site.baseline)
            self.assertEqual(site.route.read_text(), "off")
            self.assertNotIn("publish", site.steps)

    def test_stale_or_unknown_proof_and_changed_owner_block_publication(self):
        for obtain in (lambda: None, lambda: (1, 42, 85, 133),
                       lambda: (transition.stamp_ns(), True, 2**43, 133),
                       lambda: (transition.stamp_ns(), 42, 2**43 + 1, 133),
                       lambda: (transition.stamp_ns(), 42, 2**43, 134)):
            site = Site(self)
            site.verify_monitor = lambda state: obtain()
            with self.assertRaises(transition.Refused):
                transition.adopt(site, site.baseline)
            self.assertEqual(site.route.read_text(), "off")
            self.assertNotIn("publish", site.steps)

    def test_owner_changes_during_endpoint_check_withdraws_only_our_route(self):
        site = self.signed()
        site.verify_endpoint = lambda state: (transition.stamp_ns(), 43, 2**43, 133)
        with self.assertRaises(transition.Refused):
            transition.rollback(site, site.baseline)
        self.assertEqual(site.route.read_text(), "off")
        self.assertEqual(site.observe().roles, transition.LOGIN)

    def test_unknown_publication_never_overwrites_a_foreign_route(self):
        site = Site(self)

        def wrong(state, route, owner):
            site.route.write_text("c" * 16)

        site.publish = wrong
        with self.assertRaises(transition.WithdrawalUnconfirmed):
            transition.adopt(site, site.baseline)
        self.assertEqual(site.route.read_text(), "c" * 16)
        self.assertEqual(site.observe().roles, transition.SIGNED)

    def test_lost_authority_after_publication_leaves_reservation_for_recovery(self):
        site = Site(self)

        def uncertain(state):
            site.admin.rename(site.root / "ours")
            site.admin.mkdir()
            raise InterruptedError

        site.verify_endpoint = uncertain
        with self.assertRaises(transition.WithdrawalUnconfirmed):
            transition.adopt(site, site.baseline)
        self.assertEqual(site.route.read_text(), site.baseline.session)
        self.assertEqual(site.observe().roles, transition.SIGNED)
        self.assertNotEqual(site.observe().admin, site.baseline.original.admin)

    def test_reused_generation_is_refused_before_returning_the_window(self):
        site = self.signed()
        site.baseline = replace(site.baseline, original=replace(site.baseline.original, mode="d" * 32))
        with patch.object(transition.secrets, "token_hex", return_value=site.baseline.original.mode), \
                self.assertRaises(transition.Refused):
            transition.rollback(site, site.baseline)
        self.assertTrue(site.control.is_dir())
        self.assertEqual(site.observe().mode, "hold")
        self.assertTrue(site.window.is_dir())
        self.assertNotIn("restore_mode", site.steps)

    def test_inexact_claims(self):
        original = Site(self).baseline.original
        for invalid in (dict(window=None), dict(admin=(True, 1)), dict(window=original.admin),
                        dict(roles=set(transition.LOGIN)), dict(mode=None), dict(route=None),
                        dict(key=(1, *original.key[1:])), dict(key=(*original.key[:-1], 0o644)), dict(inputs="")):
            with self.assertRaises(transition.Refused):
                replace(original, **invalid)
        for invalid in (replace(original, window=()), replace(original, roles=transition.SIGNED),
                        replace(original, mode="hold"), replace(original, route="off")):
            with self.assertRaises(transition.Refused):
                transition.Baseline(invalid, "f" * 16)


if __name__ == "__main__":
    unittest.main()
