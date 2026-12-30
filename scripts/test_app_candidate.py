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
    def local_records(self, models=()):
        current = candidate.snapshot()
        plan = candidate.app_plan.plan(models)
        build = {name: "b" * 64 for name in candidate.layout.BUILD_FILES}
        code = {"Contents/Info.plist": "c" * 64, "Contents/_CodeSignature/CodeResources": "d" * 64,
                candidate.app_protected.MAIN: "f" * 64}
        for name in candidate.app_bundle.LIBS:
            code["Contents/Frameworks/" + name] = "c" * 64
        for name in ("mlx.metallib", "LICENSE", "LICENSE-APACHE-2.0", "NOTICE"):
            code["Contents/Resources/" + name] = "b" * 64
        files = {"models/" + model + "/config.json": "a" * 64 for model in plan["models"]}
        links = {"served/" + model: "../models/" + model for model in plan["models"]}
        receipt = {"schema": "deep-mountain/local-app/v1", "code": code, "plan": plan,
                   "inputs": {"recipe_engine": candidate.app_build.BASE_SHA256,
                              "additional_patch": dict(candidate.app_build.PATCH)},
                   "links": links, "sha256": files}
        for model, pin in candidate.app_assets.pack_digests(files, links).items():
            current["models"][model]["app_sha256"] = pin
        return current, build, receipt

    def test_private_binding_requires_the_full_candidate_and_never_prints_records(self):
        current, build, receipt = self.local_records()
        with tempfile.TemporaryDirectory() as tmp, patch.object(candidate, "snapshot", return_value=current):
            manifest, before, after = [Path(tmp) / n for n in ("candidate", "build", "app")]
            manifest.write_text(candidate.render(current))
            before.write_text(json.dumps(build))
            after.write_text(json.dumps(receipt))
            args = (str(manifest), "--bind", str(before), str(after))
            rc, digest, err = self.run_cli(*args)
            self.assertEqual((rc, err), (0, ""))
            self.assertRegex(digest, r"^[a-f0-9]{64}\n$")
            for obj, changed in ((build, {"LICENSE": "0" * 64}), (build, {"mlx-serve": "wrong"}),
                                 (receipt["plan"], {"default": "qwen4-35b-a3b"}),
                                 (receipt["plan"]["args"], {"--prefill-chunk": "128"}),
                                 (receipt["plan"]["models"]["inkling-2-mini"], {"settings": {}}),
                                 (receipt["sha256"], {next(iter(receipt["sha256"])): "0" * 64}),
                                 (receipt, {"unknown": "private-input"})):
                with self.subTest(changed=changed), patch.dict(obj, changed):
                    before.write_text(json.dumps(build))
                    after.write_text(json.dumps(receipt))
                    rc, text, error = self.run_cli(*args)
                    self.assertEqual((rc, text), (1, ""))
                    self.assertNotIn("private-input", error)
            before.write_text(json.dumps(build))
            after.write_text('{"schema": "duplicate", ' + json.dumps(receipt)[1:])
            self.assertEqual(self.run_cli(*args)[:2], (1, ""))
            # Both the signed and unsigned identities contribute to the private record.
            for obj, key in [(build, "mlx-serve"), (receipt["code"], candidate.app_protected.MAIN)]:
                with patch.dict(obj, {key: "e" * 64}):
                    self.assertNotEqual(candidate.binding(current, build, receipt), digest.strip())

    def test_binding_requires_the_exact_requested_selection(self):
        default, extra = "qwen4-35b-a3b-spellbreaker", "inkling-2-mini"
        for models in ((default,), (default, extra)):
            current, build, receipt = self.local_records(models)
            with self.subTest(models=models), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(candidate, "snapshot", return_value=current):
                manifest, before, after = [Path(tmp) / n for n in ("candidate", "build", "app")]
                manifest.write_text(candidate.render(current))
                before.write_text(json.dumps(build))
                after.write_text(json.dumps(receipt))
                args = (str(manifest), "--bind", str(before), str(after))
                flags = [arg for name in models for arg in ("--model", name)]
                expected = hashlib.sha256(candidate.render([current, build, receipt]).encode()).hexdigest()
                self.assertEqual(self.run_cli(*args, *flags), (0, expected + "\n", ""))
                self.assertEqual(self.run_cli(*args)[:2], (1, ""))
                for wrong in ((default,), (default, extra), (default, "qwen4-35b-a3b"), (extra,), (default, default)):
                    if wrong != models:
                        with self.assertRaises(ValueError):
                            candidate.binding(current, build, receipt, wrong)
                for name in models:
                    with patch.dict(receipt["sha256"], {"models/" + name + "/config.json": "0" * 64}):
                        with self.assertRaises(ValueError):
                            candidate.binding(current, build, receipt, models)

    def test_proposed_pack_digests_use_the_reviewed_inventory_and_hide_private_paths(self):
        current, _, receipt = self.local_records()
        inventory = dict(models=list(current["models"]), links=receipt["links"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(candidate.os, "geteuid", return_value=501), \
                patch.object(candidate.layout, "inventory", return_value=inventory), \
                patch.object(candidate.layout, "reviewed_hashes", return_value=receipt["sha256"]) as reviewed:
            manifest = Path(tmp) / "assets.json"
            manifest.write_text('{"other": "private-input"}')
            args = ("--pack-digests", str(manifest))
            rc, text, err = self.run_cli(*args)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(json.loads(text), {k: v["app_sha256"] for k, v in current["models"].items()})
            reviewed.assert_called_once_with(inventory, {"other": "private-input"})
            with patch.dict(inventory, models=["one"]):
                self.assertEqual(self.run_cli(*args)[:2], (1, ""))
            reviewed.side_effect = ValueError("private-input")
            self.assertEqual(self.run_cli(*args)[:2], (1, ""))
            with patch.object(candidate.os, "geteuid", return_value=0):
                self.assertEqual(self.run_cli(*args)[:2], (1, ""))

    def test_reviewed_candidate_matches_checkout(self):
        self.assertEqual(self.run_cli(str(ROOT / "docs/app-candidate.json")), (0, "", ""))

    def test_login_and_signed_clients_keep_distinct_defaults(self):
        serve = json.loads(candidate.service.SERVE_JSON.read_bytes())
        catalog = serve["models"]
        regular = "qwen4-35b-a3b"
        self.assertEqual(serve["default"], regular)
        signed = candidate.app_plan.plan()
        self.assertEqual(signed["default"], regular + "-spellbreaker")
        self.assertEqual(list(signed["models"])[0], signed["default"])
        self.assertEqual(signed["models"].keys(), catalog.keys())
        self.assertEqual(len(catalog), 4)
        candidate.check_clients(signed, catalog)
        with tempfile.TemporaryDirectory() as home:
            for requested in ([], list(catalog)):
                ids = candidate.service.selected_ids(serve, Path(home), requested)
                self.assertEqual(ids, [regular, *sorted(set(requested) - {regular})])
                login = {"default": serve["default"], "models": {i: catalog[i] for i in ids}, "ctx": signed["ctx"]}
                candidate.check_clients(login, catalog)

    def test_measurements_name_the_reviewed_inputs(self):
        digest = hashlib.sha256((ROOT / "docs/app-candidate-2026-12-26.json").read_bytes()).hexdigest()
        report = (ROOT / "docs/app-candidate.md").read_text()
        self.assertIn("](app-candidate-2026-12-26.json)", report)
        self.assertEqual(report.count(f"`{digest}`"), 1,
                         "Review the measurements before linking them to changed candidate inputs")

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
        self.assertFalse(any(name.startswith("bench/") for name in data["sources_sha256"]))
        for name in ("serve/app_identity.c", "serve/app_protected.py", "serve/app_worker.py",
                     "serve/build-engine.sh", "scripts/engine.sh", "scripts/gpu-lock.sh",
                     "serve/ownership.py", "schema/recipe.v1.json", "serve/app_background.py"):
            self.assertEqual(data["sources_sha256"][name], hashlib.sha256((ROOT / name).read_bytes()).hexdigest())
        self.assertEqual(data["default"], json.loads(serve)["app_default"])
        self.assertEqual(data["default"], "qwen4-35b-a3b-spellbreaker")
        self.assertEqual(set(data["models"]), set(json.loads(serve)["models"]))
        for name, row in data["models"].items():
            self.assertRegex(row["app_sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual(row["app_sha256"], json.loads(serve)["models"][name]["app_sha256"])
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

    def test_helper_drift_and_redirected_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            helper = root / "helper.c"
            helper.write_text("fixture")
            with patch.object(candidate.service, "ROOT", root), patch.object(candidate, "SOURCES", ("helper.c",)):
                original = candidate.source_digests()
                helper.write_text("changed")
                self.assertNotEqual(candidate.source_digests(), original)
                helper.rename(root / "other")
                helper.symlink_to("other")
                with self.assertRaises(ValueError):
                    candidate.source_digests()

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

    def test_check_auxiliary_agents_and_credential_destinations(self):
        render = candidate.service.client_files
        for file, path in (
                ("opencode", ("agents", "title", "model")),
                ("opencode", ("agents", "summary", "model")),
                ("opencode", ("agents", "compaction", "model")),
                ("opencode", ("providers", "tailnet", "settings", "baseURL")),
                ("opencode", ("providers", "tailnet", "settings", "apiKey")),
                ("pi-models", ("providers", "tailnet", "baseUrl")),
                ("pi-models", ("providers", "tailnet", "apiKey")),
                ("pi-settings", ("defaultThinkingLevel",)),
                ("pi-settings", ("enabledModels",))):
            def changed(config, endpoint):
                files = render(config, endpoint)
                data = part = json.loads(files[file + ".json"])
                for key in path[:-1]:
                    part = part[key]
                part[path[-1]] = "unexpected"
                files[file + ".json"] = json.dumps(data).encode()
                return files

            with self.subTest(path=path), patch.object(candidate.service, "client_files", changed):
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
