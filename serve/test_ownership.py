"""Exercise admission with disposable directories and synthetic launchd replies."""
import os, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

import ownership as guard

TOKEN = "a" * 32
LOGIN = f"1 login {TOKEN}\n"


def absent(args, **kwargs):
    label = args[-1].split("/")[1]
    error = f'Bad request.\nCould not find service "{label}" in domain for system\n'
    return subprocess.CompletedProcess(args, 113, b"", error.encode())


class Admission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.control = self.root / guard.DIRECTORY
        self.mode = self.control / "mode"
        self.root.chmod(0o755)
        for target, attr, value in [(guard, "ROOT", (os.getuid(), os.getgid())),
                                    (guard.sys, "platform", "darwin")]:
            self.replace(patch.object(target, attr, value))
        self.replace(patch.dict(os.environ))
        os.environ.pop("DM_LOGIN_GENERATION", None)
        self.replace(patch.object(guard, "parent_dir",
                                  lambda stack, _: guard.directory(stack, None, str(self.root))))
        self.run_job = self.replace(patch.object(guard.subprocess, "run", side_effect=absent))

    def replace(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def enroll(self):
        self.control.mkdir()
        self.control.chmod(0o755)
        self.mode.write_text(LOGIN)
        self.mode.chmod(0o444)

    def refused(self):
        with self.assertRaises(guard.Hold):
            guard.current()

    def test_legacy_requires_all_jobs_absent_and_no_plist_even_a_dangling_link(self):
        self.assertEqual(guard.current(), "legacy")
        self.assertEqual([call.args[0][-1] for call in self.run_job.call_args_list],
                         ["system/" + label for label in guard.LABELS])
        for name in guard.LABELS:
            file = self.root / (name + ".plist")
            file.symlink_to("missing")
            self.refused()
            file.unlink()

    def test_login_record_binds_the_generation_and_missing_record_is_a_hold(self):
        self.enroll()
        self.assertEqual(guard.current(TOKEN), TOKEN)
        with self.assertRaises(guard.Hold):
            guard.current("legacy")
        for stale in ("legacy", "", "b" * 32):
            with patch.dict(os.environ, DM_LOGIN_GENERATION=stale):
                self.refused()
        self.mode.unlink()
        self.refused()

    def test_unreadable_ancestors_do_not_count_as_absence(self):
        for error in (FileNotFoundError(), PermissionError(), OSError()):
            with patch.object(guard, "parent_dir", side_effect=error):
                self.refused()

    def test_malformed_and_non_login_modes(self):
        self.enroll()
        for record in ("", LOGIN * 2, LOGIN.upper(), LOGIN[:-1], LOGIN + "x", LOGIN.replace("1 ", "2 "),
                       *(LOGIN.replace("login", state) for state in ("system", "pending", "maintenance", "other"))):
            self.mode.unlink()
            self.mode.write_text(record)
            self.mode.chmod(0o444)
            self.refused()

    def test_identity_permissions_and_links(self):
        self.enroll()
        with patch.object(guard, "ROOT", (-1, -1)):
            self.refused()
        self.control.chmod(0o775)
        self.refused()
        self.control.chmod(0o755)
        self.mode.chmod(0o644)
        self.refused()
        self.mode.chmod(0o444)
        other = self.root / "other"
        os.link(self.mode, other)
        self.refused()
        self.mode.unlink()
        self.mode.symlink_to(other)
        self.refused()
        self.mode.unlink()
        os.mkfifo(self.mode)
        self.refused()
        self.mode.unlink()
        self.control.rmdir()
        self.control.symlink_to(self.root)
        self.refused()

    def test_job_without_pid_and_ambiguous_evidence(self):
        self.run_job.side_effect = None
        error = absent(["system/" + guard.LABELS[0]]).stderr
        for code, out, err in [(0, b"waiting", b""), (113, b"waiting", error), (5, b"", error),
                               (113, b"", b""), (113, b"", error.replace(b"system", b"gui")),
                               (113, b"", error + b"denied"), (113, b"", error.replace(b"mlx", b"other"))]:
            self.run_job.return_value = subprocess.CompletedProcess([], code, out, err)
            self.refused()
        self.run_job.side_effect = subprocess.TimeoutExpired("launchctl", 3)
        self.refused()

    def test_enrollment_and_replacement_during_job_lookup(self):
        def switch(args, **kwargs):
            if args[-1].endswith(guard.LABELS[-1]):
                if self.control.exists():
                    new = self.root / "new"
                    new.write_text(LOGIN)
                    new.chmod(0o444)
                    new.replace(self.mode)
                else:
                    self.enroll()
            return absent(args)
        self.run_job.side_effect = switch
        self.refused()
        self.refused()


if __name__ == "__main__":
    unittest.main()
