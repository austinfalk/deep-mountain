#!/usr/bin/env python3
"""Tests for serve/service.py, the mlx-serve service, and its health check. Each test renders into a scratch home,
with recipes read from model repos made in a scratch folder, a stub in place of the mlx-serve build, and packs that
are a config.json. Nothing here starts a server, loads a job or reads the network. Standard library only:

  python3 serve/test_service.py
"""
import copy, importlib.util, io, json, os, plistlib, re, shlex, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

SERVE = Path(__file__).resolve().parent
ROOT = SERVE.parent
spec = importlib.util.spec_from_file_location("service", SERVE / "service.py")
svc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(svc)
CR = svc.recipe_check()
H40, H64 = "a" * 40, "b" * 64
BUILD = "26.12.2-test"


def recipe(model, args, env=None):
    r = {"schema": "deep-mountain/recipe/v1", "model": model, "variant": "8bit",
         "machine": {"chip": "apple-m1-max", "memory_gb": 64},
         "engine": {"name": "mlx-serve", "git": "https://github.com/ddalcu/mlx-serve.git", "tag": "v26.12.2",
                    "commit": H40, "patches": [], "deps": {"zig": {"version": "0.17.0", "sha256": H64},
                                                           "libllama": {"sha256": H64}}},
         "weights": {"source": {"ref": f"org/{model}@{H40}", "manifest": "config/source.sha256"},
                     "draft": {"ref": f"org/{model}-draft@{H40}", "manifest": "config/draft.sha256"},
                     "pack": {"id": f"{model}-8bit", "make": "scripts/make.sh", "manifest": "config/pack.sha256",
                              "manifest_sha256": H64}},
         "launch": {"args": args, "env": env or {}}, "needs": None,
         "bench": {"series": model, "noise": "bench/noise.json", "settings": "bench/settings.json"},
         "evidence": {"release": "r1", "windows": [], "instrument": None, "kld": None, "gates": None,
                      "decision_card": None},
         "withdrawn": None}
    r["launch_sha256"] = CR.launch_sha256(r)
    return r


BASE_ARGS = {"--ctx-size": "262144", "--kv-quant": "8", "--warmup-full": None}
# check-recipe.py takes only recipes.json's models, so the two served here are recipes.json's, under short ids.
A, B = "inkling-2-mini", "qwen4-35b-a3b"


def facts_of(text):
    """What verify.sh gets from `service.py facts`, as a dict: sh, and so shlex, reads each NAME='VALUE' as one
    word, a value that spans lines included."""
    return dict(w.split("=", 1) for w in shlex.split(text))


def serve_json(**over):
    s = {"schema": "deep-mountain/serve/v1", "build": BUILD, "env": "none", "args": {}, "default": "beta",
         "models": {"alpha": {"recipe": A, "pack": "local/Alpha-8bit", "name": "Alpha", "input": ["text"],
                              "thinking": {"off": "none", "high": "high"}},
                    "beta": {"recipe": B, "pack": "org/Beta-8bit", "name": "Beta", "input": ["text", "image"],
                             "thinking": {"off": "off", "low": "low", "high": "high", "xhigh": "xhigh"}}}}
    s.update(over)
    return s


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.p = svc.paths(self.home)
        admission = mock.patch.object(svc, "login_generation", return_value="legacy")
        self.admit = admission.start()
        self.addCleanup(admission.stop)
        self.git_base = self.tmp / "git"
        env = mock.patch.dict(os.environ, {"DEEP_MOUNTAIN_GIT_BASE": self.git_base.as_uri()})
        env.start()
        self.addCleanup(env.stop)
        ram = mock.patch.object(svc, "ram_gb", lambda: None)
        ram.start()
        self.addCleanup(ram.stop)
        self.registry = {"schema": "deep-mountain/recipes/v1",
                         "recipes": {A: {"repo": f"o/{A}", "commit": None}, B: {"repo": f"o/{B}", "commit": None}}}
        self.publish(A, recipe(A, dict(BASE_ARGS)))
        self.publish(B, recipe(B, dict(BASE_ARGS)))
        b = self.p["builds"] / BUILD / "mlx-serve"
        b.parent.mkdir(parents=True)
        b.write_text("#!/bin/sh\necho 'mlx-serve 26.12.2 (test)'\n")
        b.chmod(0o755)
        for pack in ("local/Alpha-8bit", "org/Beta-8bit"):
            (self.p["models"] / pack).mkdir(parents=True)
            (self.p["models"] / pack / "config.json").write_text("{}")

    def publish(self, name, r, tag=None):
        """Commits r as recipe.json in o/NAME's repo under the scratch git base, and tags it."""
        work = self.tmp / "work" / name
        if not work.exists():
            work.mkdir(parents=True)
            self.git(work, "init", "-q", "-b", "main")
            bare = self.git_base / "o" / f"{name}.git"
            bare.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            self.git(work, "remote", "add", "origin", str(bare))
        (work / "recipe.json").write_text(json.dumps(r, indent=2) + "\n")
        self.git(work, "add", "recipe.json")
        # --allow-empty: a publish is a new commit, even when it holds the recipe the repo already holds.
        self.git(work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "r")
        if tag:  # annotated, as a release tag is
            self.git(work, "-c", "user.name=t", "-c", "user.email=t@example.com", "tag", "-a", tag, "-m", tag)
        self.git(work, "push", "-q", "origin", "main", *([tag] if tag else []))
        bare = self.git_base / "o" / f"{name}.git"
        subprocess.run(["git", "-C", str(bare), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)

    def git(self, cwd, *a):
        subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)

    def rev(self, name, what="HEAD"):
        """A revision's sha in o/NAME's working clone: a commit, or an annotated tag's own object."""
        return subprocess.run(["git", "-C", str(self.tmp / "work" / name), "rev-parse", what], check=True,
                              capture_output=True, text=True).stdout.strip()

    def plan(self, serve=None):
        catalog = serve or serve_json()
        return svc.plan(catalog, self.registry, self.home, list(catalog["models"]))

    def installed(self, serve=None):
        return svc.installed(self.home, serve or serve_json(), self.registry)

    def render(self, serve=None, endpoint="https://llm.example.com"):
        return svc.render(self.plan(serve), self.home, endpoint)

    def home_cli(self, cmd, *args, answer=""):
        # Keep the scratch home and its mocked login ownership in the same process.
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(answer)), mock.patch.object(sys, "stdout", stdout), \
                mock.patch.object(sys, "stderr", stderr):
            rc = svc.main([cmd, "--home", str(self.home), *args])
        return rc, stdout.getvalue(), stderr.getvalue()

    def problems(self, serve=None):
        with self.assertRaises(svc.Problems) as e:
            self.plan(serve)
        return str(e.exception)

    def job(self):
        return plistlib.loads(self.p["plist"].read_bytes())


class Tracked(unittest.TestCase):
    def test_the_tracked_serve_json_names_recipes_json_s_models(self):
        serve, registry = json.loads(svc.SERVE_JSON.read_text()), json.loads(svc.REGISTRY.read_text())
        self.assertEqual(svc.check_serve(serve, registry), [])

    def assert_client_efforts(self, catalog):
        files = svc.client_files({**catalog, "clients": catalog["models"], "ctx": 262144}, "https://example.com")
        pi = json.loads(files["pi-models.json"])["providers"]["tailnet"]["models"]
        oc = json.loads(files["opencode.json"])["providers"]["tailnet"]["models"]
        self.assertEqual({m["id"] for m in pi}, set(catalog["models"]))
        self.assertEqual(set(oc), set(catalog["models"]))
        for m in pi:
            with self.subTest(model=m["id"]):
                thinking = catalog["models"][m["id"]]["thinking"]
                self.assertEqual(m["thinkingLevelMap"], thinking)
                efforts = oc[m["id"]]["capabilities"]["reasoning"]["effort"]
                self.assertCountEqual(efforts, set(thinking.values()))

    def test_clients_use_each_listed_models_effort_map(self):
        self.assert_client_efforts(json.loads(svc.SERVE_JSON.read_text()))

    def test_clients_allow_high_only_and_model_specific_efforts(self):
        catalog = serve_json()
        catalog["models"]["alpha"]["thinking"] = {"high": "strong"}
        catalog["models"]["beta"]["thinking"] = {"off": "off", "medium": "full", "high": "full"}
        self.assertEqual(svc.check_serve(catalog, {"recipes": {A: {}, B: {}}}), [])
        self.assert_client_efforts(catalog)

    def test_released_packs_still_map_off_to_none(self):
        released = json.loads((ROOT / "releases" / "v26.12.20.json").read_text())["serve"]
        packs = {m["pack"] for m in released["models"].values()}
        for model in json.loads(svc.SERVE_JSON.read_text())["models"].values():
            if model["pack"] in packs:
                with self.subTest(pack=model["pack"]):
                    self.assertEqual(model["thinking"].get("off"), "none")
                    self.assertNotIn("off", model["thinking"].values())

    def test_bench_restores_and_reads_the_service_this_installs(self):
        """bench/window.sh boots production out and back in by its label, plist and port, and bench.py reads the
        key from the key file."""
        window = (ROOT / "bench" / "window.sh").read_text()
        self.assertIn(f"L={svc.LABEL}\n", window)
        self.assertIn("P=$HOME/Library/LaunchAgents/$L.plist", window)
        self.assertIn('serve/health.py" --ready', window)
        p = svc.paths("/h")
        self.assertEqual(p["plist"], Path(f"/h/Library/LaunchAgents/{svc.LABEL}.plist"))
        self.assertIn(f'KEYFILE = Path("{svc.CLIENT_KEY}")', (ROOT / "bench" / "bench.py").read_text())
        self.assertEqual(p["key_file"], Path("/h") / svc.CLIENT_KEY[2:])
        self.assertIn('LOCK=$HOME/.mlx-serve/window.lock', (ROOT / "scripts/gpu-lock.sh").read_text())
        self.assertEqual(p["lock"], Path("/h/.mlx-serve/window.lock"))

    def test_serve_json_refuses_what_serve_owns_and_names_it_cannot_resolve(self):
        registry = {"recipes": {A: {}, B: {}}}
        self.assertEqual(svc.check_serve(serve_json(), registry), [])
        for edit, want in ((lambda s: s["args"].update({"--port": "9000"}), "--port"),
                           (lambda s: s["args"].update({"--api-key-env": "X"}), "--api-key-env"),
                           (lambda s: s["args"].update({"--reserved-fds": "3,4"}), "--reserved-fds"),
                           (lambda s: s.update(default="gamma"), "default 'gamma'"),
                           (lambda s: s.update(env="both"), "env is one of"),
                           (lambda s: s.update(build="../x"), "build"),
                           (lambda s: s["models"]["alpha"].update(recipe="gamma"), "recipe 'gamma'"),
                           (lambda s: s["models"]["alpha"].update(pack="/abs/path"), "pack"),
                           (lambda s: s["models"]["alpha"].update(thinking={"huge": "x"}), "thinking"),
                           (lambda s: s["models"]["alpha"].update(thinking={"off": "none"}), "high among them"),
                           (lambda s: s["models"]["alpha"].update(pack="org/Beta-8bit"), "two models serve pack"),
                           (lambda s: s["models"].update({"a b": s["models"]["alpha"]}), "an id")):
            s = serve_json()
            edit(s)
            with self.subTest(want=want):
                self.assertTrue(any(want in e for e in svc.check_serve(s, registry)), svc.check_serve(s, registry))


class Selection(Base):
    def setUp(self):
        super().setUp()
        self.catalog = serve_json(env="per-model")
        for attr, data in (("SERVE_JSON", self.catalog), ("REGISTRY", self.registry)):
            path = self.tmp / attr
            path.write_text(json.dumps(data))
            patch = mock.patch.object(svc, attr, path)
            patch.start()
            self.addCleanup(patch.stop)

    def cli(self, cmd, *args, answer="", status=0):
        rc, stdout, stderr = self.home_cli(cmd, *args, answer=answer)
        self.assertEqual(rc, status, stderr)
        return stdout, stderr

    def apply(self, *args, **kw):
        return self.cli("render", "--endpoint", "https://example.com", *args, **kw)

    def test_fresh_install_needs_only_the_default_and_its_recipe(self):
        (self.p["models"] / "local/Alpha-8bit/config.json").unlink()
        shutil.rmtree(self.git_base / "o" / f"{A}.git")
        menu, _ = self.cli("models")
        self.assertIn("missing", menu)
        self.assertIn("default", menu)
        self.assertFalse(self.p["state"].exists())
        self.apply()
        pl = json.loads(self.p["launch"].read_text())
        self.assertEqual(list(pl["models"]), ["beta"])
        self.assertEqual(list(pl["recipes"]), [B])
        self.assertFalse((self.p["recipes"] / f"{A}.git").exists())
        self.assertEqual(facts_of(svc.facts(self.home))["SERVE_IDS"], "beta")
        self.assertTrue(all(l.startswith("ok") for l in self.installed(self.catalog)))
        self.assertEqual(self.apply(), ("", ""))

    def test_existing_install_keeps_routes_until_explicitly_replaced(self):
        self.render(self.catalog)
        before = svc.server_stamp(self.home)
        self.assertEqual(json.loads(self.cli("plan")[0])["models"].keys(), self.catalog["models"].keys())
        self.assertEqual(self.apply("--default-only")[1], "")
        self.assertNotEqual(svc.server_stamp(self.home), before)
        self.assertFalse((self.p["served"] / "alpha").is_symlink())
        self.assertTrue((self.p["models"] / "local/Alpha-8bit/config.json").exists())
        self.assertEqual(list(json.loads(self.p["settings"].read_text())), [str(self.p["served"] / "beta")])
        for f in self.p["clients"].iterdir():
            self.assertNotIn("alpha", f.read_text())
        self.assertEqual(self.apply(), ("", ""))
        self.apply("--models", "alpha")
        self.assertEqual(svc.server_stamp(self.home), before)
        self.assertEqual(self.apply("--all"), ("", ""))
        self.assertEqual(self.apply(), ("", ""))

    def test_missing_or_invalid_choices_never_replace_the_previous_plan(self):
        self.apply()
        before = self.p["launch"].read_bytes()
        stamp = svc.server_stamp(self.home)
        (self.p["models"] / "local/Alpha-8bit/config.json").unlink()
        for ids, message in (("alpha", "alpha: no pack"), ("bogus", "unknown model"), ("alpha,", "empty model")):
            self.assertIn(message, self.apply("--models", ids, status=1)[1])
        (self.p["models"] / "org/Beta-8bit/config.json").unlink()
        self.assertIn("required default", self.apply("--default-only", status=1)[1])
        self.assertEqual(before, self.p["launch"].read_bytes())
        self.assertEqual(stamp, svc.server_stamp(self.home))

    def test_picker_handles_defaults_numbers_cancellation_and_saved_choices(self):
        pick = lambda answer, **kw: self.cli("models", "--choose", answer=answer, **kw)
        self.assertEqual(pick("\n")[0], "beta\n")
        self.assertEqual(pick("1\n")[0], "beta,alpha\n")
        self.assertEqual(pick("all\n")[0], "beta,alpha\n")
        self.assertIn("cancelled", pick("", status=1)[1])
        self.assertIn("invalid selection", pick("2\n", status=1)[1])
        self.apply("--all")
        ids, menu = pick("\n")
        self.assertEqual(ids, "beta,alpha\n")
        self.assertIn("[x]", menu)
        self.assertEqual(pick("none\n")[0], "beta\n")

    def test_catalog_growth_does_not_silently_add_packs(self):
        self.apply()
        for i in range(18):
            self.catalog["models"][f"variant-{i}"] = dict(self.catalog["models"]["beta"], pack=f"Variant-{i}")
        svc.SERVE_JSON.write_text(json.dumps(self.catalog))
        self.assertEqual(self.apply(), ("", ""))
        self.assertEqual(self.cli("models", "--choose", answer="1, 19\n")[0], "beta,alpha,variant-9\n")
        self.assertEqual(len(self.cli("models", "--choose", answer="all\n")[0].split(",")), 20)
        self.assertTrue(all(l.startswith("ok") for l in self.installed(self.catalog)))

    def test_retired_id_and_changed_default_require_reconciliation(self):
        self.apply("--all")
        self.catalog["default"] = "alpha"
        self.assertTrue(any("required default" in l for l in self.installed(self.catalog)))
        del self.catalog["models"]["beta"]
        svc.SERVE_JSON.write_text(json.dumps(self.catalog))
        self.assertIn("unknown model", self.apply(status=1)[1])
        self.apply("--default-only")
        self.assertTrue(all(l.startswith("ok") for l in self.installed(self.catalog)))
        self.p["launch"].write_text("{")
        self.assertIn("previous selection", self.apply(status=1)[1])
        self.p["started"].write_text("previous")
        self.p["launch"].unlink()
        self.assertIn("previous launch.json is missing", self.apply(status=1)[1])
        self.apply("--default-only")

    def test_same_recipe_variant_must_match_its_own_pack(self):
        self.apply()
        self.catalog["models"]["beta"]["pack"] = "Different"
        self.assertTrue(any("should serve" in l for l in self.installed(self.catalog)))
        self.catalog["models"]["beta"]["recipe"] = A
        self.assertTrue(any("requires recipe" in l for l in self.installed(self.catalog)))


class Plan(Base):
    def test_it_renders_one_job_for_every_model_from_one_folder(self):
        changed = self.render()
        job = self.job()
        served = str(self.p["served"])
        self.assertEqual(job["ProgramArguments"],
                         ["/bin/sh", "-c", svc.start_shell(self.p, "legacy"), str(self.p["key_file"]),
                          "/usr/bin/sandbox-exec", "-f", str(self.p["sandbox"]),
                          str(self.p["builds"] / BUILD / "mlx-serve"),
                          "--model", f"{served}/beta", "--model-dir", served, "--host", "127.0.0.1", "--port", "8000",
                          "--api-key-env", "MLX_SERVE_API_KEY", "--api-key-strict", "--log-file", "off",
                          "--ctx-size", "262144", "--kv-quant", "8", "--warmup-full"])
        self.assertEqual((job["Label"], job["KeepAlive"], job["RunAtLoad"]), (svc.LABEL, {"SuccessfulExit": False}, True))
        self.assertNotIn("EnvironmentVariables", job)
        self.assertEqual({e.name: os.readlink(e) for e in self.p["served"].iterdir()},
                         {"alpha": str(self.p["models"] / "local/Alpha-8bit"),
                          "beta": str(self.p["models"] / "org/Beta-8bit")})
        self.assertEqual(json.loads(self.p["settings"].read_text()),
                         {str(self.p["served"] / "alpha"): {}, str(self.p["served"] / "beta"): {}})
        kinds = {line.split()[0] for line in changed}
        self.assertEqual(kinds, {"server", "health", "client", "record"})

    def test_refusal_before_render_leaves_no_job_or_links(self):
        self.admit.side_effect = svc.Problems("hold")
        with self.assertRaises(svc.Problems):
            self.render()
        for name in ("served", "settings", "plist", "ownership", "launch"):
            self.assertFalse(self.p[name].exists())

    def test_stale_login_job_stops_cleanly_before_key_access_and_detects_drift(self):
        generation = "a" * 32
        self.admit.return_value = generation
        self.render()
        args = self.job()["ProgramArguments"][:4]
        self.assertIn(generation, args[2])
        self.assertIn(generation, plistlib.loads(self.p["health_plist"].read_bytes())["ProgramArguments"])
        # A blocking key file would hang head if the guard ran too late.
        key = self.p["key_file"]
        key.parent.mkdir(parents=True)
        os.mkfifo(key)
        for program in ("raise SystemExit(1)", "", 'print("legacy")'):
            self.p["ownership"].write_text(program)
            result = subprocess.run([*args, "false"], capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertTrue(any(line.startswith("FAIL") and "ownership" in line for line in self.installed()))
        self.admit.return_value = "b" * 32
        self.assertEqual(sum(line.startswith("FAIL") for line in self.installed()), 3)
        self.render()
        self.assertEqual(self.render(), [])

    def test_health_job_bundles_the_monitor_and_checks_the_exact_server_command(self):
        self.render()
        job = plistlib.loads(self.p["health_plist"].read_bytes())
        args = job["ProgramArguments"]
        self.assertEqual(args, ["/bin/sh", str(self.p["health_sh"]), svc.LABEL, str(svc.PORT), str(self.p["lock"]),
                                str(job["StartInterval"]), "legacy", " ".join(self.job()["ProgramArguments"][7:])])
        self.assertIn(svc.HEALTH_SRC.read_bytes(), self.p["health_sh"].read_bytes())
        # With a GPU window active, a standalone invocation has no reason to inspect a real job.
        self.p["lock"].mkdir()
        script = self.p["health_sh"]
        script.write_bytes(script.read_bytes().replace(b"/usr/bin/python3", os.fsencode(shlex.quote(sys.executable)))
                           .replace(b"/bin/launchctl", b"/nonexistent/launchctl"))
        subprocess.run(args, cwd=self.home, check=True, timeout=5)
        self.assertTrue(self.p["lock"].is_dir())

    def test_the_key_never_lands_in_a_file_it_writes(self):
        self.p["key_file"].parent.mkdir(parents=True)
        self.p["key_file"].write_text("K3yThatMustStayInItsFile0123456789\n")
        self.render()
        for f in self.home.rglob("*"):
            if f.is_file() and f != self.p["key_file"]:
                self.assertNotIn(b"K3yThatMustStay", f.read_bytes(), f)

    def test_the_key_shell_starts_mlx_serve_with_the_key_in_its_environment_only(self):
        key = self.tmp / "key"
        key.write_text("abc123\n")
        out = subprocess.run(["/bin/sh", "-c", svc.KEY_SH, str(key), "sh", "-c",
                              'printf "%s|%s" "$MLX_SERVE_API_KEY" "$*"', "x", "--flag"],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout), (0, "abc123|--flag"))
        key.write_text("\n")
        self.assertEqual(subprocess.run(["/bin/sh", "-c", svc.KEY_SH, str(key), "true"]).returncode, 1)

    def test_a_second_render_changes_nothing(self):
        self.render()
        self.assertEqual(self.render(), [])

    def test_a_new_endpoint_changes_only_the_clients_and_the_record(self):
        self.render()
        changed = self.render(endpoint="https://llm.example.com:8443")
        self.assertEqual({c.split()[0] for c in changed}, {"client", "record"})

    def test_a_changed_default_restarts_the_server(self):
        self.render()
        changed = self.render(serve_json(default="alpha"))
        self.assertIn(f"server {self.p['plist']}", changed)
        args = self.job()["ProgramArguments"]
        self.assertEqual(args[args.index("--model") + 1], str(self.p["served"] / "alpha"))

    def test_a_model_dropped_from_serve_json_leaves_the_served_folder(self):
        self.render()
        s = serve_json()
        del s["models"]["alpha"]
        changed = self.render(s)
        self.assertIn(f"server {self.p['served'] / 'alpha'}", changed)
        self.assertEqual([e.name for e in self.p["served"].iterdir()], ["beta"])

    def test_it_refuses_anything_but_its_links_in_the_served_folder_before_it_changes_one(self):
        self.render()
        s = serve_json()
        del s["models"]["alpha"]
        (self.p["served"] / "stray").mkdir()
        with self.assertRaises(svc.Problems):
            self.render(s)
        self.assertTrue((self.p["served"] / "alpha").is_symlink())

    def test_a_link_an_interrupted_render_left_goes_and_is_not_counted(self):
        self.render()
        os.symlink("/nowhere", self.p["served"] / ".beta.tmp.123")
        self.assertTrue(all(l.startswith("ok") for l in self.installed()), self.installed())
        self.render()
        self.assertFalse((self.p["served"] / ".beta.tmp.123").is_symlink())

    def test_a_pack_made_again_in_place_restarts_the_server(self):
        self.render()
        f = self.p["models"] / "org/Beta-8bit" / "model.safetensors"
        f.write_bytes(b"new")
        self.assertEqual(self.render(), [f"server {self.p['models'] / 'org/Beta-8bit'}", f"record {self.p['launch']}"])
        self.assertEqual(self.render(), [])
        # As a reconversion leaves it: the same names and sizes, written again.
        st = f.stat()
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertEqual(self.render(), [f"server {self.p['models'] / 'org/Beta-8bit'}", f"record {self.p['launch']}"])

    def test_it_names_a_missing_build_and_a_missing_pack(self):
        (self.p["models"] / "org/Beta-8bit/config.json").unlink()
        (self.p["builds"] / BUILD / "mlx-serve").unlink()
        msg = self.problems()
        self.assertIn(f"no build {BUILD}", msg)
        self.assertIn("beta: no pack", msg)
        self.assertFalse(self.p["plist"].exists())

    def test_it_refuses_a_mac_with_less_memory_than_a_recipe_was_measured_on(self):
        with mock.patch.object(svc, "ram_gb", lambda: 32.0):
            self.assertIn("measured on 64 GB", self.problems())

    def test_it_reads_the_commit_recipes_json_pins_rather_than_the_tip(self):
        self.publish(B, recipe(B, {**BASE_ARGS, "--kv-quant": "4"}))
        pinned = self.rev(B)
        self.publish(B, recipe(B, dict(BASE_ARGS)))  # the tip, which the pin must keep it from reading
        self.publish(A, recipe(A, {**BASE_ARGS, "--kv-quant": "4"}))
        self.registry["recipes"][B]["commit"] = pinned
        pl = self.plan()
        self.assertEqual(pl["args"]["--kv-quant"], "4")  # the pinned recipe's flag, not the tip's
        self.assertEqual(pl["recipes"][B]["commit"], pinned)
        self.assertNotEqual(pinned, self.rev(B))
        # pinned is the one fact the record cannot carry otherwise: A's commit is HEAD's, and moves.
        self.assertEqual({n: r["pinned"] for n, r in pl["recipes"].items()}, {A: False, B: True})

    def test_it_refuses_a_pin_the_fetch_answers_with_another_commit(self):
        """A pin is read at that commit or not at all, however often the install is re-run.

        An annotated tag's own object is the case a remote serves that way: the fetch succeeds, and FETCH_HEAD
        peels to the commit the tag names, not to the sha asked for. `git rev-parse r5` prints such a sha, it is
        40 lower-case hex so the registry lint accepts it, and install.sh runs no lint. The refused fetch leaves
        the tag in the cache, so the refusal has to hold on the second run too: it is the cache shortcut, not
        only the fetch, that has to prove the pin is a commit of its own."""
        self.publish(B, recipe(B, dict(BASE_ARGS)), tag="v1")
        self.registry["recipes"][B]["commit"] = self.rev(B, "v1")
        self.assertNotEqual(self.rev(B, "v1"), self.rev(B))
        for attempt in (1, 2, 3):
            with self.subTest(attempt=attempt):
                self.assertIn("a recipe is read at the commit recipes.json pins", self.problems())
        self.registry["recipes"][B]["commit"] = "c" * 40  # no such commit in the repo: the fetch itself fails
        self.assertIn(f"could not read recipe.json from {self.git_base.as_uri()}/o/{B}.git at {'c' * 40}",
                      self.problems())

    def test_a_pin_that_is_a_name_rather_than_a_commit_is_never_read_from_the_cache(self):
        """A pin is an object name. recipes.json takes 40 hex and nothing else, but install.sh runs no lint, so a
        hand-edited `FETCH_HEAD` must not resolve against a cache the last fetch wrote."""
        for n in (A, B):
            self.registry["recipes"][n]["commit"] = self.rev(n)
        self.plan()  # the cache now holds both pins, and FETCH_HEAD names one of them
        self.registry["recipes"][B]["commit"] = "FETCH_HEAD"
        self.assertIn("could not read recipe.json", self.problems())

    def test_a_pinned_cache_survives_git_gc_so_the_offline_repeat_holds(self):
        """The objects a pin fetched are reachable from a ref of their own, not only from FETCH_HEAD, so pruning
        the cache does not quietly cost the install its network-free repeat."""
        for n in (A, B):
            self.registry["recipes"][n]["commit"] = self.rev(n)
        pin = self.registry["recipes"][B]["commit"]
        self.plan()
        cache = self.p["recipes"] / f"{B}.git"
        subprocess.run(["git", "-C", str(cache), "gc", "-q", "--prune=now"], check=True, capture_output=True)
        shutil.rmtree(self.git_base)  # no remote left: only the cache can answer
        self.assertEqual(self.plan()["recipes"][B]["commit"], pin)

    def test_an_interrupted_fetch_heals_on_the_next_run(self):
        """A cache holding the pinned commit without the recipe at it is a fetch that did not finish. The
        shortcut needs recipe.json readable, so the next run fetches again rather than failing for good."""
        for n in (A, B):
            self.registry["recipes"][n]["commit"] = self.rev(n)
        pin = self.registry["recipes"][B]["commit"]
        cache = self.p["recipes"] / f"{B}.git"
        self.plan()
        blob = subprocess.run(["git", "-C", str(cache), "rev-parse", f"{pin}:recipe.json"], check=True,
                              capture_output=True, text=True).stdout.strip()
        (cache / "objects" / blob[:2] / blob[2:]).unlink()  # the commit stays, its recipe.json does not
        subprocess.run(["git", "-C", str(cache), "cat-file", "-e", f"{pin}:recipe.json"], capture_output=True)
        self.assertEqual(self.plan()["recipes"][B]["commit"], pin)

    def test_a_pinned_recipe_the_cache_holds_is_read_without_the_remote(self):
        """A pinned commit is immutable, so a second install reads the cache: it is idempotent and needs no
        network. HEAD is not, so it is fetched every time, and says so when the remote is gone."""
        for n in (A, B):
            self.registry["recipes"][n]["commit"] = self.rev(n)
        self.plan()
        shutil.rmtree(self.git_base)
        self.assertEqual(self.plan()["recipes"][B]["commit"], self.rev(B))
        self.registry["recipes"][B]["commit"] = None
        self.assertIn("could not read recipe.json", self.problems())

    def test_the_recipes_it_serves_have_to_pin_one_engine(self):
        """One process runs one engine. serve.json's build names a folder under ~/.mlx-serve/builds, not a pin, and
        args settles the launch flags, so without this a half-updated pair of recipes installs without a word."""
        self.plan()  # the fixtures agree, field for field
        other = recipe(B, dict(BASE_ARGS))
        other["engine"]["commit"] = "c" * 40  # the same tag and patches, another commit
        other["launch_sha256"] = CR.launch_sha256(other)
        self.publish(B, other)
        self.assertIn("the recipes pin different engines", self.problems())
        self.assertFalse(self.p["plist"].exists())

    def test_it_refuses_a_recipe_that_fails_its_check_or_is_withdrawn_or_another_model_s(self):
        bad = recipe(B, dict(BASE_ARGS))
        bad["launch"]["args"]["--kv-quant"] = "4"  # launch_sha256 no longer matches
        self.publish(B, bad)
        self.assertIn("launch_sha256", self.problems())
        w = recipe(B, dict(BASE_ARGS))
        w["withdrawn"] = {"reason": "slower", "src": "PR #1"}
        self.publish(B, w)
        self.assertIn("withdrawn (slower)", self.problems())
        self.publish(B, recipe(A, dict(BASE_ARGS)))
        self.assertIn(f"{A}'s", self.problems())


class Args(Base):
    def test_where_the_recipes_disagree_serve_json_settles_it(self):
        self.publish(A, recipe(A, {**BASE_ARGS, "--prefix-cache-mem": "16GB", "--prefill-chunk": "4096"}))
        self.publish(B, recipe(B, {**BASE_ARGS, "--prefix-cache-mem": "8GB"}))
        msg = self.problems()
        self.assertIn(f"disagree on --prefix-cache-mem ({A} 16GB, {B} 8GB)", msg)
        self.assertIn(f"disagree on --prefill-chunk ({A} 4096, {B} leaves it out)", msg)
        pl = self.plan(serve_json(args={"--prefix-cache-mem": "8GB", "--prefill-chunk": "4096"}))
        self.assertEqual((pl["args"]["--prefix-cache-mem"], pl["args"]["--prefill-chunk"]), ("8GB", "4096"))
        self.assertEqual(pl["settled"], ["--prefill-chunk", "--prefix-cache-mem"])

    def test_a_flag_one_recipe_sets_bare_and_another_leaves_out_disagrees(self):
        self.publish(B, recipe(B, {"--ctx-size": "262144", "--kv-quant": "8"}))
        self.assertIn(f"--warmup-full ({A} bare, {B} leaves it out)", self.problems())
        self.assertIn("--warmup-full", self.plan(serve_json(args={"--warmup-full": None}))["args"])

    def test_serve_owns_the_log(self):
        self.publish(A, recipe(A, {**BASE_ARGS, "--log-file": "off"}))
        pl = self.plan()
        self.assertNotIn("--log-file", pl["args"])
        self.assertEqual(svc.argv(pl, self.p).count("--log-file"), 1)

    def test_the_context_clients_get_is_the_process_s(self):
        self.publish(A, recipe(A, {"--kv-quant": "8", "--warmup-full": None}))
        self.publish(B, recipe(B, {"--kv-quant": "8", "--warmup-full": None}))
        self.assertIn("--ctx-size", self.problems())


class Env(Base):
    LIMITS = {"MLX_MAX_OPS_PER_BUFFER": "100", "MLX_MAX_MB_PER_BUFFER": "1000000"}

    def setUp(self):
        super().setUp()
        self.publish(A, recipe(A, dict(BASE_ARGS), dict(self.LIMITS)))

    def test_none_sets_no_environment_anywhere(self):
        self.render()
        self.assertNotIn("EnvironmentVariables", self.job())
        self.assertEqual(list(json.loads(self.p["settings"].read_text()).values()), [{}, {}])

    def test_process_sets_every_recipe_s_environment_and_refuses_a_conflict(self):
        self.render(serve_json(env="process"))
        self.assertEqual(self.job()["EnvironmentVariables"], self.LIMITS)
        self.publish(B, recipe(B, dict(BASE_ARGS), {"MLX_MAX_OPS_PER_BUFFER": "50"}))
        self.assertIn("MLX_MAX_OPS_PER_BUFFER to 100 and 50", self.problems(serve_json(env="process")))

    def test_per_model_writes_model_settings_keyed_by_the_served_link_and_keeps_other_entries(self):
        other = {"/elsewhere/Pack": {"drafter": "off"}}
        self.p["settings"].parent.mkdir(parents=True, exist_ok=True)
        self.p["settings"].write_text(json.dumps(other))
        changed = self.render(serve_json(env="per-model"))
        self.assertIn(f"server {self.p['settings']}", changed)
        self.assertNotIn("EnvironmentVariables", self.job())
        self.assertEqual(json.loads(self.p["settings"].read_text()),
                         {**other, str(self.p["served"] / "alpha"): {"max_ops_per_buffer": 100,
                                                                     "max_mb_per_buffer": 1000000},
                          str(self.p["served"] / "beta"): {}})
        self.assertEqual(self.installed(), [l for l in self.installed() if l.startswith("ok")])
        # Back to none: the served entries empty, the other stays.
        self.assertIn(f"server {self.p['settings']}", self.render())
        self.assertEqual(json.loads(self.p["settings"].read_text()),
                         {**other, str(self.p["served"] / "alpha"): {}, str(self.p["served"] / "beta"): {}})

    def test_each_served_link_has_an_entry_so_a_real_path_entry_never_applies(self):
        """mlx-serve falls back to an entry keyed by the pack's real path only when the link has none."""
        real = str(self.p["models"] / "org/Beta-8bit")
        self.p["settings"].parent.mkdir(parents=True, exist_ok=True)
        self.p["settings"].write_text(json.dumps({real: {"drafter": "off"}}))
        self.render()
        got = json.loads(self.p["settings"].read_text())
        self.assertEqual((got[real], got[str(self.p["served"] / "beta")]), ({"drafter": "off"}, {}))
        got[str(self.p["served"] / "beta")] = {"drafter": "off"}
        self.p["settings"].write_text(json.dumps(got))
        self.assertTrue(any(l.startswith("FAIL") and "model-settings" in l for l in self.installed()))

    def test_per_model_refuses_what_mlx_serve_cannot_set_per_model(self):
        self.publish(B, recipe(B, dict(BASE_ARGS), {"MLX_OTHER": "1", "MLX_MAX_OPS_PER_BUFFER": "0"}))
        msg = self.problems(serve_json(env="per-model"))
        self.assertIn(f"{B} sets MLX_OTHER, which mlx-serve cannot take per model", msg)
        self.assertIn("MLX_MAX_OPS_PER_BUFFER to 0, not an integer", msg)

    def test_a_model_settings_file_it_cannot_read_stops_render_and_stays(self):
        self.p["settings"].parent.mkdir(parents=True, exist_ok=True)
        self.p["settings"].write_text("{not json")
        with self.assertRaises(svc.Problems):
            self.render(serve_json(env="per-model"))
        self.assertEqual(self.p["settings"].read_text(), "{not json")

    def test_two_models_a_recipe_serve_packs_one_level_deep_and_share_the_recipe_s_limits(self):
        """serve.json serves a plain and an uncensored pack of each model, each a folder directly under
        ~/.mlx-serve/models. The fixtures above are one model a recipe, two levels deep, so nothing else here
        pins a one-level pack or two served models on one recipe, whose settings the recipe gives them both."""
        base = serve_json()["models"]
        s = serve_json(env="per-model", models={
            "alpha": {**base["alpha"], "pack": "Alpha-8bit"},
            "alpha-sb": {**base["alpha"], "pack": "Alpha-SB-8bit", "name": "Alpha uncensored"},
            "beta": {**base["beta"], "pack": "Beta-8bit"},
            "beta-sb": {**base["beta"], "pack": "Beta-SB-8bit", "name": "Beta uncensored"}})
        want = {i: str(self.p["models"] / m["pack"]) for i, m in s["models"].items()}
        for pack in want.values():
            Path(pack).mkdir(parents=True)
            (Path(pack) / "config.json").write_text("{}")
        self.assertEqual({i: m["pack"] for i, m in self.plan(s)["models"].items()}, want)
        self.render(s)
        self.assertEqual({e.name: os.readlink(e) for e in self.p["served"].iterdir()}, want)
        limits = {"max_ops_per_buffer": 100, "max_mb_per_buffer": 1000000}
        self.assertEqual(json.loads(self.p["settings"].read_text()),
                         {str(self.p["served"] / "alpha"): limits, str(self.p["served"] / "alpha-sb"): limits,
                          str(self.p["served"] / "beta"): {}, str(self.p["served"] / "beta-sb"): {}})
        self.assertTrue(all(l.startswith("ok") for l in self.installed(s)), self.installed(s))
        f = facts_of(svc.facts(self.home))
        self.assertEqual(f["SERVE_LIMITS"],
                         "beta - -\nalpha 100 1000000\nalpha-sb 100 1000000\nbeta-sb - -")
        self.assertEqual(f["SERVE_IDS"], "beta alpha alpha-sb beta-sb")

    def test_facts_give_verify_the_limits_each_load_should_log(self):
        self.render(serve_json(env="per-model"))
        f = facts_of(svc.facts(self.home))
        self.assertEqual(f["SERVE_LIMITS"], "beta - -\nalpha 100 1000000")  # - : the build's own default
        self.assertEqual(f["SERVE_IDS"], "beta alpha")
        self.assertEqual(facts_of(svc.facts(self.home))["SERVE_LIMITS"], f["SERVE_LIMITS"])
        args = self.job()["ProgramArguments"]
        build = str(self.p["builds"] / BUILD / "mlx-serve")
        self.assertEqual(f["SERVE_COMMAND"], " ".join(args[args.index(build):]))
        self.assertEqual(f["SERVE_ENV_MODE"], "per-model")


class Listed(Base):
    def test_verify_compares_the_list_the_default_first_and_the_rest_in_any_order(self):
        self.render()
        want = facts_of(svc.facts(self.home))["SERVE_LISTED"]
        self.assertEqual(want, "beta:262144 alpha:262144")
        for order in (["beta", "alpha"],):
            data = json.dumps({"data": [{"id": i, "context_length": 262144} for i in order]})
            r = subprocess.run([sys.executable, str(SERVE / "service.py"), "listed"], input=data, capture_output=True,
                               text=True)
            self.assertEqual(r.stdout.strip(), want)
        self.assertEqual(svc.listed([{"id": "d"}, {"id": "c"}, {"id": "a"}]), "d:None a:None c:None")
        r = subprocess.run([sys.executable, str(SERVE / "service.py"), "listed"], input="{}", capture_output=True,
                           text=True)
        self.assertEqual((r.returncode, r.stdout), (1, ""))


class Clients(Base):
    def test_pi_defaults_to_serve_json_s_model_and_maps_each_model_s_effort(self):
        self.render()
        c = self.p["clients"]
        models = json.loads((c / "pi-models.json").read_text())["providers"]["tailnet"]
        self.assertEqual(models["baseUrl"], "https://llm.example.com/v1")
        self.assertEqual(models["apiKey"], f"!cat {svc.CLIENT_KEY}")
        self.assertEqual([m["id"] for m in models["models"]], ["beta", "alpha"])
        self.assertEqual(models["models"][1]["thinkingLevelMap"], {"off": "none", "high": "high"})
        self.assertEqual({m["contextWindow"] for m in models["models"]}, {262144})
        settings = json.loads((c / "pi-settings.json").read_text())
        self.assertEqual((settings["defaultProvider"], settings["defaultModel"]), ("tailnet", "beta"))
        oc = json.loads((c / "opencode.json").read_text())
        self.assertEqual(oc["model"], "tailnet/beta")
        self.assertEqual(oc["providers"]["tailnet"]["models"]["beta"]["capabilities"]["reasoning"]["effort"],
                         ["off", "low", "high", "xhigh"])
        self.assertIn("OPENAI_MODEL=beta\n", (c / "openai.env").read_text())


class Pins(Base):
    """installed's reading of the recorded plan's commits against the ones recipes.json pins now, which is what
    verify.sh prints and counts."""

    def test_it_reports_a_pin_the_install_runs_one_it_is_behind_and_one_that_is_not_pinned(self):
        self.render()  # both unpinned: the plan read each repo's HEAD
        commit = self.rev(B)
        self.assertIn(f"ok    {B} is not pinned (development): read HEAD at {commit[:12]}", self.installed())
        self.registry["recipes"][B]["commit"] = commit
        self.assertIn(f"ok    {B} runs the pinned {commit[:12]}", self.installed())
        self.registry["recipes"][B]["commit"] = "c" * 40
        self.assertIn(f"FAIL  {B} runs {commit[:12]}, not the pinned {'c' * 12}: "
                      "run sh serve/install.sh", self.installed())
        del self.registry["recipes"][B]
        self.assertIn(f"FAIL  {B} is in the recorded plan and no longer a recipe in recipes.json: "
                      "run sh serve/install.sh", self.installed())

    def test_only_a_selected_recipe_missing_from_the_record_fails(self):
        self.render()
        serve = serve_json()
        serve["models"]["gamma"] = {**serve["models"]["beta"], "recipe": "gamma", "pack": "local/Gamma-8bit"}
        self.assertTrue(all(l.startswith("ok") for l in self.installed(serve)))
        pl = json.loads(self.p["launch"].read_text())
        del pl["recipes"][A]
        self.p["launch"].write_text(json.dumps(pl))
        self.assertIn(f"FAIL  {A} is a recipe serve.json serves and the recorded plan never read: "
                      "run sh serve/install.sh", self.installed(serve))

    def test_a_record_that_names_no_recipes_fails(self):
        self.render()
        pl = json.loads(self.p["launch"].read_text())
        del pl["recipes"]
        self.p["launch"].write_text(json.dumps(pl))
        self.assertEqual(self.installed()[0], "FAIL  the recorded plan read no recipes: "
                                              "run sh serve/install.sh")


class Installed(Base):
    def test_it_passes_what_render_wrote_and_names_each_drift(self):
        self.assertTrue(self.installed()[0].startswith("FAIL  no plan recorded"))
        self.render()
        self.assertTrue(all(l.startswith("ok") for l in self.installed()), self.installed())
        job = self.job()
        job["ProgramArguments"].append("--extra")
        self.p["plist"].write_bytes(plistlib.dumps(job))
        (self.p["served"] / "alpha").unlink()
        self.p["sandbox"].write_bytes(b"(version 1)\n(allow default)\n")
        fails = [l for l in self.installed() if l.startswith("FAIL")]
        self.assertEqual(len(fails), 3, fails)

    def test_the_cli_reports_through_exit_status(self):
        run = lambda *a: subprocess.run([sys.executable, str(SERVE / "service.py"), *a], capture_output=True,
                                        text=True)
        r = run("check")
        self.assertEqual((r.returncode, r.stdout), (0, "ok   serve.json\n"))
        rc, out, err = self.home_cli("installed")
        self.assertEqual(rc, 1)
        self.assertTrue(out.startswith("FAIL  no plan recorded"), out + err)
        self.render()
        rc, out, err = self.home_cli("installed")
        # The scratch IDs are absent from the real checkout's catalog.
        fails = [l for l in out.splitlines() if l.startswith("FAIL")]
        self.assertEqual((rc, err), (len(fails), ""))
        self.assertTrue(any("selected model alpha is no longer" in l for l in fails), fails)
        r = run("paths", "--home", "/h")
        self.assertIn("MLX_SERVE_LABEL=com.llmserver.mlx-serve\n", r.stdout)

    def test_the_stamp_follows_what_the_server_reads_at_start(self):
        self.render()
        stamp = svc.server_stamp(self.home)
        self.assertEqual((self.render(), svc.server_stamp(self.home)), ([], stamp))
        self.render(endpoint="https://other.example.com")  # the clients only
        self.assertEqual(svc.server_stamp(self.home), stamp)
        served = self.p["served"]
        for name, edit in (("settings", lambda: self.p["settings"].write_text(json.dumps({str(served / "beta"): {"x": 1}}))),
                           ("link", lambda: (served / "alpha").unlink()),
                           ("plist", lambda: self.p["plist"].write_bytes(self.p["plist"].read_bytes() + b" ")),
                           ("sandbox", lambda: self.p["sandbox"].write_bytes(b"(version 1)\n(allow default)\n"))):
            with self.subTest(name):
                self.render()
                before = svc.server_stamp(self.home)
                edit()
                self.assertNotEqual(svc.server_stamp(self.home), before)
        self.render()
        before = svc.server_stamp(self.home)
        (self.p["models"] / "org/Beta-8bit" / "w.safetensors").write_bytes(b"w")  # the pack made again
        self.render()
        self.assertNotEqual(svc.server_stamp(self.home), before)


class Sandbox(Base):
    """The server runs under sandbox-exec, with the profile config/mlx-serve.sb, installed beside the plan."""

    def test_render_installs_the_checkout_s_profile_where_the_launch_agent_names_it(self):
        changed = self.render()
        self.assertEqual(self.p["sandbox"], self.home / ".deep-mountain" / "serve" / "mlx-serve.sb")
        self.assertIn(f"server {self.p['sandbox']}", changed)  # server, so a change to it restarts the server
        self.assertEqual(self.p["sandbox"].read_bytes(), svc.SANDBOX_SRC.read_bytes())
        self.assertEqual(self.p["sandbox"].stat().st_mode & 0o777, 0o644)

    def test_a_sandbox_that_cannot_run_stops_the_plan_before_anything_is_installed(self):
        """install.sh would otherwise start a LaunchAgent that cannot run and wait out its /health timeout."""
        with mock.patch.object(svc, "sandbox_problem", lambda: "no sandbox-exec here"):
            self.assertIn("no sandbox-exec here", self.problems())
        for gone in ("plist", "sandbox", "served"):
            self.assertFalse(self.p[gone].exists(), gone)

    @unittest.skipUnless(sys.platform == "darwin", "sandbox-exec is macOS's; the tests also run on Linux")
    def test_the_profile_runs_a_command_and_the_key_still_reaches_it(self):
        """What the plan's guard asks of the profile, and what the LaunchAgent asks of it: the key shell execs
        sandbox-exec, which execs the command with the key in its environment, and an empty key still stops the
        start."""
        self.assertIsNone(svc.sandbox_problem())
        key = self.tmp / "key"
        key.write_text("abc123\n")
        sh = ["/bin/sh", "-c", svc.KEY_SH, str(key), svc.SANDBOX_EXEC, "-f", str(svc.SANDBOX_SRC)]
        out = subprocess.run(sh + ["sh", "-c", 'printf "%s|%s" "$MLX_SERVE_API_KEY" "$*"', "x", "--flag"],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout), (0, "abc123|--flag"), out.stderr)
        key.write_text("\n")
        self.assertEqual(subprocess.run(sh + ["true"]).returncode, 1)

    def test_the_profile_holds_the_rules_the_window_qualified_and_no_others(self):
        """Comments are free; the rules are not. Nothing else would stop a loosened profile passing every check
        here, since the live probes run whatever profile the checkout holds."""
        lines = [l.strip() for l in svc.SANDBOX_SRC.read_text().splitlines()]
        self.assertEqual([l for l in lines if l and not l.startswith(";")],
                         ["(version 1)", "(allow default)", "(deny network-outbound)",
                          '(allow network-outbound (remote ip "localhost:*"))'])

    def test_the_recorded_command_line_names_no_wrapper(self):
        """sandbox-exec execs the build in place, so SERVE_COMMAND is what ps shows. A wrapper in it would make
        server_current false for good: every install.sh would restart the server and verify.sh never pass."""
        self.render()
        f = facts_of(svc.facts(self.home))
        self.assertNotIn(svc.SANDBOX_EXEC, f["SERVE_COMMAND"])
        self.assertTrue(f["SERVE_COMMAND"].startswith(str(self.p["builds"] / BUILD / "mlx-serve")), f["SERVE_COMMAND"])

    @unittest.skipUnless(sys.platform == "darwin", "the kernel's sandbox is macOS's; the tests also run on Linux")
    def test_the_kernel_says_which_process_refuses_an_outbound_connection(self):
        """verify.sh reads this for the server's own pid, because an installed plist and an installed profile say
        nothing about the process that is running. The bare profile is the case that makes it worth asking: it
        sandboxes the process without denying egress."""
        bare = self.tmp / "bare.sb"
        bare.write_text("(version 1)\n(allow default)\n")
        self.assertEqual(svc.sandboxed(os.getpid()), {"sandboxed": 0, "network-outbound": 0})
        for profile, want in ((svc.SANDBOX_SRC, 1), (bare, 0)):
            with self.subTest(profile=profile.name):
                p = subprocess.Popen([svc.SANDBOX_EXEC, "-f", str(profile), "/bin/sh", "-c", "echo ready; read x"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                try:
                    self.assertEqual(p.stdout.readline().strip(), "ready")
                    self.assertEqual(svc.sandboxed(p.pid), {"sandboxed": 1, "network-outbound": want})
                finally:
                    p.kill()
                    p.wait()
                    p.stdin.close()
                    p.stdout.close()
        out = subprocess.run([sys.executable, str(SERVE / "service.py"), "sandboxed", "--pid", str(os.getpid())],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "sandboxed=0 network-outbound=0"), out.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "sandbox-exec is macOS's; the tests also run on Linux")
    def test_the_guard_says_which_profile_cannot_run_and_what_sandbox_exec_said(self):
        bad = self.tmp / "bad.sb"
        bad.write_text("(version 1)\n(this is not a rule)\n")
        with mock.patch.object(svc, "SANDBOX_SRC", bad):
            said = svc.sandbox_problem()
            self.assertIn(f"{bad} is no profile {svc.SANDBOX_EXEC} can run", said)
            self.assertIn("line 2", said)  # sandbox-exec says where, on its first line
            with mock.patch.object(svc, "SANDBOX_EXEC", "/usr/bin/nothing-here"):
                self.assertEqual(svc.sandbox_problem(), "/usr/bin/nothing-here is missing, and the server runs under it")


class Lib(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name

        self.serve = Path(self.home) / "serve"
        self.serve.mkdir()
        for name in ("lib.sh", "service.py", "ownership.py"):
            shutil.copy(SERVE / name, self.serve)

    def sh(self, script, env=None):
        r = subprocess.run(["sh", "-c", f'SERVE="$1"; . "$SERVE/lib.sh"; {script}', "sh", str(self.serve)],
                           capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "HOME": self.home,
                                **(env or {})})
        return r.returncode, r.stdout, r.stderr

    def test_service_paths_are_service_py_s(self):
        rc, out, err = self.sh('LLM_HOME=/h; service_paths; printf "%s\\n" "$KEY_FILE" "$MLX_SERVE_PLIST" "$LLM_PORT"')
        self.assertEqual((rc, out.split()), (0, [str(svc.paths("/h")["key_file"]), str(svc.paths("/h")["plist"]),
                                                 str(svc.PORT)]), err)

    def test_server_current_wants_the_plan_s_command_line_and_the_key(self):
        """install.sh leaves a running server alone only when it runs the recorded plan and takes the key."""
        stubs = ('job_loaded() { [ "$LOADED" = yes ]; }; '
                 'launchctl() { printf "\tpid = 42\n"; }; '
                 'python3() { case $2 in stamp) echo "$STAMP" ;; '
                 'facts) printf "SERVE_COMMAND=%s\n" "\'/b/mlx-serve --model x\'" ;; esac; }; '
                 'ps() { printf "%s\n" "$RUNS"; }; '
                 'lsof() { case " $* " in *" -a -p 42 "*) printf "p42\\nf1\\nn%s\\n" "$LISTENER" ;; esac; }; '
                 'http_code() { if [ -n "$2" ]; then echo "$CODE"; else echo "$UNAUTH"; fi; }; '
                 'key() { echo read >&2; echo fixture; }; '
                 'LLM_UID=501 MLX_SERVE_LABEL=l LLM_PORT=8000 LLM_LISTENER=$EXPECTED; '
                 'server_current && echo current || echo stale')
        with tempfile.TemporaryDirectory() as d:
            started = Path(d) / "started"
            started.write_text("s1\n")
            ok = {"LOADED": "yes", "STAMP": "s1", "RUNS": "/b/mlx-serve --model x", "CODE": "200",
                  "SERVE_STARTED": str(started), "UNAUTH": "401", "EXPECTED": f"{svc.HOST}:{svc.PORT}",
                  "LISTENER": f"{svc.HOST}:{svc.PORT}"}
            for change, want in (({}, "current"), ({"LOADED": "no"}, "stale"), ({"STAMP": "s2"}, "stale"),
                                 ({"RUNS": "/b/mlx-serve --model old"}, "stale"), ({"CODE": "401"}, "stale"),
                                 ({"UNAUTH": "200"}, "stale"), ({"LISTENER": ""}, "stale"),
                                 ({"LISTENER": "*:8000"}, "stale"), ({"LISTENER": ok["LISTENER"] + "\nn*:9000"}, "stale"),
                                 ({"SERVE_STARTED": f"{d}/none"}, "stale")):
                with self.subTest(change=change):
                    rc, out, err = self.sh(stubs, {**ok, **change})
                    self.assertEqual(out.strip(), want, err)
                    if "LISTENER" in change or "UNAUTH" in change:
                        self.assertNotIn("read", err)

    def test_log_since_boot_starts_at_the_last_start_line_whatever_the_version_is(self):
        """launchd appends to the log across restarts, so verify.sh reads this boot's [buffer-limits] lines from
        the last start line on. A build's version is not always a number, and a log with no start line at all
        must give nothing rather than every boot it holds."""
        log = Path(self.home) / "mlx-serve.log"
        log.write_text("mlx-serve 26.12.2 (MLX 0.33.0)\nold boot\n"
                       "mlx-serve main-b0e52437-r7-pmenvladpin (MLX 0.33.0)\nthis boot\n")
        rc, out, err = self.sh(f'log_since_boot "{log}"')
        self.assertEqual((rc, out), (0, "mlx-serve main-b0e52437-r7-pmenvladpin (MLX 0.33.0)\nthis boot\n"), err)
        log.write_text("mlx-serve started, and said so in another shape\nold boot\n")
        self.assertEqual(self.sh(f'log_since_boot "{log}"')[:2], (1, ""))

    def test_log_since_boot_returns_the_last_timestamped_start_and_refuses_uncertain_restarts(self):
        log = Path(self.home) / "mlx-serve.log"
        old = "mlx-serve 1 (MLX 0.33.0)\nold boot\n"
        banner = "mlx-serve main-dev (source 456abc) (MLX 0.33.1)\n"
        latest = "02:34:56.789 INFO  " + banner + "02:35:00.013 DEBUG #3   > " + banner
        log.write_text(old + latest)
        self.assertEqual(self.sh(f'log_since_boot "{log}"')[:2], (0, latest))
        for prefix in ("02:34:56.789 INFO  #3 ", "25:34:56.789 INFO  ", "02:34:56.789 WARN  "):
            with self.subTest(prefix=prefix):
                log.write_text(old + prefix + banner)
                self.assertEqual(self.sh(f'log_since_boot "{log}"')[:2], (1, ""))

    def test_last_buffer_limits_matches_only_the_requested_model_and_ignores_prompt_echoes(self):
        log = Path(self.home) / "mlx-serve.log"
        limits = "max_ops_per_buffer=16 (setting) max_mb_per_buffer=24 (default)\n"
        for prefix in ("", "01:02:03.004 INFO  ", "01:02:03.004 INFO  #19 "):
            with self.subTest(prefix=prefix):
                log.write_text("[buffer-limits] a.b: old\n" + prefix + "[buffer-limits] a.b: " + limits +
                               "[buffer-limits] axb: wrong model\n01:02:03.005 DEBUG #20   > [buffer-limits] a.b: echo\n")
                self.assertEqual(self.sh(f'last_buffer_limits a.b < "{log}"')[:2], (0, limits))

    def test_curl_hdr_keeps_the_header_off_curl_s_command_line(self):
        rc, out, err = self.sh('curl() { printf "args: %s\\n" "$*"; cat; }; curl_hdr "Authorization: Bearer s3cret" -s http://x/')
        self.assertEqual(rc, 0, err)
        args, rest = out.split("\n", 1)
        self.assertTrue(args.startswith("args: -q "), "disable user curl settings before passing credentials")
        self.assertIn("--noproxy *", args)
        self.assertNotIn("s3cret", args)
        self.assertIn('header = "Authorization: Bearer s3cret"', rest)

    def test_curl_hdr_rejects_config_injection(self):
        script = 'curl() { echo called; }; curl_hdr "$HEADER"'
        for value in ('"\\nurl = "other"', "x\\y", "x\ny", "x\ry"):
            self.assertEqual(self.sh(script, {"HEADER": value}), (1, "", ""))
        for value in ("X-Api-Key;", "Authorization: Bearer a+/-~_.,:="):
            self.assertEqual(self.sh(script, {"HEADER": value}), (0, "called\n", ""))

    def test_url_port_and_endpoint_url(self):
        rc, out, err = self.sh('url_port https://llm.example.com; echo; url_port https://llm.example.com:8443; echo; '
                               'endpoint_host() { echo llm.example.com; }; endpoint_url; echo; '
                               'LLM_HTTPS_PORT=8443; endpoint_url')
        self.assertEqual(out.split(), ["443", "8443", "https://llm.example.com", "https://llm.example.com:8443"], err)


if __name__ == "__main__":
    unittest.main()
