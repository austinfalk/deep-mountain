#!/usr/bin/env python3
"""Tests for scripts/check-metal.py: each case stages files in a scratch repo and runs the check on it, as check.sh
does, from the repo's top level. Standard library and git only:

  python3 scripts/test_check_metal.py
"""
import subprocess, sys, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check-metal.py"
TOOL = "import mlx.core as mx\n\ndef run():\n    return mx.zeros(1)\n"
TOOLS = {  # modules that are not tests: the first four load MLX as they load, the last only when a function runs
    "tool.py": TOOL,
    "try_tool.py": "try:\n    import mlx.core as mx\nexcept ImportError:\n    mx = None\n",
    "scripts/gpu-tool.py": "import mlx_lm\n",
    "helper.py": "import tool\n",
    "scripts/lazy-tool.py": "def load():\n    from mlx_lm import load\n    return load\n",
    "pkg/gpu.py": "import mlx\n",
    "main_tool.py": 'def f():\n    return 1\n\n\nif __name__ == "__main__":\n    import mlx\n',  # MLX as a script only
    "plain.py": "def tool():\n    return 1\n",  # a function named as a tool is
}
GUARDED = {
    "test_try.py": 'import os\nMETAL = os.environ.get("DM_METAL_TESTS") == "1"\ntry:\n    if not METAL:\n'
                   '        raise ImportError("off")\n    import mlx.core as mx\nexcept ImportError:\n    mx = None\n',
    "test_if.py": 'import os\nif os.environ.get("DM_METAL_TESTS") == "1":\n    import mlx_lm\n',
    "test_skip.py": 'import os, unittest\nif os.environ.get("DM_METAL_TESTS") != "1":\n'
                    '    raise unittest.SkipTest("off")\nimport tool\n',
    "test_none.py": "import json\nimport mlxtra\n",  # another package whose name starts with mlx
    "test_else.py": 'import os\nif os.environ.get("DM_METAL_TESTS") != "1":\n    mx = None\nelse:\n'
                    '    import mlx.core as mx\n',
    "test_class.py": 'import os, unittest\nMETAL = os.environ.get("DM_METAL_TESTS") == "1"\n\n\n'
                     '@unittest.skipUnless(METAL, "off")\nclass T(unittest.TestCase):\n    def test_it(self):\n'
                     '        import mlx.core\n',
    "test_source.py": 'from pathlib import Path\nTEXT = Path("scripts/gpu-tool.py").read_text()\n',  # loads nothing
    "test_lazy.py": 'import importlib.util\nspec = importlib.util.spec_from_file_location("lazy", '
                    '"scripts/lazy-tool.py")\n',
    "test_main.py": "import main_tool\n",
    "test_fn.py": "from plain import tool\n",
    "test_zero.py": 'import os\nif os.environ.get("DM_METAL_TESTS", "0") == "0":\n    raise SystemExit\nimport mlx\n',
}


class CheckMetal(unittest.TestCase):
    def check(self, files):
        """check-metal.py's exit code and output on a scratch repo holding files, staged."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for path, text in {**TOOLS, **files}.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
        r = subprocess.run([sys.executable, str(SCRIPT)], cwd=root, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_a_guarded_import_passes(self):
        rc, out = self.check(GUARDED)
        self.assertEqual((rc, out), (0, "ok   no test loads MLX without DM_METAL_TESTS=1\n"))

    def test_an_import_without_the_opt_in_fails_with_its_place(self):
        for path, text, line in (
                ("test_top.py", "import os\nimport mlx.core as mx\n", 2),
                ("sub/test_from.py", "from mlx_lm import load\n", 1),
                ("test_tool.py", "import tool\n", 1),  # a module that imports mlx at its top level
                ("test_late.py", 'import os\nimport mlx\nif os.environ.get("DM_METAL_TESTS") != "1":\n    raise '
                                 'SystemExit\n', 2),  # the guard must come first
                ("test_in_def.py", "def setUpModule():\n    import mlx.core\n", 2),
                ("test_open_if.py", 'import os\nif os.environ.get("DM_METAL_TESTS") != "1":\n    print("off")\n'
                                    "import mlx\n", 4),  # an if that does not leave guards nothing after it
                ("test_else_on.py", 'import os\nif os.environ.get("DM_METAL_TESTS") == "1":\n    pass\nelse:\n'
                                    "    import mlx\n", 5),  # the else of an opt-in runs without it
                ("test_skip_on.py", 'import os, unittest\nif os.environ.get("DM_METAL_TESTS") == "1":\n'
                                    '    raise unittest.SkipTest("on")\nimport mlx\n', 4),  # leaves the wrong way
                ("test_try_tool.py", "import try_tool\n", 1),  # a tool's import in a block at its top level
                ("test_helper.py", "import helper\n", 1),  # a module that loads a tool
                ("test_from_pkg.py", "from pkg import gpu\n", 1),
                ("test_none_on.py", 'import os\nif os.environ.get("DM_METAL_TESTS") is None:\n    import mlx\n',
                 3),  # true with the opt-in off
                ("test_spec.py", 'import importlib.util\nspec = importlib.util.spec_from_file_location("g", '
                                 '"scripts/gpu-tool.py")\n', 2),  # a hyphenated tool, loaded by its path
                ("test_runpy.py", 'import runpy\nrunpy.run_path("tool.py")\n', 2),
                ("test_child.py", 'import subprocess, sys\nsubprocess.run([sys.executable, "scripts/gpu-tool.py"])\n',
                 2)):
            with self.subTest(path):
                rc, out = self.check({**GUARDED, path: text})
                self.assertEqual(rc, 1, out)
                self.assertEqual(out, f"FAIL {path}:{line}: loads MLX, or a tool that does, without the "
                                      "DM_METAL_TESTS=1 opt-in\n")

    def test_a_tool_that_is_not_a_test_may_import_mlx(self):
        rc, out = self.check({"scripts/convert.py": "import mlx.core as mx\nfrom mlx_lm.utils import load_model\n"})
        self.assertEqual(rc, 0, out)

    def test_this_repo_passes(self):
        """bench/test_mlxlm_collect.py imported mlx whenever a python had it: it now asks DM_METAL_TESTS first."""
        r = subprocess.run([sys.executable, str(SCRIPT)], cwd=SCRIPT.parent, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
