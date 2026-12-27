"""Offline scratch-pack assembly with the real pinned recipes and tiny files."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import app_assets
import app_build
import model_source
import prepare_models
import service
import spellbreaker


class Prepare(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home, self.cache = self.root / "home", self.root / "cache"
        self.home.mkdir(mode=0o700)
        self.cache.mkdir(mode=0o700)
        self.catalog = json.loads(service.SERVE_JSON.read_bytes())
        self.default = self.catalog["app_default"]
        self.models = self.home / ".mlx-serve/models"
        if sys.platform != "darwin":
            clone = patch.object(app_assets, "_clonefile", shutil.copyfile)
            clone.start()
            self.addCleanup(clone.stop)

    def pack(self, model):
        return self.models / self.catalog["models"][model]["pack"]

    def download(self, spec, manifest, dest):
        self.assertEqual(dest.parent, self.cache)
        self.assertEqual(dest.name, hashlib.sha256(manifest).hexdigest())
        dest.mkdir()
        (dest / "config.json").write_bytes(b"original")

    def edit(self, pack, recipe, fetch):
        self.assertIs(fetch, model_source.fetch)
        self.assertEqual(pack, self.pack(recipe + "-spellbreaker"))
        (pack / "config.json").write_bytes(b"edited")

    def test_default_only_uses_the_pinned_pack_and_edits_a_clone(self):
        with patch.object(model_source, "download", side_effect=self.download) as download, \
                patch.object(spellbreaker, "apply", side_effect=self.edit):
            for ids in ([], ["inkling-2-mini"], [self.default] * 2):
                with self.assertRaises(ValueError):
                    prepare_models.prepare(self.home, self.cache, ids)
            download.assert_not_called()
            prepare_models.prepare(self.home, self.cache, [self.default])
            download.assert_called_once()
            spec, _, source = download.call_args.args
            self.assertEqual(spec["manifest"], "config/model-pack.sha256")
            self.assertEqual((source / "config.json").read_bytes(), b"original")
            self.assertEqual(list(self.models.parent.iterdir()), [self.models])
            self.assertEqual(list(self.models.iterdir()), [self.pack(self.default)])
            self.assertEqual((self.pack(self.default) / "config.json").read_bytes(), b"edited")
            with self.assertRaises(ValueError):
                prepare_models.prepare(self.home, self.cache, [self.default])

    def test_variants_share_conversion_and_drafter_but_edit_independently(self):
        script = self.root / "converter.py"
        engine = app_build.candidate(service.ROOT / "recipes/inkling-2-mini")

        def build(command, *, cwd, **kwargs):
            (cwd / app_build.VERSION).mkdir()

        with patch.object(app_build, "subprocess") as builder:
            builder.run.side_effect = build
            builder.check_output.return_value = b"fixture"
            converter = app_build.build(engine, self.root / "engine", converter=script)
            self.assertEqual(builder.check_output.call_args.args[0][-1],
                             engine["commit"] + ":tests/convert_inkling2.py")
            self.assertEqual(converter, (script, hashlib.sha256(b"fixture").hexdigest()))

        def run(command, *, cwd, env, check, umask):
            self.assertEqual(env["HOME"], str(cwd))
            self.assertNotIn("PYTHONPATH", env)
            self.assertEqual(command[1], "-I")
            if "--src" in command:
                self.assertEqual(command[2].read_bytes(), b"fixture")
                dest = command[-1]
                dest.mkdir()
                (dest / "config.json").write_bytes(b"original")

        with patch.object(model_source, "download", side_effect=self.download) as download, \
                patch.object(spellbreaker, "apply", side_effect=self.edit), \
                patch.object(shutil, "which", return_value="/python3.12"), \
                patch.object(prepare_models, "subprocess") as processes:
            processes.run.side_effect = run
            prepare_models.prepare(self.home, self.cache, list(self.catalog["models"]), converter)
            self.assertEqual(download.call_count, 3)
            self.assertEqual(processes.run.call_count, 3)
            self.assertIn("--require-hashes", processes.run.call_args_list[1].args[0])
            self.assertEqual(list(self.home.iterdir()), [self.models.parent])
            for model in self.catalog["models"]:
                expected = b"edited" if model.endswith("-spellbreaker") else b"original"
                self.assertEqual((self.pack(model) / "config.json").read_bytes(), expected)
            draft = self.pack("inkling-2-mini") / "drafter"
            self.assertTrue(draft.samefile(self.pack("inkling-2-mini-spellbreaker") / "drafter"))
            self.assertEqual(draft.resolve().parent, self.models.parent / "drafters")
            script.write_bytes(b"replaced")
            with self.assertRaisesRegex(ValueError, "digest"):
                prepare_models._convert(self.cache, self.root / "new", converter, self.root,
                                        {"converter": app_build.CONVERTER, "requirements": "req",
                                         "requirements_sha256": "0" * 64})
            self.assertEqual(processes.run.call_count, 3)


if __name__ == "__main__":
    unittest.main()
