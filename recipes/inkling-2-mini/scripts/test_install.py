"""Run the installer against a scratch home with fake downloads, jobs and a fake converter."""
import os, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONFIG = """
touch loaded
LLM_USER=test
id() { if [ "$1" = -un ]; then echo test; else echo 501; fi; }
dscl() { echo "NFSHomeDirectory: $HOME"; }
brew() { echo brew >>calls; }
git() { echo "$MLX_SERVE_COMMIT"; }
python3() { echo MLX_SERVE_LABEL=server; }
launchctl() { return "$JOB"; }
curl() {
    echo download >>calls
    if [ "$FAULT" = download ]; then echo changed >owner; fi
    printf part
}
"""

GUARD = """
import os
from pathlib import Path
state = Path("owner").read_text().strip()
if state != os.environ.get("DM_LOGIN_GENERATION", state):
    raise SystemExit(1)
print(state)
"""


class Install(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "recipes" / ROOT.name
        for name in ("scripts/1-install.sh", "scripts/pins.sh", "scripts/lib.sh",
                     "../../serve/lib.sh", "../../scripts/gpu-lock.sh"):
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dst)
        (self.root / "../../serve/ownership.py").write_text(GUARD)
        (self.root.parents[1] / "config.env").write_text(CONFIG)
        (self.root / "owner").write_text("legacy")
        self.config = self.root / "config"
        self.config.mkdir()
        for kind in ("model-source", "draft-source", "model-pack"):
            (self.config / f"{kind}.sha256").touch()
        self.data = self.root / ".mlx-serve"
        self.pack = self.data / "models/Inkling-2-Mini-8bit"

    def install(self, uid=501, **options):
        entry = self.root / "scripts/1-install.sh"
        entry.write_text((ROOT / "scripts/1-install.sh").read_text().replace("/usr/bin/id -u", f"echo {uid}"))
        result = subprocess.run(["/bin/sh", "scripts/1-install.sh"], cwd=self.root,
                                env=dict(HOME=str(self.root), PATH=os.environ["PATH"],
                                         **{"JOB": "113", "FAULT": "", **options}),
                                timeout=15, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result)
        self.assertFalse((self.data / "window.lock").exists())
        return result.stderr

    def test_root_refuses_before_configuration(self):
        self.assertIn("without sudo", self.install(uid=0))
        self.assertFalse((self.root / "loaded").exists())

    def test_stale_generation_refuses_before_configuration(self):
        self.assertIn("login ownership", self.install(DM_LOGIN_GENERATION="stale"))
        self.assertFalse((self.root / "loaded").exists())
        self.assertFalse(self.data.exists())

    def test_registered_or_unknown_job_blocks_packages_and_downloads(self):
        for status in ("0", "5"):
            self.install(JOB=status)
            self.assertFalse((self.root / "calls").exists())

    def test_handoff_during_download_leaves_only_the_partial_file(self):
        (self.config / "model-source.sha256").write_text("unused 4 weights\n")
        self.assertIn("login generation", self.install(FAULT="download"))
        self.assertEqual([p.name for p in (self.data / "sources").glob("*/*")], ["weights.part"])
        self.assertFalse(self.pack.exists())

    def test_handoff_during_conversion_preserves_the_installed_pack(self):
        self.pack.mkdir(parents=True)
        (self.pack / "original").touch()
        converter = self.data / "builds/src/tests/convert_inkling2.py"
        converter.parent.mkdir(parents=True)
        converter.touch()
        tools = self.data / "builds/venv/bin"
        tools.mkdir(parents=True)
        for name, command in (("pip", ":"), ("python", "echo changed > owner")):
            program = tools / name
            program.write_text("#!/bin/sh\n" + command + "\n")
            program.chmod(0o755)
        self.assertIn("login generation", self.install())
        self.assertTrue((self.pack / "original").exists())


if __name__ == "__main__":
    unittest.main()
