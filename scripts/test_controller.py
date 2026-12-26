"""Controller source, candidate and private binding checks without service access."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("controller", Path(__file__).with_name("check-controller.py"))
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)
ROOT = controller.ROOT


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = controller.main(args)
    return rc, out.getvalue(), err.getvalue()


class Controller(unittest.TestCase):
    def test_reviewed_controller(self):
        self.assertEqual(run_cli(str(ROOT / "docs/controller.json")), (0, "", ""))

    def test_complete_public_snapshot(self):
        rc, text, error = run_cli("--print")
        self.assertEqual((rc, error), (0, ""))
        files = [ROOT / "scripts/check-controller.py", *(ROOT / "serve").glob("controller_*")]
        self.assertIn(ROOT / "serve/controller_observe.c", files)
        self.assertIn(ROOT / "serve/controller_startup.py", files)
        expected = {
            "schema": "deep-mountain/controller/v1",
            "app_candidate_sha256": hashlib.sha256((ROOT / "docs/app-candidate.json").read_bytes()).hexdigest(),
            "sources_sha256": {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in files},
        }
        self.assertEqual(text, json.dumps(expected, sort_keys=True, indent=2) + "\n")

    def test_candidate_or_verifier_drift_prevents_generation(self):
        read = Path.read_bytes
        for name in ("docs/app-candidate.json", "scripts/check-app-candidate.py", "serve/app_worker.py"):
            def changed(path):
                return read(path) + (b"private-input" if path == ROOT / name else b"")
            with self.subTest(name=name), patch.object(Path, "read_bytes", changed):
                rc, out, err = run_cli("--print")
                self.assertEqual((rc, out), (1, ""))
                self.assertNotIn("private-input", err)

    def test_changed_redirected_missing_and_extra_modules(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(controller, "verify_app"):
            root = Path(tmp).resolve()
            manifest = root / "controller.json"
            manifest.write_bytes(controller.snapshot())
            files = [ROOT / "scripts/check-controller.py", *(ROOT / "serve").glob("controller_*")]
            for path in files:
                copy = root / path.relative_to(ROOT)
                copy.parent.mkdir(exist_ok=True)
                copy.write_bytes(path.read_bytes())
            with patch.object(controller, "ROOT", root):
                self.assertEqual(run_cli(str(manifest)), (0, "", ""))
                local = root / "binding"
                local.write_text("c" * 64)
                args = (str(manifest), "--bind", str(local))
                rc, initial, error = run_cli(*args)
                self.assertEqual((rc, error), (0, ""))
                native = root / "serve/controller_observe.c"
                raw = native.read_bytes()
                native.write_bytes(raw + b"changed")
                self.assertEqual(run_cli(*args)[:2], (1, ""))
                native.write_bytes(raw)
                extra = root / "serve/controller_other.py"
                extra.touch()
                self.assertEqual(run_cli("--print")[:2], (1, ""))
                extra.unlink()
                worker = root / "serve/controller_worker.py"
                worker.rename(root / "original")
                self.assertEqual(run_cli("--print")[:2], (1, ""))
                worker.symlink_to(root / "original")
                self.assertEqual(run_cli("--print")[:2], (1, ""))
                worker.unlink()
                worker.write_text("changed")
                self.assertEqual(run_cli(*args)[:2], (1, ""))
                manifest.write_bytes(controller.snapshot())
                rc, changed, error = run_cli(*args)
                self.assertEqual((rc, error), (0, ""))
                self.assertNotEqual(changed, initial)

    def test_private_binding_requires_canonical_manifest_and_one_digest(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(controller, "verify_app"):
            manifest, local = Path(tmp) / "controller.json", Path(tmp) / "private-input"
            args = (str(manifest), "--bind", str(local))
            raw = controller.snapshot()
            manifest.write_bytes(raw)
            local.write_bytes(b"a" * 64 + b"\n")
            rc, bound, error = run_cli(*args)
            self.assertEqual((rc, error), (0, ""))
            self.assertRegex(bound, r"^[a-f0-9]{64}\n$")
            self.assertNotIn("a" * 64, bound)
            local.write_bytes(b"a" * 64)
            self.assertEqual(run_cli(*args), (0, bound, ""))
            local.write_bytes(b"b" * 64)
            rc, other, error = run_cli(*args)
            self.assertEqual((rc, error), (0, ""))
            self.assertNotEqual(bound, other)
            for altered in (raw.replace(b'"schema"', b'"extra"'), raw[:-1], raw + b"\n"):
                manifest.write_bytes(altered)
                self.assertEqual(run_cli(*args)[:2], (1, ""))
            manifest.write_bytes(raw)
            for bad in (b"", b"private-input", b"A" * 64, b"0" * 63, b"0" * 66, b"0" * 64 + b" "):
                local.write_bytes(bad)
                rc, out, err = run_cli(*args)
                self.assertEqual((rc, out), (1, ""))
                self.assertNotIn("private-input", err)
            with self.assertRaises(SystemExit) as denied:
                run_cli("--print", "--bind", str(local))
            self.assertEqual(denied.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
