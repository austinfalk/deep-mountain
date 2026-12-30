"""Disposable recipe fixtures with fake ownership, downloads and collectors. No model or network use."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUARD = """
import os
from pathlib import Path
home = Path(os.environ["HOME"])
owner = (home / "owner").read_text().strip()
if owner == "hold":
    raise SystemExit(1)
print(owner)
"""
CONFIG = """
touch configured
LLM_USER=fixture
id() { echo 501; }
dscl() { echo "NFSHomeDirectory: $HOME"; }
tmutil() { :; }
curl() { echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa > "$HOME/owner"; printf abc; }
"""


class Ownership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "recipes" / REPO.name
        scripts = self.root / "scripts"
        scripts.mkdir(parents=True)
        for name in ("lib.sh", "pins.sh", "convert.sh", "fetch.sh", "convert.py", "stream-check.py"):
            shutil.copy(REPO / "scripts" / name, scripts)
        for name in ("convert.sh", "fetch.sh"):
            entry = scripts / name
            entry.write_text(entry.read_text().replace("/usr/bin/id -u", "echo 501"))
        dm = self.root.parents[1]
        self.bench = dm / "bench"
        self.bench.mkdir(parents=True)
        shutil.copy(REPO.parents[1] / "bench" / "login_owner.py", self.bench)
        (dm / "scripts").mkdir()
        shutil.copy(REPO.parents[1] / "scripts/gpu-lock.sh", dm / "scripts")
        (dm / "serve").mkdir()
        (dm / "serve" / "ownership.py").write_text(GUARD)
        (dm / "config.env").write_text(CONFIG)
        self.owner = self.root / "owner"
        self.owner.write_text("legacy")

    def run_script(self, name, *args, **env):
        command = [sys.executable, "-IS"] if name.endswith(".py") else ["/bin/sh"]
        return subprocess.run([*command, "scripts/" + name, *args], cwd=self.root, timeout=10,
                              env={"HOME": str(self.root), "PATH": os.environ["PATH"], **env},
                              capture_output=True, text=True)

    def test_refuses_before_configuration_or_mlx(self):
        for owner, env in (("hold", {}), ("", {}), ("unknown", {}), ("a" * 32, {"DM_LOGIN_GENERATION": "legacy"})):
            self.owner.write_text(owner)
            for name, args in (("convert.sh", []), ("fetch.sh", []), ("convert.py", ["src", "dst"]),
                               ("stream-check.py", [])):
                with self.subTest(owner=owner, name=name):
                    result = self.run_script(name, *args, **env)
                    self.assertEqual(result.returncode, 1, result)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertFalse((self.root / "configured").exists())
                    self.assertFalse((self.root / ".mlx-serve").exists())

    def test_handoff_during_download_leaves_pack_unpublished(self):
        (self.root / "manifest").write_text("# example/model at rev:\nignored 3 file\n")
        result = self.run_script("fetch.sh", "example/model", "rev", "manifest")
        self.assertNotEqual(result.returncode, 0, result)
        folder = self.root / ".mlx-serve" / "models" / "example" / "model"
        self.assertEqual((folder / "file.part").read_text(), "abc")
        self.assertFalse((folder / "file").exists())
        self.assertFalse((folder / ".verified-rev").exists())

    def test_handoff_between_collectors_releases_own_lock_and_stops(self):
        (self.root / "bench").mkdir()
        (self.root / "bench" / "settings.json").write_text('{"reference":"fixture"}')
        (self.bench / "bench.py").write_text('print("fixture")')
        (self.bench / "mlxlm_collect.py").write_text("""
from pathlib import Path
import sys
Path("second" if "--stream" in sys.argv else "first").touch()
Path("owner").write_text("a" * 32)
""")
        # Supply a synthetic cut so no model code is imported.
        stream = self.root / "scripts" / "stream-check.py"
        stream.write_text(stream.read_text().replace("cut(src, DST, layers)", "DST.mkdir(parents=True)"))
        result = self.run_script("stream-check.py")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("login ownership", result.stderr)
        self.assertTrue((self.root / "first").exists())
        self.assertFalse((self.root / "second").exists())
        self.assertFalse((self.root / ".mlx-serve" / "window.lock").exists())


if __name__ == "__main__":
    unittest.main()
