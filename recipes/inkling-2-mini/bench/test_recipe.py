#!/usr/bin/env python3
"""This repo's own consistency, which deep-mountain's bench harness takes as given: the harness reads recipe.json
and the bench settings and noise without a problem, and they agree with scripts/pins.sh, scripts/lib.sh and the
tracked configs, and the control serves the recipe's launch. No server, no GPU,
standard library only. Run from the repo's top level, inside the recipe directory:

  python3 bench/test_recipe.py
"""
import hashlib, json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO.parents[1] / "bench"))
# Results go to a scratch folder, never to the real results home.
SCRATCH_OUT = tempfile.TemporaryDirectory()
os.environ["BENCH_OUT"] = SCRATCH_OUT.name
os.environ["DEEP_MOUNTAIN_REPO"] = str(REPO)
import bench as b  # noqa: E402

b.use(REPO)
RECIPE = json.loads((REPO / "recipe.json").read_text())
SETTINGS = json.loads((REPO / RECIPE["bench"]["settings"]).read_text())
# What the harness adds before the recipe's flags (deep-mountain's production argv).
KEYED = ["--api-key-env", "MLX_SERVE_API_KEY", "--api-key-strict"]
# A file this big or smaller is checked by its SHA-256, a larger one by its size (see the reference test).
BIG = 64 * 1024 * 1024


def sh_vars(script, *names):
    """NAME=value lines from sourcing a script of this repo in sh."""
    out = subprocess.run(["sh", "-c", f'. "$1"; printf "%s\\n" {" ".join(f"${n}" for n in names)}', "sh",
                          str(REPO / script)], capture_output=True, text=True, check=True,
                         env=dict(os.environ, LLM_REPO=str(REPO))).stdout
    return dict(zip(names, out.splitlines()))


def sha256(*paths):
    return hashlib.sha256(b"".join(((REPO.parents[1] if p.startswith("patches/") else REPO) / p).read_bytes() for p in paths)).hexdigest()


def argv_of(flags):
    return [x for f, v in flags.items() for x in ([f] if v is None else [f, v])]


# The harness reads its settings only from model files it finds no problem in: with one, the tests that go through
# it would fail on that alone, so they skip, and test_the_harness_reads_the_model names the problem.
needs_harness = unittest.skipIf(b.PROBLEMS, "the harness found a problem in the model's files")


class Recipe(unittest.TestCase):
    def test_the_harness_reads_the_model(self):
        """recipe.json, the settings and the noise pass the harness's own checks."""
        self.assertEqual(b.PROBLEMS, [])

    @needs_harness
    def test_every_metric_has_a_noise(self):
        """Each noise metric is one the harness scores, and the noise holds at least the metrics the harness scored
        at 2c88eb5. A harness that adds a metric does not fail here: its noise comes after a window measures it.
        Until then compare still judges a new tok/s metric, with LOSS_BAR as its bar, and gives a new mechanism
        metric no verdict."""
        noise = {m for s in b.NOISE_SERIES for m in s["noise"]}
        self.assertEqual(noise - {m for m, _ in b.METRICS}, set(), "noise for metrics the harness does not score")
        self.assertEqual({
            "greedy_med", "t1_med", "t1_tot", "edit_chars_med", "think_med", "think_tot", "thinkdef_med",
            "thinkdef_tot", "c2_aggregate", "c4_aggregate", "p3k_med", "p10k_med", "p30k_med", "follow_p3k_s",
            "follow_p10k_s", "follow_p30k_s", "depth_0", "depth_1", "startup_s", "plain_step_ms", "drafted_per_round",
            "copy_per_round", "plain_share"} - noise, set(), "metrics with no noise")

    def test_bench_holds_no_config_outside_configs(self):
        """A window resolves a step's config against bench/ as well as bench/configs/, and the scope rule watches
        only bench/configs/: outside it, the only JSON tracked under bench/ is the settings, noise and frozen input index."""
        tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", ":(glob)bench/**/*.json"], capture_output=True,
                                 text=True, check=True).stdout.split()
        self.assertEqual(sorted(f for f in tracked if not f.startswith("bench/configs/")),
                         sorted([RECIPE["bench"]["settings"], RECIPE["bench"]["noise"], "bench/frozen/index.json"]))

    def test_old_rows_read_as_they_ran(self):
        """panel.legacy says how rows from older harnesses read. It never changes: a change relabels those rows."""
        self.assertEqual(SETTINGS["panel"]["legacy"], {
            "name": "inkling-1", "panel_effort": "none",
            "efforts": {"greedy": "minimal", "t1": "minimal", "edit": "minimal", "think": "medium", "thinkdef": None,
                        "conc": "minimal", "prefill": None, "follow": "minimal", "depth": "minimal"}})

    @needs_harness
    def test_control_is_production(self):
        """The tracked control serves the recipe's launch on 127.0.0.1:8001, its log file off."""
        c = b.load(HERE / "configs" / "control.json")
        flags = {**RECIPE["launch"]["args"], "--log-file": "off"}
        self.assertEqual(c["argv"], [os.path.expanduser(SETTINGS["bin"]), "--model",
                                     os.path.expanduser(SETTINGS["pack"]), "--host", "127.0.0.1", "--port", "8001",
                                     *KEYED, *argv_of(flags)])
        self.assertEqual((c["name"], c["env_all"]), ("control", RECIPE["launch"]["env"]))

    def test_tracked_configs_pass(self):
        for f in sorted((HERE / "configs").glob("*.json")):
            with self.subTest(config=f.name):
                self.assertEqual(b.check_config(f), [])

    def test_production_runs_the_pinned_build(self):
        """Settings' bin is a build of the recipe's pin, as deep-mountain/bench/build.sh lays one out and names it.
        The folder's name is what build.sh compiles in as the binary's version (-Dversion) and checks --version
        against, so it is the build's identity, not a label: renaming it would change the binary's bytes.

        build.sh's production path takes any folder under ~/.mlx-serve/builds whose name starts with the recipe's
        tag less a leading `v`, so the rest of the name is free. By the convention both model repos follow, the
        field after the tag is the pinned commit's first 8 hex, which is how a reader ties the binary to the pin now
        that the tag is a branch and the name holds no patch hash. The patches are tied to the pin elsewhere:
        check-recipe.py hashes each one, scripts/check-patch.sh applies all of them to the pinned commit in order,
        and test_the_patch_set_is_pinned holds their joint hash.

        So a bin left on an older build fails here when the pin moves, and a bin pointed at a build of another tag
        or commit fails too. It does not catch a bin pointed at another build of the same commit, such as one of a
        different patch set: nothing in a build folder records which patches went into it. The pack is the one the
        recipe names, flat in the folder the packs live in."""
        e = RECIPE["engine"]
        prefix, bin_path = "~/.mlx-serve/builds/", SETTINGS["bin"]
        self.assertTrue(bin_path.startswith(prefix) and bin_path.endswith("/mlx-serve"),
                        f"bin {bin_path} is not {prefix}BUILD/mlx-serve, as build.sh lays a build out")
        folder = bin_path[len(prefix):-len("/mlx-serve")]
        self.assertNotIn("/", folder, f"bin names {folder}, not one folder under {prefix}")
        tag = e["tag"].removeprefix("v")
        self.assertTrue(folder.startswith(f"{tag}-"),
                        f"build {folder} is not the recipe's {e['tag']}: build.sh refuses to build production there")
        self.assertEqual(folder[len(tag) + 1:].split("-")[0], e["commit"][:8],
                         f"the build folder {folder} does not name the pinned commit {e['commit'][:8]} after its tag")
        self.assertEqual(SETTINGS["pack"], f"~/.mlx-serve/models/{RECIPE['weights']['pack']['id']}")

    def test_the_patch_set_is_pinned(self):
        """engine.patches is every patch the repo tracks, in an order whose joint hash scripts/pins.sh pins.

        The build folder's name used to carry that joint hash, so changing the patch set changed the name settings'
        bin had to have, which made build.sh build again. The name cannot carry it now: build.sh compiles the name
        in as the binary's version (-Dversion), so renaming the folder would change the binary's bytes. Holding it
        in pins.sh keeps the forcing function one step back: add, remove, reorder or edit a patch and this fails
        until someone edits MLX_SERVE_PATCHSET, which is where the decision to build again gets made.

        It does not make the build happen. build.sh writes no joint hash into a build folder, so its "already
        built" path cannot notice that the patches moved under one commit."""
        e = RECIPE["engine"]
        tracked = subprocess.run(["git", "-C", str(REPO.parents[1]), "ls-files", "patches/"], capture_output=True, text=True,
                                 check=True).stdout.split()
        self.assertTrue(tracked, "production runs the patched build, so the repo tracks the patches it pins")
        self.assertEqual(sorted(p["path"] for p in e["patches"]), sorted(tracked),
                         "engine.patches and the tracked patches/ files are not the same set")
        joint = sha256(*(p["path"] for p in e["patches"]))
        self.assertEqual(joint[:8], sh_vars("scripts/pins.sh", "MLX_SERVE_PATCHSET")["MLX_SERVE_PATCHSET"],
                         f"the patches joined in the recipe's order hash to {joint[:8]}, which is not the pinned "
                         "MLX_SERVE_PATCHSET: the patch set moved, so decide whether to build the engine again")

    def test_recipe_agrees_with_the_pins(self):
        """Every pin the recipe carries is scripts/pins.sh's: the engine, its downloads, the release and the drafter;
        the pack's converter pins are this repo's files; and watch.sh checks namp's patch against its pin."""
        p = sh_vars("scripts/pins.sh", "MLX_SERVE_GIT", "MLX_SERVE_TAG", "MLX_SERVE_COMMIT", "ZIG_VERSION",
                    "ZIG_SHA256", "LLAMA_DYLIB_SHA256", "LLM_SOURCE_REPO", "LLM_SOURCE_REVISION", "LLM_DRAFT_REPO",
                    "LLM_DRAFT_REVISION", "NAMP_PATCH_COMMIT")
        e = RECIPE["engine"]
        self.assertEqual((e["git"], e["tag"], e["commit"]),
                         (p["MLX_SERVE_GIT"], p["MLX_SERVE_TAG"], p["MLX_SERVE_COMMIT"]))
        self.assertEqual(e["deps"]["zig"], {"version": p["ZIG_VERSION"], "sha256": p["ZIG_SHA256"]})
        self.assertEqual(e["deps"]["libllama"]["sha256"], p["LLAMA_DYLIB_SHA256"])
        w = RECIPE["weights"]
        for k, pin in (("source", "LLM_SOURCE"), ("draft", "LLM_DRAFT")):
            self.assertEqual(w[k]["ref"], f"{p[pin + '_REPO']}@{p[pin + '_REVISION']}", k)
        convert = w["pack"]["convert"]
        self.assertEqual(convert["requirements_sha256"], sha256(convert["requirements"]))
        self.assertEqual(SETTINGS["watch"]["commits"], {"namp/mlx-serve-inkling2-m1": p["NAMP_PATCH_COMMIT"]})

    def test_the_reference_holds_the_pinned_release(self):
        """Settings' `reference`, the weights `bench.py kldref` scores against, is a folder that holds the release
        at the pinned revision: every file config/model-source.sha256 names, each by its SHA-256 up to BIG bytes
        and by its size above that. The two files over BIG are the weights themselves, 20 GB together, and hashing
        them on every commit would cost more than the check is worth; `bench.py kldref` records what it read.

        Nothing else in the repo reads that path. `kldref_missing` checks only that the folder is there, and only
        inside a window step that needs a GPU and an mlx-lm python, so until this test a typo in it, or a folder
        emptied or replaced, was first seen by the next KLD run. The pack and the binary have the same kind of
        check in the harness (`missing`, which refuses a config whose bin or pack is absent); this is the
        reference's.

        **This runs only on a machine that has the pack**, because the reference weights are a 20 GB download that
        only the Mac that serves keeps, and nothing in this repo installs them. On a machine doing repo text work
        the pack is absent, so the whole check skips and `check.sh` passes. Where the pack IS installed, a
        `reference` that is absent or wrong is a misconfiguration and fails here: that machine is the one that will
        run `bench.py kldref`, and a one-line fix (set `reference` to null) says so on purpose. A null reference
        skips, as the settings schema allows.

        It reads the path through the harness's own expansion, so a `~` the harness would resolve differently
        fails here too."""
        if SETTINGS["reference"] is None:
            self.skipTest("settings reference is null: kldref has no reference weights")
        if not Path(os.path.expanduser(SETTINGS["pack"])).is_dir():
            self.skipTest("this machine does not hold the pack, so it holds no reference weights either")
        ref = b.REFERENCE
        self.assertTrue(ref.is_dir(), f"settings reference {SETTINGS['reference']} is not a folder: {ref}")
        for line in (REPO / "config" / "model-source.sha256").read_text().splitlines():
            if line.startswith("#") or not line.strip():
                continue
            sha, size, name = line.split(None, 2)
            with self.subTest(file=name):
                f = ref / name
                self.assertTrue(f.is_file(), f"the reference {ref} does not hold {name}")
                self.assertEqual(f.stat().st_size, int(size), f"the reference's {name} is another size")
                if int(size) <= BIG:
                    self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(), sha,
                                     f"the reference's {name} is not the pinned revision's")

    @unittest.skipUnless(sys.platform == "darwin", "lib.sh reads the home folder with dscl")
    def test_paths_agree_with_lib(self):
        """The pack and the source tree, whose converter makes it, are the ones 1-install.sh uses."""
        v = sh_vars("scripts/lib.sh", "LLM_MODEL_DIR", "MLX_SERVE_SRC")
        self.assertEqual(v["LLM_MODEL_DIR"], os.path.expanduser(SETTINGS["pack"]))
        self.assertEqual(v["MLX_SERVE_SRC"], os.path.expanduser(SETTINGS["src"]))

    @needs_harness
    def test_edit_targets(self):
        """Each edit names a file of this repo that holds the old name as the edit workload reads it (at the panel's
        edit commit, or as it stands when that is null), only ever as a whole name, and not the new one: the rename
        is unambiguous and changes the file."""
        for path, old, new in SETTINGS["panel"]["edits"]["files"]:
            with self.subTest(path=path):
                src = b.edit_source(path)
                whole = re.findall(rf"(?<![A-Za-z0-9_]){re.escape(old)}(?![A-Za-z0-9_])", src)
                self.assertGreater(len(whole), 1)
                self.assertEqual(len(whole), src.count(old))
                self.assertNotIn(new, src)


if __name__ == "__main__":
    unittest.main()
