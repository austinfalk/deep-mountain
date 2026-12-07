#!/usr/bin/env python3
"""Tests for scripts/check-public.sh on text given on stdin.

  python3 scripts/test_check_public.py
"""
import importlib.util, subprocess, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKEN = "hf_" + "Z" * 34
SHAPES = (TOKEN, '"sk-' + "b" * 24, "sk-proj-" + "e-" * 20, "sk-ant-api03-" + "f" * 30, "ghp_" + "c" * 36,
          "github_pat_" + "d" * 40)


def scan(text):
    r = subprocess.run(["sh", str(HERE / "check-public.sh"), "--stdin"], input=text, capture_output=True, text=True)
    return r.returncode, r.stdout


class Public(unittest.TestCase):
    def test_home_paths(self):
        for text in ("/" + "Users/bob/x", "/" + "home/bob/x"):
            self.assertIn("home directory path", scan(text)[1], text)
        self.assertEqual(scan("/Users/$USER and /home/<name>")[0], 0)

    def test_tokens_are_found_and_never_printed(self):
        for text in SHAPES:
            code, out = scan(f"key {text}\n")
            self.assertEqual(code, 1, text)
            self.assertIn("token", out)
            self.assertNotIn(text.lstrip('"')[6:], out)
        self.assertEqual(scan("task-" + "a" * 30 + " and shf_" + "x" * 40)[0], 0)

    def test_check_recipe_scans_the_same_shapes(self):
        spec = importlib.util.spec_from_file_location("check_recipe", HERE / "check-recipe.py")
        cr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cr)
        for text in SHAPES:
            self.assertTrue(cr.TOKEN.search(f"key {text}"), text)
        self.assertFalse(cr.TOKEN.search("task-" + "a" * 30))


if __name__ == "__main__":
    unittest.main()
