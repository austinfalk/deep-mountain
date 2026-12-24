"""Disposable assets only. No launchd, sandbox, GPU, installed key or privileged operation."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import layout
import service
from test_layout import LayoutFixture
import trial


class Trial(LayoutFixture):
    def setUp(self):
        super().setUp()
        self.user = SimpleNamespace(pw_name="_fixture", pw_uid=os.getuid() + 1, pw_gid=os.getgid() + 1,
                                    pw_shell="/usr/bin/false", pw_dir="/private/var/db/fixture")
        self.base = self.home / "protected"
        for mock in (patch.object(trial, "BASE", self.base),
                     patch.object(trial.pwd, "getpwnam", return_value=self.user),
                     patch.object(trial.grp, "getgrgid", return_value=SimpleNamespace(gr_name="_fixture"))):
            mock.start()
            self.addCleanup(mock.stop)
        self.review = layout.manifest(self.root, layout.inventory(self.home, ["variant"]))
        self.launcher = self.home / "trial-exec"
        self.launcher.write_bytes(b"fixture")
        self.out = self.home / "candidate"
        self.target = trial.location("sample")

    def prepare(self):
        with patch.object(service, "private_key", side_effect=AssertionError):
            trial.prepare(self.home, self.review, "_fixture", "sample", self.launcher, self.out)
        return json.loads((self.out / "trial.json").read_bytes())

    def test_only_the_reviewed_model_and_pinned_flags_reach_the_job(self):
        login = self.paths["launch"]
        login.write_text(json.dumps(dict(json.loads(login.read_text()), args={"--ctx-size": "99999"})))
        before = login.read_bytes()
        rec = self.prepare()
        self.assertEqual(login.read_bytes(), before)
        self.assertFalse(self.base.exists())
        job = plistlib.loads((self.out / "job.plist").read_bytes())
        self.assertFalse(job["KeepAlive"] or job["RunAtLoad"] or job["InitGroups"])
        self.assertEqual(job["UserName"], job["GroupName"])
        self.assertEqual(job["Label"], service.LABEL + "-trial")
        self.assertNotIn("EnvironmentVariables", job)
        spec = json.loads((self.out / "client.json").read_bytes())
        self.assertEqual(spec, rec["spec"])
        self.assertEqual(spec["uid"], self.user.pw_uid)
        self.assertEqual(spec["listed"], "variant:4096")
        self.assertNotEqual(spec["port"], service.PORT)
        argv = spec["argv"]
        self.assertEqual(job["ProgramArguments"][7:], argv)
        self.assertEqual(job["ProgramArguments"][3], str(self.target / "runtime-home"))
        self.assertIn("--api-key-strict", argv)
        self.assertIn("--no-plugins", argv)
        self.assertNotIn("--model-dir", argv)
        self.assertEqual(argv[argv.index("--prefill-chunk") + 1], "512")
        self.assertEqual(argv[argv.index("--host") + 1], service.HOST)
        self.assertNotIn("private-client-value", json.dumps(rec))
        self.assertNotIn(str(self.root), json.dumps(rec))
        self.assertEqual(json.loads((self.out / trial.SETTINGS).read_bytes()),
                         {str(self.target / "release/served/variant"): {"max_ops_per_buffer": 123}})
        profile = (self.out / "trial.sb").read_text()
        for fragment in ("(deny network*)", "(deny file-write*)", "(deny process-fork)", "(deny process-exec)",
                         str(self.user.pw_dir), argv[0], f"localhost:{trial.PORT}"):
            self.assertIn(fragment, profile)
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_empty_entry_preserved(self):
        plan = trial.plan_for(self.home, self.review)
        plan["models"]["variant"]["settings"] = {}
        files, _ = trial.render(plan, self.user, "sample")
        self.assertEqual(json.loads(files[trial.SETTINGS]), {str(self.target / "release/served/variant"): {}})

    def test_never_publish_in_the_live_tree(self):
        for parent in (self.root, self.paths["served"], self.paths["launch"].parent):
            self.out = parent / "trial"
            with self.assertRaisesRegex(ValueError, "outside installed"):
                self.prepare()
            self.assertFalse(self.out.exists())

    def test_cli_binds_review_before_preflight(self):
        rec = self.prepare()
        data = (self.out / "trial.json").read_bytes()
        argv = ["trial.py", "verify", "--sha256", hashlib.sha256(data).hexdigest()]
        with patch.object(sys, "argv", argv), patch.object(trial, "verify") as verify:
            with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data + b" "))), self.assertRaises(ValueError):
                trial.main()
            verify.assert_not_called()
            with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data))), patch.object(sys, "stdout", io.StringIO()):
                trial.main()
            verify.assert_called_once_with(rec)

    def test_refuse_unreviewed_selection_paths_and_accounts(self):
        for tag in ("../other", "a/b", "", "a\"", "ab\n"):
            with self.assertRaises(ValueError):
                trial.location(tag)
        for field, value in (("pw_uid", 0), ("pw_uid", os.geteuid()), ("pw_gid", 0),
                             ("pw_shell", "/bin/sh"), ("pw_dir", "/tmp"), ("pw_dir", "/private/var/db/evil\"")):
            with self.subTest(field=field), patch.object(self.user, field, value), self.assertRaises(ValueError):
                self.prepare()
        self.review["links"]["served/variant"] = "../models/base"
        with self.assertRaises(ValueError):
            self.prepare()
        self.review = layout.manifest(self.root, layout.inventory(self.home))
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def stage(self):
        rec = self.prepare()
        target = self.target
        target.mkdir(parents=True)
        (self.base / "gate").touch(mode=0o640)
        for name in rec["generated"]:
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.out / name, target / name)
        shutil.copyfile(self.launcher, target / "trial-exec")
        release = target / "release"
        for name in self.review["sha256"]:
            (release / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.root / name, release / name)
        for name, dest in self.review["links"].items():
            (release / name).parent.mkdir(parents=True, exist_ok=True)
            (release / name).symlink_to(dest)
        for folder, _, files in os.walk(target):
            Path(folder).chmod(0o750)
            for name in files:
                (Path(folder) / name).chmod(0o750 if name in ("trial-exec", "mlx-serve") else 0o640)
        (target / "secrets").mkdir(mode=0o750)
        key = target / "secrets/trial-key"
        key.write_text(secrets.token_hex(24))
        key.chmod(0o600)
        return rec

    def verify(self, rec, bad_owner=None):
        # Simulate only ownership and trusted system parents. Read the real fixture tree and hashes.
        original = Path.lstat
        def metadata(path):
            info = original(path)
            values = list(info)
            values[4] = self.user.pw_uid if path == bad_owner else 0
            values[5] = self.user.pw_gid
            if path in self.base.parents:
                values[0] = stat.S_IFDIR | 0o755
            return os.stat_result(values)
        with patch.object(Path, "lstat", metadata), patch.object(os, "geteuid", return_value=self.user.pw_uid), \
                patch.object(os, "getegid", return_value=self.user.pw_gid), patch.object(trial.asset_copy, "_no_acl"), \
                patch.object(service, "private_key") as check:
            trial.verify(rec)
            check.assert_called_once_with(self.target / "secrets/trial-key")

    def test_verified_tree_and_denials(self):
        rec = self.stage()
        self.verify(rec)
        with self.assertRaises(ValueError):
            trial.verify(rec)
        for path in (self.base, self.target / "release/models", self.target / "trial.sb"):
            with self.assertRaises(ValueError):
                self.verify(rec, path)
        for name in ("enabled", "release/extra", "runtime-home/extra"):
            extra = self.target / name
            extra.touch()
            with self.assertRaises(ValueError):
                self.verify(rec)
            extra.unlink()
        shard = self.target / "release/models/variant/model.safetensors"
        shard.chmod(0o660)
        with self.assertRaises(ValueError):
            self.verify(rec)
        shard.chmod(0o640)
        shard.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "differs from review"):
            self.verify(rec)
        shard.unlink()
        with self.assertRaises(ValueError):
            self.verify(rec)

    def test_changed_links_and_profile_stop_before_credentials(self):
        rec = self.stage()
        with patch.object(service, "file_launch", side_effect=AssertionError):
            for name in self.review["links"]:
                link = self.target / "release" / name
                old = os.readlink(link)
                link.unlink()
                link.symlink_to(self.home)
                with self.assertRaises(ValueError):
                    self.verify(rec)
                link.unlink()
                link.symlink_to(old)
            (self.target / "trial.sb").write_text("(allow default)")
            with self.assertRaises(ValueError):
                self.verify(rec)


class Gate(unittest.TestCase):
    def test_real_exec_inherits_exclusive_lock_and_clean_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # Exercise the same launch function with caller-owned fixture controls and a harmless child.
            harness = root / "probe.c"
            harness.write_text('#define main production_main\n#include "trial-exec.c"\n#undef main\n'
                               'int main(int argc, char **argv) { return argc > 4 ? launch(argv, getuid()) : 1; }\n')
            exe = root / "probe"
            subprocess.run(["cc", "-Wall", "-Werror", "-I", str(Path(__file__).parent), str(harness), "-o", str(exe)],
                           check=True)
            gate, marker = root / "gate", root / "enabled"
            gate.touch(mode=0o400)
            os.chown(gate, -1, os.getgid())
            probe = """import fcntl, os, sys
assert 'INHERITED' not in os.environ
assert os.environ['HOME'] == sys.argv[2] and os.environ['TMPDIR'] == sys.argv[2] + '/'
with open(sys.argv[1]) as other:
    try: fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: sys.exit(0)
sys.exit(1)
"""
            def run():
                return subprocess.run([exe, gate, marker, root, sys.executable, "-IB", "-c", probe, gate, root],
                                      env={"INHERITED": "yes"}, timeout=10).returncode
            self.assertEqual(run(), 74)
            marker.write_text("trial\nextra")
            marker.chmod(0o600)
            os.chown(marker, -1, os.getgid())
            self.assertEqual(run(), 74)
            marker.write_text("trial\n")
            self.assertEqual(run(), 0)
            with gate.open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(run(), 73)
            gate.unlink()
            gate.symlink_to(marker)
            self.assertEqual(run(), 73)


if __name__ == "__main__":
    unittest.main()
