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

    def prepare(self, *, installed_selection=False):
        with patch.object(service, "private_key", side_effect=AssertionError):
            trial.prepare(self.home, self.review, "_fixture", "sample", self.launcher, self.out,
                          installed_selection=installed_selection)
        return json.loads((self.out / "trial.json").read_bytes())

    def test_only_the_reviewed_model_and_pinned_flags_reach_the_job(self):
        login = self.paths["launch"]
        login.write_text(json.dumps(dict(json.loads(login.read_text()), args={"--ctx-size": "99999"})))
        before = login.read_bytes()
        rec = self.prepare()
        self.assertEqual(rec["schema"], "deep-mountain/trial/v1")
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

    def stage(self, *, installed_selection=False):
        rec = self.prepare(installed_selection=installed_selection)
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

    def pin_recipe(self, recipe):
        name = recipe["model"]
        cache = self.paths["recipes"] / (name + ".git")
        (cache / "recipe.json").write_text(json.dumps(recipe))
        git = ["git", "-C", str(cache)]
        subprocess.run(git + ["-c", "user.name=Test", "-c", "user.email=fixture",
                              "-c", "commit.gpgsign=false", "commit", "-qam", name], check=True)
        pin = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
        for path in (service.REGISTRY, self.paths["launch"]):
            data = json.loads(path.read_text())
            data["recipes"][name] = {"commit": pin}
            path.write_text(json.dumps(data))

    def pin_engine(self):
        recipe = json.loads((self.paths["recipes"] / "base.git/recipe.json").read_text())
        recipe["engine"] = {"name": "mlx-serve", "git": "https://example.org/mlx-serve.git", "tag": "v1",
                            "commit": "a" * 40, "patches": [{"path": "patches/buffers.patch", "sha256": "b" * 64}],
                            "deps": {"zig": {"version": "0.17.0", "sha256": "c" * 64}}}
        self.pin_recipe(recipe)

    def second_recipe(self, ctx="4096", withdrawn=False, patch_hash="b" * 64):
        # Give the variant its own pinned recipe, distinct limits and the same drafter.
        self.pin_engine()
        cache = self.paths["recipes"] / "variant.git"
        shutil.copytree(self.paths["recipes"] / "base.git", cache)
        recipe = json.loads((cache / "recipe.json").read_text())
        recipe.update(model="variant", withdrawn=withdrawn, launch={"args": {"--ctx-size": ctx}, "env": {}})
        recipe["engine"]["patches"][0]["sha256"] = patch_hash
        digest = hashlib.sha256(b"different").hexdigest()
        (cache / "pack.sha256").write_text(f"{digest} model.safetensors\n")
        self.pin_recipe(recipe)
        for path in (self.paths["launch"], service.SERVE_JSON, self.paths["settings"]):
            data = json.loads(path.read_text())
            if path in (self.paths["launch"], service.SERVE_JSON):
                data["models"]["variant"]["recipe"] = "variant"
                data["default"] = "variant"
            if path == self.paths["launch"]:
                data["models"]["variant"]["settings"] = {}
            if path == self.paths["settings"]:
                data[str(self.paths["served"] / "variant")] = {}
            path.write_text(json.dumps(data))
        self.review = layout.manifest(self.root, layout.inventory(self.home))

    def test_selection_uses_catalog_default_and_both_settings(self):
        self.second_recipe()
        rec = self.stage(installed_selection=True)
        self.assertEqual(rec["schema"], trial.SELECTION_SCHEMA)
        self.assertEqual(rec["spec"]["listed"], "variant:4096 base:4096")
        argv = rec["spec"]["argv"]
        served = self.target / "release/served"
        self.assertEqual(argv[argv.index("--model") + 1], str(served / "variant"))
        self.assertEqual(argv[argv.index("--model-dir") + 1], str(served))
        self.assertEqual(plistlib.loads((self.out / "job.plist").read_bytes())["ProgramArguments"][7:], argv)
        self.assertEqual(json.loads((self.out / trial.SETTINGS).read_bytes()),
                         {str(served / "base"): {"max_ops_per_buffer": 123}, str(served / "variant"): {}})
        self.verify(rec)
        with patch.object(service, "file_launch", side_effect=AssertionError):
            links = {**rec["assets"]["links"], "served/variant": "../models/base"}
            with self.assertRaisesRegex(ValueError, "same pack"):
                self.verify({**rec, "assets": dict(rec["assets"], links=links)})
            with patch.object(trial, "PORT", service.PORT), self.assertRaisesRegex(ValueError, "separate port"):
                self.verify(rec)
            for change in ({"schema": trial.SCHEMA}, {"schema": "unknown"},
                           {"plan": dict(rec["plan"], default="base")},
                           {"assets": dict(rec["assets"], build="other")},
                           {"assets": dict(rec["assets"], models=["variant"])},
                           {"assets": dict(rec["assets"], settings={})}):
                with self.assertRaises(ValueError):
                    self.verify({**rec, **change})
            (served / "other").symlink_to("../models/base")
            with self.assertRaises(ValueError):
                self.verify(rec)

    def test_selection_requires_complete_inventory_and_multiple_ids(self):
        with self.assertRaises(ValueError):
            self.prepare(installed_selection=True)
        login = self.paths["launch"]
        data = json.loads(login.read_text())
        del data["models"]["variant"]
        login.write_text(json.dumps(data))
        self.review = layout.manifest(self.root, layout.inventory(self.home))
        with self.assertRaisesRegex(ValueError, "multiple models"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_selection_refuses_disagreement_between_pinned_recipes(self):
        self.second_recipe(ctx="8192")
        with self.assertRaisesRegex(ValueError, "invalid trial recipe"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_selection_refuses_withdrawn_recipe(self):
        self.second_recipe(withdrawn=True)
        with self.assertRaisesRegex(ValueError, "invalid trial recipe"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_selection_refuses_missing_engine(self):
        self.review = layout.manifest(self.root, layout.inventory(self.home))
        with self.assertRaisesRegex(ValueError, "invalid trial engine"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_selection_refuses_different_patch_with_same_flags(self):
        self.second_recipe(patch_hash="d" * 64)
        with self.assertRaisesRegex(ValueError, "different engines"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_selection_refuses_two_ids_pointing_to_one_pack(self):
        self.pin_engine()
        for path in (self.paths["launch"], service.SERVE_JSON):
            data = json.loads(path.read_text())
            data["models"]["variant"]["pack"] = data["models"]["base"]["pack"]
            path.write_text(json.dumps(data))
        link = self.paths["served"] / "variant"
        link.unlink()
        link.symlink_to(self.paths["models"] / "base")
        self.review = layout.manifest(self.root, layout.inventory(self.home))
        with self.assertRaisesRegex(ValueError, "same pack"):
            self.prepare(installed_selection=True)
        self.assertFalse(self.out.exists())

    def test_cli_explicit_selection_with_shared_recipe(self):
        self.pin_engine()
        review = self.home / "review.json"
        review.write_text(json.dumps(layout.manifest(self.root, layout.inventory(self.home))))
        argv = ["trial.py", "prepare", "--account", "_fixture", "--manifest", str(review), "--tag", "sample",
                "--launcher", str(self.launcher), "--out", str(self.out)]
        with patch.object(Path, "home", return_value=self.home), patch.object(sys, "argv", argv):
            with self.assertRaises(ValueError):
                trial.main()
            argv.append("--installed-selection")
            trial.main()
        rec = json.loads((self.out / "trial.json").read_bytes())
        self.assertEqual(rec["spec"]["listed"], "base:4096 variant:4096")
        self.assertEqual(list(rec["assets"]["commits"]), ["base"])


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
