"""Exercise local setup and session handoff without downloads, signing or inference."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import app_setup as setup
import controller_install
import controller_manage
import controller_upgrade
import prepare_models


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.catalog = json.loads(setup.service.SERVE_JSON.read_bytes())
        self.default = self.catalog["app_default"]

    def test_default_build_and_reuse_use_only_the_signed_selection(self):
        ids = setup.selection(self.catalog)
        self.assertEqual(ids, [self.default])
        self.assertEqual(set(setup.selection(self.catalog, all_models=True)), set(self.catalog["models"]))
        plan = setup.app_plan.plan(ids)
        receipt = {"plan": plan, "sha256": {}, "links": {}}

        def build(engine, output, *, log, converter):
            self.assertIsNone(converter)
            log.write_bytes(b"private build log")
            for name in setup.layout.BUILD_FILES:
                (output / name).parent.mkdir(parents=True, exist_ok=True)
                (output / name).write_bytes(b"fixture")

        def download(home, cache, models, *, converter):
            self.assertEqual(models, ids)
            self.assertFalse(any(home.iterdir()))
            self.assertIsNone(converter)
            (cache / "base").mkdir()
            return {cache / "base"}

        with patch.object(setup.app_build, "build", side_effect=build) as builder, \
                patch.object(setup.app_trial, "window", return_value=nullcontext(Mock())), \
                patch.object(prepare_models, "prepare", side_effect=download), \
                patch.object(setup.app_assets, "pack_manifest", return_value={}), \
                patch.object(setup.app_bundle, "prepare") as package, \
                patch.object(setup.app_plan, "receipt", return_value=receipt), \
                patch.object(setup.app_plan, "inspect", return_value=receipt), \
                patch.object(setup, "subprocess") as verifier, \
                redirect_stdout(io.StringIO()):
            verify = verifier.check_output
            verify.return_value = b"f" * 64 + b"\n"
            recipe = setup.ROOT / "recipes" / self.catalog["models"][self.default]["recipe"]
            self.assertEqual(setup.assemble(self.root, ids, "A" * 40, "B" * 10, recipe, False), plan)
            package.assert_called_once()
            self.assertEqual(package.call_args.kwargs["models"], ids)
            self.assertEqual(verify.call_args_list[0].args[0][-2:], ["--model", self.default])
            folder = self.root / "current"
            self.assertEqual(list(self.root.iterdir()), [folder])
            self.assertEqual(setup.existing(folder, None, None), plan)
            builder.assert_called_once()
            with self.assertRaises(ValueError):
                setup.existing(folder, setup.selection(self.catalog, ["inkling-2-mini"]), None)
            (folder / "app.sha256").write_bytes(b"different")
            with self.assertRaisesRegex(ValueError, "binding"):
                setup.existing(folder, None, None)

    def test_enrolled_commands_do_not_launch_a_foreground_worker_or_change_selection(self):
        def cli(*args):
            with patch.object(sys, "argv", ["deep-mountain", *args]), patch.object(os, "umask"), \
                    patch.object(setup.signal, "signal"), redirect_stderr(io.StringIO()):
                setup.main()

        with patch.object(controller_manage, "installed", return_value=True) as installed, \
                patch.object(controller_manage, "drain") as stop, patch.object(controller_manage, "start") as start, \
                patch.object(setup, "check_inputs"), patch.object(setup, "setup", return_value={"default": "model"}) as build, \
                patch.object(setup.app_trial, "run") as serve, redirect_stdout(io.StringIO()):
            for args in [("--all",), ("--model", "inkling-2-mini"), ("--identity", "test")]:
                with self.assertRaises(SystemExit):
                    cli("start", *args)
            start.assert_not_called()
            cli("start")
            start.assert_called_once_with(restart=False)
            cli("restart")
            start.assert_called_with(restart=True)
            for action in ("stop", "drain"):
                cli(action)
            self.assertEqual(stop.call_count, 2)
            build.assert_not_called()
            serve.assert_not_called()
            installed.return_value = False
            for action in ("restart", "stop"):
                with self.assertRaisesRegex(ValueError, "not installed"):
                    cli(action)
            cli("start")
            build.assert_called_once()
            serve.assert_called_once()

    def test_upgrade_from_failed_legacy_attempt_prepares_or_authorizes_and_waits(self):
        plan = {"models": {"one": {}}, "build": "test"}
        config = dict(receipt={"plan": plan}, signer=["signer", "team"])
        state = controller_manage._State("legacy failure", config, "issuer", self.root)
        with patch.object(setup.app_worker, "unprivileged"), patch.object(sys, "platform", "darwin"), \
                patch.object(setup, "private"), patch.object(controller_manage, "installed", return_value=True), \
                patch.object(controller_manage, "_state", return_value=state) as current, \
                patch.object(controller_manage.site, "engines", return_value=set()), \
                patch.object(controller_upgrade, "installed_seal", return_value="a"*64), \
                patch.object(setup.app_plan, "plan", return_value=plan), patch.object(setup, "prepare_upgrade"), \
                patch.object(controller_install, "package", return_value=b"request"), \
                patch.object(controller_install, "authorize") as authorize, \
                patch.object(controller_manage, "wait_ready") as wait, redirect_stdout(io.StringIO()):
            setup.upgrade(self.root, "prepare")
            authorize.assert_not_called()
            wait.assert_not_called()
            setup.upgrade(self.root, None)
            authorize.assert_called_once_with(b"request")
            wait.assert_called_once_with(after=state.exchange)
            current.return_value = state._replace(stage="ready")
            with self.assertRaises(ValueError):
                setup.upgrade(self.root, None)
            authorize.assert_called_once()

    def test_controller_only_upgrade_clones_and_reinspects_without_resigning(self):
        plan = {"models": {"one": {}}, "build": "test"}
        receipt = dict(plan=plan, code={"binary": "digest"}, sha256={}, links={},
                       inputs={"recipe_engine": setup.app_build.BASE_SHA256, "additional_patch": setup.app_build.PATCH})
        config = dict(receipt=receipt, signer=["identity", "team"], previous="a"*64, prepared="b"*64)
        source = setup.private(self.root / ("upgrade-" + config["prepared"]), create=True)
        app = setup.private(source / setup.APP, create=True)
        (app / "binary").write_bytes(b"signed")
        (app / "alias").symlink_to("binary")
        (source / "build.json").write_bytes(b"{}")
        (source / "build.json").chmod(0o600)
        (source / "controller.sha256").write_bytes(b"prior")
        folder = self.root / "new"
        clone = setup.app_assets._clonefile if sys.platform == "darwin" else shutil.copy2
        with patch.object(setup.app_assets, "_clonefile", side_effect=clone), \
                patch.object(setup.app_plan, "plan", return_value=plan), patch.object(setup, "signing_identity") as signer, \
                patch.object(setup.app_plan, "inspect", return_value=dict(receipt, code={})) as inspect, \
                patch.object(setup, "bindings", return_value="binding") as bind, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "differs"):
                setup.prepare_upgrade(self.root, folder, config)
            self.assertFalse(folder.exists())
            bind.assert_not_called()
            inspect.return_value = receipt
            checked, identities, binding = setup.prepare_upgrade(self.root, folder, config)
            self.assertEqual((checked, identities, binding), (receipt, config["signer"], "binding"))
            self.assertEqual(inspect.call_args.args[1:], ("identity", "team", {}, {}, ["one"]))
            self.assertNotEqual(inspect.call_args.args[0], app)
            bind.assert_called_once_with(inspect.call_args.args[0].parent, ["one"], create=True)
            signer.assert_not_called()
            self.assertTrue((folder / setup.APP / "alias").is_symlink())
            (folder / setup.APP / "binary").write_bytes(b"changed")
            self.assertEqual((app / "binary").read_bytes(), b"signed")
            self.assertEqual((source / "controller.sha256").read_bytes(), b"prior")
            with self.assertRaisesRegex(ValueError, "signing identity"):
                setup.prepare_upgrade(self.root, self.root / "other", dict(config, receipt=dict(receipt, inputs={})))
            signer.assert_called_once()

    def test_session_is_private_temporary_and_does_not_print_the_credential(self):
        path = self.root / "session.sock"
        token = "a" * 64
        ready, stop = threading.Event(), threading.Event()

        def check():
            ready.set()
            if stop.is_set():
                raise KeyboardInterrupt

        output = io.StringIO()
        args = argparse.Namespace(action="client", command=["example", "arg"])
        with redirect_stdout(output), ThreadPoolExecutor(1) as pool:
            serving = pool.submit(setup.serve, path, self.default, 54321, token, check)
            try:
                self.assertTrue(ready.wait(3))
                self.assertTrue(path.is_socket())
                with patch.object(os, "execvpe") as run:
                    setup.client(path, args)
                    exe, command, env = run.call_args.args
                    self.assertEqual((exe, command), ("example", args.command))
                    self.assertTrue(env["OPENAI_API_KEY"] == token and token not in repr(command))
                    self.assertEqual(env["OPENAI_MODEL"], self.default)
                    self.assertEqual(env["OPENAI_BASE_URL"], f"http://{setup.service.HOST}:54321/v1")
                    for name in ("NO_PROXY", "no_proxy"):
                        self.assertIn(setup.service.HOST, env[name].split(","))
            finally:
                stop.set()
                serving.result(timeout=4)
        self.assertFalse(path.exists())
        self.assertNotIn(token, output.getvalue())


if __name__ == "__main__":
    unittest.main()
