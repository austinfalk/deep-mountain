"""Exercise the asset inventory against a disposable installed plan and pinned recipe."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import layout
import service


def put(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data) if isinstance(data, dict) else data)


class LayoutFixture(unittest.TestCase):
    def setUp(self):
        clean = patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.addCleanup(self.unlock_fixture)
        self.root = self.home / ".mlx-serve"
        self.dest = self.home / "copy"
        self.paths = p = service.paths(self.home)
        build = p["builds"] / "demo"
        for f in layout.BUILD_FILES:
            put(build / f, f)
        cache = p["recipes"] / "base.git"
        recipe = {"model": "base", "launch": {"args": {"--ctx-size": "4096"}, "env": {"MLX_MAX_OPS_PER_BUFFER": "123"}},
                  "weights": {"pack": {"manifest": "pack.sha256", "convert": {}},
                              "draft": {"ref": "org/shared@revision", "manifest": "draft.sha256"}}}
        put(cache / "recipe.json", recipe)
        self.sha = hashlib.sha256(b"tensor").hexdigest()
        put(cache / "pack.sha256", f"# fixture\n{self.sha} model.safetensors\n")
        put(cache / "draft.sha256", f"{self.sha} 6 config.json\n{self.sha} 6 model.safetensors\n")
        git = ["git", "-C", str(cache)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["-c", "user.name=Test", "-c", "user.email=fixture",
                              "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"], check=True)
        pin = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
        draft = p["drafters"] / "shared"
        put(draft / "model.safetensors", "tensor")
        put(draft / "config.json", "tensor")
        self.marker = draft / (".verified-" + "a" * 40)
        self.marker.touch()
        p["served"].mkdir()
        models, recorded, settings = {}, {}, {}
        for model in ("base", "variant"):
            pack = p["models"] / model
            put(pack / "model.safetensors", "tensor" if model == "base" else "different")
            for f in layout.CONVERTED:
                put(pack / f, "{}")
            (pack / "drafter").symlink_to(draft)
            (p["served"] / model).symlink_to(pack)
            limits = {"max_ops_per_buffer": 123}
            settings[str(p["served"] / model)] = limits
            models[model] = {"recipe": "base", "pack": model}
            recorded[model] = {"recipe": "base", "pack": str(pack), "settings": limits}
        put(p["settings"], settings)
        put(p["launch"], {"schema": "deep-mountain/serve-launch/v1", "build": str(build / "mlx-serve"),
                          "default": "base", "models": recorded, "env_mode": "per-model",
                          "recipes": {"base": {"commit": pin}}, "endpoint": "private-client-value"})
        for attr, data in [("SERVE_JSON", {"models": models, "build": "demo", "default": "base",
                                           "args": {"--prefill-chunk": "512"}, "env": "per-model"}),
                           ("REGISTRY", {"recipes": {"base": {"commit": pin}}})]:
            put(self.home / attr, data)
            swap = patch.object(service, attr, self.home / attr)
            swap.start()
            self.addCleanup(swap.stop)

    def unlock_fixture(self):
        for directory, _, _ in os.walk(self.home):
            os.chmod(directory, 0o700)


class Layout(LayoutFixture):
    def test_inventory_refuses_redirected_and_special_metadata(self):
        for key in ("launch", "settings"):
            path = self.paths[key]
            saved = path.with_suffix(".original")
            path.rename(saved)
            path.symlink_to(saved)
            with self.assertRaisesRegex(ValueError, "metadata"):
                layout.inventory(self.home)
            path.unlink()
            os.mkfifo(path)
            with self.assertRaisesRegex(ValueError, "metadata"):
                layout.inventory(self.home)
            path.unlink()
            saved.rename(path)

    def test_candidate_inventory_only_tolerates_a_known_change_of_default(self):
        original = layout.inventory(self.home)
        catalog = json.loads(service.SERVE_JSON.read_bytes())
        put(service.SERVE_JSON, {**catalog, "default": "variant"})
        with self.assertRaisesRegex(ValueError, "selection or recipe"):
            layout.inventory(self.home)
        self.assertEqual(layout.inventory(self.home, allow_default_change=True), original)
        with patch.object(sys, "argv", ["layout.py", "--home", str(self.home), "--hash",
                                        "--allow-default-change"]), redirect_stdout(io.StringIO()) as output:
            layout.main()
        self.assertEqual(json.loads(output.getvalue()), layout.manifest(self.root, original))
        launch = json.loads(self.paths["launch"].read_bytes())
        for bad in ({**launch, "default": "missing"},
                    {**launch, "models": {"base": launch["models"]["base"]}},
                    {**launch, "recipes": {"base": {"commit": "b" * 40}}}):
            put(self.paths["launch"], bad)
            with self.assertRaisesRegex(ValueError, "selection or recipe"):
                layout.inventory(self.home, allow_default_change=True)
        put(self.paths["launch"], launch)
        put(service.SERVE_JSON, {**catalog, "default": "missing"})
        with self.assertRaisesRegex(ValueError, "selection or recipe"):
            layout.inventory(self.home, allow_default_change=True)

    def test_dry_run_never_hashes_and_keeps_client_state_out(self):
        with patch.object(layout.asset_copy, "digest", side_effect=AssertionError):
            data = layout.inventory(self.home, ["variant"])
        self.assertEqual(data["models"], ["variant"])
        self.assertEqual(set(data["recipe_sha256"]), {"drafters/shared/config.json", "drafters/shared/model.safetensors"})
        text = json.dumps(data)
        for unexpected in ("private-client-value", str(self.home), "models/base", ".verified-"):
            self.assertNotIn(unexpected, text)

    def test_copy_exact_selection_and_regenerate_paths(self):
        data = layout.inventory(self.home)
        reviewed = layout.manifest(self.root, data)
        self.assertEqual(layout.rehearse(self.root, data, reviewed, self.dest), len(data["sizes"]))
        self.assertEqual(layout.rehearse(self.root, data, reviewed, self.dest), 0)
        settings = json.loads((self.dest / "model-settings.json").read_text())
        self.assertEqual(len(settings), 2)
        for model in ("base", "variant"):
            link = self.dest / "served" / model
            self.assertFalse(os.path.isabs(os.readlink(link)))
            self.assertEqual((link / "drafter").resolve(strict=True), self.dest / "drafters/shared")
            self.assertEqual(settings[str(link)], {"max_ops_per_buffer": 123})

    def test_cli_review_then_stage_one_model(self):
        def run(*args):
            argv = ["layout.py", "--home", str(self.home), "--model", "base", *args]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as output:
                layout.main()
            return output.getvalue()

        review = self.home / "review.json"
        review.write_text(run("--hash"))
        args = ("--manifest", str(review), "--stage", str(self.dest))
        self.assertEqual(run(*args), f"{len(json.loads(review.read_text())['sizes'])} assets copied\n")
        self.assertEqual(run(*args), "0 assets copied\n")
        self.assertFalse((self.dest / "models/variant").exists())

    def test_changed_pin_and_unreviewed_bytes(self):
        data = layout.inventory(self.home)
        reviewed = layout.manifest(self.root, data)
        for key in ("models/base/model.safetensors", "drafters/shared/model.safetensors"):
            (self.root / key).write_text("change")
            with self.assertRaisesRegex(ValueError, "pinned recipe"):
                layout.manifest(self.root, data)
            (self.root / key).write_text("tensor")
        (self.root / "models/variant/model.safetensors").write_text("tnereffid")
        with self.assertRaisesRegex(ValueError, "digest"):
            layout.rehearse(self.root, data, reviewed, self.dest)
        self.assertFalse(self.dest.exists())

    def test_shared_drafter_digests_must_agree_in_either_order(self):
        for first, second in (("a", "b"), ("b", "a")):
            pins = {}
            draft = Path("drafters/shared")
            layout.pin_files(pins, draft, {"config.json": first})
            layout.pin_files(pins, draft, {"config.json": first})
            with self.assertRaisesRegex(ValueError, "disagree"):
                layout.pin_files(pins, draft, {"config.json": second})

    def test_stale_manifest_and_bad_paths(self):
        data = layout.inventory(self.home)
        m = layout.manifest(self.root, data)
        for bad in (data, {**m, "sha256": None}, {**m, "models": ["variant"]}, {**m, "links": {}},
                    {**m, "sha256": {**m["sha256"], "models/base/model.safetensors": "0" * 64}}):
            with self.assertRaises(ValueError):
                layout.rehearse(self.root, data, bad, self.dest)
        with self.assertRaises(ValueError):
            layout.rehearse(self.root, data, m, self.root / "draft")
        self.assertFalse(self.dest.exists())

    def test_case_alias_cannot_stage_in_service_state(self):
        alias = self.home / ".DEEP-MOUNTAIN"
        if not alias.exists():
            self.skipTest("case-sensitive volume")
        data = layout.inventory(self.home)
        with self.assertRaisesRegex(ValueError, "physical scratch|outside installed"):
            layout.rehearse(self.root, data, layout.manifest(self.root, data), alias / "copy")

    def test_reject_unexpected_inputs(self):
        for selection in (["absent"], ["base", "base"]):
            with self.assertRaises(ValueError):
                layout.inventory(self.home, selection)
        for path in (self.marker, self.root / "models/variant/extra"):
            path.write_text("stray")
            with self.assertRaises(ValueError):
                layout.inventory(self.home)
            path.unlink()
        for rel in ("models/variant/drafter", "served/base"):
            path = self.root / rel
            target = os.readlink(path)
            path.unlink()
            path.symlink_to(self.home)
            with self.assertRaises(ValueError):
                layout.inventory(self.home)
            path.unlink()
            path.symlink_to(target)
        shard = self.root / "models/base/model.safetensors"
        shard.unlink()
        with self.assertRaisesRegex(ValueError, "missing asset"):
            layout.inventory(self.home)
        shard.symlink_to(self.marker)
        with self.assertRaisesRegex(ValueError, "single-link"):
            layout.inventory(self.home)


if __name__ == "__main__":
    unittest.main()
