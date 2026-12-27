"""Exercise local setup and session handoff without downloads, signing or inference."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import app_setup as setup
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
