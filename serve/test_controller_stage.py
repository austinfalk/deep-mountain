"""Exercise Darwin descriptor operations with disposable files and no privileged account."""
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

import controller_stage as stage


@unittest.skipUnless(sys.platform == "darwin" and os.getuid(), "unprivileged APFS fixture")
class Stage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.uid, self.gid = os.getuid(), os.getgid()
        self.addCleanup(self.make_writable)

    def make_writable(self):
        for folder, _, _ in os.walk(self.home):
            os.chmod(folder, 0o700)

    def test_payload_creation_never_replaces_or_follows(self):
        folder = self.home / "payload"
        stage.mkdir(folder, self.uid, self.gid, 0o750)
        stage.put(folder / "data", b"original", self.uid, self.gid, 0o440)
        with self.assertRaises(FileExistsError):
            stage.mkdir(folder, self.uid, self.gid, 0o700)
        with self.assertRaises(FileExistsError):
            stage.put(folder / "data", b"changed", self.uid, self.gid, 0o600)
        alias = self.home / "alias"
        alias.symlink_to(folder)
        with self.assertRaises(ValueError):
            stage.put(alias / "other", b"redirected", self.uid, self.gid, 0o600)
        self.assertEqual(folder.stat().st_mode, stat.S_IFDIR | 0o750)
        self.assertEqual((folder / "data").stat().st_mode, stat.S_IFREG | 0o440)
        self.assertEqual((folder / "data").read_bytes(), b"original")
        self.assertFalse((folder / "other").exists())

    def test_receipt_drives_apfs_copy(self):
        src = self.home / ".deep-mountain-app/current/DeepMountain.app"
        main = stage.app_protected.MAIN
        pack = stage.app_protected.ASSETS + "models/demo/config.json"
        alias = stage.app_protected.ASSETS + "served/demo"
        target = "../models/demo"
        files = {name: hashlib.sha256(name.encode()).hexdigest() for name in (main, pack)}
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        for name in files:
            (src / name).parent.mkdir(parents=True)
            (src / name).write_bytes(name.encode())
            (src / name).chmod(0o700 if name == main else 0o400)
        (src / alias).parent.mkdir()
        (src / alias).symlink_to(target)
        for folder, _, _ in os.walk(src / stage.app_protected.ASSETS):
            os.chmod(folder, 0o500)

        def copy(slot):
            app = self.home / slot / src.name
            app.parent.mkdir()
            # Substitute the owner only in this staging process. The independent
            # protected-tree verifier has separate tests for real root metadata.
            with patch.object(stage, "_ROOT", self.uid), patch.object(stage.app_protected, "_physical"), \
                    patch.object(stage.app_protected, "inventory", return_value=(files, {alias: target})):
                stage.copy_bundle(src, app, {}, self.uid, self.gid, self.gid)
            return app

        app = copy("new")
        self.assertEqual(app.stat().st_mode, stat.S_IFDIR | 0o550)
        self.assertEqual((app / main).stat().st_mode, stat.S_IFREG | 0o550)
        self.assertEqual((app / pack).stat().st_mode, stat.S_IFREG | 0o440)
        self.assertEqual((app / alias).lstat().st_mode, stat.S_IFLNK | 0o750)
        self.assertEqual(os.readlink(app / alias), target)
        self.assertEqual((app / alias / "config.json").read_bytes(), pack.encode())
        self.assertFalse((src / pack).samefile(app / pack))
        (src / main).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "receipt"):
            copy("mismatch")
        self.assertEqual((app / main).read_bytes(), main.encode())
        (src / main).unlink()
        (src / main).symlink_to(src / pack)
        with self.assertRaises(ValueError):
            copy("linked")


if __name__ == "__main__":
    unittest.main()
