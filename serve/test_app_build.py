"""Offline checks for the opt-in App Sandbox engine build."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import app_build


class Candidate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "candidate"
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.recipes = sorted((app_build.ROOT / "recipes").glob("*/recipe.json"))
        self.recipe = self.recipes[0].parent

    def test_both_models_use_the_same_pinned_engine_plus_one_patch(self):
        engines = []
        for path in self.recipes:
            base = json.loads(path.read_bytes())["engine"]
            engine = app_build.candidate(path.parent)
            self.assertEqual(engine["patches"], [*base["patches"], app_build.PATCH])
            self.assertEqual(engine["commit"], "513700ca3f578a6a2d286e13109abe123c199a60")
            engines.append(engine)
        self.assertTrue(engines and all(e == engines[0] for e in engines))

    def test_rejects_changed_engine_or_patch(self):
        with patch.object(app_build, "BASE_SHA256", "0" * 64):
            with self.assertRaisesRegex(ValueError, "engine"):
                app_build.candidate(self.recipe)
        with patch.dict(app_build.PATCH, sha256="0" * 64):
            with self.assertRaisesRegex(ValueError, "patch"):
                app_build.candidate(self.recipe)

    def test_build_has_disposable_paths_and_keeps_the_machine_lock(self):
        engine = app_build.candidate(self.recipe)

        def run(command, *, cwd, env, check):
            self.assertTrue(check)
            self.assertEqual(command, ["sh", app_build.ROOT / "bench/build.sh"])
            self.assertEqual(env["HOME"], str(self.root))
            self.assertNotIn("GIT_DIR", env)
            self.assertEqual(Path(env["DEEP_MOUNTAIN_REPO"]), cwd)
            self.assertEqual(cwd.parent, self.root)
            recipe = json.loads((cwd / "recipe.json").read_bytes())
            self.assertEqual(recipe["engine"], engine)
            settings = json.loads((cwd / recipe["bench"]["settings"]).read_bytes())
            binary = Path(settings["bin"])
            self.assertEqual(binary.parent.parent, cwd)
            self.assertEqual(Path(settings["src"]).parent, cwd)
            self.assertFalse(self.out.exists())
            binary.parent.mkdir()
            binary.write_bytes(b"candidate")

        with patch.dict(os.environ, DEEP_MOUNTAIN_REPO="/other", GIT_DIR="/other"), \
                patch.object(app_build.subprocess, "run", side_effect=run):
            app_build.build(engine, self.out)
        self.assertEqual((self.out / "mlx-serve").read_bytes(), b"candidate")
        self.assertEqual(list(self.root.iterdir()), [self.out])

    def test_cannot_replace_an_empty_directory_created_during_the_build(self):
        def compete(command, *, cwd, env, check):
            binary = Path(json.loads((cwd / "settings.json").read_bytes())["bin"])
            binary.parent.mkdir()
            binary.write_bytes(b"candidate")
            self.out.mkdir()

        with patch.object(app_build.subprocess, "run", side_effect=compete):
            with self.assertRaises(FileExistsError):
                app_build.build(app_build.candidate(self.recipe), self.out)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.root.iterdir()), [self.out])

    def test_optional_build_log_survives_failed_build_and_never_overwrites(self):
        def fail(command, *, cwd, env, check):
            binary = Path(json.loads((cwd / "settings.json").read_bytes())["bin"])
            binary.parent.with_name(binary.parent.name + ".log").write_bytes(b"diagnostics")
            raise subprocess.CalledProcessError(1, "sh")

        engine = app_build.candidate(self.recipe)
        log = self.root / "record"
        with patch.object(app_build.subprocess, "run", side_effect=fail) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                app_build.build(engine, self.out, log)
            self.assertEqual(log.read_bytes(), b"diagnostics")
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                app_build.build(engine, self.out, log)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(list(self.root.iterdir()), [log])

    def test_no_replacement_or_partial_build(self):
        engine = app_build.candidate(self.recipe)
        with patch.object(app_build.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "sh")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                app_build.build(engine, self.out)
            self.assertEqual(list(self.root.iterdir()), [])
            self.out.mkdir()
            for target in (self.out, Path.home() / ".mlx-serve" / "builds" / "candidate"):
                with self.assertRaises(ValueError):
                    app_build.build(engine, target)
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
