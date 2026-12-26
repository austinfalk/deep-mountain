"""Local catalog, verification and migration tests. No live packs, cache, network or GPU."""
import copy
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

import layout
import service

ROOT = service.ROOT
CHECK = service.recipe_check()
RELEASE = runpy.run_path(str(ROOT / "scripts/check-release.py"))


class LocalRecipes(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(service.SERVE_JSON.read_bytes())
        self.registry = json.loads(service.REGISTRY.read_bytes())
        self.entries = self.registry["recipes"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.paths = service.paths(self.home)

    def plan(self):
        build = self.paths["builds"] / self.catalog["build"] / "mlx-serve"
        build.parent.mkdir(parents=True)
        build.write_text("#!/bin/sh\necho mlx-serve stub\n")
        build.chmod(0o700)
        for spec in self.catalog["models"].values():
            pack = self.paths["models"] / spec["pack"]
            pack.mkdir(parents=True)
            (pack / "config.json").write_text("{}")
        with (patch.object(service, "sandbox_problem", return_value=None),
              patch.object(service, "ram_gb", return_value=None),
              patch.object(service, "fetch_recipe", side_effect=AssertionError("unexpected Git fetch"))):
            return service.plan(self.catalog, self.registry, self.home, list(self.catalog["models"]))

    def test_all_routes_and_installed_pins_work_without_a_git_cache(self):
        plan = self.plan()
        self.assertEqual(set(plan["models"]), set(self.catalog["models"]))
        self.assertEqual(set(plan["recipes"]), set(self.entries))
        for name, pin in self.entries.items():
            recipe, manifests = layout.recipe_inputs(None, name, pin)
            self.assertTrue(manifests["pack"])
            self.assertEqual(plan["recipes"][name]["launch_sha256"], CHECK.launch_sha256(recipe))
        self.assertFalse(self.paths["recipes"].exists())
        verify = lambda: service.pin_lines(plan, self.catalog, self.registry)
        self.assertTrue(all(line.startswith("ok") for line in verify()))
        plan["recipes"][next(iter(self.entries))] = {"repo": "org/old", "commit": "c" * 40}
        self.assertTrue(any(line.startswith("FAIL") for line in verify()))

    def test_login_and_generated_clients_keep_regular_qwen_as_default(self):
        plan = self.plan()
        default = "qwen4-35b-a3b"
        variant = "qwen4-35b-a3b-spellbreaker"
        self.assertEqual(service.selected_ids(self.catalog, self.home, []), [default])
        self.assertEqual(next(iter(plan["models"])), default)
        self.assertEqual(Path(plan["models"][default]["pack"]).name, "Qwen4-35B-A3B-8bit")
        self.assertEqual(Path(plan["models"][variant]["pack"]).name, "Qwen4-35B-A3B-Spellbreaker-8bit")
        command = service.argv(plan, self.paths)
        self.assertEqual(command[command.index("--model") + 1], str(self.paths["served"] / default))
        files = service.client_files(plan, "https://example.invalid")
        self.assertEqual(json.loads(files["pi-settings.json"])["defaultModel"], default)
        opencode = json.loads(files["opencode.json"])
        self.assertEqual(opencode["model"], "tailnet/" + default)
        self.assertIn(variant, opencode["providers"]["tailnet"]["models"])
        self.assertIn("OPENAI_MODEL=" + default, files["openai.env"].decode().splitlines())

    def test_local_release_pins_are_exact_and_include_the_engine(self):
        plan = self.plan()
        recipes = copy.deepcopy(plan["recipes"])
        for entry in recipes.values():
            del entry["pinned"]
        n = next(iter(recipes))
        engine = CHECK.local_inputs(n, self.entries[n])[0]["engine"]
        engine["patches_sha256"] = hashlib.sha256(b"".join(
            (ROOT / p["path"]).read_bytes() for p in engine["patches"])).hexdigest()
        rel = {"serve": self.catalog, "recipes": recipes, "engine": engine}
        self.assertFalse(RELEASE["check_recipes"](recipes))
        self.assertFalse(RELEASE["check_tree"](rel, self.catalog, self.registry))
        self.assertTrue(all(line.startswith("ok") for line in RELEASE["engine_lines"](rel, plan["recipes"], self.home)))
        bad = copy.deepcopy(rel)
        bad["engine"]["patches_sha256"] = "0" * 64
        self.assertTrue(RELEASE["check_tree"](bad, self.catalog, self.registry))
        recipes[n]["launch_sha256"] = "0" * 64
        self.assertTrue(RELEASE["check_tree"](rel, self.catalog, self.registry))
        recipes[n]["path"] = "../other"
        self.assertTrue(RELEASE["check_recipes"](recipes))

    def test_modified_or_redirected_inputs_fail_closed(self):
        for directory in ("patches", "recipes"):
            shutil.copytree(ROOT / directory, self.home / directory)
        name, entry = next(iter(self.entries.items()))
        base = self.home / entry["path"]
        recipe, _ = CHECK.local_inputs(name, entry, self.home)
        for target in (base / "recipe.json", base / recipe["weights"]["source"]["manifest"],
                       self.home / recipe["engine"]["patches"][0]["path"]):
            with self.subTest(file=target.name):
                data = target.read_bytes()
                target.write_bytes(data + b" ")
                with self.assertRaises(ValueError):
                    CHECK.local_inputs(name, entry, self.home)
                target.unlink()
                target.symlink_to(self.home / "other")
                with self.assertRaises(ValueError):
                    CHECK.local_inputs(name, entry, self.home)
                (self.home / "other").write_bytes(data)
                with self.assertRaises(ValueError):
                    CHECK.local_inputs(name, entry, self.home)
                target.unlink()
                (self.home / "other").rename(target)

    def test_frozen_inputs_match_their_index(self):
        for pin in self.entries.values():
            directory = ROOT / pin["path"] / "bench/frozen"
            index = json.loads((directory / "index.json").read_bytes())
            self.assertEqual(index, {str(f.relative_to(directory)): hashlib.sha256(f.read_bytes()).hexdigest()
                                     for f in directory.rglob("*.txt")})


if __name__ == "__main__":
    unittest.main()
