#!/usr/bin/env python3
"""Tests for scripts/check-old-paths.sh. Each case commits files in a scratch repo and runs the script on it: as a
model repo runs it, from outside its tree, or as deep-mountain runs it, from the repo's own scripts/. The old paths
are built from parts, so this file names none. Standard library and git only:

  python3 scripts/test_check_old_paths.py
"""
import os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check-old-paths.sh"
OUT = "bench" + "/out"
OLD_HOME = "~/.mlx-serve" + "/bench/inkling"
MIGRATE = ("migrate" + "-out.sh", "migrate" + "-home.sh")
EXEMPT = re.search(r'^EXEMPT="([^"]*)"', SCRIPT.read_text(), re.M).group(1).split()


class OldPaths(unittest.TestCase):
    def repo(self, files, own_copy=False, setup=(), env=None):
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
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always"]
        for args in (["init", "-q"], *setup, ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "c"]):
            subprocess.run(git + args, cwd=root, check=True, capture_output=True)
        script = root / "scripts" / "check-old-paths.sh" if own_copy else SCRIPT
        r = subprocess.run(["sh", str(script)], cwd=root, capture_output=True, text=True, env=env)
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
                                     "~/.mlx-serve/benchmarks\n~/.mlx-serve/builds\n~/.mlx-serve/window.lock\n"
                                     "brew " + "migrate" + "-homebrew\n" + "migrate" + "-outbox\n"
                                     "auto" + "migrate" + "-home\ndb-" + "migrate" + "-out\n"})
        self.assertEqual(rc, 0, out)
        self.assertIn("ok   results paths", out)

    def test_outside_a_repo_it_fails(self):
        with tempfile.TemporaryDirectory() as t:
            r = subprocess.run(["sh", str(SCRIPT)], cwd=t, capture_output=True, text=True,
                               env={"PATH": "/usr/bin:/bin",
                                    "GIT_CEILING_DIRECTORIES": os.path.dirname(os.path.realpath(t))})
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("ok   results paths", r.stdout)

    def test_a_git_grep_that_fails_fails(self):
        """git grep exits 1 on no match and above 1 on an error, which must not read as a clean repo."""
        real = shutil.which("git")
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "git").write_text(f'#!/bin/sh\nfor a; do [ "$a" = grep ] && exit 128; done\nexec "{real}" "$@"\n')
            (Path(t) / "git").chmod(0o755)
            env = {**os.environ, "PATH": f"{t}:{os.environ['PATH']}"}
            for own_copy in (False, True):
                with self.subTest(own_copy=own_copy):
                    files = {f: f"{OLD_HOME}\n" for f in EXEMPT} if own_copy else {"README.md": "fine\n"}
                    rc, out = self.repo(files, own_copy=own_copy, env=env)
                    self.assertEqual(rc, 2, out)
                    self.assertIn("FAIL git grep exited 128", out)
                    self.assertNotIn("ok   results paths", out)

    def test_a_submodule_is_its_own_repo_to_check(self):
        """deep-mountain, a model repo's submodule, keeps its exemptions to itself: a model repo with
        submodule.recurse set still checks only its own files."""
        with tempfile.TemporaryDirectory() as t:
            sub = Path(t) / "sub"
            sub.mkdir()
            (sub / "a.md").write_text(f"{OUT}\n")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always"]
            for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "c"]):
                subprocess.run(git + args, cwd=sub, check=True, capture_output=True)
            rc, out = self.repo({"README.md": "fine\n"},
                                setup=[["submodule", "add", "-q", str(sub), "deep-mountain"],
                                       ["config", "submodule.recurse", "true"]])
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
