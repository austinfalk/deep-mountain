#!/usr/bin/env python3
"""Tests for scripts/check-release.py, the release-manifest lint, on manifests in a scratch releases/ folder and a
launch record fixture. One test reads the tracked releases/, serve.json and recipes.json, which is what makes the
real release self-checking. Nothing here reads ~/.deep-mountain or the network.

  python3 scripts/test_check_release.py
"""
import copy, importlib.util, io, json, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
spec = importlib.util.spec_from_file_location("check_release", HERE / "check-release.py")
crel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crel)

NAME = "v26.12.12"
H40, H64 = "a" * 40, "b" * 64
PACKS = {"alpha": "Alpha-8bit", "alpha-sb": "Alpha-SB-8bit", "beta": "org/Beta-8bit"}


def manifest(**over):
    """A whole release manifest: two recipes, three served packs, five qualified dimensions."""
    rel = {
        "schema": "deep-mountain/release/v1", "name": NAME, "date": "2026-12-12",
        "serve": {"build": "main-abc1234-test", "env": "per-model", "default": "beta",
                  "args": {"--prefill-chunk": "4096"},
                  "models": {i: {"recipe": "alpha" if i.startswith("alpha") else "beta", "pack": p}
                             for i, p in PACKS.items()}},
        "launch": {"ctx": 262144,
                   "args": {"--ctx-size": "262144", "--kv-quant": "8", "--prefill-chunk": "4096",
                            "--warmup-full": None}},
        "engine": {"name": "mlx-serve", "git": "https://github.com/ddalcu/mlx-serve.git", "tag": "main",
                   "commit": H40, "patches": [{"path": "patches/p.patch", "sha256": H64}],
                   "patches_sha256": H64,
                   "deps": {"zig": {"version": "0.17.1", "sha256": H64},
                            "libllama": {"version": "b12774", "sha256": H64}},
                   "binary_sha256": H64},
        "recipes": {n: {"repo": f"o/{n}-m1-max", "commit": H40, "launch_sha256": H64} for n in ("alpha", "beta")},
        "qualification": {d: {"verdict": "pass", "note": f"what the {d} windows measured",
                              "evidence": [f"window {d}1"]} for d in crel.DIMENSIONS}}
    rel.update(over)
    return rel


def serve_json(rel=None):
    """A serve.json that the manifest describes: the tracked one holds more per model, which the lint ignores."""
    s = copy.deepcopy((rel or manifest())["serve"])
    return {"schema": "deep-mountain/serve/v1", "build": s["build"], "env": s["env"], "args": s["args"],
            "default": s["default"],
            "models": {i: {**m, "name": i, "input": ["text"], "thinking": {"high": "high"}}
                       for i, m in s["models"].items()}}


def registry(rel=None, commit=True):
    r = (rel or manifest())["recipes"]
    return {"schema": "deep-mountain/recipes/v1",
            "recipes": {n: {"repo": e["repo"], "commit": e["commit"] if commit else None} for n, e in r.items()}}


def record(rel=None):
    """A launch.json as service.py renders it for that release."""
    rel = rel or manifest()
    return {"schema": "deep-mountain/serve-launch/v1",
            "recipes": {n: {"repo": e["repo"], "commit": e["commit"], "pinned": True,
                            "launch_sha256": e["launch_sha256"]} for n, e in rel["recipes"].items()},
            "build": f"/h/.mlx-serve/builds/{rel['serve']['build']}/mlx-serve",
            "args": copy.deepcopy(rel["launch"]["args"]), "env_mode": rel["serve"]["env"],
            "default": rel["serve"]["default"],
            "ctx": rel["launch"]["ctx"],
            "models": {i: {"recipe": m["recipe"], "pack": f"/h/.mlx-serve/models/{m['pack']}"}
                       for i, m in rel["serve"]["models"].items()}}


class Offline(unittest.TestCase):
    """Every manifest in releases/, read without the tree it describes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.write(manifest())

    def write(self, rel, stem=None, notes="the notes\n"):
        stem = stem or (rel.get("name") if isinstance(rel, dict) else None) or NAME
        (self.dir / f"{stem}.json").write_text(json.dumps(rel, indent=2))
        if notes is not None:
            (self.dir / f"{stem}.md").write_text(notes)

    def fails(self, rel=None, stem=NAME):
        if rel is not None:
            self.write(rel, stem)
        return crel.check_one(json.loads((self.dir / f"{stem}.json").read_text()), stem, self.dir)

    def assertFails(self, edit, want):
        rel = manifest()
        edit(rel)
        got = self.fails(rel)
        self.assertTrue(any(want in f for f in got), (want, got))

    def test_a_whole_manifest_passes(self):
        self.assertEqual(self.fails(), [])

    def test_the_schema_and_the_blocks_it_needs(self):
        self.assertFails(lambda r: r.update(schema="deep-mountain/release/v2"), "schema must be")
        self.assertFails(lambda r: r.update(proof=[]), "unknown field proof")
        for block in ("serve", "launch", "engine", "recipes", "qualification", "date"):
            self.assertFails(lambda r, b=block: r.pop(b), f"lacks {block}")
        self.assertEqual(crel.check_one([1], NAME, self.dir), ["a release manifest is a JSON object"])

    def test_the_name_is_the_version_the_file_and_the_date(self):
        for name in ("2026-12-12", "v26.12.9", "v26.13.12", "v26.12.32", "v26.12.12.0", "v26.12.12.01", "v1", 26):
            self.assertFails(lambda r, n=name: r.update(name=n), "is no release name")
        rel = manifest(name="v26.12.13")
        self.assertTrue(any("releases/v26.12.13.json" in f for f in self.fails(rel, stem=NAME)))
        self.assertFails(lambda r: r.update(date="2026-12-11"), "date is '2026-12-11', and v26.12.12 is 2026-12-12")
        self.assertFails(lambda r: r.update(date="12 December"), "date is '12 December'")

    def test_the_notes_are_beside_the_manifest(self):
        (self.dir / f"{NAME}.md").unlink()
        self.assertTrue(any(f"releases/{NAME}.md" in f for f in self.fails()))
        (self.dir / f"{NAME}.md").write_text("\n  \n")
        self.assertTrue(any(f"releases/{NAME}.md" in f for f in self.fails()))

    def test_the_serve_block_is_a_served_machine(self):
        self.assertFails(lambda r: r["serve"].update(build="../elsewhere"), "serve build")
        self.assertFails(lambda r: r["serve"].update(env="both"), "serve env")
        self.assertFails(lambda r: r["serve"].update(default="gamma"), "serve default 'gamma' is not one of models")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(recipe="gamma"), "recipe 'gamma' is not one")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(pack="/abs/path"), "serve models beta: pack")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(name="Beta"), "unknown field name")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].pop("pack"), "serve models beta: lacks pack")
        self.assertFails(lambda r: r["serve"]["models"]["alpha-sb"].update(pack=PACKS["alpha"]),
                         "two models record pack")
        self.assertFails(lambda r: r["serve"].update(models={}), "a release serves at least one model")
        self.assertFails(lambda r: r["serve"]["args"].update({"--api-key": "x"}),
                         "--api-key is a flag serve/ sets itself")

    def test_the_launch_block_is_the_process_s_flags(self):
        self.assertFails(lambda r: r["launch"].update(ctx=0), "launch ctx 0")
        self.assertFails(lambda r: r["launch"].update(ctx="262144"), "launch ctx '262144'")
        self.assertFails(lambda r: r["launch"].update(ctx=131072), "--ctx-size is '262144', and ctx is 131072")
        self.assertFails(lambda r: r["launch"]["args"].pop("--prefill-chunk"),
                         "launch args lacks --prefill-chunk, which serve args settles")
        self.assertFails(lambda r: r["launch"]["args"].update({"--prefill-chunk": "2048"}),
                         "launch args --prefill-chunk is '2048', and serve args settles it at '4096'")
        self.assertFails(lambda r: r["launch"]["args"].update({"--kv-quant": 8}),
                         "--kv-quant is a string, or null for a bare flag")
        self.assertFails(lambda r: r["launch"]["args"].update({"kv-quant": "8"}), "'kv-quant' is no flag")
        self.assertFails(lambda r: r["launch"]["args"].update({"--log-file": "off"}),
                         "--log-file is a flag serve/ sets itself")

    def test_the_engine_block_pins_a_build_that_can_be_made_again(self):
        self.assertFails(lambda r: r["engine"].update(commit=H40[:12]), "engine commit")
        self.assertFails(lambda r: r["engine"].update(commit=H40.upper()), "engine commit")
        self.assertFails(lambda r: r["engine"].update(patches=[]), "engine patches:")
        self.assertFails(lambda r: r["engine"].update(patches_sha256="xyz"), "engine patches_sha256")
        self.assertFails(lambda r: r["engine"].update(binary_sha256=None), "engine binary_sha256")
        self.assertFails(lambda r: r["engine"]["patches"][0].update(path="/etc/p.patch"), "engine patches[0]: path")
        self.assertFails(lambda r: r["engine"]["patches"][0].update(sha256=H40), "engine patches[0] sha256")
        self.assertFails(lambda r: r["engine"]["deps"].pop("zig"), "engine deps: lacks zig")
        self.assertFails(lambda r: r["engine"]["deps"]["libllama"].pop("version"),
                         "engine deps libllama: lacks version")
        self.assertFails(lambda r: r["engine"]["deps"]["zig"].update(sha256="b" * 63), "engine deps zig sha256")
        self.assertFails(lambda r: r["engine"].update(tag=""), "engine tag")
        self.assertFails(lambda r: r["engine"].pop("binary_sha256"), "engine: lacks binary_sha256")

    def test_a_release_records_each_recipe_at_a_commit(self):
        self.assertFails(lambda r: r["recipes"]["beta"].update(commit=None), "recipes beta commit")
        self.assertFails(lambda r: r["recipes"]["beta"].update(commit="main"), "recipes beta commit")
        self.assertFails(lambda r: r["recipes"]["beta"].update(repo="beta-m1-max"), "repo 'beta-m1-max'")
        self.assertFails(lambda r: r["recipes"]["beta"].update(launch_sha256=H40), "recipes beta launch_sha256")
        self.assertFails(lambda r: r["recipes"]["beta"].update(tag="r5"), "recipes beta: unknown field tag")
        self.assertFails(lambda r: r.update(recipes={}), "a release records at least one recipe")

    def test_every_dimension_carries_a_verdict_and_its_evidence(self):
        self.assertFails(lambda r: r["qualification"].pop("soak"), "qualification: lacks soak")
        self.assertFails(lambda r: r["qualification"].update(vision={}), "qualification: unknown field vision")
        for verdict in ("fail", "FAIL", "PASS", "ok", None):
            self.assertFails(lambda r, v=verdict: r["qualification"]["gates"].update(verdict=v),
                             "a release records no failing dimension")
        self.assertFails(lambda r: r["qualification"]["speed"].update(note="  "), "qualification speed note")
        for ev in ([], "window s1", [""], [1]):
            self.assertFails(lambda r, e=ev: r["qualification"]["speed"].update(evidence=e),
                             "qualification speed: evidence names at least one")

    def test_no_personal_path_and_no_token(self):
        self.assertFails(lambda r: r["qualification"]["soak"]["evidence"].append("/" + "Users/someone/soak.jsonl"),
                         "a personal path")
        self.assertFails(lambda r: r["qualification"]["soak"].update(note="key hf_" + "A" * 34), "a token")

    def test_check_reads_every_manifest_and_a_broken_one_by_name(self):
        self.write(manifest(name="v26.12.13", date="2026-12-13"))
        fails = crel.check(self.dir, serve_json(), registry())
        self.assertEqual(fails, [])
        (self.dir / "v26.12.13.json").write_text("{not json")
        fails = crel.check(self.dir, serve_json(), registry())
        self.assertTrue(all(f.startswith("FAIL v26.12.13.json:") for f in fails), fails)
        for f in self.dir.glob("*"):
            f.unlink()
        self.assertTrue(crel.check(self.dir, serve_json(), registry())[0].endswith("holds no release manifest"))


class Newest(unittest.TestCase):
    """The newest release is the greatest parsed version, which is what has to describe the tree."""

    def test_the_version_key_orders_by_day_then_by_the_day_s_count(self):
        self.assertEqual(crel.version("v26.12.12"), (26, 12, 12, 0))
        self.assertEqual(crel.version("v26.12.12.3"), (26, 12, 12, 3))
        self.assertIsNone(crel.version("v26.02.30"))  # no such day
        self.assertEqual(crel.version("v28.02.29"), (28, 2, 29, 0))  # a leap day
        self.assertLess(crel.version("v26.12.12.2"), crel.version("v26.12.12.10"))
        self.assertLess(crel.version("v26.12.12"), crel.version("v26.12.12.1"))
        self.assertLess(crel.version("v26.09.30"), crel.version("v26.12.01"))

    def test_newest_is_the_greatest_version_not_the_last_name_in_order(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for name, date in (("v26.12.12.2", "2026-12-12"), ("v26.12.12.10", "2026-12-12"), ("v26.12.12", "2026-12-12")):
            (d / f"{name}.json").write_text(json.dumps(manifest(name=name, date=date)))
        self.assertEqual(sorted(f.stem for f in d.glob("*.json"))[-1], "v26.12.12.2")  # what a string sort gives
        self.assertEqual(crel.newest(d)["name"], "v26.12.12.10")
        self.assertIsNone(crel.newest(d / "nothing"))


class Tree(unittest.TestCase):
    """The newest release against serve.json and recipes.json: the rule that keeps the tree releasable."""

    def tree(self, edit_serve=None, edit_registry=None, rel=None):
        rel = rel or manifest()
        s, reg = serve_json(rel), registry(rel)
        (edit_serve or (lambda x: None))(s)
        (edit_registry or (lambda x: None))(reg)
        return crel.check_tree(rel, s, reg)

    def test_a_tree_the_release_describes_passes(self):
        self.assertEqual(self.tree(), [])

    def test_a_null_commit_says_to_pin_it_before_committing(self):
        fails = crel.check_tree(manifest(), serve_json(), registry(commit=False))
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("recipes.json reads HEAD for alpha, beta (commit: null)", fails[0])
        self.assertIn("pin the commit v26.12.12 records before this is committed", fails[0])

    def test_a_tree_that_moved_on_says_to_amend_the_manifest_or_add_the_next(self):
        for edit, want in ((lambda s: s.update(build="main-other"), "serve build"),
                           (lambda s: s.update(env="process"), "serve env"),
                           (lambda s: s.update(default="alpha"), "serve default"),
                           (lambda s: s["args"].update({"--prefill-chunk": "2048"}), "serve args"),
                           (lambda s: s["models"]["beta"].update(pack="org/Beta-4bit"), "serve models beta: pack"),
                           (lambda s: s["models"]["beta"].update(recipe="alpha"), "serve models beta: recipe"),
                           (lambda s: s["models"].pop("alpha-sb"), "record alpha-sb, which serve.json no longer"),
                           (lambda s: s["models"].update(gamma=s["models"]["beta"]),
                            "serve.json serves gamma, which this release does not record")):
            fails = self.tree(edit_serve=edit)
            with self.subTest(want=want):
                self.assertTrue(any(want in f for f in fails), (want, fails))
                self.assertIn("moved past releases/v26.12.12.json", fails[-1])
                self.assertIn("amend that manifest", fails[-1])

    def test_a_recipe_pinned_elsewhere_names_both_commits(self):
        fails = self.tree(edit_registry=lambda r: r["recipes"]["beta"].update(commit="c" * 40))
        self.assertIn(f"recipes beta: commit is {'a' * 12}, and recipes.json pins {'c' * 12}", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"]["beta"].update(repo="o/other"))
        self.assertIn("recipes beta: repo is 'o/beta-m1-max', and recipes.json's is 'o/other'", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"].pop("beta"))
        self.assertIn("recipes record beta, which recipes.json no longer lists", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"].update(gamma={"repo": "o/g", "commit": "c" * 40}))
        self.assertIn("recipes.json lists gamma, which this release does not record", fails[0])


class Installed(unittest.TestCase):
    """A release against a rendered launch.json: whether this machine runs that release."""

    def lines(self, edit=None, rel=None):
        rel = rel or manifest()
        rec = record(rel)
        (edit or (lambda x: None))(rec)
        return crel.check_installed(rel, rec)

    def fails(self, edit=None, rel=None):
        return [l for l in self.lines(edit, rel) if l.startswith("FAIL")]

    def test_a_record_of_that_release_passes_but_for_the_binary_it_cannot_read(self):
        lines = self.lines()
        self.assertEqual([l for l in lines if l.startswith("FAIL")], [])
        # The build is not on this machine, so its hash is an info line, never a failure.
        self.assertEqual([l for l in lines if l.startswith("info")],
                         ["info  /h/.mlx-serve/builds/main-abc1234-test/mlx-serve is not readable here, "
                          "so its sha256 was not compared"])
        self.assertIn("ok    beta is the release's recipe, pinned at " + "a" * 12, lines)

    def test_it_compares_the_binary_it_can_read(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        build = Path(tmp.name) / "main-abc1234-test" / "mlx-serve"
        build.parent.mkdir()
        build.write_bytes(b"not the engine")
        rel = manifest()
        rel["engine"]["binary_sha256"] = crel.sha256_of(build)
        rec = record(rel)
        rec["build"] = str(build)
        self.assertIn("ok    the engine binary hashes to the release's binary_sha256", crel.check_installed(rel, rec))
        rel["engine"]["binary_sha256"] = H64
        self.assertTrue(any("not the release's " + "b" * 12 in l for l in crel.check_installed(rel, rec)))

    def test_it_names_each_way_the_install_is_not_the_release(self):
        for edit, want in (
                (lambda r: r["recipes"]["beta"].update(commit="c" * 40), f"beta: commit {'c' * 12}, not {'a' * 12}"),
                (lambda r: r["recipes"]["beta"].update(pinned=False), "beta: read at HEAD, not at the pin"),
                (lambda r: r["recipes"]["beta"].pop("pinned"), "beta: read at HEAD, not at the pin"),
                (lambda r: r["recipes"]["beta"].update(launch_sha256=H64[:-1] + "c"), "beta: launch_sha256"),
                (lambda r: r["recipes"]["beta"].update(repo="o/other"), "beta: repo o/other, not o/beta-m1-max"),
                (lambda r: r["recipes"].pop("beta"), "beta is in the release and not installed"),
                (lambda r: r["recipes"].update(gamma={}), "gamma is installed and not in the release"),
                (lambda r: r.update(build="/h/.mlx-serve/builds/main-other/mlx-serve"), "the build is 'main-other'"),
                (lambda r: r.update(env_mode="process"), "the env is 'process'"),
                (lambda r: r.update(default="alpha"), "the default model is 'alpha'"),
                (lambda r: r.update(ctx=131072), "the context is 131072"),
                (lambda r: r["args"].pop("--kv-quant"), "the launch flags are"),
                (lambda r: r["models"]["beta"].update(pack="/h/.mlx-serve/models/org/Beta-4bit"),
                 "beta: pack /h/.mlx-serve/models/org/Beta-4bit, not the release's org/Beta-8bit"),
                (lambda r: r["models"]["beta"].update(recipe="alpha"), "beta: recipe 'alpha', not 'beta'"),
                (lambda r: r["models"].pop("alpha-sb"), "alpha-sb is in the release and not served"),
                (lambda r: r["models"].update(gamma={}), "gamma is served and not in the release")):
            fails = self.fails(edit)
            with self.subTest(want=want):
                self.assertTrue(any(want in f for f in fails), (want, fails))

    def test_a_pack_one_level_deep_is_matched_whole(self):
        """A record's pack is the pack's own path, so the release's name must be its last part, not any suffix."""
        rel = manifest()
        rec = record(rel)
        rec["models"]["alpha"]["pack"] = "/h/.mlx-serve/models/Other-Alpha-8bit"
        self.assertTrue(any("alpha: pack" in l for l in crel.check_installed(rel, rec)))

    def test_the_cli_takes_the_record_to_compare(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        f = Path(tmp.name) / "launch.json"
        f.write_text(json.dumps(record(tracked())))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = crel.main(["--installed", str(f)])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn(f"info  {tracked()['name']} against {f}", out.getvalue())
        f.write_text("{not json")
        with redirect_stdout(out):
            self.assertEqual(crel.main(["--installed", str(f)]), 1)
        self.assertIn("no plan recorded", out.getvalue())


def tracked():
    return crel.newest(crel.RELEASES)


class Tracked(unittest.TestCase):
    def test_the_tracked_release_passes_and_is_what_serve_json_and_recipes_json_hold(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(crel.main([]), 0, out.getvalue())
        self.assertTrue(out.getvalue().startswith("ok   releases:"), out.getvalue())

    def test_the_tracked_release_records_the_serve_json_models_it_serves(self):
        rel, serve = tracked(), json.loads((ROOT / "serve" / "serve.json").read_text())
        self.assertEqual(sorted(rel["serve"]["models"]), sorted(serve["models"]))
        self.assertEqual(sorted(rel["recipes"]), sorted(json.loads((ROOT / "recipes.json").read_text())["recipes"]))
        self.assertEqual(rel["launch"]["args"]["--ctx-size"], str(rel["launch"]["ctx"]))


if __name__ == "__main__":
    unittest.main()
