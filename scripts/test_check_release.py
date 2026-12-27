#!/usr/bin/env python3
"""Tests for scripts/check-release.py, the release-manifest lint, on manifests in a scratch releases/ folder and a
launch record fixture. The Tracked tests read the tracked releases/, serve.json and recipes.json, which is what
makes the real release self-checking. Neither of them requires main to be the newest release: the user decides when
to release, so main may be ahead of it. Nothing here reads ~/.deep-mountain or the network.

  python3 scripts/test_check_release.py
"""
import copy, importlib.util, io, json, subprocess, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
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
        "serve": {"schema": "deep-mountain/serve/v1", "build": "main-abc1234-test", "env": "per-model",
                  "args": {"--prefill-chunk": "4096"}, "default": "beta",
                  "models": {i: {"recipe": "alpha" if i.startswith("alpha") else "beta", "pack": p,
                                 "name": i, "input": ["text"], "thinking": {"high": "high"}}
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
    """The serve.json the manifest froze. The block is the whole file, so this is a copy of it."""
    return copy.deepcopy((rel or manifest())["serve"])


def registry(rel=None):
    """The recipes.json the manifest's recipes block was frozen from: each recipe at the commit it pins."""
    r = (rel or manifest())["recipes"]
    return {"schema": "deep-mountain/recipes/v1",
            "recipes": {n: {"repo": e["repo"], "commit": e["commit"]} for n, e in r.items()}}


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

    def test_signed_cut_checks_the_controller_but_history_can_diverge(self):
        name = "v26.12.13"
        signed = dict(schema="deep-mountain/signed-release/v1", name=name, date="2026-12-13",
                      controller_sha256=crel.sha256_of(crel.ROOT / "docs/controller.json"),
                      qualification=manifest()["qualification"])
        self.write(signed)
        self.assertEqual(crel.check_cut(name, self.dir), [])
        with patch.object(crel.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "check")):
            self.assertTrue(crel.check_cut(name, self.dir))
        self.write(dict(signed, controller_sha256=H64))
        self.assertEqual(crel.check(self.dir), [])
        self.assertTrue(crel.check_cut(name, self.dir))
        with patch.object(crel, "RELEASES", self.dir), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(crel.main(["--installed", str(self.dir / "missing")]), 1)
        self.assertIn("signed", output.getvalue())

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
        """The service's own checker reads the block, so serve.json's shape is the release's shape, the per-model
        client facts included."""
        self.assertFails(lambda r: r["serve"].update(build="../elsewhere"), "serve build")
        self.assertFails(lambda r: r["serve"].update(env="both"), "serve env")
        self.assertFails(lambda r: r["serve"].update(default="gamma"), "serve default 'gamma' is not one of models")
        self.assertFails(lambda r: r["serve"].pop("schema"), "serve schema must be deep-mountain/serve/v1")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(recipe="gamma"),
                         "recipe 'gamma' is not in recipes.json")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(pack="/abs/path"), "serve models beta: pack")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(effort="high"), "unknown field effort")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].pop("pack"), "serve models beta: pack is a folder")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].pop("thinking"), "serve models beta: thinking maps")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(input=["audio"]),
                         "serve models beta: input lists text")
        self.assertFails(lambda r: r["serve"]["models"]["beta"].update(name=""), "serve models beta: name is what")
        self.assertFails(lambda r: r["serve"]["models"]["alpha-sb"].update(pack=PACKS["alpha"]),
                         "two models serve pack")
        self.assertFails(lambda r: r["serve"].update(models={}), "models lists at least one model")
        self.assertFails(lambda r: r["serve"]["args"].update({"--api-key": "x"}),
                         "--api-key, which is no flag a recipe can hold")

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
        fails = crel.check(self.dir, registry())
        self.assertEqual(fails, [])
        (self.dir / "v26.12.13.json").write_text("{not json")
        fails = crel.check(self.dir, registry())
        self.assertTrue(fails, "a manifest that is not JSON is named, not skipped")
        self.assertTrue(all(f.startswith("FAIL v26.12.13.json:") for f in fails), fails)
        for f in self.dir.glob("*"):
            f.unlink()
        self.assertTrue(crel.check(self.dir, registry())[0].endswith("holds no release manifest"))
        # The pin rule is not a release's, so an empty releases/ does not hide it: both come back in one run.
        reg = registry()
        reg["recipes"]["beta"]["commit"] = None
        fails = crel.check(self.dir, reg)
        self.assertTrue(any("holds no release manifest" in f for f in fails), fails)
        self.assertTrue(any("reads HEAD for beta" in f for f in fails), fails)

    def test_check_fails_a_recipes_json_that_reads_head(self):
        """The pin rule is about an install that repeats, not about releases, so check() holds it for every recipe
        recipes.json lists, whether or not the newest release records that recipe."""
        reg = registry()
        reg["recipes"]["beta"]["commit"] = None
        reg["recipes"]["gamma"] = {"repo": "o/gamma-m1-max", "commit": None}
        fails = crel.check(self.dir, reg)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("FAIL recipes.json: reads HEAD for beta, gamma (commit: null)", fails[0])
        self.assertIn("pin each recipe's commit before this is committed", fails[0])


class Newest(unittest.TestCase):
    """The newest release is the greatest parsed version, which is the one a cut holds to the tree."""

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
    """A release manifest against serve.json and recipes.json: the rule at cut time, which Cut exercises through
    check_cut. Here it is the list of differences, which the offline run counts into one info line."""

    def tree(self, edit_serve=None, edit_registry=None, rel=None):
        rel = rel or manifest()
        s, reg = serve_json(rel), registry(rel)
        (edit_serve or (lambda x: None))(s)
        (edit_registry or (lambda x: None))(reg)
        return crel.check_tree(rel, s, reg)

    def test_a_tree_the_release_describes_passes(self):
        self.assertEqual(self.tree(), [])

    def test_a_tree_that_moved_on_names_every_fact_that_moved(self):
        for edit, want in ((lambda s: s.update(build="main-other"), "serve build"),
                           (lambda s: s.update(env="process"), "serve env"),
                           (lambda s: s.update(default="alpha"), "serve default"),
                           (lambda s: s["args"].update({"--prefill-chunk": "2048"}), "serve args"),
                           (lambda s: s["models"]["beta"].update(pack="org/Beta-4bit"), "serve models beta: pack"),
                           (lambda s: s["models"]["beta"].update(recipe="alpha"), "serve models beta: recipe"),
                           (lambda s: s["models"]["beta"]["thinking"].update(high="minimal"),
                            "serve models beta: thinking"),
                           (lambda s: s["models"]["beta"].update(input=["text", "image"]),
                            "serve models beta: input"),
                           (lambda s: s["models"]["beta"].update(name="Beta 2"), "serve models beta: name"),
                           (lambda s: s.update(schema="deep-mountain/serve/v2"), "serve schema"),
                           (lambda s: s["models"].pop("alpha-sb"), "record alpha-sb, which serve.json no longer"),
                           (lambda s: s["models"].update(gamma=s["models"]["beta"]),
                            "serve.json serves gamma, which this release does not record")):
            fails = self.tree(edit_serve=edit)
            with self.subTest(want=want):
                self.assertTrue(any(want in f for f in fails), (want, fails))

    def test_a_recipe_pinned_elsewhere_names_both_commits(self):
        fails = self.tree(edit_registry=lambda r: r["recipes"]["beta"].update(commit="c" * 40))
        self.assertIn(f"recipes beta: commit is {'a' * 12}, and recipes.json pins {'c' * 12}", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"]["beta"].update(commit=None))
        self.assertIn(f"recipes beta: commit is {'a' * 12}, and recipes.json reads HEAD (commit: null)", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"]["beta"].update(repo="o/other"))
        self.assertIn("recipes beta: repo is 'o/beta-m1-max', and recipes.json's is 'o/other'", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"].pop("beta"))
        self.assertIn("recipes record beta, which recipes.json no longer lists", fails[0])
        fails = self.tree(edit_registry=lambda r: r["recipes"].update(gamma={"repo": "o/g", "commit": "c" * 40}))
        self.assertIn("recipes.json lists gamma, which this release does not record", fails[0])


class Cut(unittest.TestCase):
    """Main may be ahead of the newest release, because the user decides when to release. The offline run says
    which of the two it is, and --cut is where a manifest has to record the tree as it is."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.write(manifest())

    def write(self, rel):
        (self.dir / f"{rel['name']}.json").write_text(json.dumps(rel, indent=2))
        (self.dir / f"{rel['name']}.md").write_text("the notes\n")

    def test_a_serve_json_change_with_no_new_release_passes_the_offline_run_and_fails_the_cut(self):
        """The reason for the two modes: a qualified config change lands on main before the release that records
        it, so CI cannot hold the newest manifest to serve.json. The cut does."""
        moved = serve_json()
        moved["args"]["--prefill-chunk"] = "2048"
        self.assertEqual(crel.check(self.dir, registry()), [])
        self.assertTrue(crel.ahead_line(manifest(), moved, registry())
                        .startswith(f"info main differs from releases/{NAME}.json in 1 place"))
        fails = crel.check_cut(NAME, self.dir, moved, registry())
        self.assertTrue(any(f.startswith(f"FAIL {NAME}.json: serve args") for f in fails), fails)
        self.assertIn(f"moved past releases/{NAME}.json", fails[-1])
        self.assertIn("amend that manifest", fails[-1])

    def test_the_offline_run_says_main_is_the_release_when_it_is(self):
        self.assertEqual(crel.ahead_line(manifest(), serve_json(), registry()),
                         f"info main is releases/{NAME}.json: serve.json and recipes.json are what it records")

    def test_a_cut_that_records_the_tree_passes_and_still_reads_every_manifest(self):
        self.assertEqual(crel.check_cut(NAME, self.dir, serve_json(), registry()), [])
        broken = manifest()
        broken["qualification"]["soak"]["verdict"] = "fail"
        self.write(broken)
        fails = crel.check_cut(NAME, self.dir, serve_json(), registry())
        self.assertTrue(any("no failing dimension" in f for f in fails), fails)

    def test_the_release_being_cut_is_the_newest_manifest(self):
        self.write(manifest(name="v26.12.13", date="2026-12-13"))
        fails = crel.check_cut(NAME, self.dir, serve_json(), registry())
        self.assertIn(f"FAIL {NAME}: the newest manifest is releases/v26.12.13.json", fails[-1])
        self.assertEqual(crel.check_cut("v26.12.13", self.dir, serve_json(), registry()), [])

    def test_a_name_with_no_manifest_is_nothing_to_cut(self):
        fails = crel.check_cut("v26.12.13", self.dir, serve_json(), registry())
        self.assertIn("releases/v26.12.13.json is not here, so there is no manifest to cut", fails[-1])
        fails = crel.check_cut("../serve/serve", self.dir, serve_json(), registry())
        self.assertIn("no release is named that", fails[-1])

    def test_a_tree_it_cannot_read_is_a_fail_line_and_not_a_traceback(self):
        """Every mode's contract is a FAIL line for each problem, so each mode guards the reads it makes. The pin
        rule is checked for a recipes.json that parses and reported as unread for one that does not."""
        broken = self.dir / "tree"
        broken.mkdir()
        (broken / "recipes.json").write_text("{not json")
        old = crel.SVC.REGISTRY
        crel.SVC.REGISTRY = broken / "recipes.json"
        self.addCleanup(setattr, crel.SVC, "REGISTRY", old)
        self.assertTrue(any(f.startswith("FAIL recipes.json:") for f in crel.check(self.dir)), "check")
        self.assertTrue(any("cannot be read" in f for f in crel.check_cut(NAME, self.dir)), "check_cut")
        self.assertIn("cannot be read", crel.ahead_line(manifest()))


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
        self.assertIn("ok    beta is the release's recipe at " + "a" * 12, lines)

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

    def test_how_the_install_was_told_the_commit_is_said_and_not_failed_on(self):
        """A recipe's bytes are a function of its commit, so an install that resolved HEAD to the release's commit
        serves the release. Whether it read the pin is provenance: an info line, which does not fail the run. That
        is also what a record written before the field existed looks like, and the first release's record is one."""
        for edit, want in ((lambda r: r["recipes"]["beta"].update(pinned=False), "resolved HEAD to it"),
                           (lambda r: r["recipes"]["beta"].pop("pinned"), "written before the record carried")):
            lines = self.lines(edit)
            with self.subTest(want=want):
                self.assertEqual([l for l in lines if l.startswith("FAIL")], [])
                self.assertTrue(any(l.startswith("info  beta's install") and want in l for l in lines), lines)
        # A commit that is not the release's is a failure, and then the provenance is not reported at all.
        lines = self.lines(lambda r: r["recipes"]["beta"].update(commit="c" * 40, pinned=False))
        self.assertTrue(any(l.startswith("FAIL  beta: commit") for l in lines), lines)
        self.assertEqual([l for l in lines if "beta's install" in l], [])

    def test_the_engine_block_is_read_from_the_pinned_recipe_beside_the_record(self):
        """The offline check reads nothing outside the repo, so a mistyped engine commit, patch hash or dep only
        ever meets the recipe here, out of the bare cache the install fetched it into."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cache, rel = Path(tmp.name) / "recipes", manifest()
        work = Path(tmp.name) / "work"
        work.mkdir()
        run = lambda *a, **k: subprocess.run(a, check=True, capture_output=True, cwd=k.get("cwd", work))
        run("git", "init", "-q", "-b", "main")
        (work / "recipe.json").write_text(json.dumps({"engine": copy.deepcopy(rel["engine"])}))
        run("git", "add", "recipe.json")
        run("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "r")
        at = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
                            cwd=work).stdout.strip()
        for n in ("alpha", "beta"):
            run("git", "clone", "-q", "--bare", str(work), str(cache / f"{n}.git"), cwd=Path(tmp.name))
        rec = record(rel)
        for e in rec["recipes"].values():
            e["commit"] = at
        for n in rel["recipes"].values():
            n["commit"] = at
        lines = crel.check_installed(rel, rec, cache)
        self.assertIn(f"ok    the engine block is beta's recipe's at {at[:12]}", lines)
        rel["engine"]["commit"] = "c" * 40
        rel["engine"]["deps"]["zig"]["version"] = "0.17.2"
        bad = [l for l in crel.check_installed(rel, rec, cache) if l.startswith("FAIL")]
        self.assertTrue(any("the engine block is not beta's recipe's" in l and "commit, deps differ" in l
                            for l in bad), bad)
        # patches_sha256 and binary_sha256 are the release's own, so they are not held against a recipe.
        rel["engine"].update(commit=H40, patches_sha256="c" * 64, binary_sha256="c" * 64,
                             deps={**rel["engine"]["deps"], "zig": {"version": "0.17.1", "sha256": H64}})
        self.assertIn(f"ok    the engine block is beta's recipe's at {at[:12]}",
                      crel.check_installed(rel, rec, cache))
        # A cache that does not hold the recipe is an info line, not a failure.
        self.assertTrue(any(l.startswith("info  beta's recipe at") for l in
                            crel.check_installed(rel, rec, Path(tmp.name) / "nowhere")))

    def test_the_cli_takes_the_record_to_compare(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Exercise the login-record CLI against its own release format.
        releases = patch.object(crel, "RELEASES", Path(tmp.name))
        releases.start()
        self.addCleanup(releases.stop)
        (Path(tmp.name) / f"{NAME}.json").write_text(json.dumps(manifest()))
        f = Path(tmp.name) / "launch.json"
        f.write_text(json.dumps(record(tracked())))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = crel.main(["--installed", str(f)])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn(f"info  {tracked()['name']} against {f}", out.getvalue())
        # The exit status is the number of failures, so a record of another release is counted, not swallowed.
        f.write_text(json.dumps({**record(tracked()), "ctx": 4096, "env_mode": "none"}))
        with redirect_stdout(out):
            rc = crel.main(["--installed", str(f)])
        self.assertEqual(rc, 2, out.getvalue())
        f.write_text("{not json")
        with redirect_stdout(out):
            self.assertEqual(crel.main(["--installed", str(f)]), 1)
        self.assertIn("no plan recorded", out.getvalue())
        # Valid JSON that is not an object is a FAIL line, not a traceback.
        f.write_text("[]")
        with redirect_stdout(out):
            self.assertEqual(crel.main(["--installed", str(f)]), 1)
        self.assertIn("not an object that render wrote", out.getvalue())


def tracked():
    return crel.newest(crel.RELEASES)


class Tracked(unittest.TestCase):
    def test_every_tracked_manifest_passes_and_the_run_says_where_main_is(self):
        """What CI runs on this repo. Both states of the info line pass: main is the newest release, or it is
        ahead of it with the release still to be cut."""
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(crel.main([]), 0, out.getvalue())
        lines, name = out.getvalue().splitlines(), tracked()["name"]
        self.assertTrue(lines[0].startswith(f"info main is releases/{name}.json")
                        or lines[0].startswith(f"info main differs from releases/{name}.json in "), lines)
        self.assertTrue(lines[-1].startswith("ok   releases:"), lines)

    def test_the_cli_names_a_release_that_is_not_here_to_cut(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(crel.main(["--cut", "v99.12.31"]), 1, out.getvalue())
        self.assertIn("FAIL v99.12.31: releases/v99.12.31.json is not here", out.getvalue())


if __name__ == "__main__":
    unittest.main()
