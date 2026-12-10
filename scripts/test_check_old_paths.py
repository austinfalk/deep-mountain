#!/usr/bin/env python3
"""Tests for scripts/check-old-paths.sh. Each case commits files in a scratch repo and runs the script on it: as a
model repo runs it, from outside its tree, or as deep-mountain runs it, from the repo's own scripts/. The old paths
are built from parts, so this file names none. Standard library and git only:

  python3 scripts/test_check_old_paths.py
"""
import re, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check-old-paths.sh"
OUT = "bench" + "/out"
OLD_HOME = "~/.mlx-serve" + "/bench/inkling"
MIGRATE = ("migrate" + "-out.sh", "migrate" + "-home.sh")
EXEMPT = re.search(r'^EXEMPT="([^"]*)"', SCRIPT.read_text(), re.M).group(1).split()


class OldPaths(unittest.TestCase):
    def repo(self, files, own_copy=False):
        """A scratch repo holding files, committed, and the script to run on it: deep-mountain's own copy in its
        scripts/ when own_copy, else this checkout's, from outside the repo, as a model repo runs it."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        if own_copy:
            files = {**files, "scripts/check-old-paths.sh": SCRIPT.read_text()}
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "c"]):
            subprocess.run(git + args, cwd=root, check=True, capture_output=True)
        script = root / "scripts" / "check-old-paths.sh" if own_copy else SCRIPT
        r = subprocess.run(["sh", str(script)], cwd=root, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_each_old_path_fails_with_its_place(self):
        for text in (f"see `{OUT}/ledger.jsonl`", f"ls {OUT}", f"cd deep-mountain/{OUT}/", f"{OLD_HOME}/PLAN.md",
                     "$HOME/.mlx-serve" + "/bench/x", f"sh deep-mountain/bench/{MIGRATE[0]}", f"{MIGRATE[1]} has run",
                     f"{OUT}\n"):
            with self.subTest(text=text):
                rc, out = self.repo({"README.md": "fine\n", "docs/a.md": f"one\n{text}\n"})
                self.assertEqual(rc, 1, out)
                self.assertIn("FAIL docs/a.md:2:", out)
                self.assertNotIn("README.md", out)

    def test_the_results_home_and_lookalikes_pass(self):
        rc, out = self.repo({"a.md": "~/.deep-mountain/bench/inkling\nbench/output.txt\nmybench/out\n"
                                     "~/.mlx-serve/benchmarks\n~/.mlx-serve/builds\n~/.mlx-serve/window.lock\n"})
        self.assertEqual(rc, 0, out)
        self.assertIn("ok   results paths", out)

    def test_a_model_repo_has_no_exemptions(self):
        """The bench files exempt in deep-mountain are not exempt in a model repo, nor is a copy of the script."""
        rc, out = self.repo({"bench/README.md": f"{OUT}\n", "scripts/check-old-paths.sh": f"{OUT}\n"})
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL bench/README.md:1:", out)
        self.assertIn("FAIL scripts/check-old-paths.sh:1:", out)

    def test_deep_mountain_exempts_its_bench_files_while_they_name_an_old_path(self):
        files = {f: f"{OLD_HOME}\n" for f in EXEMPT}
        rc, out = self.repo(files, own_copy=True)
        self.assertEqual(rc, 0, out)
        rc, out = self.repo({**files, "serve/README.md": f"{OUT}\n"}, own_copy=True)
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL serve/README.md:1:", out)

    def test_an_exemption_that_names_no_old_path_fails(self):
        """So the list shrinks when bench/ drops the migration, and a deleted file's entry goes with it."""
        files = {f: f"{OLD_HOME}\n" for f in EXEMPT}
        for gone in (EXEMPT[0], EXEMPT[-1]):
            for change in ("clean", "deleted"):
                with self.subTest(file=gone, change=change):
                    rest = {f: t for f, t in files.items() if f != gone}
                    rc, out = self.repo({**rest, gone: "clean\n"} if change == "clean" else rest, own_copy=True)
                    self.assertEqual(rc, 1, out)
                    self.assertIn(f"FAIL {gone}: exempt, but names no old path", out)


if __name__ == "__main__":
    unittest.main()
