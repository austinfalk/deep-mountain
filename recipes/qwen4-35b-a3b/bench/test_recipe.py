#!/usr/bin/env python3
"""This repo's own consistency, which deep-mountain's bench harness takes as given: recipe.json and the bench
settings agree with scripts/pins.sh, scripts/lib.sh and the tracked configs, and the control serves the recipe's
launch. No server, no GPU, standard library only. Run from the repo's top level, inside the recipe directory:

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
# The 21 metrics bench/noise.json has measured since window w1b: the noise may gain metrics, never lose one.
MEASURED_NOISE = {"greedy_med", "t1_med", "t1_tot", "edit_chars_med", "think_med", "think_tot", "thinkdef_med",
                  "thinkdef_tot", "c2_aggregate", "c4_aggregate", "p3k_med", "p10k_med", "p30k_med", "follow_p3k_s",
                  "follow_p10k_s", "follow_p30k_s", "startup_s", "depth_0", "depth_1", "drafted_per_round",
                  "copy_per_round"}
# The harness reads its settings only from model files it finds no problem in: with one, the tests that go through
# it would fail on that alone, so they skip, and test_the_harness_reads_the_model names the problem.
needs_harness = unittest.skipIf(b.PROBLEMS, "the harness found a problem in the model's files")


def sh_vars(script, *names):
    """NAME=value lines from sourcing a script of this repo in sh."""
    out = subprocess.run(["sh", "-c", f'. "$1"; printf "%s\\n" {" ".join(f"${n}" for n in names)}', "sh",
                          str(REPO / script)], capture_output=True, text=True, check=True,
                         env=dict(os.environ, LLM_REPO=str(REPO))).stdout
    return dict(zip(names, out.splitlines()))


class Recipe(unittest.TestCase):
    def test_the_harness_reads_the_model(self):
        """bench.py reads the recipe, settings and noise without a problem."""
        self.assertEqual(b.PROBLEMS, [])

    @needs_harness
    def test_control_is_the_base(self):
        """The tracked control serves the recipe's launch: the production binary and pack at the recipe's launch
        args, which draft with the MTP head on Metal, on 127.0.0.1:8002, with the key required from loopback too and
        read from the environment, not argv."""
        c = b.load(HERE / "configs" / "control.json")
        flags = [x for f, v in RECIPE["launch"]["args"].items() for x in ([f] if v is None else [f, v])]
        self.assertEqual(c["argv"], [os.path.expanduser(SETTINGS["bin"]), "--model", os.path.expanduser(SETTINGS["pack"]),
                                     "--host", "127.0.0.1", "--port", "8002", "--api-key-env", "MLX_SERVE_API_KEY",
                                     "--api-key-strict", *flags, "--log-file", "off"])
        self.assertEqual((c["name"], c["env_all"]), ("control", RECIPE["launch"]["env"]))

    @needs_harness
    def test_the_noise_holds_known_metrics_and_drops_none(self):
        """Every noise metric is one the harness knows, and none of the 21 measured since w1b is gone. The noise need
        not hold every metric: compare judges a metric with no noise against the loss bar, and a mechanism metric
        not at all, so a harness may bring a metric before a window here measures its noise."""
        self.assertLessEqual(set(b.NOISE), {m for m, _ in b.METRICS})
        self.assertLessEqual(MEASURED_NOISE, set(b.NOISE))

    def test_bench_holds_no_config_outside_configs(self):
        """A window resolves a step's config against bench/ as well as bench/configs/, and the scope rule watches
        only bench/configs/: the only JSON tracked anywhere else under bench/ is the settings, noise and frozen input index."""
        tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", ":(glob)bench/**/*.json"], capture_output=True,
                                 text=True, check=True).stdout.split()
        named = {RECIPE["bench"]["settings"], RECIPE["bench"]["noise"], "bench/frozen/index.json"}
        self.assertEqual([f for f in tracked if not f.startswith("bench/configs/") and f not in named], [])
        self.assertLessEqual(named, set(tracked))

    @needs_harness
    def test_tracked_configs_pass(self):
        for f in sorted((HERE / "configs").glob("*.json")):
            with self.subTest(config=f.name):
                self.assertEqual(b.check_config(f), [])

    def test_base_runs_the_pinned_patched_build(self):
        """The bench's base is the binary deep-mountain/bench/build.sh writes for this engine pin under this repo's
        patches, which is what production runs.

        The build folder's name is the version string build.sh compiles into the binary (-Dversion), so the name is
        part of the bytes and renaming the folder would build another binary. It has to name the pin: build.sh
        refuses a production folder whose name does not start with the tag, and the convention adds the commit, so
        a pin that moves without a rebuild cannot keep pointing at the old binary. The patches are this repo's own,
        every tracked file in patches/, so a patch file added without a recipe entry fails here, as does a recipe
        entry for an untracked file that exists on one machine only.
        """
        e = RECIPE["engine"]
        tag = e["tag"][1:] if e["tag"].startswith("v") else e["tag"]
        build = Path(SETTINGS["bin"]).parent.name
        # The whole folder name, the patch set's label included, which the pin cannot give. sh_vars reads only
        # MLX_SERVE_BUILD, which lib.sh derives from pins.sh alone, so this runs where dscl does not and the
        # darwin-only test_paths_agree_with_lib is not the only thing holding the label.
        self.assertEqual(build, sh_vars("scripts/lib.sh", "MLX_SERVE_BUILD")["MLX_SERVE_BUILD"],
                         "bench/settings.json's bin and scripts/lib.sh name different build folders: a build of "
                         "the same commit under another patch set is a different binary")
        self.assertTrue(build.startswith(f"{tag}-"),
                        f"bench/settings.json's bin is in {build}, which build.sh refuses: a production build "
                        f"folder is named {tag}-SOMETHING, because its name is the version it reports")
        self.assertEqual(build[len(tag) + 1:].split("-")[0], e["commit"][:8],
                         f"the build folder {build} does not name the pinned commit {e['commit'][:8]}")
        tracked = subprocess.run(["git", "-C", str(REPO.parents[1]), "ls-files", "patches/"], capture_output=True, text=True,
                                 check=True).stdout.split()
        self.assertTrue(tracked, "production runs the patched build, so the repo tracks the patches it pins")
        self.assertEqual(sorted(p["path"] for p in e["patches"]), tracked,
                         "engine.patches and the tracked patches/ files are not the same set")

    def test_recipe_agrees_with_the_pins(self):
        """Every pin the recipe carries is scripts/pins.sh's: the engine, whose commit the corpus and the build read,
        its downloads, the release, and the pack, upstream's at its pinned revision, with the manifest that names it
        and hashes to its pin. The folder the bench serves that pack from is checked against the recipe, not the
        pack pin: since 2026-12-12 the served packs are flat folders directly under the models directory, so the
        folder no longer carries the Hugging Face repo's name and what ties it to this recipe is the model and the
        variant it names. The manifest is what says which Hugging Face pack the folder holds.

        The patch set is pinned as one hash over the patch files' bytes in the recipe's order, because the commit
        alone does not say what was built and a per-file checksum does not say in what order. The build folder's
        name no longer carries it, so nothing else here would notice a patch edited in place or a list reordered."""
        p = sh_vars("scripts/pins.sh", "MLX_SERVE_GIT", "MLX_SERVE_TAG", "MLX_SERVE_COMMIT", "MLX_SERVE_PATCHSET",
                    "ZIG_VERSION", "ZIG_SHA256", "LLAMA_DYLIB_SHA256", "LLM_SOURCE_REPO", "LLM_SOURCE_REVISION",
                    "UPSTREAM_PACK_REPO", "UPSTREAM_PACK_REVISION", "UPSTREAM_PACK_MANIFEST_SHA256")
        e = RECIPE["engine"]
        self.assertEqual((e["git"], e["tag"], e["commit"]), (p["MLX_SERVE_GIT"], p["MLX_SERVE_TAG"], p["MLX_SERVE_COMMIT"]))
        joint = hashlib.sha256()
        for q in e["patches"]:
            joint.update((REPO.parents[1] / q["path"]).read_bytes())
        self.assertEqual(joint.hexdigest()[:len(p["MLX_SERVE_PATCHSET"])], p["MLX_SERVE_PATCHSET"],
                         f"the patch set hashes to {joint.hexdigest()}, not pins.sh's {p['MLX_SERVE_PATCHSET']}: the "
                         f"patches' bytes or their order changed, so the binary is not the pinned one")
        self.assertEqual(e["deps"]["zig"], {"version": p["ZIG_VERSION"], "sha256": p["ZIG_SHA256"]})
        self.assertEqual(e["deps"]["libllama"]["sha256"], p["LLAMA_DYLIB_SHA256"])
        w = RECIPE["weights"]
        self.assertEqual(w["source"]["ref"], f"{p['LLM_SOURCE_REPO']}@{p['LLM_SOURCE_REVISION']}")
        pack = (p["UPSTREAM_PACK_REPO"], p["UPSTREAM_PACK_REVISION"])
        self.assertEqual(w["pack"], {"ref": "@".join(pack), "manifest": "config/model-pack.sha256"})
        manifest = (REPO / w["pack"]["manifest"]).read_bytes()
        self.assertTrue(manifest.decode().startswith("# {} at {}: ".format(*pack)))
        self.assertEqual(hashlib.sha256(manifest).hexdigest(), p["UPSTREAM_PACK_MANIFEST_SHA256"])
        source = (REPO / w["source"]["manifest"]).read_text()
        self.assertTrue(source.startswith("# {} at {}: ".format(p["LLM_SOURCE_REPO"], p["LLM_SOURCE_REVISION"])),
                        "config/model-source.sha256 was not written again at the pinned revision")
        self.assertEqual(Path(SETTINGS["pack"]).name.lower(), f"{RECIPE['model']}-{RECIPE['variant']}",
                         "bench/settings.json serves a folder that does not name this recipe's model and variant")

    def test_the_served_pack_is_in_a_noise_series(self):
        """A row reads the one series whose key holds it, and a series names the pack folders it holds: the folder
        bench runs serve is one of them, so the pack is not what puts a row outside every series.

        That is all this checks. It does not mean production's rows get a verdict: a key names the build too, and
        since 2026-12-12 production runs a build no series here names, so a compare over its rows reads NOISE OUT
        OF SERIES until a series is measured on that build. What this does catch is a pack folder renamed or
        repointed without the series being re-keyed, which would put the rows outside on the pack as well."""
        noise = json.loads((REPO / "bench" / "noise.json").read_text())
        folders = {m for e in noise["series"] for m in e["key"]["model"]}
        self.assertIn(Path(SETTINGS["pack"]).name, folders)

    def test_the_corpus_commits_are_explicit(self):
        """Each corpus names the mlx-serve commit it was generated at, rather than leaving it null.

        corpus.py reads `c or RECIPE["engine"]["commit"]`, so a null commit follows the engine pin. The texts are
        meant to stay put while the engine moves: the gate prompts, grow and the KLD texts are what every row was
        measured on, rows record no corpus identity, and upstream's KLD compare refuses two runs whose texts
        tokenize differently. With a null commit, moving the engine pin would silently regenerate all three. The
        gate corpus in the results home is 1,559,246 characters, which is what c05df81c generates; b0e52437 gives
        1,517,166."""
        for which, spec in SETTINGS["panel"]["corpus"].items():
            with self.subTest(corpus=which):
                self.assertRegex(str(spec["commit"]), r"\A[0-9a-f]{40}\Z",
                                 f"settings.panel.corpus.{which}.commit is {spec['commit']!r}: name the commit the "
                                 f"corpus was generated at, or it follows the engine pin")

    def test_the_local_conversion_shares_no_folder_name_with_a_series(self):
        """scripts/convert.sh writes this repo's own conversion to a folder no noise series names. A row reads its
        series by the pack folder's last path component alone (bench.py's pack_of), so two packs under that one name
        share a verdict: the conversion would draw figures from windows that served upstream's pack. Since
        2026-12-12 upstream's pack is served from a flat folder whose name the conversion's used to match."""
        name = re.search(r"^name=(\S+)$", (REPO / "scripts" / "convert.sh").read_text(), re.M)
        self.assertIsNotNone(name, "scripts/convert.sh no longer sets the pack folder with a name= line")
        noise = json.loads((REPO / "bench" / "noise.json").read_text())
        self.assertNotIn(name.group(1), {m for e in noise["series"] for m in e["key"]["model"]})

    def test_watched_revisions_are_the_pins(self):
        """deep-mountain/bench/watch.sh reads the Hugging Face repos to watch from the recipe's weights (the release
        and upstream's pack), and this repo pins no other, so the settings add none."""
        self.assertNotIn("hf", SETTINGS["watch"])

    @unittest.skipUnless(sys.platform == "darwin", "lib.sh reads the home folder with dscl")
    def test_paths_agree_with_lib(self):
        """The production binary and pack (the flat folder under lib.sh's models directory that the server finds
        the pack by), the corpus's source tree, the lock and probe's python (scripts/convert.sh's venv) are the
        paths lib.sh's scripts use."""
        v = sh_vars("scripts/lib.sh", "MLX_SERVE_BIN", "MLX_SERVE_SRC", "MLX_SERVE_HOME", "MODELS", "GPU_LOCK")
        self.assertEqual(v["MLX_SERVE_BIN"], os.path.expanduser(SETTINGS["bin"]))
        self.assertEqual(f"{v['MODELS']}/Qwen4-35B-A3B-8bit", os.path.expanduser(SETTINGS["pack"]))
        self.assertEqual(v["MLX_SERVE_SRC"], os.path.expanduser(SETTINGS["src"]))
        self.assertEqual(v["GPU_LOCK"], str(b.LOCK))
        self.assertIn("V=$MLX_SERVE_HOME/venv-qwen4-convert\n", (REPO / "scripts" / "convert.sh").read_text())
        self.assertEqual(f"{v['MLX_SERVE_HOME']}/venv-qwen4-convert/bin/python",
                         os.path.expanduser(SETTINGS["python"]["mlx"]))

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
