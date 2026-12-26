"""Offline candidate input checks against the checkout and synthetic drift."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("candidate", Path(__file__).with_name("check-app-candidate.py"))
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)
ROOT = candidate.service.ROOT


class Candidate(unittest.TestCase):
    def test_reviewed_candidate_matches_checkout(self):
        self.assertEqual(self.run_cli(str(ROOT / "docs/app-candidate.json")), (0, "", ""))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = candidate.main(args)
        return rc, out.getvalue(), err.getvalue()

    def test_public_inputs_and_ordered_digest(self):
        rc, text, err = self.run_cli("--print")
        self.assertEqual((rc, err), (0, ""))
        self.assertNotIn(str(ROOT), text)
        data = json.loads(text)
        self.assertEqual(data["schema"], "deep-mountain/app-candidate/v1")
        self.assertNotIn("qualification", data)
        self.assertEqual(data["entitlements"], {"com.apple.security.app-sandbox": True})
        serve, pins = (ROOT / "serve/serve.json").read_bytes(), (ROOT / "recipes.json").read_bytes()
        self.assertEqual(data["serve_sha256"], hashlib.sha256(serve).hexdigest())
        self.assertEqual(data["recipes_sha256"], hashlib.sha256(pins).hexdigest())
        self.assertEqual(data["recipes"], json.loads(pins)["recipes"])
        self.assertEqual(data["default"], json.loads(serve)["app_default"])
        self.assertEqual(data["default"], "qwen4-35b-a3b-spellbreaker")
        self.assertEqual(set(data["models"]), set(json.loads(serve)["models"]))
        recipe = next(iter(data["recipes"].values()))
        engine = json.loads((ROOT / recipe["path"] / "recipe.json").read_bytes())["engine"]
        extra = ROOT / "serve/patches/reserved-fds.patch"
        raw = b"".join((ROOT / p["path"]).read_bytes() for p in engine["patches"]) + extra.read_bytes()
        self.assertEqual(data["engine"]["commit"], engine["commit"])
        self.assertEqual(data["engine"]["patches_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(data["engine"]["additional_patch"]["sha256"], hashlib.sha256(extra.read_bytes()).hexdigest())

    def test_canonical_round_trip_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "candidate.json"
            _, text, _ = self.run_cli("--print")
            path.write_bytes(text.encode())
            self.assertEqual(self.run_cli(str(path)), (0, "", ""))
            path.write_bytes((text + "\n").encode())
            self.assertEqual(self.run_cli(str(path))[0], 1)
            data = json.loads(text)
            data["models"].pop(data["default"])
            data["extra"] = "untrusted detail"
            path.write_text(candidate.render(data))
            rc, out, err = self.run_cli(str(path))
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("models", err)
            self.assertNotIn("untrusted", err)

    def test_reject_changed_shared_and_service_patch_bytes(self):
        original = Path.read_bytes
        for rel in ("patches/inkling2-m1.patch", "serve/patches/reserved-fds.patch"):
            def changed(path):
                return original(path) + (b"extra" if path == ROOT / rel else b"")
            with self.subTest(rel=rel), patch.object(Path, "read_bytes", changed):
                self.assertEqual(self.run_cli("--print")[:2], (1, ""))

    def test_reject_client_drift_before_writing_any_snapshot(self):
        render = candidate.service.client_files
        for name in ("pi-settings.json", "pi-models.json", "opencode.json", "openai.env"):
            def changed(config, endpoint):
                files = render(config, endpoint)
                files[name] = files[name].replace(config["default"].encode(), b"unselected")
                return files

            with self.subTest(name=name), patch.object(candidate.service, "client_files", changed):
                self.assertEqual(self.run_cli("--print")[:2], (1, ""))

    def test_reject_private_argument_and_expanded_rights(self):
        plan = candidate.app_plan.plan()
        for flag, value in (("--prefill-chunk", "/private/value"), ("--prefill-chunk", "8GB"),
                            ("--prefix-cache-mem", "8MB")):
            with self.subTest(flag=flag, value=value), patch.dict(plan["args"], {flag: value}), \
                    patch.object(candidate.app_plan, "plan", return_value=plan):
                self.assertEqual(self.run_cli("--print")[:2], (1, ""))
        with patch.dict(candidate.app_bundle.RIGHTS, extra=True):
            self.assertEqual(self.run_cli("--print")[:2], (1, ""))


if __name__ == "__main__":
    unittest.main()
