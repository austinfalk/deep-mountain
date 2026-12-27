"""Local release patch replay. Every source checkout has a deliberately dirty working tree."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("upstream", Path(__file__).with_name("check-upstream.py"))
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def commit(repo):
    up.git(repo, "init", "-q", "--template=", "--object-format=sha1")
    up.git(repo, "add", ".")
    up.git(repo, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
           "commit", "-qm", "fixture")
    return up.git(repo, "rev-parse", "HEAD").decode().strip()


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source tree"
        self.source.mkdir()
        (self.source / "text").write_text("one\n")
        self.at = commit(self.source)
        (self.source / "text").write_text("staged\n")
        up.git(self.source, "add", "text")
        (self.source / "text").write_text("local\n")
        self.files = [("patches/first.patch", b"--- a/text\n+++ b/text\n@@ -1 +1 @@\n-one\n+two\n"),
                      ("patches/next.patch", b"--- a/text\n+++ b/text\n@@ -1 +1 @@\n-two\n+three\n")]
        self.engine = dict(commit=self.at, patches=[dict(path=n, sha256=sha(data)) for n, data in self.files])
        self.rel = dict(engine=dict(self.engine, patches_sha256=sha(b"".join(d for n, d in self.files)),
                                    binary_sha256="0" * 64), recipes={})

    def add_recipe(self, model, damaged=False):
        path = self.root / model
        (path / "patches").mkdir(parents=True)
        r = dict(model=model, engine=self.engine)
        r["launch_sha256"] = up.release.CR.launch_sha256(r)
        (path / "recipe.json").write_text(json.dumps(r))
        for n, data in self.files:
            (path / n).write_bytes(b"bad" if damaged else data)
        self.rel["recipes"][model] = dict(repo="owner/" + model, commit=commit(path), launch_sha256=r["launch_sha256"])
        (path / "recipe.json").write_text("working copy")

    def test_replay_reads_the_pin_and_changes_neither_source_nor_index(self):
        self.add_recipe("a")
        self.add_recipe("b")
        files = up.patches(self.rel, self.root)
        self.assertEqual(files, self.files)
        before = up.git(self.source, "count-objects")
        with patch.dict(os.environ, GIT_INDEX_FILE=str(self.source / ".git/index")):
            up.replay(self.source, self.at, files)
            with self.assertRaisesRegex(ValueError, "next.patch"):
                up.replay(self.source, self.at, files[::-1])
        self.assertEqual(up.git(self.source, "count-objects"), before)
        self.assertEqual(up.git(self.source, "show", ":text"), b"staged\n")
        self.assertEqual((self.source / "text").read_text(), "local\n")

    def test_every_recipe_is_checked_and_bytes_have_a_combined_digest(self):
        self.add_recipe("a")
        self.rel["engine"]["patches_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "combined patch digest"):
            up.patches(self.rel, self.root)
        self.rel["engine"]["patches_sha256"] = sha(b"".join(d for n, d in self.files))
        self.add_recipe("b", damaged=True)
        with self.assertRaisesRegex(ValueError, "b: patches/first.patch digest"):
            up.patches(self.rel, self.root)

    def test_signed_replay_includes_the_service_patch_in_the_digest(self):
        app = json.loads((up.release.ROOT / "docs/app-candidate.json").read_bytes())
        files = up.signed_patches(app)
        self.assertEqual(files[-1][0], "serve/patches/reserved-fds.patch")
        app["engine"]["patches_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "patch digest"):
            up.signed_patches(app)

    def test_wrong_pin_wrong_model_and_missing_objects(self):
        self.add_recipe("a")
        self.rel["recipes"]["wrong"] = self.rel["recipes"].pop("a")
        with self.assertRaisesRegex(ValueError, "model or engine"):
            up.patches(self.rel, self.root)
        self.rel["recipes"]["wrong"]["commit"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "cannot read"):
            up.patches(self.rel, self.root)
        with self.assertRaisesRegex(ValueError, "full engine commit"):
            up.replay(self.source, "HEAD", self.files)
        with self.assertRaisesRegex(ValueError, "cannot stage"):
            up.replay(self.source, "0" * 40, self.files)


if __name__ == "__main__":
    unittest.main()
