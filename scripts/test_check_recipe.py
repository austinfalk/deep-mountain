#!/usr/bin/env python3
"""Tests for scripts/check-recipe.py, on recipes in a temporary model repo.

  python3 scripts/test_check_recipe.py
"""
import copy, hashlib, importlib.util, io, json, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("check_recipe", HERE / "check-recipe.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

H40, H64 = "a" * 40, "b" * 64
PATCH = b"--- a/x\n+++ b/x\n"
PACK = b"abc  model.safetensors\n"


def recipe():
    r = {"schema": "deep-mountain/recipe/v1", "model": "inkling-2-mini", "variant": "uncensored-8bit",
         "machine": {"chip": "apple-m1-max", "memory_gb": 64},
         "engine": {"name": "mlx-serve", "git": "https://github.com/ddalcu/mlx-serve.git", "tag": "v26.12.2",
                    "commit": H40, "patches": [{"path": "patches/p.patch", "sha256": hashlib.sha256(PATCH).hexdigest()}],
                    "deps": {"zig": {"version": "0.17.0", "sha256": H64}, "libllama": {"sha256": H64}}},
         "weights": {"source": {"ref": f"thinkingmachines/Inkling-2-Mini@{H40}", "manifest": "config/source.sha256"},
                     "draft": {"ref": f"incoai/Inkling-2-Mini-DFlash2@{H40}", "manifest": "config/draft.sha256"},
                     "pack": {"id": "Inkling-2-Mini-Uncensored-8bit", "make": "scripts/merge.py",
                              "manifest": "config/pack.sha256",
                              "manifest_sha256": hashlib.sha256(PACK).hexdigest()}},
         "launch": {"args": {"--ctx-size": "262144", "--warmup-full": None}, "env": {"MLX_MAX_OPS_PER_BUFFER": "100"}},
         "needs": None,
         "bench": {"series": "inkling", "noise": "bench/noise.json", "settings": "bench/settings.json"},
         "evidence": {"release": "r6", "windows": ["w1"], "instrument": None, "kld": None, "gates": None,
                      "decision_card": "PR #1"},
         "withdrawn": None}
    r["launch_sha256"] = cr.launch_sha256(r)
    return r


class Recipe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        for f in ("config/source.sha256", "config/draft.sha256", "config/pack.sha256", "scripts/merge.py",
                  "bench/noise.json", "bench/settings.json"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("x\n")
        (self.repo / "config/pack.sha256").write_bytes(PACK)
        (self.repo / "patches").mkdir()
        (self.repo / "patches/p.patch").write_bytes(PATCH)

    def tearDown(self):
        self.tmp.cleanup()

    def fails(self, r, repo=True):
        return cr.check(r, self.repo if repo else None)

    def test_a_whole_recipe_passes(self):
        self.assertEqual(self.fails(recipe()), [])

    def test_the_hash_binds_engine_weights_and_launch_only(self):
        r = recipe()
        r["evidence"]["kld"] = "PASS"
        self.assertEqual(self.fails(r), [])  # evidence may grow under one launch
        for edit in (lambda r: r["launch"]["args"].update({"--kv-quant": "8"}),
                     lambda r: r["engine"].update({"tag": "v26.12.3"}),
                     lambda r: r["weights"]["source"].update({"ref": f"thinkingmachines/Inkling-2-Mini@{'c' * 40}"})):
            r = recipe()
            edit(r)
            self.assertTrue(any("launch_sha256" in f for f in self.fails(r)))

    def test_hash_is_canonical(self):
        r = recipe()
        shuffled = json.loads(json.dumps(r, indent=3, sort_keys=False))
        shuffled["launch"] = dict(reversed(list(shuffled["launch"].items())))
        self.assertEqual(cr.launch_sha256(shuffled), r["launch_sha256"])

    def test_weights_need_a_repo_at_a_commit(self):
        for ref in ("thinkingmachines/Inkling-2-Mini@main", "Inkling-2-Mini@" + H40, f"a/b@{H40[:12]}"):
            r = recipe()
            r["weights"]["source"]["ref"] = ref
            self.assertTrue(any("does not match" in f for f in self.fails(r)), ref)
        r = recipe()
        del r["weights"]["source"]["manifest"]
        self.assertIn("recipe.weights.source: lacks manifest", self.fails(r))

    def test_serve_owns_model_host_port_and_key(self):
        for flag in ("--model", "--model-dir", "--host", "--port", "--api-key", "--api-key-env", "--api-key-file",
                     "--reserved-fds"):
            r = recipe()
            r["launch"]["args"][flag] = "x"
            self.assertTrue(any("is not allowed" in f for f in self.fails(r)), flag)
        r = recipe()
        r["launch"]["args"]["--mtp-depth"] = "3"
        r["launch"]["env"]["MLX_KEYWORDS"] = "x"  # KEY as a word part only
        r["launch_sha256"] = cr.launch_sha256(r)
        self.assertEqual(self.fails(r), [])
        for name in ("MLX_SERVE_API_KEY", "HF_TOKEN", "SECRET"):
            r = recipe()
            r["launch"]["env"][name] = "x"
            self.assertTrue(any("is not allowed" in f for f in self.fails(r)), name)

    def test_no_personal_path_or_token(self):
        r = recipe()
        r["weights"]["pack"]["make"] = "/" + "Users/someone/merge.py"
        self.assertTrue(any("personal path" in f for f in self.fails(r)))
        r = recipe()
        r["evidence"]["kld"] = "hf_" + "A" * 34
        self.assertTrue(any("a token" in f for f in self.fails(r)))

    def test_withdrawn_needs_src_and_reason(self):
        r = recipe()
        r["withdrawn"] = {"src": "PR #9", "reason": "the gates failed on a second machine"}
        self.assertEqual(self.fails(r), [])
        r["withdrawn"] = {"src": "PR #9"}
        self.assertTrue(any("withdrawn" in f for f in self.fails(r)))

    def test_a_built_pack_has_a_manifest(self):
        r = recipe()
        del r["weights"]["pack"]["manifest"]
        self.assertTrue(any("weights.pack" in f for f in self.fails(r)))
        (self.repo / "config/pack.sha256").write_bytes(PACK + b"x")
        self.assertIn("weights.pack: config/pack.sha256 does not hash to its manifest_sha256", self.fails(recipe()))

    def test_patterns_match_the_whole_string(self):
        r = recipe()
        r["engine"]["commit"] += "\n"
        self.assertTrue(any("does not match" in f for f in self.fails(r)))
        r = recipe()
        r["launch"]["args"]["--model\n"] = "x"
        self.assertTrue(any("does not match" in f for f in self.fails(r)))

    def test_model_is_in_the_registry(self):
        r = recipe()
        r["model"] = "inklng"
        self.assertTrue(any("not in recipes.json" in f for f in self.fails(r)))

    def test_unknown_fields_and_schema_version(self):
        r = recipe()
        r["proof"] = []
        self.assertIn("recipe: unknown field proof", self.fails(r))
        r = recipe()
        r["schema"] = "deep-mountain/recipe/v2"
        self.assertTrue(any("must be 'deep-mountain/recipe/v1'" in f for f in self.fails(r)))

    def test_needs_are_measured(self):
        r = recipe()
        del r["needs"]
        self.assertIn("recipe: lacks needs", self.fails(r))  # null until measured, never left out
        r = recipe()
        r["needs"] = {"memory_gb": float("nan"), "disk_gb": 38, "measured": "x"}
        self.assertTrue(any("is not a number" in f for f in self.fails(r)))
        r = recipe()
        r["needs"] = {"memory_gb": 41.5, "disk_gb": 38, "measured": "memwatch of window w1"}
        self.assertEqual(self.fails(r), [])
        del r["needs"]["measured"]
        self.assertIn("recipe.needs: lacks measured", self.fails(r))

    def test_repo_files(self):
        r = recipe()
        (self.repo / "patches/p.patch").write_bytes(PATCH + b"x")
        (self.repo / "bench/noise.json").unlink()
        (self.repo / "bench/settings.json").unlink()
        f = self.fails(r)
        self.assertIn("engine.patches: patches/p.patch does not hash to its sha256", f)
        self.assertIn("bench/noise.json is not in the repo", f)
        self.assertIn("bench/settings.json is not in the repo", f)
        self.assertEqual(self.fails(r, repo=False), [])

    def test_bench_names_a_settings_file_in_the_repo(self):
        r = recipe()
        del r["bench"]["settings"]
        self.assertIn("recipe.bench: lacks settings", self.fails(r))
        for path in ("/etc/settings.json", "../settings.json", "bench/settings json"):
            r = recipe()
            r["bench"]["settings"] = path
            self.assertTrue(any("recipe.bench.settings" in f and "does not match" in f for f in self.fails(r)), path)
        r = recipe()
        r["bench"]["settings"] = "bench/other.json"
        self.assertEqual(r["launch_sha256"], cr.launch_sha256(r))  # the bench is not part of the launch
        self.assertEqual(self.fails(r), ["bench/other.json is not in the repo"])

    def test_cli(self):
        path = self.repo / "recipe.json"
        path.write_text(json.dumps(recipe()))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cr.main(["--repo", str(self.repo)]), 0)
            self.assertEqual(cr.main(["--hash", str(path)]), 0)
        self.assertEqual(out.getvalue().splitlines()[1], recipe()["launch_sha256"])
        path.write_text("[1]")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cr.main(["--repo", str(self.repo)]), 1)
        self.assertIn("a recipe is a JSON object", out.getvalue())


class Registry(unittest.TestCase):
    def test_this_repos_registry_passes(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cr.main(["--registry"]), 0, out.getvalue())

    def test_entries(self):
        sha = "f8ff227ff66542f646ef88622ba80a646b2b3f32"
        ok = {"schema": "deep-mountain/recipes/v1", "recipes": {"qwen4-35b-a3b": {"repo": "o/r", "commit": sha}}}
        self.assertEqual(cr.check_registry(ok), [])
        null = copy.deepcopy(ok)  # the development setting: read the default branch's HEAD
        null["recipes"]["qwen4-35b-a3b"]["commit"] = None
        self.assertEqual(cr.check_registry(null), [])
        bad = copy.deepcopy(ok)
        bad["recipes"]["qwen4-35b-a3b"] = {"repo": "o/r@r1", "commit": "r1"}
        self.assertEqual(len(cr.check_registry(bad)), 2)
        # A tag is mutable, a short sha is ambiguous and an upper-case one is not what git prints: a pin is 40 hex.
        for commit in ("r1", sha[:12], sha.upper(), sha + "0", 5, True, {"sha": sha}):
            bad["recipes"]["qwen4-35b-a3b"] = {"repo": "o/r", "commit": commit}
            fails = cr.check_registry(bad)
            self.assertEqual(len(fails), 1, (commit, fails))
            self.assertIn("is not a full 40-hex commit sha", fails[0])
        bad["recipes"]["qwen4-35b-a3b"] = {"repo": "o/r", "tag": None}
        self.assertEqual(cr.check_registry(bad), ["recipes.json: qwen4-35b-a3b needs exactly repo and commit"])
        self.assertTrue(cr.check_registry({"schema": "deep-mountain/recipes/v1", "recipes": {}}))
        self.assertTrue(cr.check_registry({"schema": "deep-mountain/recipes/v1", "recipes": []}))
        self.assertTrue(cr.check_registry([]))


if __name__ == "__main__":
    unittest.main()
