"""Exercise the supervisor's crash marker in private disposable directories."""
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import controller_guard as guard
from controller_protocol import Refused


BOOT = "a" * 32
RECORD = b"1 " + BOOT.encode() + b"\n"


def stamp(path):
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


class CrashMarker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name).resolve()
        self.directory = self.parent / "state"
        self.directory.mkdir(mode=0o700)
        self.active = self.directory / "active"
        self.retired = Mock(return_value=None)

    def interrupt(self):
        with self.assertRaises(InterruptedError), guard.claim(self.directory, BOOT, self.retired):
            raise InterruptedError
        self.retired.assert_not_called()
        return stamp(self.active)

    def test_attempt_is_checked_before_claim_and_again_at_retirement(self):
        for invalid in ("", "abcd1234\n", "a" * 32, "A" * 8, 12345678):
            with self.subTest(invalid=invalid), self.assertRaises(Refused), \
                    guard.claim(self.directory, BOOT, self.retired, attempt=invalid):
                self.fail("accepted invalid attempt")
        self.assertFalse(self.active.exists())
        with self.assertRaises(InterruptedError), guard.claim(self.directory, BOOT, self.retired,
                                                             attempt="abcd1234") as check:
            check()
            raise InterruptedError
        self.assertEqual(self.active.read_bytes(), b"2 " + BOOT.encode() + b" abcd1234\n")
        before = stamp(self.active)
        for attempt in (None, "abcd1235", "Abcd1234"):
            with self.subTest(attempt=attempt), self.assertRaises(Refused):
                guard.reconcile(self.directory, BOOT, before, self.retired, attempt=attempt)
            self.assertEqual(stamp(self.active), before)
        self.retired.assert_not_called()
        guard.reconcile(self.directory, BOOT, before, self.retired, attempt="abcd1234")
        self.retired.assert_called_once_with()
        self.assertFalse(self.active.exists())

    def test_claim_serializes_until_retirement_and_expires_its_check(self):
        def verify():
            self.assertEqual(self.active.read_bytes(), RECORD)
            with self.assertRaises(FileExistsError), guard.claim(self.directory, BOOT, self.retired):
                self.fail("reentered during retirement")

        self.retired.side_effect = verify
        with guard.claim(self.directory, BOOT, self.retired) as check:
            check()
            self.retired.assert_not_called()
            with self.assertRaises(BlockingIOError):
                guard.reconcile(self.directory, BOOT, stamp(self.active), self.retired)
        self.retired.assert_called_once_with()
        self.assertFalse(self.active.exists())
        with self.assertRaises((Refused, OSError)):
            check()

    @unittest.skipIf(os.getuid() == 0 or os.geteuid() == 0, "requires a non-root test child")
    def test_abrupt_process_exit_preserves_only_boot_record_until_fresh_review(self):
        script = """
import os, sys
sys.path.insert(0, sys.argv[1])
from controller_guard import claim
with claim(sys.argv[2], sys.argv[3], lambda: os._exit(91)) as check:
    check()
    os._exit(27)
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", script, str(Path(__file__).resolve().parent),
                                 str(self.directory), BOOT], cwd=self.parent, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 27)
        self.assertEqual(list(self.directory.iterdir()), [self.active])
        self.assertEqual(self.active.lstat().st_mode, stat.S_IFREG | 0o600)
        self.assertEqual(self.active.read_bytes(), RECORD)
        prior = stamp(self.active)
        for boot in (BOOT, "b" * 32):
            with self.assertRaises(FileExistsError), guard.claim(self.directory, boot, self.retired):
                self.fail("a crash silently authorized a replacement")
        self.retired.assert_not_called()
        guard.reconcile(self.directory, BOOT, prior, self.retired)
        self.retired.assert_called_once_with()
        with self.assertRaises(FileNotFoundError):
            guard.reconcile(self.directory, BOOT, prior, self.retired)
        with guard.claim(self.directory, BOOT, self.retired) as check:
            check()
        self.assertFalse(self.active.exists())

    def test_foreign_lock_and_wrong_incident_refuse_without_review(self):
        prior = self.interrupt()
        with self.active.open("rb") as foreign:
            fcntl.flock(foreign, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                guard.reconcile(self.directory, BOOT, prior, self.retired)
            with self.active.open("rb") as probe, self.assertRaises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for index in range(len(prior)):
            stale = prior[:index] + (prior[index] + 1,) + prior[index + 1:]
            with self.subTest(index=index), self.assertRaises(Refused):
                guard.reconcile(self.directory, BOOT, stale, self.retired)
        with self.assertRaises(Refused):
            guard.reconcile(self.directory, "b" * 32, prior, self.retired)
        self.retired.assert_not_called()
        self.assertEqual(stamp(self.active), prior)

    def test_failed_retirement_and_failed_recovery_leave_the_marker(self):
        self.retired.side_effect = TimeoutError
        with self.assertRaises(TimeoutError), guard.claim(self.directory, BOOT, self.retired):
            pass
        prior = stamp(self.active)
        self.retired.side_effect = None
        self.retired.return_value = False
        with self.assertRaises(Refused):
            guard.reconcile(self.directory, BOOT, prior, self.retired)
        self.assertEqual(stamp(self.active), prior)
        self.retired.return_value = None
        guard.reconcile(self.directory, BOOT, prior, self.retired)
        self.assertFalse(self.active.exists())

    def test_changed_record_during_review_preserves_both_files(self):
        prior = self.interrupt()
        moved = self.directory / "original"

        def swap():
            self.active.rename(moved)
            self.active.write_bytes(RECORD)
            self.active.chmod(0o600)

        with self.assertRaises(Refused):
            guard.reconcile(self.directory, BOOT, prior, swap)
        self.assertEqual(moved.read_bytes(), RECORD)
        self.assertEqual(self.active.read_bytes(), RECORD)
        with self.assertRaises(Refused):
            guard.reconcile(self.directory, BOOT, prior, self.retired)
        self.retired.assert_not_called()

    def test_redirected_or_replaced_directory(self):
        alias = self.parent / "alias"
        alias.symlink_to(self.directory)
        with self.assertRaises(Refused), guard.claim(alias, BOOT, self.retired):
            self.fail("accepted redirected state")
        with self.assertRaises(Refused), guard.claim(self.directory, BOOT, self.retired) as check:
            self.directory.rename(self.parent / "old")
            self.directory.mkdir(mode=0o700)
            self.active.write_bytes(b"another owner")
            check()
            self.fail("missed directory replacement")
        self.retired.assert_not_called()
        self.assertEqual(self.active.read_bytes(), b"another owner")
        self.assertEqual((self.parent / "old" / "active").read_bytes(), RECORD)

    def test_linked_or_widened_marker_never_cleared(self):
        self.interrupt()
        other = self.parent / "other"
        os.link(self.active, other)
        with self.assertRaises(Refused):
            guard.reconcile(self.directory, BOOT, stamp(self.active), self.retired)
        self.active.unlink()
        self.active.symlink_to(other)
        with self.assertRaises((Refused, OSError)):
            guard.reconcile(self.directory, BOOT, stamp(other), self.retired)
        self.assertTrue(self.active.is_symlink())
        self.active.unlink()
        other.rename(self.active)
        self.active.chmod(0o644)
        with self.assertRaises(Refused):
            guard.reconcile(self.directory, BOOT, stamp(self.active), self.retired)
        self.retired.assert_not_called()
        self.assertEqual(self.active.read_bytes(), RECORD)

    def test_malformed_boot_or_partial_record_cannot_authorize_recovery(self):
        for bad in (BOOT + "\n", "A" * 32, "0" * 31, "z" * 32, None):
            with self.subTest(boot=bad), self.assertRaises(Refused), guard.claim(self.directory, bad, self.retired):
                self.fail("invalid boot")
        self.assertFalse(self.active.exists())
        self.interrupt()
        for data in (b"", RECORD[:-1], RECORD + b"\0", RECORD.replace(b"1 ", b"0 ")):
            self.active.write_bytes(data)
            with self.subTest(data=data), self.assertRaises(Refused):
                guard.reconcile(self.directory, BOOT, stamp(self.active), self.retired)
            self.assertEqual(self.active.read_bytes(), data)
        self.retired.assert_not_called()

    def test_partial_write_or_failed_file_sync_cannot_publish_a_marker(self):
        for operation in ("write", "fsync"):
            with patch.object(os, operation, side_effect=OSError), self.assertRaises(OSError), \
                    guard.claim(self.directory, BOOT, self.retired, attempt="12345678"):
                self.fail("undurable marker")
            self.assertEqual(list(self.directory.iterdir()), [])
        self.retired.assert_not_called()

    def test_failed_directory_sync_never_enters_and_later_claims_stay_blocked(self):
        with patch.object(os, "fsync", side_effect=[None, OSError]), self.assertRaises(OSError), \
                guard.claim(self.directory, BOOT, self.retired):
            self.fail("undurable marker")
        self.assertEqual(self.active.read_bytes(), RECORD)
        with self.assertRaises(FileExistsError), guard.claim(self.directory, BOOT, self.retired):
            self.fail("overwrote a failed attempt")
        self.retired.assert_not_called()


if __name__ == "__main__":
    unittest.main()
