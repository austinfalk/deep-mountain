"""Exercise recipe safeguards in a single scratch checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Rules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "recipes" / "tiny"
        (self.root / "scripts").mkdir()
        (self.folder / "scripts").mkdir(parents=True)
        (self.folder / "bench").mkdir()
        (self.root / "bench").mkdir()
        for f in ("check-rules.sh", "check-scope.py"):
            shutil.copy(HERE / f, self.root / "scripts")
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.repo_json = self.folder / "recipe.json"
        self.settings = self.folder / "bench/settings.json"
        self.settings.write_text('{"bin":"old", "panel":{"size":2}}')
        (self.folder / "bench/noise.json").write_text("{}")
        self.repo_json.write_text(json.dumps({"engine": {}, "weights": {}, "launch": {},
                                              "bench": {"settings": "bench/settings.json", "noise": "bench/noise.json"}}))
        self.commit()
        self.base = self.git("rev-parse", "HEAD")
        (self.root / "bench/bench.py").write_text("# new harness\n")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True,
                                       env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}).strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def check(self, error=None):
        result = subprocess.run(["sh", "scripts/check-rules.sh", self.base], cwd=self.root,
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stdout + result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_settings_and_what_the_harness_measures(self):
        self.settings.write_text('{"bin":"new", "panel":{"size":2, "optional":true}}')
        self.commit()
        self.check()
        self.settings.write_text('{"bin":"new", "panel":{"size":3}}')
        self.commit()
        self.check("harness PR scope")

    def test_changed_engine(self):
        data = json.loads(self.repo_json.read_bytes())
        data["engine"]["tag"] = "new"
        self.repo_json.write_text(json.dumps(data))
        self.commit()
        self.check("harness PR scope")

    def test_unsafe_script_and_link(self):
        script = self.folder / "scripts/prepare.sh"
        script.write_text('echo "$KEY"\nlaunchctl bootstrap\n')
        self.git("add", "-A")
        self.check("prints the API key")
        self.check("LaunchAgent")
        script.unlink()
        script.symlink_to("../recipe.json")
        self.git("add", "-A")
        self.check("regular files only")


if __name__ == "__main__":
    unittest.main()
