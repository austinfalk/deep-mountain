"""Package synthetic packs. Never sign, read a keychain or use the installed service."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import app_assets
import app_bundle
import layout
import service


class PackInputs(unittest.TestCase):
    def test_stage_only_the_app_default_without_a_login_install(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        root = home / ".mlx-serve"
        catalog = json.loads(service.SERVE_JSON.read_bytes())
        model = catalog["app_default"]
        spec = catalog["models"][model]
        name = spec["recipe"]
        pin = json.loads(service.REGISTRY.read_bytes())["recipes"][name]
        _, manifests = layout.recipe_inputs(None, name, pin)
        pack = Path("models") / spec["pack"]
        (root / pack).mkdir(parents=True)
        files = {}
        for filename in manifests["pack"]:
            (root / pack / filename).write_bytes(b"fixture")
            files[str(pack / filename)] = hashlib.sha256(b"fixture").hexdigest()
        links = {f"served/{model}": f"../{pack}"}
        spec["app_sha256"] = app_assets.pack_digests(files, links)[model]
        (home / "catalog.json").write_text(json.dumps(catalog))
        with patch.object(service, "SERVE_JSON", home / "catalog.json"):
            with self.assertRaises(FileNotFoundError):
                layout.inventory(home, [model])
            review = app_assets.pack_manifest(home, [model])
            self.assertEqual(review["settings"], {model: {}})
            self.assertEqual(review["recipe_pins"], {name: pin})
            with self.assertRaises(ValueError):
                app_assets.selection(home, review, ())
            changed = {**files, str(pack / "config.json"): hashlib.sha256(b"changed").hexdigest()}
            with self.assertRaisesRegex(ValueError, "pack digest"):
                app_assets.selection(home, {**review, "sha256": changed}, [model])
            dest = home / "Assets"
            try:
                clone = app_assets._clonefile if sys.platform == "darwin" else shutil.copyfile
                with patch.object(app_assets, "_clonefile", clone):
                    self.assertEqual(app_assets.stage(home, review, [model], dest), (files, links))
                self.assertEqual((dest / "served" / model / "config.json").read_bytes(), b"fixture")
            finally:
                for folder, _, _ in os.walk(dest):
                    os.chmod(folder, 0o700)
            (root / pack / "config.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "pack digest"):
                app_assets.pack_manifest(home, [model])


class Assets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.addCleanup(self.unlock)
        self.root = self.home / ".mlx-serve"
        self.app = self.home / "Trial.app"
        self.assets = self.app / "Contents/Resources/Assets"
        self.assets.parent.mkdir(parents=True)
        self.seal = self.app / "Contents/_CodeSignature/CodeResources"
        self.seal.parent.mkdir()
        self.catalog = {"base": "org/pack", "variant": "variant", "plain": "plain", "other": "other"}
        for pack in self.catalog.values():
            folder = self.root / "models" / pack
            folder.mkdir(parents=True)
            (folder / "config.json").write_text("{}")
            (folder / "model.safetensors").write_text(pack)
        draft = self.root / "drafters/shared"
        draft.mkdir(parents=True)
        (draft / "config.json").write_text("{}")
        (draft / "model.safetensors").write_text("draft")
        self.shard = self.root / "models/variant/model.safetensors"
        paths = service.paths(self.home)
        build = paths["builds"] / "demo"
        for name in layout.BUILD_FILES:
            path = build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        paths["served"].mkdir()
        installed, specs, settings = {}, {}, {}
        for model, pack in self.catalog.items():
            recipe = "base" if model in ("base", "variant") else "plain"
            path = self.root / "models" / pack
            link = paths["served"] / model
            link.symlink_to(path)
            if recipe == "base":
                (path / "drafter").symlink_to(draft)
            installed[model] = {"recipe": recipe, "pack": str(path), "settings": {}}
            specs[model] = {"recipe": recipe, "pack": pack}
            settings[str(link)] = {}
        pins = {name: {"commit": "a" * 40} for name in ("base", "plain")}
        plan = {"schema": "deep-mountain/serve-launch/v1", "build": str(build / "mlx-serve"),
                "models": installed, "default": "base", "recipes": pins, "env_mode": "per-model"}
        paths["state"].mkdir(parents=True)
        paths["launch"].write_text(json.dumps(plan))
        paths["settings"].write_text(json.dumps(settings))
        for attr, data in (("SERVE_JSON", {"models": specs, "default": "base", "build": "demo"}),
                           ("REGISTRY", {"recipes": pins})):
            path = self.home / attr
            path.write_text(json.dumps(data))
            self.replace(service, attr, path)
        self.replace(layout, "recipe_inputs", self.recipe)
        if sys.platform != "darwin":
            self.replace(app_assets, "_clonefile", shutil.copyfile)
        self.review = self.manifest()

        files = {k: v for k, v in self.review["sha256"].items() if not k.startswith("builds/")}
        pins = app_assets.pack_digests(files, self.review["links"])
        catalog = json.loads(service.SERVE_JSON.read_bytes())
        catalog["app_default"] = "variant"
        for name, digest in pins.items():
            catalog["models"][name]["app_sha256"] = digest
        service.SERVE_JSON.write_text(json.dumps(catalog))

    def unlock(self):
        for folder, _, _ in os.walk(self.home):
            os.chmod(folder, 0o700)

    def manifest(self, selected=()):
        return layout.manifest(self.root, layout.inventory(self.home, selected))

    def replace(self, module, name, value):
        change = patch.object(module, name, value)
        change.start()
        self.addCleanup(change.stop)

    def recipe(self, cache, name, pin):
        def hashes(text):
            return {"config.json": hashlib.sha256(b"{}").hexdigest(),
                    "model.safetensors": hashlib.sha256(text.encode()).hexdigest()}

        weights = {"pack": {}}
        manifests = {"pack": hashes(self.catalog[name])}
        if name == "base":
            weights["draft"] = {"ref": "org/shared@revision"}
            manifests["draft"] = hashes("draft")
        return {"launch": {"env": {}}, "weights": weights}, manifests

    def stage(self, models=()):
        return app_assets.stage(self.home, self.review, models, self.assets)

    def sign(self, files, links, seal=None):
        entries = {"Resources/Assets/" + k: {"hash2": bytes.fromhex(v)} for k, v in files.items()}
        entries.update({"Resources/Assets/" + k: {"symlink": v} for k, v in links.items()})
        entries["Resources/NOTICE"] = {"hash2": bytes(32)}
        (seal or self.seal).write_bytes(plistlib.dumps({"files2": entries}))
        return entries

    @unittest.skipIf(os.geteuid() == 0, "requires unprivileged directory ownership")
    def test_publish_only_after_verifying_the_signed_models(self):
        build = self.root / "builds/demo"
        sums = {name: self.review["sha256"]["builds/demo/" + name] for name in layout.BUILD_FILES}
        dest = self.home / "Candidate.app"
        fingerprint = "F" * 40
        files = {k: v for k, v in self.review["sha256"].items() if not k.startswith("builds/")}

        def signer(path, identity, team, rights=None):
            if rights:
                self.assertTrue((path / "Contents/Resources/Assets/served/variant/config.json").is_file())
                seal = path / "Contents/_CodeSignature/CodeResources"
                seal.parent.mkdir()
                self.sign(files, self.review["links"], seal)

        def package():
            app_bundle.prepare(build, sums, dest, fingerprint, "A" * 10, assets=self.review, home=self.home)

        with patch.object(app_bundle, "tool", return_value=f"1) {fingerprint} Test".encode()), \
                patch.object(app_bundle, "check_paths"), patch.object(app_bundle, "sign", signer):
            config = files.pop("models/plain/config.json")
            with self.assertRaises(ValueError):
                package()
            self.assertFalse(dest.exists())
            files["models/plain/config.json"] = config
            package()
        self.assertEqual((dest / "Contents/Resources/Assets/served/base/model.safetensors").read_text(), "org/pack")

    def test_selection_without_app_default_refused_before_copy_or_signing(self):
        with patch.object(app_bundle, "assemble") as assemble, patch.object(app_bundle, "tool") as tool:
            for ids in (["base"], ["variant", "variant"], ["variant", "unknown"]):
                with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "select the default"):
                    app_bundle.prepare(self.root, {}, assets=self.review, home=self.home, models=ids)
            assemble.assert_not_called()
            tool.assert_not_called()

    def test_rehashed_variant_still_needs_the_recorded_pack_digest(self):
        self.shard.write_text("changed")
        for subset in ((), ("variant",)):
            review = self.manifest(subset)
            with self.subTest(subset=subset), self.assertRaisesRegex(ValueError, "pack digest"):
                app_assets.selection(self.home, review, subset)
        review = self.manifest()
        self.assertEqual(app_assets.selection(self.home, review, ["plain"])[0]["models"], ["plain"])
        with self.assertRaisesRegex(ValueError, "pack digest"):
            app_assets.selection(self.home, review, ["variant"])

    def test_pack_hash_binds_metadata_links_and_shared_drafter(self):
        files = {k: v for k, v in self.review["sha256"].items() if not k.startswith("builds/")}
        links = self.review["links"]
        pins = app_assets.pack_digests(files, links)
        self.assertEqual(pins, app_assets.pack_digests(dict(reversed(list(files.items()))), links))
        for name, changed_routes in (("models/variant/config.json", {"variant"}),
                                     ("drafters/shared/config.json", {"base", "variant"})):
            changed = app_assets.pack_digests({**files, name: "a" * 64}, links)
            self.assertEqual({k for k in pins if pins[k] != changed[k]}, changed_routes)
        swapped = dict(links)
        a, b = "served/variant", "served/base"
        swapped[a], swapped[b] = swapped[b], swapped[a]
        changed = app_assets.pack_digests(files, swapped)
        self.assertEqual({k for k in pins if pins[k] != changed[k]}, {"base", "variant"})
        with self.assertRaises(ValueError):
            app_assets.pack_digests({**files, "models/unserved/config.json": "0" * 64}, links)

    def test_all_routes_shared_drafter_and_nested_pack(self):
        files, links = self.stage()
        self.assertEqual({p.name for p in self.assets.iterdir()}, {"served", "models", "drafters"})
        self.assertEqual({p.name for p in (self.assets / "served").iterdir()}, set(self.catalog))
        self.assertEqual(len(files), 10)
        for name in files:
            target = self.assets / name
            self.assertFalse(target.samefile(self.root / name))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o400)
            self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o500)
        for model in ("base", "variant"):
            link = self.assets / "served" / model / "drafter"
            self.assertFalse(os.path.isabs(os.readlink(link)))
            self.assertEqual(link.resolve(strict=True), self.assets / "drafters/shared")
        self.shard.write_text("changed")
        self.assertEqual((self.assets / "served/variant/model.safetensors").read_text(), "variant")
        self.sign(files, links)
        app_assets.verify(self.app, files, links)

    def test_explicit_subset_from_full_or_matching_review(self):
        selected = ["plain"]
        for narrow in (False, True):
            self.assets = self.assets.parent / str(narrow)
            if narrow:
                self.review = self.manifest(selected)
                with self.assertRaises(ValueError):
                    self.stage()
            self.stage(selected)
            self.assertEqual({p.name for p in self.assets.iterdir()}, {"served", "models"})
            for folder in ("served", "models"):
                self.assertEqual([p.name for p in (self.assets / folder).iterdir()], ["plain"])

    def test_partial_install_requires_explicit_trial_selection(self):
        launch = service.paths(self.home)["launch"]
        plan = json.loads(launch.read_bytes())
        del plan["models"]["other"]
        launch.write_text(json.dumps(plan))
        self.review = self.manifest()
        for selected in ((), ["other"], ["base", "base"]):
            with self.assertRaises(ValueError):
                self.stage(selected)
        self.stage(["variant"])
        self.assertEqual((self.assets / "served/variant/drafter/model.safetensors").read_text(), "draft")

    def test_no_fallback_or_source_mutation_if_clone_fails_or_returns_a_hardlink(self):
        for substitute in (OSError("clone failed"), os.link):
            with patch.object(app_assets, "_clonefile", side_effect=substitute), self.assertRaises((OSError, ValueError)):
                self.stage()
            self.assets = self.assets.parent / "next"
        self.assertTrue((self.root / "models/org/pack/config.json").stat().st_mode & stat.S_IWUSR)

    def test_reject_substitution_links_and_incomplete_review(self):
        for field in ("links", "sha256", "models"):
            old = self.review[field]
            self.review[field] = {}
            with self.assertRaises(ValueError):
                self.stage()
            self.review[field] = old
        self.shard.write_text("changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.stage()

    def test_reject_extra_missing_and_redirected_source(self):
        extra = self.shard.parent / "unreviewed"
        extra.touch()
        with self.assertRaises(ValueError):
            self.stage()
        extra.unlink()
        self.shard.unlink()
        with self.assertRaises(ValueError):
            self.stage()
        self.shard.write_text("variant")
        drafter = self.shard.parent / "drafter"
        drafter.unlink()
        drafter.symlink_to(self.shard.parent)
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.assets.exists())

    def test_reject_redirected_source_before_clone(self):
        original = self.home / "original"
        self.shard.rename(original)
        for link in (os.link, os.symlink):
            link(original, self.shard)
            with self.assertRaises((OSError, ValueError)):
                self.stage()
            self.shard.unlink()
            self.assets = self.assets.parent / link.__name__
        self.assertEqual(original.read_text(), "variant")

    @unittest.skipUnless(sys.platform == "darwin", "macOS extended attributes")
    def test_unreviewed_metadata_is_rejected_and_source_is_unchanged(self):
        attr = "example.extra"
        subprocess.run(["/usr/bin/xattr", "-w", attr, "unreviewed", self.shard], check=True)
        before = self.shard.stat()
        with self.assertRaisesRegex(ValueError, "extended attributes"):
            self.stage()
        self.assertEqual(subprocess.check_output(["/usr/bin/xattr", "-p", attr, self.shard]), b"unreviewed\n")
        self.assertEqual(self.shard.stat().st_ctime_ns, before.st_ctime_ns)

    @unittest.skipUnless(sys.platform == "darwin", "macOS extended attributes")
    def test_unsealed_metadata_on_clone_is_rejected(self):
        files, links = self.stage()
        self.sign(files, links)
        target = self.assets / "models/variant/model.safetensors"
        target.chmod(0o600)
        subprocess.run(["/usr/bin/xattr", "-w", "example.extra", "unreviewed", target], check=True)
        target.chmod(0o400)
        with self.assertRaisesRegex(ValueError, "extended attributes"):
            app_assets.verify(self.app, files, links)

    def test_reject_seal_with_extra_missing_or_substituted_entry(self):
        files, links = self.stage()
        for name, value in (("extra", {}), ("served/base", None), ("served/base", {"symlink": "../models/plain"}),
                            ("models/plain/config.json", {"hash2": bytes(32)})):
            entries = self.sign(files, links)
            key = "Resources/Assets/" + name
            if value is None:
                entries.pop(key)
            else:
                entries[key] = value
            self.seal.write_bytes(plistlib.dumps({"files2": entries}))
            with self.assertRaises(ValueError):
                app_assets.verify(self.app, files, links)

    def test_reject_unsealed_extras_and_mutable_or_redirected_output(self):
        files, links = self.stage()
        self.sign(files, links)
        shard = self.assets / "models/variant/model.safetensors"
        shard.chmod(0o600)
        with self.assertRaises(ValueError):
            app_assets.verify(self.app, files, links)
        shard.chmod(0o400)
        served = self.assets / "served"
        served.chmod(0o700)
        (served / "extra").touch()
        served.chmod(0o500)
        with self.assertRaises(ValueError):
            app_assets.verify(self.app, files, links)
        served.chmod(0o700)
        (served / "extra").unlink()
        (served / "variant").unlink()
        (served / "variant").symlink_to(self.root / "models/variant")
        served.chmod(0o500)
        with self.assertRaises(ValueError):
            app_assets.verify(self.app, files, links)


if __name__ == "__main__":
    unittest.main()
