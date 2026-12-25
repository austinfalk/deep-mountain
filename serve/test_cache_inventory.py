"""Exercise the descriptor checks on disposable trees without changing accounts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cache_inventory as cache


class CacheInventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.uid, self.gid = os.getuid(), os.getgid()
        self.metal = self.root / cache.METAL
        self.markers = self.root / cache.MARKERS
        self.mark = self.markers / "0123456789abcdef.full"
        self.data = self.metal / "com.apple.metal" / "fixture" / "functions.data"
        self.metal.mkdir(mode=0o700)
        self.markers.mkdir(mode=0o700)
        self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)

    def inspect(self, phase="populated", count=1):
        return cache._inventory(self.fd, self.uid, self.gid, phase, count)

    def populate(self):
        self.mark.touch(mode=0o600)
        self.data.parent.mkdir(parents=True)
        self.data.write_bytes(b"shader")

    def test_exact_cache_path_and_service_identity(self):
        path = "/var/folders/ab/" + "z" * 30 + "/C"
        for raw in (path, path + "/", "/private" + path, "/private" + path + "/"):
            self.assertEqual(cache.canonical(raw), "/private" + path)
        for raw in (None, ".", path + "/../C", path + "//", path + "\n", path.lower(),
                    path[:-3] + "/C", path.replace("ab", "a."), path.replace("ab", "abc")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                cache.canonical(raw)
        with patch.object(cache.sys, "platform", "darwin"), patch.object(subprocess, "check_output") as query:
            with self.assertRaises(ValueError):
                cache.snapshot(path, self.uid + 1, self.gid, "warmup", 1)
            query.assert_not_called()
            query.return_value = path.replace("ab", "ac") + "\n"
            with self.assertRaises(ValueError):
                cache.snapshot(path, self.uid, self.gid, "warmup", 1)

    def test_parent_cannot_be_a_link_or_replaced_during_inspection(self):
        parent = self.root / "C"
        parent.symlink_to(self.metal)
        with self.assertRaises(ValueError), cache._entry(self.fd, "C", self.uid, mode=0o700):
            self.fail("opened a symlink")
        parent.unlink()
        parent.mkdir(mode=0o700)
        with self.assertRaises(ValueError), cache._entry(self.fd, "C", self.uid, mode=0o700):
            parent.rename(self.root / "old")
            parent.mkdir(mode=0o700)

    def test_reuse_preserves_identities_and_only_metal_may_change(self):
        if sys.platform == "darwin":
            cache._local_apfs(self.fd)
        before = self.inspect("warmup")
        self.assertFalse(before["markers"])
        self.populate()
        after = self.inspect()
        self.assertEqual(after["roots"], before["roots"])
        self.assertEqual(json.loads(json.dumps(after)), after)
        with self.assertRaises(ValueError):
            self.inspect("reuse")
        self.markers.chmod(0o750)
        self.mark.chmod(0o640)
        if self.uid:
            with self.assertRaises(ValueError):
                self.inspect("reuse")
        with patch.object(cache, "_ADMIN", self.uid):
            self.assertEqual(self.inspect("reuse"), after)
            mtime = self.data.stat().st_mtime_ns
            self.data.write_bytes(b"change")
            os.utime(self.data, ns=(mtime, mtime))
            new = self.inspect("complete")
            self.assertNotEqual(new["metal"], after["metal"])
            self.assertEqual(new["markers"], after["markers"])
            os.utime(self.mark, (1, 1))
            self.assertNotEqual(self.inspect("complete")["markers"], after["markers"])
            self.data.unlink()
            with self.assertRaises(ValueError):
                self.inspect("complete")

    def test_phase_and_marker_constraints(self):
        self.populate()
        for phase, count in (("warmup", 1), ("other", 1), ("populated", 2),
                             ("populated", 0), ("populated", True)):
            with self.assertRaises(ValueError):
                self.inspect(phase, count)
        self.mark.rename(self.markers / "1234.full")
        with self.assertRaises(ValueError):
            self.inspect()
        (self.markers / "1234.full").rename(self.mark)
        self.mark.chmod(0o640)
        with self.assertRaises(ValueError):
            self.inspect()
        self.mark.chmod(0o600)
        self.mark.write_bytes(b"x")
        with self.assertRaises(ValueError):
            self.inspect()

    def test_reject_extra_marker_attributes(self):
        self.populate()
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-w", "fixture", "1", self.mark], check=True)
        else:
            os.setxattr(self.mark, "user.fixture", b"1")
        with self.assertRaises(ValueError):
            self.inspect()

    def test_reject_links_fifo_and_wrong_modes(self):
        self.populate()
        for leaf in (self.data, self.mark, self.metal, self.markers):
            with self.subTest(leaf=leaf):
                saved = self.root / "saved"
                leaf.rename(saved)
                leaf.symlink_to(saved)
                with self.assertRaises(ValueError):
                    self.inspect()
                leaf.unlink()
                if saved.is_file():
                    os.mkfifo(leaf)
                    with self.assertRaises(ValueError):
                        self.inspect()
                    leaf.unlink()
                    os.link(saved, leaf)
                    with self.assertRaises(ValueError):
                        self.inspect()
                    leaf.unlink()
                saved.rename(leaf)
                mode = leaf.stat().st_mode
                leaf.chmod(mode | 0o020)
                with self.assertRaises(ValueError):
                    self.inspect()
                leaf.chmod(mode)
        self.inspect()

    def test_reject_unexpected_or_oversize_metal_tree(self):
        self.populate()
        with patch.object(cache, "_MAX_ENTRIES", 2), self.assertRaises(ValueError):
            self.inspect()
        (self.metal / "other").mkdir()
        with self.assertRaises(ValueError):
            self.inspect()
        (self.metal / "other").rmdir()
        with self.data.open("wb") as f:
            f.truncate(2**30 + 1)
        with self.assertRaises(ValueError):
            self.inspect()

    def test_detect_replacement_during_read(self):
        self.populate()
        read = os.read

        def replace(fd, size):
            self.metal.rename(self.root / "original")
            self.metal.mkdir(mode=0o700)
            return read(fd, size)

        with patch.object(os, "read", replace), self.assertRaises(ValueError):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
