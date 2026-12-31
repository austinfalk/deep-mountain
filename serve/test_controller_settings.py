"""Recover interrupted signed app settings in a disposable sandbox."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import app_bundle
import app_trial


class Settings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.data = self.home / "Library/Containers" / app_bundle.APP_ID / "Data"
        for part in (self.home / "Library", self.home / "Library/Containers", self.data.parent, self.data):
            part.mkdir(mode=0o700)
        self.path = self.data / ".mlx-serve/model-settings.json"
        self.expected = {"example": {"max_ops_per_buffer": 8}}
        self.raw = json.dumps(self.expected, sort_keys=True).encode()

    def clear(self):
        import controller_settings
        controller_settings.clear(self.home, self.raw, os.getuid())

    def create(self):
        self.path.parent.mkdir(mode=0o700)
        self.path.write_bytes(self.raw)
        self.path.chmod(0o600)

    def test_interrupted_holder_can_start_again(self):
        child = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import app_trial
with app_trial.model_settings(Path(sys.argv[2]), json.load(sys.stdin)) as check:
    check()
    os._exit(17)
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", child, Path(__file__).resolve().parent, self.data],
                                input=self.raw, cwd=self.home, timeout=10)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(self.path.read_bytes(), self.raw)
        with self.assertRaises(FileExistsError), app_trial.model_settings(self.data, self.expected):
            self.fail("unexpected second start")
        self.clear()
        self.clear()
        with app_trial.model_settings(self.data, self.expected) as check:
            check()
        self.assertFalse(self.path.exists())

    def test_missing_settings_do_not_create_directories(self):
        self.clear()
        self.assertFalse(self.path.parent.exists())

    def test_other_settings_and_unsafe_permissions_are_preserved(self):
        self.create()
        for body, mode, folder in ((self.raw + b" ", 0o600, 0o700), (b"x" * len(self.raw), 0o600, 0o700),
                                   (self.raw, 0o640, 0o700), (self.raw, 0o600, 0o770)):
            with self.subTest(mode=mode, folder=folder):
                self.path.write_bytes(body)
                self.path.chmod(mode)
                self.path.parent.chmod(folder)
                with self.assertRaises(ValueError):
                    self.clear()
                self.assertEqual(self.path.read_bytes(), body)

    def test_refuses_linked_file_or_redirected_directory(self):
        self.create()
        other = self.home / "other"
        os.link(self.path, other)
        with self.assertRaises(ValueError):
            self.clear()
        self.path.unlink()
        self.path.symlink_to(other)
        with self.assertRaises((OSError, ValueError)):
            self.clear()
        self.assertTrue(self.path.is_symlink())
        self.path.unlink()
        other.rename(self.path)
        self.path.parent.rename(other)
        self.path.parent.symlink_to(other)
        with self.assertRaises((OSError, ValueError)):
            self.clear()
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_replacement_during_read_is_preserved_even_with_identical_bytes(self):
        self.create()
        read = os.pread

        def replace(*args):
            self.path.rename(self.data / "original")
            self.path.write_bytes(self.raw)
            self.path.chmod(0o600)
            return read(*args)

        with patch.object(os, "pread", replace), self.assertRaises(ValueError):
            self.clear()
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual((self.data / "original").read_bytes(), self.raw)


if __name__ == "__main__":
    unittest.main()
