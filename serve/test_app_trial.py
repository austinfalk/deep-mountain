"""Offline checks for the signed trial. All processes, HTTP and signing checks are synthetic."""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import app_plan
import app_trial as trial
from app_worker import Refused


DEFAULT = "qwen4-35b-a3b-spellbreaker"
OTHER = "inkling-2-mini"


class Fixture(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        self.home = Path(self.use(tempfile.TemporaryDirectory())).resolve()
        self.use(patch.dict(os.environ, HOME=str(self.home)))
        self.app = self.home / "Candidate.app"
        self.app.mkdir()


class Launch(Fixture):
    def test_checked_catalog_and_sandbox_command(self):
        plan = app_plan.plan()
        self.assertEqual(plan["default"], DEFAULT)
        self.assertEqual(next(iter(plan["models"])), DEFAULT)
        served = self.app / "Contents/Resources/Assets/served"
        settings = app_plan.settings(self.app, plan)
        self.assertEqual(settings[str(served / DEFAULT)], {})
        self.assertIn("max_ops_per_buffer", settings[str(served / OTHER)])
        for catalog in (True, False):
            args = app_plan.render(self.app, plan, 52345, 4, 5, 6, catalog_only=catalog)
            self.assertEqual(args[0], str(self.app / "Contents/MacOS" / trial.app_bundle.ENGINE))
            expected = {"--model-dir": str(served), "--host": trial.service.HOST, "--port": "52345",
                        "--reserved-fds": "4,5", "--api-key-file": "/dev/fd/6", "--log-file": "off"}
            if catalog:
                self.assertNotIn("--model", args)
            else:
                expected["--model"] = str(served / DEFAULT)
            for flag, value in expected.items():
                self.assertEqual(args.count(flag), 1)
                self.assertEqual(args[args.index(flag) + 1], value)
            for flag in ("--no-plugins", "--api-key-strict", "--serve"):
                self.assertEqual(args.count(flag), 1)
            self.assertFalse({"--api-key", "--api-key-env"}.intersection(args))

    def test_only_the_signed_path_requires_an_explicit_app_default(self):
        catalog = json.loads(trial.service.SERVE_JSON.read_bytes())
        registry = json.loads(trial.service.REGISTRY.read_bytes())
        self.assertEqual(catalog.pop("app_default"), DEFAULT)
        self.assertFalse(trial.service.check_serve(catalog, registry))
        path = self.home / "catalog.json"
        self.use(patch.object(trial.service, "SERVE_JSON", path))
        path.write_text(json.dumps(catalog))
        with self.assertRaisesRegex(ValueError, "app_default"):
            app_plan.plan()
        for bad in (None, [], 1, "", "unknown"):
            with self.subTest(value=bad):
                catalog["app_default"] = bad
                self.assertTrue(trial.service.check_serve(catalog, registry))
                path.write_text(json.dumps(catalog))
                with self.assertRaises(ValueError):
                    app_plan.plan()

    def test_missing_pack_digests_are_allowed_only_for_login_or_unselected_routes(self):
        catalog = json.loads(trial.service.SERVE_JSON.read_bytes())
        registry = json.loads(trial.service.REGISTRY.read_bytes())
        catalog["models"][OTHER].pop("app_sha256")
        path = self.home / "catalog.json"
        self.use(patch.object(trial.service, "SERVE_JSON", path))
        path.write_text(json.dumps(catalog))
        self.assertFalse(trial.service.check_serve(catalog, registry))
        with self.assertRaisesRegex(ValueError, "content digest"):
            app_plan.plan()
        self.assertEqual(app_plan.plan([DEFAULT])["default"], DEFAULT)
        for bad in (False, "A" * 64, "b" * 63, [], "0" * 64 + "\n"):
            with self.subTest(bad=bad):
                catalog["models"][OTHER]["app_sha256"] = bad
                self.assertTrue(trial.service.check_serve(catalog, registry))

    def test_subset_requires_default_and_unique_known_models(self):
        self.assertEqual(list(app_plan.plan([OTHER, DEFAULT])["models"]), [DEFAULT, OTHER])
        for selection in ([OTHER], [DEFAULT, DEFAULT], [DEFAULT, "unknown"]):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                app_plan.plan(selection)

    def test_rejects_override_flags_and_descriptor_confusion(self):
        plan = app_plan.plan()
        for flag, value in (("--api-key", "fixture"), ("--reserved-fds", "8,9"), ("--host", "other"),
                            ("--prefill-chunk", "--api-key-env"), ("--plugins", None)):
            changed = dict(plan, args={**plan["args"], flag: value})
            with self.subTest(flag=flag), self.assertRaises(trial.service.Problems):
                app_plan.render(self.app, changed, 52345, 4, 5, 6)
        for args in ((trial.service.PORT, 4, 5, 6), (52345, 4, 5, 5), (52345, 2, 4, 5)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                app_plan.render(self.app, plan, *args)


class Admission(Fixture):
    def setUp(self):
        super().setUp()
        self.assets = self.home / "assets.json"
        self.assets.write_text("{}")
        self.receipt = self.home / "receipt.json"
        self.record = {"plan": {"default": DEFAULT, "ctx": 1}, "code": {"engine": "reviewed"}}
        self.review = self.use(patch.object(app_plan, "receipt", return_value=self.record))
        self.execute = trial.run
        self.run_trial = self.use(patch.object(trial, "run"))
        # Simulate CLI admission only. Atomic publication needs the host's libc.
        self.use(patch.object(trial, "sys", Mock(wraps=sys, platform="darwin")))
        self.use(patch.object(os, "geteuid", return_value=501))
        self.use(patch.object(os, "umask"))

    def invoke(self, *flags):
        args = ["app_trial.py", str(self.app), "--assets", str(self.assets), "--identity", "fixture",
                "--team", "fixture", "--model", DEFAULT, *flags]
        with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            trial.main()
            return output.getvalue()

    def test_inspection_does_not_run_the_worker(self):
        self.assertEqual(json.loads(self.invoke("--inspect")), self.record)
        self.run_trial.assert_not_called()
        self.review.assert_called_once_with(self.app, "fixture", "fixture", {}, [DEFAULT])

    def test_cli_preserves_an_existing_maintenance_window(self):
        self.receipt.write_text(json.dumps(self.record))
        self.run_trial.side_effect = self.execute
        lock = trial.service.paths(self.home)["lock"]
        lock.mkdir(mode=0o700, parents=True)
        marker = lock / "owner"
        marker.write_text("another operation")
        original = (lock.stat(), marker.stat())
        with patch.object(trial.subprocess, "run") as process, patch.object(trial.app_worker, "trial") as start:
            for mode in ("--catalog", "--smoke"):
                with self.subTest(mode=mode), self.assertRaises(FileExistsError):
                    self.invoke(mode, "--receipt", str(self.receipt))
                self.assertTrue(os.path.samestat(lock.stat(), original[0]))
                self.assertTrue(os.path.samestat(marker.stat(), original[1]))
                self.assertEqual(list(lock.iterdir()), [marker])
                self.assertEqual(marker.read_text(), "another operation")
            process.assert_not_called()
            start.assert_not_called()

    def test_cli_retires_its_settings_and_window_on_reservation_failure(self):
        self.run_trial.side_effect = self.execute
        self.record["plan"] = app_plan.plan([DEFAULT])
        self.receipt.write_text(json.dumps(self.record))
        lock = trial.service.paths(self.home)["lock"]
        lock.parent.mkdir()
        data = self.home / "container"
        data.mkdir()
        settings = data / ".mlx-serve/model-settings.json"

        def refuse():
            self.assertTrue(lock.is_dir())
            self.assertEqual(json.loads(settings.read_bytes()), app_plan.settings(self.app, self.record["plan"]))
            raise Refused("reservation refused")

        with patch.object(trial, "require_idle"), patch.object(trial.subprocess, "run"), \
                patch.object(trial.app_worker, "Inspector"), patch.object(trial, "initialize", return_value=data), \
                patch.object(trial.app_worker, "reservation", side_effect=refuse), \
                patch.object(trial.app_worker, "trial") as start:
            for mode in ("--catalog", "--smoke"):
                with self.subTest(mode=mode), self.assertRaisesRegex(Refused, "reservation refused"):
                    self.invoke(mode, "--receipt", str(self.receipt))
                self.assertFalse(lock.exists())
                self.assertFalse(settings.exists())
            start.assert_not_called()

    def test_requires_one_mode_and_review_for_execution(self):
        for args in ((), ("--inspect", "--catalog"), ("--inspect", "--receipt", str(self.receipt)),
                     ("--catalog",), ("--smoke",)):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.invoke(*args)
        for stop in (patch.object(os, "geteuid", return_value=0), patch.object(trial.sys, "platform", "linux")):
            with stop, self.assertRaises(SystemExit):
                self.invoke("--inspect")
        self.review.assert_not_called()
        self.run_trial.assert_not_called()

    def test_compares_the_entire_receipt_before_execution(self):
        for changed in (dict(self.record, code={}), dict(self.record, plan={"default": DEFAULT, "ctx": True})):
            self.receipt.write_text(json.dumps(changed))
            with self.assertRaises(Refused):
                self.invoke("--smoke", "--receipt", str(self.receipt))
        self.run_trial.assert_not_called()
        self.receipt.write_text(json.dumps(self.record, indent=2))
        for mode in ("--catalog", "--smoke"):
            self.invoke(mode, "--receipt", str(self.receipt))
            self.run_trial.assert_called_with(self.app, self.record["plan"], mode == "--catalog")


class Isolation(Fixture):
    def setUp(self):
        super().setUp()
        self.data = self.home / "Library/Containers" / trial.app_bundle.APP_ID / "Data"
        self.data.mkdir(parents=True)
        self.settings = self.data / ".mlx-serve/model-settings.json"
        self.normal = self.home / ".mlx-serve/model-settings.json"
        self.normal.parent.mkdir(mode=0o700)
        self.normal.write_text("unchanged")

    def test_initialization_requires_matching_container_metadata(self):
        metadata = self.data.parent / ".com.apple.containermanagerd.metadata.plist"
        with patch.object(trial.app_worker, "unprivileged"), patch.object(trial.subprocess, "run") as launch:
            launch.return_value.stdout = b"mlx-serve fixture"
            with self.assertRaisesRegex(Refused, "engine version"):
                trial.initialize(self.app)
            launch.return_value.stdout = b"mlx-serve " + trial.app_build.VERSION.encode("ascii")
            metadata.write_bytes(plistlib.dumps({"MCMMetadataIdentifier": "other"}))
            with self.assertRaises(Refused):
                trial.initialize(self.app)
            metadata.write_bytes(plistlib.dumps({"MCMMetadataIdentifier": trial.app_bundle.APP_ID}))
            self.assertEqual(trial.initialize(self.app), self.data)
            self.assertEqual(launch.call_args.args[0], [self.app / "Contents/MacOS" / trial.app_bundle.ENGINE,
                                                       "--version"])

    def test_private_settings_removed_on_failure(self):
        expected = app_plan.settings(self.app, app_plan.plan())
        with self.assertRaisesRegex(RuntimeError, "interrupted"), trial.model_settings(self.data, expected) as check:
            check()
            self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
            self.assertEqual(json.loads(self.settings.read_bytes()), expected)
            raise RuntimeError("interrupted")
        self.assertFalse(self.settings.exists())
        self.assertEqual(self.normal.read_text(), "unchanged")

    def test_interrupted_write_does_not_publish_partial_settings(self):
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError), \
                trial.model_settings(self.data, {"demo": {}}):
            self.fail("offered uncommitted settings")
        self.assertEqual(list(self.settings.parent.iterdir()), [])
        with trial.model_settings(self.data, {}) as check:
            check()

    def test_preserves_preexisting_and_replaced_settings(self):
        self.settings.parent.mkdir(mode=0o700)
        self.settings.write_text("unrecognized")
        with self.assertRaises((Refused, FileExistsError)), trial.model_settings(self.data, {}):
            self.fail("overwrote existing settings")
        self.assertEqual(self.settings.read_text(), "unrecognized")
        self.settings.rename(self.data / "old")
        with self.assertRaises(Refused), trial.model_settings(self.data, {}) as check:
            self.settings.rename(self.data / "moved")
            self.settings.write_text("replacement")
            with self.assertRaises(Refused):
                check()
        self.assertEqual(self.settings.read_text(), "replacement")

    def test_refuses_settings_redirected_to_login_home(self):
        self.settings.parent.symlink_to(self.normal.parent)
        with self.assertRaises(Refused), trial.model_settings(self.data, {}):
            self.fail("used login settings")
        self.assertEqual(self.normal.read_text(), "unchanged")

    def test_window_refuses_running_engine_or_competing_controller(self):
        lock = trial.service.paths(self.home)["lock"]
        with patch.object(trial.subprocess, "run") as lookup, patch.object(trial.service, "login_generation") as owner:
            for status, generation in ((0, "legacy"), (2, "legacy"), (1, "other")):
                lookup.return_value = Mock(returncode=status, stdout=b"", stderr=b"")
                owner.return_value = generation
                with self.assertRaises(Refused), trial.window():
                    self.fail("entered a contested window")
                self.assertFalse(lock.exists())
            owner.return_value = "legacy"
            with trial.window() as owns:
                owns()
                self.assertTrue(lock.is_dir())
            self.assertFalse(lock.exists())
            with self.assertRaises(Refused), trial.window() as owns:
                lock.rename(self.home / "original")
                lock.mkdir()
                with self.assertRaises(Refused):
                    owns()
            self.assertTrue(lock.is_dir())


class Readiness(Fixture):
    def setUp(self):
        super().setUp()
        self.plan = app_plan.plan([DEFAULT, OTHER])
        self.client = self.use(patch.object(trial.http.client, "HTTPConnection")).return_value
        self.check = Mock(return_value=None)
        self.requests = []
        self.now = 0
        self.client.request.side_effect = self.record
        self.rows = {"data": [{"id": name, "loaded": name == DEFAULT, "context_length": self.plan["ctx"]}
                              for name in self.plan["models"]]}
        self.chat = {"model": DEFAULT, "choices": [{"finish_reason": "stop", "message": {"content": "6"}}]}

    def record(self, method, path, body=None, headers=None):
        self.assertFalse(self.client.auto_open)
        if headers is None:
            self.assertEqual((method, path, body), ("GET", "/health", None))
            headers = {}
        self.assertFalse("Authorization" in headers and "X-Api-Key" in headers)
        auth = ("X-Api-Key " + headers["X-Api-Key"]) if "X-Api-Key" in headers else headers.get("Authorization")
        self.requests.append((self.now, method, path, auth, json.loads(body) if body else None))

    def replies(self, *responses):
        def reply(value):
            status = value if isinstance(value, int) else 200
            if isinstance(value, tuple):
                status, value = value
            response = Mock(status=status)
            response.read.return_value = value if isinstance(value, bytes) else json.dumps(value).encode()
            response.getheader.return_value = str(len(response.read.return_value))
            return response

        self.client.getresponse.side_effect = [reply(value) for value in responses]

    def rehearse(self, catalog_only=False, *, idle=None, cycle=None, serve=None):
        listener = Mock()
        listener.getsockname.return_value = (trial.service.HOST, 52345)
        session = (Mock(), "fixture", self.check)
        clock = Mock()
        clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = lambda seconds: setattr(self, "now", self.now + seconds)
        with patch.object(trial, "window", return_value=nullcontext(Mock())), \
                patch.object(trial, "require_idle", side_effect=idle), \
                patch.object(trial, "catalog_recovery", side_effect=cycle or trial.catalog_recovery), \
                patch.object(trial.subprocess, "run"), patch.object(trial.app_worker, "Inspector"), \
                patch.object(trial, "initialize", return_value=self.home), \
                patch.object(trial, "model_settings", return_value=nullcontext(Mock())), \
                patch.object(trial.app_worker, "reservation", return_value=nullcontext(listener)), \
                patch.object(trial.app_worker, "trial", return_value=nullcontext(session)), \
                patch.object(trial, "time", clock):
            trial.run(self.app, self.plan, catalog_only, serve=serve)

    def test_foreground_only_publishes_after_authenticated_readiness_without_generation(self):
        serve = Mock()
        self.replies({"status": "ok"}, *self.smoke_prefix()[:4], 200)
        with self.assertRaises(Refused):
            self.rehearse(serve=serve)
        serve.assert_not_called()
        self.replies({"status": "ok"}, *self.smoke_prefix())
        self.rehearse(serve=serve)
        serve.assert_called_once_with(52345, "fixture", self.check)
        self.assertNotIn(("POST", "/v1/chat/completions", "Bearer fixture"), [r[1:4] for r in self.requests])

    def test_no_credential_before_connected_worker_check(self):
        def reject():
            self.client.connect.assert_called_once()
            raise Refused("changed")

        with self.assertRaises(Refused):
            trial.request(52345, reject, "/v1/models", 200, "fixture")
        self.client.request.assert_not_called()
        self.client.close.assert_called_once()

    def test_stops_on_competition_after_initialization_or_between_workers(self):
        with self.assertRaises(Refused):
            self.rehearse(idle=Refused("new owner"))

        def two_starts(listener, inspector, plan, start, authorize):
            with start(authorize):
                pass
            with start(authorize):
                self.fail("unexpected replacement")

        with self.assertRaises(Refused):
            self.rehearse(True, idle=[None, Refused("new engine")], cycle=two_starts)
        self.client.request.assert_not_called()
        self.client.connect.assert_not_called()

    def smoke_prefix(self):
        return [401, 401, self.rows, {"status": "ok"}, 401, 401, 401, self.rows, 401, 401]

    def test_authentication_default_chat_and_second_catalog_after_renewal(self):
        self.replies({"status": "ok"}, *self.smoke_prefix(), self.chat, self.rows, {"status": "ok"})
        self.rehearse()
        models = ("GET", "/v1/models")
        chat = ("POST", "/v1/chat/completions")
        self.assertEqual([req[1:4] for req in self.requests],
                         [("GET", "/health", None), (*models, None), (*models, "Bearer wrong"), (*models, "Bearer fixture"),
                          ("GET", "/health", None), ("GET", "/metrics", None),
                          (*models, "X-Api-Key "), (*models, "X-Api-Key wrong"), (*models, "X-Api-Key fixture"),
                          (*chat, None), (*chat, "Bearer wrong"), (*chat, "Bearer fixture"),
                          (*models, "Bearer fixture"), ("GET", "/health", None)])
        self.assertEqual(self.requests[-3][4]["model"], DEFAULT)
        self.assertEqual([req[4] for req in self.requests if req[1] == "POST"], [self.requests[-3][4]] * 3)
        self.assertGreater(self.requests[-2][0], trial.app_lease.LIFETIME)
        self.assertEqual(self.client.close.call_count, len(self.requests))
        self.assertGreaterEqual(self.check.call_count, 2 * len(self.requests))

    def test_stops_at_each_unprotected_route_or_invalid_alternate_catalog(self):
        for index, response in enumerate(self.smoke_prefix()):
            if response != 401 and index != 7:
                continue
            with self.subTest(index=index), self.assertRaises(Refused):
                self.replies(*self.smoke_prefix()[:index], {"data": []})
                trial.probe(52345, self.check, "fixture", self.plan, False)

    def test_only_anonymous_startup_health_retries_during_warmup(self):
        warming = (503, {"status": "warming"})
        self.replies(warming, warming, warming, {"status": "ok"},
                     *self.smoke_prefix(), self.chat, self.rows, {"status": "ok"})
        self.rehearse()
        self.assertEqual(self.requests[:4], [(t, "GET", "/health", None, None) for t in (0, 0.5, 1, 1.5)])
        self.assertEqual(self.requests[4][2], "/v1/models")
        self.assertEqual([r[3] for r in self.requests if r[1] == "POST"], [None, "Bearer wrong", "Bearer fixture"])
        self.assertEqual(self.client.close.call_count, len(self.requests))
        self.assertGreaterEqual(self.check.call_count, 2 * len(self.requests))
        self.assertGreater(self.requests[-1][0] - 1.5, trial.app_lease.LIFETIME)

    def test_startup_rejects_any_other_response_without_a_key(self):
        for status, value in [(503, {"status": "gpu context lost"}), (503, {"status": "loading"}),
                              (503, {"status": "ok"}), (200, {"status": "warming"}),
                              (503, {"status": "warming", "extra": 1}),
                              (503, b'{"status":"ok","status":"warming"}'),
                              (200, b'{"status":"error","status":"ok"}'), (302, {"status": "ok"}),
                              (200, b" " * 513), (200, b"{")]:
            with self.subTest(status=status, value=value):
                self.requests.clear()
                self.replies((503, {"status": "warming"}), (status, value))
                with self.assertRaises((Refused, ValueError)):
                    self.rehearse()
                self.assertEqual([r[1:] for r in self.requests], [("GET", "/health", None, None)] * 2)

    def test_startup_stops_if_ownership_changes_between_polls(self):
        self.replies((503, {"status": "warming"}), {"status": "ok"})
        self.check.side_effect = [None, None, Refused("lost")]
        with self.assertRaisesRegex(Refused, "lost"):
            self.rehearse()
        self.assertEqual(self.requests, [(0, "GET", "/health", None, None)])
        self.assertEqual(self.client.close.call_count, 2)

    def test_startup_closes_truncated_or_timed_out_responses(self):
        for exc in (None, TimeoutError):
            with self.subTest(exc=exc):
                reply = Mock(status=503)
                reply.read.return_value = b'{"status":"warming"}'
                reply.read.side_effect = exc
                reply.getheader.return_value = "100"
                self.client.getresponse.side_effect = [reply]
                with self.assertRaises(exc or Refused):
                    self.rehearse()
                reply.close.assert_called_once_with()
                self.client.close.assert_called_once_with()
                self.client.reset_mock()
        self.assertEqual(len(self.requests), 2)

    def test_perpetual_warming_exhausts_one_deadline(self):
        self.replies(*([(503, {"status": "warming"})] * 180))
        with self.assertRaisesRegex(Refused, "readiness timed out"):
            self.rehearse()
        self.assertEqual(self.now, 90)
        self.assertEqual(self.client.close.call_count, 180)
        self.assertEqual(trial.http.client.HTTPConnection.call_args.kwargs["timeout"], 0.5)
        self.assertTrue(all(r[1:] == ("GET", "/health", None, None) for r in self.requests))

    def test_no_late_success_or_retry_after_renewal(self):
        def delay():
            self.now += 45

        self.replies({"status": "ok"})
        self.check.side_effect = delay
        with self.assertRaisesRegex(Refused, "readiness timed out"):
            self.rehearse()
        self.assertEqual(len(self.requests), 1)

        self.check.side_effect = None
        self.replies({"status": "ok"}, *self.smoke_prefix(), self.chat, self.rows, (503, {"status": "warming"}))
        with self.assertRaisesRegex(Refused, "unexpected HTTP status"):
            self.rehearse()
        self.assertEqual(self.requests[-1][1:], ("GET", "/health", None, None))

    def test_catalog_only_never_generates_and_refuses_a_later_load(self):
        unloaded = {"data": [dict(row, loaded=False) for row in self.rows["data"]]}
        self.replies(401, 401, unloaded, 401, 401, 401, unloaded, self.rows)
        with self.assertRaises(Refused):
            self.recovery()
        self.assertEqual([req[2] for req in self.requests], ["/v1/models"] * 8)
        self.assertEqual(self.requests[-1][3], "Bearer second")

    def test_unloaded_catalog_requires_evidence_on_every_row(self):
        for fields in ({}, {"loaded": None}, {"loaded": 0}, {"loaded": True}):
            bad = {"data": [{"id": DEFAULT, "loaded": False}, dict(fields, id=OTHER)]}
            self.replies(401, 401, bad)
            with self.subTest(fields=fields), self.assertRaises(Refused):
                self.rehearse(catalog_only=True)

    def recovery(self, *, renewal=True, status=0, generations=(7, 7), second="second", lost=True):
        listener, inspector = Mock(), Mock()
        listener.getsockname.return_value = (trial.service.HOST, 52345)
        inspector.generation.side_effect = generations
        first = Mock()
        first.wait.return_value = status
        withdrawn = trial.threading.Event()
        declined = Mock()
        self.starts = []

        @contextmanager
        def start(authorize):
            authorize()
            self.starts.append(authorize)
            if len(self.starts) == 1:
                yield first, "initial", self.check
                if lost:
                    raise trial.app_lease.LeaseError()
            else:
                first.wait.assert_called_once()
                declined.set.assert_called_once()
                yield Mock(), second, self.check

        def on_renewal(timeout):
            self.assertTrue(withdrawn.is_set())
            if renewal:
                with self.assertRaises(Refused):
                    self.starts[0]()
            return declined.set.called

        declined.wait.side_effect = on_renewal
        with patch.object(trial, "threading") as threads, patch.object(trial.time, "sleep") as sleep:
            threads.Event.side_effect = [withdrawn, declined]
            trial.catalog_recovery(listener, inspector, self.plan, start, Mock(return_value=None))
            self.assertGreater(sleep.call_args[0][0], trial.app_lease.LIFETIME)

    def test_catalog_uses_fresh_approval_and_rejects_old_credential(self):
        unloaded = {"data": [dict(row, loaded=False) for row in self.rows["data"]]}
        self.replies(401, 401, unloaded, 401, 401, 401, unloaded, unloaded)
        self.recovery()
        self.assertEqual([req[3] for req in self.requests],
                         [None, "Bearer wrong", "Bearer initial", "Bearer initial",
                          None, "Bearer wrong", "Bearer second", "Bearer second"])
        self.assertIsNot(self.starts[0], self.starts[1])

    def test_no_replacement_on_ambiguous_retirement_or_early_lease_loss(self):
        unloaded = {"data": [dict(row, loaded=False) for row in self.rows["data"]]}
        for opts in (dict(renewal=False), dict(status=1), dict(generations=(1, 2)), dict(lost=False)):
            self.replies(401, 401, unloaded)
            with self.subTest(opts=opts), self.assertRaises(Refused):
                self.recovery(**opts)
            self.assertEqual(len(self.starts), 1)
        self.check.side_effect = trial.app_lease.LeaseError()
        with self.assertRaises(trial.app_lease.LeaseError):
            self.recovery()
        self.assertEqual(len(self.starts), 1)

    def test_catalog_refuses_credential_reuse_and_acceptance_of_retired_key(self):
        unloaded = {"data": [dict(row, loaded=False) for row in self.rows["data"]]}
        for second in ("initial", "second"):
            self.replies(401, 401, unloaded, unloaded)
            with self.subTest(second=second), self.assertRaises(Refused):
                self.recovery(second=second)

    def test_rejects_wrong_default_after_renewal(self):
        changed = {"data": list(reversed(self.rows["data"]))}
        self.replies({"status": "ok"}, *self.smoke_prefix(), self.chat, changed)
        with self.assertRaises(Refused):
            self.rehearse()
        self.assertGreater(self.requests[-1][0], trial.app_lease.LIFETIME)

    def test_refuses_open_access_wrong_context_or_wrong_answer(self):
        wrong = {"data": [dict(row, context_length=1) for row in self.rows["data"]]}
        incorrect = {"model": DEFAULT, "choices": [{"finish_reason": "stop", "message": {"content": "7"}}]}
        for responses in ((401, 401, wrong), (*self.smoke_prefix(), incorrect),
                          (401, 401, self.rows, {"status": "loading"}),
                          (*self.smoke_prefix(), dict(self.chat, model=OTHER))):
            self.replies(*responses)
            with self.assertRaises(Refused):
                trial.probe(52345, self.check, "fixture", self.plan, False)


if __name__ == "__main__":
    unittest.main()
