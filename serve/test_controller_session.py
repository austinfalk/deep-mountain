"""Exercise the two session roles with synthetic identities and a private fixture home."""
from contextlib import ExitStack, nullcontext
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app_reservation
from controller_protocol import Grant, Identity, Refused
import controller_session as session
import service


TRIAL = Grant("1"*32, "2"*32, "3"*64, "4"*32, Identity(11, 12, 13),
              Identity(21, 22, 22), 19, app_reservation.PORT)
LIVE = replace(TRIAL, port=service.PORT)
NEXT = replace(TRIAL, nonce="5"*32)


class Decisions(unittest.TestCase):
    def setUp(self):
        self.consume = session.Decisions().consume

    def refused(self, grant):
        with self.assertRaises(Refused), self.consume(grant):
            self.fail("unexpected authorization")

    def test_exclusive_then_reusable_with_a_fresh_nonce(self):
        with self.consume(TRIAL):
            self.refused(NEXT)
        with self.consume(replace(NEXT, nonce="7"*32, catalog_only=True)):
            pass
        self.refused(replace(NEXT, catalog_only=True))
        self.refused(replace(TRIAL, catalog_only=True))
        self.refused(replace(TRIAL, nonce="6"*32))

    def test_new_nonce_cannot_change_session_identity(self):
        for change in (dict(boot="a"*32), dict(enrollment="b"*32), dict(release="c"*64),
                       dict(issuer=replace(TRIAL.issuer, pid=31)), dict(holder=replace(TRIAL.holder, pid=32)),
                       dict(listener=20), dict(port=service.PORT)):
            with self.subTest(field=next(iter(change))):
                consume = session.Decisions().consume
                with consume(TRIAL):
                    pass
                with self.assertRaises(Refused), consume(replace(NEXT, **change)):
                    self.fail("changed identity")

    def test_interruption_fences_even_a_fresh_nonce(self):
        with self.assertRaises(KeyboardInterrupt), self.consume(TRIAL):
            raise KeyboardInterrupt
        self.refused(NEXT)


class Credentials(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(Path, "home", return_value=home))
        stack.enter_context(patch.object(session.protocol, "_self", return_value=LIVE.issuer))
        # Only intercept this module's I/O, never the ACL inspector's subprocess.
        self.io = stack.enter_context(patch.object(session, "os", wraps=os, O_RDONLY=os.O_RDONLY,
                                                  O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK))
        self.path = service.paths(home)["key_file"]
        self.path.parent.parent.mkdir(mode=0o700)
        self.path.parent.mkdir(mode=0o700)
        self.path.write_bytes(b"fixture-value\n")
        self.path.chmod(0o600)
        st = self.path.stat()
        self.expected = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, 0o600)
        self.source = session.LoginKey(self.expected)

    def test_role_and_purpose_checked_before_lookup(self):
        trial = session.Rehearsal()
        self.assertEqual(trial(TRIAL), trial(NEXT))
        with self.assertRaises(Refused):
            trial(LIVE)
        with self.assertRaises(Refused):
            self.source(TRIAL)
        with self.assertRaises(Refused):
            self.source(replace(LIVE, issuer=replace(LIVE.issuer, pid=31)))
        self.io.open.assert_not_called()
        self.assertEqual(self.source(LIVE), "fixture-value")

    def test_every_reviewed_field_is_required_before_reading(self):
        for index in range(len(self.expected)):
            metadata = list(self.expected)
            metadata[index] += 1
            with self.subTest(index=index), self.assertRaises(Refused):
                session.LoginKey(metadata)(LIVE)
        self.io.open.assert_not_called()

    def test_widened_directory_and_linked_or_missing_key(self):
        self.path.parent.chmod(0o750)
        with self.assertRaises(Refused):
            self.source(LIVE)
        self.path.parent.chmod(0o700)
        os.link(self.path, self.path.with_name("other"))
        with self.assertRaises(Refused):
            self.source(LIVE)
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.source(LIVE)
        self.assertFalse(self.path.exists())

    def test_parent_swapped_only_during_open_never_reads_wrong_inode(self):
        other = self.path.parent.with_name("other")
        other.mkdir(mode=0o700)
        copy = other / self.path.name
        copy.write_bytes(self.path.read_bytes())
        copy.chmod(0o600)
        os.utime(copy, ns=(self.expected[2], self.expected[2]))

        def swap(path, flags):
            original = path.parent.rename(path.parent.with_name("original"))
            other.rename(path.parent)
            try:
                return os.open(path, flags)
            finally:
                path.parent.rename(other)
                original.rename(path.parent)

        self.io.open.side_effect = swap
        with self.assertRaises(Refused):
            self.source(LIVE)
        self.io.read.assert_not_called()
        self.io.close.assert_called_once()

    def test_parent_redirected_to_same_inode_during_read(self):
        def redirect(fd, size):
            parent = self.path.parent
            original = parent.rename(parent.with_name("original"))
            parent.symlink_to(original, target_is_directory=True)
            return os.read(fd, size)

        self.io.read.side_effect = redirect
        with self.assertRaises(Refused):
            self.source(LIVE)
        self.io.close.assert_called_once()

    def test_short_read_or_invalid_bearer_never_returns_a_token(self):
        for raw in (b"short", b"fixture value\n"):
            self.io.read.return_value = raw
            with self.assertRaises(Refused):
                self.source(LIVE)

    def test_descriptor_change_during_read_even_if_path_looks_unchanged(self):
        before = self.path.stat()
        after = SimpleNamespace(**{k: getattr(before, k) for k in dir(before) if k.startswith("st_")})
        after.st_ctime_ns += 1
        self.io.fstat.side_effect = [before, after]
        with self.assertRaises(Refused):
            self.source(LIVE)
        self.io.read.assert_called_once()
        self.io.close.assert_called_once()


class Admission(unittest.TestCase):
    def test_living_issuer_thread_cannot_outlast_an_expired_renewal(self):
        exchange = session._Exchange(None, None, None, None, 1, threading.Lock())
        exchange.thread = threading.current_thread()
        exchange._renewed(10)
        exchange._armed(31)
        with patch.object(session.time, "monotonic", side_effect=[9, 10]):
            exchange.current()
            with self.assertRaises(Refused):
                exchange.current()

    def test_wrong_provider_or_purpose_never_starts_exchange(self):
        real = session.LoginKey((1, 2, 3, 4, 0o600))
        trial = session.Rehearsal()
        for grant, source in ((LIVE, trial), (TRIAL, real), (replace(TRIAL, catalog_only=True), trial)):
            with self.subTest(port=grant.port), self.assertRaises(Refused), session.login(
                    nullcontext(), session.Decisions(), grant, {}, None, source, None, spawn_lock=threading.Lock()):
                self.fail("unexpected credential exchange")

    def test_holder_requires_launchd_parent_and_full_grant(self):
        with patch.object(session.controller_worker, "worker") as worker:
            for parent, grant in ((42, TRIAL), (1, replace(TRIAL, catalog_only=True))):
                with patch.object(os, "getppid", return_value=parent), self.assertRaises(Refused):
                    session.hold(nullcontext(), session.Decisions(), grant, None, inspector=None,
                                 gate=None, listener=None, settings=None, app=None, plan=None, home=None,
                                 directory=None, opened=None)
            worker.assert_not_called()

    def test_issuer_loss_during_review_blocks_the_first_health_check(self):
        release = threading.Event()

        def issue(channel, attempt, confirm_reader, source, armed, stop, **kwargs):
            self.issuer = threading.current_thread()
            kwargs["renewed"](session.time.monotonic() + 5)
            armed(31)
            release.wait(3)  # Unplanned return without a stop request.

        def review(grant, pid, connected):
            release.set()
            self.issuer.join(3)
            self.assertFalse(self.issuer.is_alive())

        with tempfile.TemporaryDirectory() as home, patch.object(session.protocol, "issue", side_effect=issue), \
                patch.object(session.controller_health, "verify") as health:
            with self.assertRaises(Refused), session.login(
                    nullcontext(), session.Decisions(), TRIAL, {}, lambda *_: None,
                    session.Rehearsal(), review, spawn_lock=threading.Lock(), startup=3):
                self.fail("failed issuer authorized a worker")
            self.assertTrue(release.is_set())
            health.assert_not_called()


if __name__ == "__main__":
    unittest.main()
