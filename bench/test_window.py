#!/usr/bin/env python3
"""Tests for the bench's shell scripts: window.sh's order of work, migrate-out.sh, migrate-home.sh, build.sh and watch.sh. Each runs
from a copy in a fixture model repo that holds a copy of this checkout as a submodule, with a temporary HOME (so a
temporary ~/.mlx-serve), real git, a stand-in bench.py, and launchctl, pgrep, curl, gh and the macOS build tools stood
in for. No server, no GPU, no network, standard library only.

  python3 bench/test_window.py
"""
import hashlib, io, json, os, re, shutil, signal, subprocess, sys, tarfile, tempfile, time, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Minutes of CPU: not beside a GPU window's scored rows, run directly or by check.sh (scripts/gpu-free.sh).
if __name__ == "__main__" and subprocess.run(["sh", str(HERE.parent / "scripts" / "gpu-free.sh")]).returncode:
    sys.exit(1)
SCRIPTS = ("lib.sh", "window.sh", "migrate-out.sh", "migrate-home.sh", "build.sh", "watch.sh")


# window.sh refuses a checkout in a temporary folder, so the fixtures go under ~/.cache, outside this checkout; each
# test removes its own.
TEST_DIR = Path.home() / ".cache" / "deep-mountain-window-tests"
TEST_DIR.mkdir(parents=True, exist_ok=True)

# A stand-in for bench.py: it logs each call with whether the GPU lock is held, and the model repo it was given.
# where prints BENCH_OUT or the recipe's series under ~/.deep-mountain/bench; check prints its steps back; with
# STATE/slowstep a step records its pid and runs until killed, and the step STATE/failstep names fails.
FAKE_BENCH = r'''import json, os, sys, time
from pathlib import Path
state, home = Path(os.environ["STATE"]), Path(os.environ["HOME"])
cmd, args = sys.argv[1], sys.argv[2:]
with open(os.environ["LOG"], "a") as f:
    f.write(f"bench.py {cmd}\t{'held' if (home / '.mlx-serve' / 'window.lock').is_dir() else 'free'}\n")
with open(state / "lockheld", "a") as f:  # what the real bench.py's guard reads: a window's own steps carry 1
    f.write(f"{cmd}\t{os.environ.get('BENCH_LOCK_HELD', '-')}\n")
with open(state / "repos", "a") as f:
    f.write(os.environ.get("DEEP_MOUNTAIN_REPO", "-") + "\n")
if cmd == "where":
    if (state / "nowhere").exists():
        sys.exit("no model repo: set DEEP_MOUNTAIN_REPO")
    series = json.loads((Path(os.environ["DEEP_MOUNTAIN_REPO"]) / "recipe.json").read_text())["bench"]["series"]
    print(os.environ.get("BENCH_OUT") or home / ".deep-mountain" / "bench" / series)
elif cmd == "check":
    (state / "check-args").write_text("\n".join(args))
    if (state / "badstep").exists():
        sys.exit(f"{args[2]}: no config")
    print("\n".join(args[2:]))
elif cmd == "stop":
    if (state / "handoff-on-stop").exists():
        (state / "changed").touch()
    if (state / "fail-stop").exists():
        sys.exit(1)
    if (state / "survivor").exists():
        (state / "pgrep").write_text("1")
elif cmd == "step":
    if (state / "handoff-on-step").exists():
        (state / "changed").touch()
    if (state / "system-on-step").exists():
        (state / "system").touch()
    if (state / "slowstep").exists():
        (state / "step.pid").write_text(str(os.getpid()))
        time.sleep(30)
    if (state / "failstep").exists() and (state / "failstep").read_text() == args[0]:
        sys.exit(1)
'''

# Stand-ins for the commands the scripts run. Each logs its call and whether the lock is held. launchctl reports
# production loaded while STATE/loaded exists, and the window's own job in the state STATE/window holds; production's
# health answers while it is loaded, unless STATE/nohealth. pgrep finds an mlx-serve the number of times in
# STATE/pgrep.
LOGGED = 'printf "%s\\t%s\\n" "{name} $*" "$([ -d "$HOME/.mlx-serve/window.lock" ] && echo held || echo free)" >>"$LOG"\n'
SHIMS = {
    "launchctl": """case $1 in
print)
	[ ! -f "$STATE/unknown" ] || exit 5
	case $2 in
	system/*-trial) [ -f "$STATE/trial" ] || exit 113 ;;
	system/*) [ ! -f "$STATE/unknown-system" ] || exit 5; [ -f "$STATE/system" ] || exit 113 ;;
	*com.llmserver.bench-window-*) [ -f "$STATE/window" ] || exit 113; echo "	state = $(cat "$STATE/window")" ;;
	*) [ ! -f "$STATE/unknown-login" ] || exit 5; [ -f "$STATE/loaded" ] || exit 113 ;;
	esac ;;
bootout)
	[ ! -f "$STATE/fail-unload" ] || exit 5
	[ ! -f "$STATE/still-loaded" ] || exit 0
	case $2 in *com.llmserver.bench-window-*) rm -f "$STATE/window" ;; *) rm -f "$STATE/loaded" ;; esac ;;
bootstrap)
	[ ! -f "$STATE/fail-restore" ] || exit 5
	case $3 in
	*com.llmserver.bench-window-*) cp "$3" "$STATE/plist" ;;
	*) : >"$STATE/loaded" ;;
	esac ;;
esac""",
    "pgrep": """[ ! -f "$STATE/fail-ps" ] || exit 2
n=$(cat "$STATE/pgrep" 2>/dev/null || echo 0)
[ "$n" -gt 0 ] || exit 1
echo $((n - 1)) >"$STATE/pgrep"
echo 4242""",
    "check-ready": """[ -f "$STATE/loaded" ] && [ ! -f "$STATE/nohealth" ]""",
    "sleep": ":",
}
UNLOGGED = {"sleep"}


def git(cwd, *args, env=None):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                           "-c", "init.defaultBranch=main", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


class Fixture(unittest.TestCase):
    """A model repo, model/, with a recipe and this checkout's scripts in its deep-mountain/ submodule, both at their
    origin/main; HOME is the fixture's folder, so the lock and every ~/.mlx-serve path are the fixture's."""
    series = "series1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TEST_DIR, prefix=".window-test-")
        self.d = Path(self.tmp.name)
        for sub in ("bin", "state"):
            (self.d / sub).mkdir()
        self.shims(SHIMS)
        self.lock = self.d / ".mlx-serve" / "window.lock"
        self.env = dict(os.environ, PATH=f"{self.d / 'bin'}:{os.environ['PATH']}", HOME=str(self.d),
                        LOG=str(self.d / "log"), STATE=str(self.d / "state"), GIT_CONFIG_NOSYSTEM="1",
                        GIT_CEILING_DIRECTORIES=str(self.d))
        for k in ("DM_LOGIN_GENERATION", "BENCH_MLX_PY", "BENCH_OUT", "DEEP_MOUNTAIN_REPO", "TMPDIR", "BENCH_LOCK_HELD", "BENCH_CPU_SLOT"):
            self.env.pop(k, None)
        self.model = self.d / "model"
        self.dm = self.model / "deep-mountain"
        (self.dm / "bench").mkdir(parents=True)
        (self.dm / "scripts").mkdir()
        for f in ("engine.sh", "gpu-lock.sh"):
            shutil.copy(HERE.parent / "scripts" / f, self.dm / "scripts" / f)
        for f in SCRIPTS:
            shutil.copy(HERE / f, self.dm / "bench" / f)
        (self.dm / "bench" / "bench.py").write_text(FAKE_BENCH)
        (self.dm / "serve").mkdir()
        (self.dm / "serve" / "ownership.py").write_text("""import os, sys
from pathlib import Path
state = Path(os.environ["STATE"])
generation = "b" * 32 if (state / "changed").exists() else "legacy"
if (state / "malformed").exists():
    print((state / "malformed").read_text())
    sys.exit(0)
if (state / "restricted").exists() or os.environ.get("DM_LOGIN_GENERATION", generation) != generation:
    sys.exit("login ownership refused")
print(generation)
""")
        (self.dm / "serve" / "health.py").write_text(
            'import os, sys\nassert sys.argv[1:] == ["--ready"]\nos.execlp("check-ready", "check-ready")\n')
        git(self.dm, "init", "-q", env=self.env)
        git(self.dm, "add", "-A", env=self.env)
        git(self.dm, "commit", "-qm", "harness", env=self.env)
        git(self.dm, "update-ref", "refs/remotes/origin/main", "HEAD", env=self.env)
        self.model_repo(self.model, submodule=True)

    def shims(self, shims):
        for name, body in shims.items():
            (self.d / "bin" / name).write_text("#!/bin/sh\n" + ("" if name in UNLOGGED else LOGGED.format(name=name))
                                              + body + "\n")
            (self.d / "bin" / name).chmod(0o755)

    def model_repo(self, path, submodule=False):
        """A model repo at path, at its origin/main: a recipe naming the series, the control config, and with
        submodule, the deep-mountain/ already in it as its submodule."""
        path.mkdir(exist_ok=True)
        git(path, "init", "-q", env=self.env)
        (path / "recipe.json").write_text(json.dumps({"model": "inkling-2-mini", "bench": {"series": self.series}}))
        (path / "bench" / "configs").mkdir(parents=True)
        (path / "bench" / "configs" / "control.json").write_text("{}")
        (path / ".gitignore").write_text("bench/out\n")
        if submodule:
            git(path, "submodule", "add", "-q", "./deep-mountain", "deep-mountain", env=self.env)
        git(path, "add", "-A", env=self.env)
        git(path, "commit", "-qm", "model", env=self.env)
        git(path, "update-ref", "refs/remotes/origin/main", "HEAD", env=self.env)

    def tearDown(self):
        self.tmp.cleanup()

    def run_sh(self, script, *args, cwd=None, timeout=60):
        return subprocess.run(["sh", str(self.dm / "bench" / script), *args], cwd=cwd or self.model, env=self.env,
                              capture_output=True, text=True, timeout=timeout)

    def log(self):
        f = self.d / "log"
        return [l.split("\t") for l in f.read_text().splitlines()] if f.exists() else []

    def calls(self):
        return [c for c, _ in self.log()]

    def held(self, call):
        """Whether the lock was held at the first call that starts with call."""
        return next(h for c, h in self.log() if c.startswith(call)) == "held"


class Window(Fixture):
    """window.sh's order of work."""
    def window(self, *flags, loaded=True, pgrep=2, steps=("bench/configs/control.json",)):
        if loaded:
            (self.d / "state" / "loaded").write_text("")
        (self.d / "state" / "pgrep").write_text(str(pgrep))
        r = self.run_sh("window.sh", *flags, "t", *steps)
        return r, self.calls()

    def bench_calls(self, calls):
        return [c for c in calls if c.startswith("bench.py")]

    def production(self, verb):
        uid = os.getuid()
        return {"bootout": f"launchctl bootout gui/{uid}/com.llmserver.mlx-serve",
                "bootstrap": f"launchctl bootstrap gui/{uid} {self.d}/Library/LaunchAgents/com.llmserver.mlx-serve.plist"
                }[verb]

    def test_stops_production_and_restores_it(self):
        """It checks the steps before the lock, boots production out once under the lock, runs a step only once no
        mlx-serve runs (pgrep -x), stops the step's server, then starts production again while it still holds the
        lock, waits for its health, and frees the lock last."""
        r, calls = self.window()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WINDOW_DONE t", r.stdout)
        self.assertEqual([c for c in calls if c.startswith("launchctl bootout")], [self.production("bootout")])
        self.assertTrue(self.held(self.production("bootout")))
        waits = [i for i, c in enumerate(calls) if c.startswith("pgrep")]
        self.assertTrue(waits)
        self.assertTrue(all(calls[i] == "pgrep -x mlx-serve" for i in waits))
        self.assertLess(waits[2], calls.index("bench.py step"))
        self.assertGreater(waits[-1], calls.index("bench.py stop"))
        self.assertLess(waits[-1], calls.index(self.production("bootstrap")))
        self.assertEqual(self.bench_calls(calls), ["bench.py where", "bench.py check", "bench.py step", "bench.py stop"])
        self.assertFalse(self.held("bench.py check"))
        self.assertTrue(self.held("bench.py step"))
        # bench.py refuses to start beside another job's lock unless BENCH_LOCK_HELD=1: the window's own step and
        # stop carry it, and its check, run before it takes the lock, does not.
        lockheld = [l.split("\t") for l in (self.d / "state" / "lockheld").read_text().splitlines()]
        self.assertEqual(lockheld, [["where", "-"], ["check", "-"], ["step", "1"], ["stop", "1"]])
        self.assertLess(calls.index("bench.py check"), calls.index(self.production("bootout")))
        said = [l for l in r.stdout.splitlines() if "stopped com.llmserver.mlx-serve" in l]
        self.assertEqual(len(said), 1)
        self.assertIn("it starts again when the window ends", said[0])
        self.assertEqual([c for c in calls if c.startswith("launchctl bootstrap")], [self.production("bootstrap")])
        self.assertLess(calls.index("bench.py stop"), calls.index(self.production("bootstrap")))
        self.assertTrue(self.held(self.production("bootstrap")))
        self.assertTrue(self.held("check-ready"))
        self.assertLess(r.stdout.index("production restored, health verified"), r.stdout.index("WINDOW_DONE"))
        self.assertFalse(self.lock.exists())

    def test_nothing_to_stop_starts_nothing(self):
        """Production not loaded: nothing is booted out, and nothing is started when the window ends."""
        r, calls = self.window(loaded=False, pgrep=0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse([c for c in calls if c.startswith(("launchctl bootout", "launchctl bootstrap", "check-ready"))])
        self.assertNotIn("stopped", r.stdout)
        self.assertFalse(self.lock.exists())

    def test_keep_down_leaves_production_stopped(self):
        """--keep-down stops production as usual and never starts it again, and says how to."""
        r, calls = self.window("--keep-down")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(self.production("bootout"), calls)
        self.assertFalse([c for c in calls if c.startswith("launchctl bootstrap")])
        self.assertIn("it stays stopped (--keep-down)", r.stdout)
        self.assertIn("production left down (--keep-down): see bench/README.md for recovery", r.stdout)
        self.assertFalse(self.lock.exists())

    def test_failed_step_stops_the_window_and_restores_production(self):
        """A step that fails stops the window: it logs FAIL, names the steps it did not run, and production comes
        back all the same."""
        (self.d / "state" / "failstep").write_text("bench/configs/control.json")
        r, calls = self.window(steps=("bench/configs/control.json", "kv4.json"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL bench/configs/control.json", r.stdout)
        self.assertIn("window t stopped; not run: kv4.json", r.stdout)
        self.assertEqual(self.bench_calls(calls).count("bench.py step"), 1)
        self.assertIn(self.production("bootstrap"), calls)
        self.assertFalse(self.lock.exists())

    def test_unknown_or_loaded_system_job_and_unknown_login_prevent_any_change(self):
        for fault in ("system", "trial", "unknown-system", "unknown-login"):
            path = self.d / "state" / fault
            path.touch()
            r, calls = self.window()
            self.assertNotEqual(r.returncode, 0, fault)
            self.assertNotIn("WINDOW_DONE", r.stdout)
            self.assertFalse([c for c in calls if c.startswith(("bench.py step", "bench.py stop",
                                                               "launchctl bootout", "launchctl bootstrap"))])
            self.assertFalse(self.lock.exists())
            path.unlink()

    def check_recovery(self, fault, *, started=False, restore=False):
        (self.d / "state" / fault).touch()
        r, calls = self.window(steps=("one", "two"))
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("WINDOW_DONE", r.stdout)
        self.assertNotIn("production restored", r.stdout)
        self.assertIn("recovery required", r.stderr)
        self.assertTrue((self.lock / "recovery").exists())
        self.assertEqual("bench.py step" in calls, started)
        self.assertEqual("bench.py stop" in calls, started)
        self.assertEqual(self.production("bootstrap") in calls, restore)
        return calls

    def test_failed_bootout(self):
        self.check_recovery("fail-unload")

    def test_bootout_success_with_job_still_loaded(self):
        self.check_recovery("still-loaded")

    def test_unknown_process_list(self):
        self.check_recovery("fail-ps")

    def test_failed_stop(self):
        self.check_recovery("fail-stop", started=True)

    def test_server_survives_stop(self):
        self.check_recovery("survivor", started=True)

    def test_system_job_appears_between_steps(self):
        calls = self.check_recovery("system-on-step", started=True)
        self.assertEqual(calls.count("bench.py step"), 1)

    def test_changed_owner_between_steps_stops_only_our_server(self):
        calls = self.check_recovery("handoff-on-step", started=True)
        self.assertEqual(calls.count("bench.py step"), 1)

    def test_changed_owner_during_cleanup_blocks_restore(self):
        self.check_recovery("handoff-on-stop", started=True)

    def test_restricted_owner_refuses_before_preflight_or_detach(self):
        (self.d / "state" / "restricted").touch()
        for flags in ((), ("--detach",)):
            r, calls = self.window(*flags)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("login ownership refused", r.stderr)
            self.assertEqual(calls, [])
            self.assertFalse(self.lock.exists())

    def test_malformed_owner_cannot_submit_a_job(self):
        for output in ("", "not-a-generation", "A" * 32, "a" * 31, "a" * 33):
            (self.d / "state" / "malformed").write_text(output)
            r, calls = self.detach()
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("invalid login generation", r.stderr)
            self.assertEqual(calls, [])

    def test_changed_owner_even_if_checker_ignores_inherited_generation(self):
        self.env["DM_LOGIN_GENERATION"] = "legacy"
        (self.d / "state" / "malformed").write_text("a" * 32)
        r, calls = self.detach()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stale login generation", r.stderr)
        self.assertEqual(calls, [])

    def test_detached_window_keeps_submitting_generation(self):
        r, calls = self.detach()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("<key>DM_LOGIN_GENERATION</key><string>legacy</string>", self.plist())
        self.env["DM_LOGIN_GENERATION"] = "legacy"
        (self.d / "state" / "changed").touch()
        r, after = self.window()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("login ownership refused", r.stderr)
        self.assertEqual(after, calls)

    def test_failed_bootstrap(self):
        self.check_recovery("fail-restore", started=True, restore=True)

    def test_health_that_never_answers(self):
        self.check_recovery("nohealth", started=True, restore=True)

    def test_detach_refuses_an_unknown_job(self):
        (self.d / "state" / "unknown").touch()
        r, calls = self.detach()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse([c for c in calls if "bootout" in c or "bootstrap" in c])

    def test_held_lock_stops_nothing(self):
        """A held lock refuses the window before any work: no fetch, bench.py or check beside the holder's rows."""
        self.lock.mkdir(parents=True)
        r, calls = self.window()
        self.assertEqual(r.returncode, 1)
        self.assertIn("window t not started: another GPU job holds", r.stdout)
        self.assertEqual(calls, [])
        self.assertTrue(self.lock.is_dir())

    def test_held_lock_names_what_to_do(self):
        """A window's marker in the lock names its pid and checkout: wait while it runs; once it is gone, stop its
        server there and free the lock."""
        self.lock.mkdir(parents=True)
        (self.lock / "window").write_text(f"{os.getpid()}\n/elsewhere\n")
        r, _ = self.window()
        self.assertIn(f"window.sh pid {os.getpid()} in /elsewhere; wait for it to end", r.stdout)
        gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        (self.lock / "window").write_text(f"{gone.stdout.strip()}\n/elsewhere\n")
        r, _ = self.window()
        self.assertIn("which no longer runs. See bench/README.md for recovery",
                      r.stdout)
        self.assertTrue(self.lock.is_dir())

    def test_a_server_that_stays_fails_the_window(self):
        """Never signal a survivor or bootstrap beside it."""
        r, calls = self.window(pgrep=1000)
        self.assertEqual(r.returncode, 1)
        self.assertIn("mlx-serve still runs as pid 4242", r.stdout)
        self.assertNotIn("bench.py step", calls)
        self.assertNotIn("bench.py stop", calls)
        self.assertNotIn(self.production("bootstrap"), calls)
        self.assertTrue((self.lock / "recovery").exists())

    def test_term_mid_step_stops_the_step_restores_production_and_frees_the_lock(self):
        """TERM, as launchctl bootout sends, ends a window mid-step at once: it kills the step, stops its server,
        starts production again, and frees the lock, whose marker named the window's pid and model repo while it
        ran."""
        (self.d / "state" / "slowstep").write_text("")
        (self.d / "state" / "pgrep").write_text("0")
        (self.d / "state" / "loaded").write_text("")
        w = subprocess.Popen(["sh", str(self.dm / "bench" / "window.sh"), "t", "bench/configs/control.json"],
                             cwd=self.model, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        pidfile = self.d / "state" / "step.pid"
        t0 = time.monotonic()
        while not pidfile.exists() and time.monotonic() - t0 < 20:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "the step never started")
        time.sleep(0.2)
        mark = (self.lock / "window").read_text().splitlines()
        self.assertEqual(mark, [str(w.pid), str(self.model)])
        step = int(pidfile.read_text())
        t0 = time.monotonic()
        w.send_signal(signal.SIGTERM)
        out, _ = w.communicate(timeout=20)
        self.assertLess(time.monotonic() - t0, 10, "the window waited for its step")
        self.assertEqual(w.returncode, 1, out)
        with self.assertRaises(ProcessLookupError):
            os.kill(step, 0)
        calls = self.calls()
        self.assertLess(calls.index("bench.py stop"), calls.index(self.production("bootstrap")))
        self.assertFalse(self.lock.exists())

    def detach(self, *flags):
        r = self.run_sh("window.sh", "--detach", *flags, "t", "bench/configs/control.json")
        return r, self.calls()

    def plist(self):
        return (self.d / "state" / "plist").read_text()

    def test_detach_never_boots_out_a_running_window(self):
        (self.d / "state" / "window").write_text("running")
        r, calls = self.detach()
        self.assertEqual(r.returncode, 1)
        self.assertIn("com.llmserver.bench-window-series1 still runs a window", r.stdout)
        self.assertFalse([c for c in calls if "bootout" in c or "bootstrap" in c])

    def test_detach_refuses_a_held_lock(self):
        self.lock.mkdir(parents=True)
        r, calls = self.detach()
        self.assertEqual(r.returncode, 1)
        self.assertIn("another GPU job holds", r.stdout)
        self.assertFalse([c for c in calls if "bootout" in c or "bootstrap" in c])

    def test_detach_reloads_a_finished_window(self):
        """A finished window's job, one a series, stays loaded: --detach boots it out and loads the new one, which
        gives a bootout's TERM 240 s to stop the step and its server before launchd kills it."""
        (self.d / "state" / "window").write_text("not running")
        r, calls = self.detach()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c for c in calls if c.startswith("launchctl bootout")],
                         [f"launchctl bootout gui/{os.getuid()}/com.llmserver.bench-window-series1"])
        plist = self.plist()
        self.assertIn("<key>Label</key><string>com.llmserver.bench-window-series1</string>", plist)
        self.assertIn("<key>ExitTimeOut</key><integer>240</integer>", plist)
        self.assertIn(f"<string>/bin/sh</string><string>{self.dm / 'bench'}/window.sh</string><string>t</string>",
                      plist)
        self.assertNotIn("BENCH_MLX_PY", plist)
        self.assertNotIn("--keep-down", plist)
        self.assertFalse(self.lock.exists())

    def test_detach_passes_keep_down_and_the_model_repo(self):
        """The job runs from the model repo, with the model repo, and with --keep-down when given it."""
        (self.d / "state" / "window").write_text("not running")
        r, _ = self.detach("--keep-down")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plist = self.plist()
        self.assertIn("window.sh</string><string>--keep-down</string><string>t</string>", plist)
        self.assertIn(f"<key>DEEP_MOUNTAIN_REPO</key><string>{self.model}</string>", plist)
        self.assertIn(f"<key>WorkingDirectory</key><string>{self.model}</string>", plist)

    def test_logs_and_results_go_to_the_results_home(self):
        """The window's log and the detached job's environment use the results home bench.py where names: the
        series' folder under ~/.deep-mountain by default, BENCH_OUT when set. The job's label stays the recipe's series
        wherever results go."""
        (self.d / "state" / "window").write_text("not running")
        r, _ = self.detach()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = self.d / ".deep-mountain" / "bench" / "series1"
        self.assertIn(f"<key>BENCH_OUT</key><string>{out}</string>", self.plist())
        self.assertIn(f"<string>{out}/logs/window-t.log</string>", self.plist())
        self.assertIn(f"log {out}/logs/window-t.log", r.stdout)
        self.assertTrue((out / "logs" / "com.llmserver.bench-window-series1.plist").is_file())
        other = self.d / "other-out"
        self.env["BENCH_OUT"] = str(other)
        (self.d / "state" / "window").write_text("not running")
        r, _ = self.detach()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"<key>BENCH_OUT</key><string>{other}</string>", self.plist())
        self.assertIn(f"<string>{other}/logs/window-t.log</string>", self.plist())
        self.assertIn("<key>Label</key><string>com.llmserver.bench-window-series1</string>", self.plist())
        self.assertTrue((other / "logs" / "com.llmserver.bench-window-series1.plist").is_file())

    def test_detach_passes_the_mlx_python_on(self):
        """launchd passes no environment on, so a detached window gets BENCH_MLX_PY in its job when this shell set it:
        probe then runs in the python check found."""
        (self.d / "state" / "window").write_text("not running")
        self.env["BENCH_MLX_PY"] = "/opt/mlx/bin/python"
        r, _ = self.detach()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("<key>BENCH_MLX_PY</key><string>/opt/mlx/bin/python</string>", self.plist())

    def test_every_bench_call_reads_the_model_repo(self):
        """Run from a folder in the model repo, the window finds the repo that holds deep-mountain as a submodule and
        hands it to every bench.py it starts; check resolves step paths from the folder it was called from."""
        r = self.run_sh("window.sh", "t", "control.json", cwd=self.model / "bench" / "configs")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        repos = set((self.d / "state" / "repos").read_text().split())
        self.assertEqual(repos, {str(self.model)})
        self.assertEqual((self.d / "state" / "check-args").read_text().split("\n"),
                         ["--from", str(self.model / "bench" / "configs"), "control.json"])

    def test_deep_mountain_repo_names_the_model_repo(self):
        """DEEP_MOUNTAIN_REPO wins over the submodule's superproject; with neither, and no recipe.json in the working
        folder's repo, the window starts nothing and says how to name one."""
        other = self.d / "other"
        self.model_repo(other)
        self.env["DEEP_MOUNTAIN_REPO"] = str(other)
        r, _ = self.window(loaded=False, pgrep=0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(set((self.d / "state" / "repos").read_text().split()), {str(other)})
        del self.env["DEEP_MOUNTAIN_REPO"]
        lone = self.d / "lone"
        shutil.copytree(self.dm, lone)
        (self.d / "log").unlink()
        r = subprocess.run(["sh", str(lone / "bench" / "window.sh"), "t", "x.json"], cwd=self.d, env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("window not started: Run from recipes/<model>", r.stdout)
        self.assertIn("DEEP_MOUNTAIN_REPO", r.stdout)
        self.assertEqual(self.calls(), [])

    def test_check_failure_stops_nothing(self):
        (self.d / "state" / "badstep").write_text("")
        r, calls = self.window()
        self.assertEqual(r.returncode, 1)
        self.assertIn("window t not started: nothing stopped", r.stdout)
        self.assertEqual(calls, ["bench.py where", "bench.py check"])
        self.assertFalse(self.lock.exists())

    def refused(self, r, words):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(words, r.stdout)
        self.assertEqual(self.calls(), [], "a refusal must run nothing")
        self.assertFalse(self.lock.exists())

    def test_refuses_a_model_repo_no_origin_ref_holds_or_uncommitted(self):
        """A window runs only at a model repo commit an origin ref holds, with nothing uncommitted: every row must
        name a commit anyone can check out again. A refusal stops nothing and takes no lock."""
        (self.model / "bench" / "configs" / "control.json").write_text('{"name": "x"}')
        r, _ = self.window()
        self.refused(r, f"the model repo ({self.model}) has uncommitted changes")
        git(self.model, "commit", "-qam", "off main", env=self.env)
        r, _ = self.window()
        self.refused(r, f"the model repo ({self.model}) is at commit {git(self.model, 'rev-parse', '--short', 'HEAD')}, "
                        "which no origin branch holds")

    def test_refuses_a_harness_no_origin_ref_holds_or_uncommitted(self):
        """The same holds for the harness: deep-mountain's own checkout, the submodule."""
        h = self.dm / "bench"
        with open(h / "bench.py", "a") as f:
            f.write("# edited\n")
        r, _ = self.window()
        self.refused(r, f"the harness checkout ({h}) has uncommitted changes")
        git(self.dm, "commit", "-qam", "off main", env=self.env)
        r, _ = self.window()
        self.refused(r, f"the harness checkout ({h}) is at commit {git(self.dm, 'rev-parse', '--short', 'HEAD')}, "
                        "which no origin branch holds")

    def test_refuses_a_model_repo_that_records_another_harness_commit(self):
        """deep-mountain at a commit its origin/main holds, but not the one the model repo records: the rows would
        mark the model repo dirty, as bench.py's repo_dirty counts a moved pointer, so the window refuses. Once the
        model repo commits the new pointer, it runs."""
        (self.dm / "bench" / "notes.txt").write_text("x\n")
        git(self.dm, "add", "-A", env=self.env)
        git(self.dm, "commit", "-qm", "newer harness", env=self.env)
        git(self.dm, "update-ref", "refs/remotes/origin/main", "HEAD", env=self.env)
        r, _ = self.window()
        self.refused(r, f"the model repo ({self.model}) has uncommitted changes")
        git(self.model, "commit", "-qam", "move deep-mountain", env=self.env)
        git(self.model, "update-ref", "refs/remotes/origin/main", "HEAD", env=self.env)
        r, _ = self.window(loaded=False, pgrep=0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_runs_from_a_branch_an_origin_ref_holds(self):
        """A commit on a branch counts, not only one origin/main holds: a window can qualify a pull request before
        it merges, and the rows name the ref they ran from."""
        (self.model / "bench" / "configs" / "control.json").write_text('{"name": "control"}')
        git(self.model, "commit", "-qam", "on a branch", env=self.env)
        git(self.model, "update-ref", "refs/remotes/origin/a-branch", "HEAD", env=self.env)
        r, _ = self.window(loaded=False, pgrep=0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_refuses_a_commit_only_another_remote_holds(self):
        """Only origin counts. A commit pushed to a fork, or held by any other remote-tracking ref, is one the next
        reader cannot fetch by name, and ref_of would record no ref for the row."""
        (self.model / "bench" / "configs" / "control.json").write_text('{"name": "control"}')
        git(self.model, "commit", "-qam", "on a fork", env=self.env)
        git(self.model, "update-ref", "refs/remotes/fork/wip", "HEAD", env=self.env)
        r, _ = self.window()
        self.refused(r, "which no origin branch holds")

    def test_refuses_a_commit_whose_branch_origin_no_longer_has(self):
        """A tracking ref left behind by a deleted branch must not vouch for its commit: the fetch prunes first, so
        a commit nobody can fetch any more is refused even though refs/remotes/origin/a-branch was there."""
        git(self.d, "init", "-q", "--bare", "origin.git", env=self.env)
        bare = self.d / "origin.git"
        git(self.model, "remote", "add", "origin", str(bare), env=self.env)
        git(self.model, "push", "-q", "origin", "HEAD:refs/heads/main", env=self.env)
        (self.model / "bench" / "configs" / "control.json").write_text('{"name": "control"}')
        git(self.model, "commit", "-qam", "on a branch", env=self.env)
        git(self.model, "push", "-q", "origin", "HEAD:refs/heads/a-branch", env=self.env)
        git(self.model, "fetch", "-q", "origin", env=self.env)
        self.assertTrue(git(self.model, "for-each-ref", "--contains", "HEAD", "refs/remotes/origin"))
        git(bare, "update-ref", "-d", "refs/heads/a-branch", env=self.env)
        r, _ = self.window()
        self.refused(r, "which no origin branch holds")

    def test_refuses_a_checkout_in_a_temporary_folder(self):
        """Not from /tmp, the system's temporary folder, or TMPDIR: the system clears them, with any results
        inside. A refusal stops nothing and takes no lock."""
        own = self.d / "scratch"
        own.mkdir()
        for base, extra in (("/tmp", {}), (tempfile.gettempdir(), {}), (str(own), {"TMPDIR": str(own)})):
            with self.subTest(base=base), tempfile.TemporaryDirectory(dir=base) as t:
                copy = Path(t) / "model"
                shutil.copytree(self.model, copy, symlinks=True)
                r = subprocess.run(["sh", str(copy / "deep-mountain" / "bench" / "window.sh"), "t", "x.json"],
                                   cwd=copy, env={**self.env, "GIT_CEILING_DIRECTORIES": t, **extra},
                                   capture_output=True, text=True, timeout=60)
                self.refused(r, "is in a temporary folder")


class MigrateOut(Fixture):
    """migrate-out.sh moves a model repo's own bench/out to the results home once, and links it back."""
    def out(self):
        return self.d / ".deep-mountain" / "bench" / self.series

    def test_moves_bench_out_and_links_it_back(self):
        legacy = self.model / "bench" / "out"
        legacy.mkdir()
        (legacy / "ledger.jsonl").write_text('{"name": "ctl"}\n')
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"moved bench/out to {self.out()} and linked it back", r.stdout)
        self.assertTrue(legacy.is_symlink())
        self.assertEqual((self.out() / "ledger.jsonl").read_text(), '{"name": "ctl"}\n')
        self.assertEqual((legacy / "ledger.jsonl").read_text(), '{"name": "ctl"}\n')
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"already migrated: bench/out -> {self.out()}", r.stdout)

    def test_links_a_checkout_with_no_results_of_its_own(self):
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("linked bench/out", r.stdout)
        self.assertTrue((self.model / "bench" / "out").is_symlink())
        self.assertTrue(self.out().is_dir())

    def test_refuses_while_the_lock_is_held_or_the_home_holds_files(self):
        legacy = self.model / "bench" / "out"
        legacy.mkdir()
        (legacy / "ledger.jsonl").write_text("{}\n")
        self.lock.mkdir(parents=True)
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("migrate once it ends", r.stdout)
        self.lock.rmdir()
        self.out().mkdir(parents=True)
        (self.out() / "ledger.jsonl").write_text("{}\n")
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already holds files: merge bench/out into it by hand", r.stdout)
        self.assertTrue(legacy.is_dir() and not legacy.is_symlink())

    def test_refuses_a_link_elsewhere(self):
        elsewhere = self.d / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.model / "bench" / "out")
        self.out().mkdir(parents=True)
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bench/out links elsewhere than", r.stdout)


class MigrateHome(Fixture):
    """migrate-home.sh moves a series' results from ~/.mlx-serve/bench to ~/.deep-mountain/bench once, under the lock,
    and links the old path to the new one."""
    def homes(self):
        return self.d / ".mlx-serve" / "bench" / self.series, self.d / ".deep-mountain" / "bench" / self.series

    def old_results(self):
        old, _ = self.homes()
        (old / "kld").mkdir(parents=True)
        (old / "ledger.jsonl").write_text('{"name": "a"}\n{"name": "b"}\n')
        (old / "kld" / "x.json").write_text("{}")
        return old

    def test_moves_the_results_and_links_the_old_path(self):
        old = self.old_results()
        os.symlink(old, self.model / "bench" / "out")  # a checkout migrated by migrate-out.sh before
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, new = self.homes()
        self.assertIn("before: 2 rows, 2 files", r.stdout)
        self.assertIn(f"after:  2 rows, 2 files in {new}, 2 rows, 2 files through the link at {old}", r.stdout)
        self.assertTrue(old.is_symlink() and new.is_dir() and not new.is_symlink())
        self.assertEqual((self.model / "bench" / "out" / "ledger.jsonl").read_text(), '{"name": "a"}\n{"name": "b"}\n')
        self.assertFalse(self.lock.exists())  # freed
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"already migrated: {old} -> {new} (2 rows, 2 files)", r.stdout)

    def test_refuses_under_the_lock_with_bench_out_or_when_the_new_home_holds_files(self):
        old = self.old_results()
        self.lock.mkdir(parents=True)
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the GPU lock is held", r.stdout)
        self.assertTrue(self.lock.is_dir())  # not its lock: left alone
        self.lock.rmdir()
        r = subprocess.run(["sh", str(self.dm / "bench" / "migrate-home.sh")], cwd=self.model, capture_output=True,
                           text=True, env=dict(self.env, BENCH_OUT=str(self.d / "x")))
        self.assertEqual(r.returncode, 1)
        self.assertIn("BENCH_OUT is set", r.stdout)
        _, new = self.homes()
        new.mkdir(parents=True)
        (new / "ledger.jsonl").write_text("{}\n")
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already holds files", r.stdout)
        self.assertTrue(old.is_dir() and not old.is_symlink())

    def test_nothing_to_migrate_and_a_link_elsewhere(self):
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to migrate", r.stdout)
        old, _ = self.homes()
        old.parent.mkdir(parents=True)
        (self.d / "elsewhere").mkdir()
        os.symlink(self.d / "elsewhere", old)
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is a link, but not to", r.stdout)

    def test_a_signal_stops_it_and_frees_only_its_own_lock(self):
        """TERM during the move exits 1 and frees the lock, and a rerun finishes; a lock another job took over in the
        meantime survives the exit. The mv stand-in sends the signal itself, so no timing decides the outcome."""
        old = self.old_results()
        _, new = self.homes()
        mv = self.d / "bin" / "mv"
        mv.write_text('#!/bin/sh\nkill -TERM "$PPID"\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stopped: run this again to finish", r.stdout)
        self.assertFalse(self.lock.exists())
        mv.unlink()
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"linked {old} -> {new}", r.stdout)
        old.unlink()
        os.rename(new, old)  # back, for a run whose lock another job takes over
        mv.write_text(f'#!/bin/sh\nprintf "1\\nelsewhere\\n" >"{self.lock}/migrate-home"\nkill -TERM "$PPID"\n'
                      'exec /bin/mv "$@"\n')
        mv.chmod(0o755)
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(self.lock.is_dir())  # not this run's lock any more: left alone
        self.assertEqual((self.lock / "migrate-home").read_text(), "1\nelsewhere\n")

    def test_a_dangling_old_link_and_files_under_the_lock(self):
        old = self.old_results()
        _, new = self.homes()
        new.mkdir(parents=True)
        (new / "x").write_text("x")
        self.lock.mkdir(parents=True)  # the lock first: no check of the new home runs while a job may write there
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the GPU lock is held", r.stdout)
        self.lock.rmdir()
        shutil.rmtree(new)
        shutil.rmtree(old)
        os.symlink(new, old)  # names the new home, which is gone
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{new} is missing", r.stdout)
        self.assertFalse(self.lock.exists())

    def test_no_old_home_makes_no_link(self):
        _, new = self.homes()
        new.mkdir(parents=True)
        (new / "ledger.jsonl").write_text("{}\n")
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to migrate", r.stdout)
        self.assertFalse((self.d / ".mlx-serve" / "bench").exists())

    def test_refuses_a_new_home_that_is_a_link(self):
        old = self.old_results()
        _, new = self.homes()
        new.parent.mkdir(parents=True)
        (self.d / "target").mkdir()
        os.symlink(self.d / "target", new)
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is a link", r.stdout)
        self.assertTrue(old.is_dir() and not old.is_symlink())
        self.assertEqual(list((self.d / "target").iterdir()), [])

    def test_a_rerun_adds_the_link_a_stopped_run_left_out(self):
        old = self.old_results()
        _, new = self.homes()
        new.parent.mkdir(parents=True)
        os.rename(old, new)  # stopped after the move, before the link
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"linked {old} -> {new} (2 rows, 2 files)", r.stdout)
        self.assertTrue(old.is_symlink())

    def test_names_a_lock_a_stopped_run_left(self):
        self.old_results()
        self.lock.mkdir(parents=True)
        (self.lock / "migrate-home").write_text(f"999999\n{self.model}\n")
        r = self.run_sh("migrate-home.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("migrate-home.sh pid 999999", r.stdout)
        self.assertIn("no longer runs", r.stdout)
        self.assertTrue(self.lock.is_dir())

    def test_migrate_out_waits_for_migrate_home(self):
        old = self.old_results()
        legacy = self.model / "bench" / "out"
        legacy.mkdir()
        (legacy / "ledger.jsonl").write_text("{}\n")
        r = self.run_sh("migrate-out.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("run sh ../../bench/migrate-home.sh first", r.stdout)
        self.assertTrue(legacy.is_dir() and not legacy.is_symlink() and old.is_dir())


class OneLock(unittest.TestCase):
    def test_every_script_names_the_one_lock(self):
        """One GPU lock for the machine: gpu-lock.sh's LOCK, which window.sh, build.sh, migrate-out.sh and migrate-home.sh take or test,
        and every Python script's LOCK name the same folder."""
        self.assertIn("\nLOCK=$HOME/.mlx-serve/window.lock\n", (HERE.parent / "scripts/gpu-lock.sh").read_text())
        defines = {f.name: re.search(r"^LOCK = (.*)$", f.read_text(), re.M) for f in HERE.glob("*.py")}
        defines = {name: m.group(1) for name, m in defines.items() if m}
        self.assertTrue(defines)
        for name, value in defines.items():
            self.assertTrue(".mlx-serve" in value and "window.lock" in value, f"{name}: LOCK = {value}")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# What a build step logs: its name, the tree it runs in, and whether the GPU lock is held.
STEP_LOG = 'printf "%s\\t%s\\n" "{what} $(basename "$PWD")" "$([ -d "$HOME/.mlx-serve/window.lock" ] && echo held || echo free)" >>"$LOG"\n'
# A stand-in for upstream's mlx-serve source: build-mlx.sh builds MLX unless its stamp is there, fetch-llama.sh stages
# libllama (other bytes with STATE/badllama), and fetch-zig.sh pins Zig 0.17.0, as upstream's do.
UPSTREAM = {
    "src/main.txt": "upstream\n",
    "scripts/fetch-zig.sh": 'ZIG_VERSION="${ZIG_VERSION:-0.17.0}"\n',
    "scripts/build-mlx.sh": "mkdir -p lib/mlx/lib\nif [ ! -f lib/mlx/.version ]; then\n" + STEP_LOG.format(what="build-mlx")
                            + ": >lib/mlx/lib/libmlx.dylib; : >lib/mlx/lib/libmlxc.dylib; : >lib/mlx/lib/mlx.metallib\n"
                            "echo stamp >lib/mlx/.version\nfi\n",
    "scripts/fetch-llama.sh": 'mkdir -p lib/llama/lib\nif [ -f "$STATE/badllama" ]; then printf other; else printf llama; fi'
                              ' >lib/llama/lib/libllama.dylib\n',
    "LICENSE": "x\n", "LICENSE-APACHE-2.0": "x\n", "NOTICE": "x\n", "app/mlx-serve.entitlements": "x\n",
    ".gitignore": "lib/mlx/lib/\nlib/mlx/.version\nlib/llama/\n.zig-toolchain/\n.zig-cache/\n.zig-download/\nzig-out/\n",
}
# The Zig in the stand-in tarball: zig build writes an mlx-serve whose --version names the version and git sha it was
# built with and the source text it saw, so a test can read which patches and diffs went in.
ZIG = "#!/bin/sh\n" + STEP_LOG.format(what="zig $1") + r"""v= c=
for a; do case $a in -Dversion=*) v=${a#*=} ;; -Dgit-sha=*) c=${a#*=} ;; esac; done
mkdir -p zig-out/bin
printf '#!/bin/sh\necho "mlx-serve %s (%s %s)"\n' "$v" "$(cat src/main.txt)" "$c" >zig-out/bin/mlx-serve
chmod +x zig-out/bin/mlx-serve
"""
# The macOS build tools: cp's copy-on-write -c (GNU cp reads it as another option) becomes a plain copy, otool lists
# only the build's own libraries, and curl hands over the stand-in Zig tarball.
BUILD_SHIMS = {
    "cp": 'if [ "$1" = -Rc ]; then shift; set -- -R "$@"; fi\nexec /bin/cp "$@"',
    "xcrun": ":", "cmake": ":", "install_name_tool": ":", "codesign": ":",
    "brew": 'echo "$STATE/webp"',
    "otool": 'if [ "$1" = -L ]; then printf "%s:\\n\\t@executable_path/lib/%s (x)\\n" "$2" "${LINKED_LIB:-libwebp.dylib}"; fi',
    "curl": 'while [ $# -gt 1 ]; do [ "$1" = -o ] && o=$2; shift; done\nexec /bin/cp "$STATE/zig.tar.xz" "$o"',
}
UNLOGGED.add("cp")


def diff(old, new):
    """A git diff of the stand-in source's one line."""
    return f"diff --git a/src/main.txt b/src/main.txt\n--- a/src/main.txt\n+++ b/src/main.txt\n@@ -1 +1 @@\n-{old}\n+{new}\n"


class Build(Fixture):
    """build.sh builds the engine the model repo's recipe pins, with its patches and deps, into settings' bin folder
    (production) or ~/.mlx-serve/builds/dev-SERIES-NAME (a candidate), from a stand-in upstream with tags v1.0 and
    v2.0 on main and a branch work whose commits carry no tag."""
    def setUp(self):
        super().setUp()
        self.shims(BUILD_SHIMS)
        webp = self.d / "state" / "webp" / "lib"
        webp.mkdir(parents=True)
        for f in ("libwebp.dylib", "libsharpyuv.dylib"):
            (webp / f).write_text("")
        with tarfile.open(self.d / "state" / "zig.tar.xz", "w:xz") as t:
            top = tarfile.TarInfo("zig-aarch64-macos-0.17.0")
            top.type, top.mode = tarfile.DIRTYPE, 0o755
            t.addfile(top)
            zig = tarfile.TarInfo("zig-aarch64-macos-0.17.0/zig")
            zig.size, zig.mode = len(ZIG.encode()), 0o755
            t.addfile(zig, io.BytesIO(ZIG.encode()))
        self.up = self.d / "upstream"
        for f, body in UPSTREAM.items():
            (self.up / f).parent.mkdir(parents=True, exist_ok=True)
            (self.up / f).write_text(body)
        git(self.up, "init", "-q", env=self.env)
        git(self.up, "add", "-A", env=self.env)
        git(self.up, "commit", "-qm", "v1.0", env=self.env)
        git(self.up, "tag", "v1.0", env=self.env)
        self.c1 = git(self.up, "rev-parse", "HEAD", env=self.env)
        (self.up / "src" / "main.txt").write_text("upstream two\n")
        git(self.up, "commit", "-qam", "v2.0", env=self.env)
        git(self.up, "tag", "v2.0", env=self.env)
        self.c2 = git(self.up, "rev-parse", "HEAD", env=self.env)
        # A branch, whose pinned commit c3 no tag contains and whose tip is one commit further, so a depth-1
        # clone of the branch holds the tip and not the pin. c3 leaves src/main.txt as v1.0 has it, so the
        # recipe's patch applies to it too.
        git(self.up, "checkout", "-q", "-b", "work", self.c1, env=self.env)
        (self.up / "src" / "note.txt").write_text("work\n")
        git(self.up, "add", "-A", env=self.env)
        git(self.up, "commit", "-qm", "work one", env=self.env)
        self.c3 = git(self.up, "rev-parse", "HEAD", env=self.env)
        (self.up / "src" / "note.txt").write_text("work two\n")
        git(self.up, "commit", "-qam", "work two", env=self.env)
        git(self.up, "checkout", "-q", "main", env=self.env)
        (self.dm / "patches").mkdir()
        (self.dm / "patches" / "a.patch").write_text(diff("upstream", "patched"))
        self.recipe()

    def recipe(self, engine=None, settings=None):
        """The fixture model repo's recipe and settings: tag v1.0 at its commit, one patch, the stand-in Zig and
        libllama pinned, and production in ~/.mlx-serve/builds/1.0-model."""
        e = {"git": self.up.as_uri(), "tag": "v1.0", "commit": self.c1,
             "patches": [{"path": "patches/a.patch",
                          "sha256": sha256((self.dm / "patches" / "a.patch").read_bytes())}],
             "deps": {"zig": {"version": "0.17.0", "sha256": sha256((self.d / "state" / "zig.tar.xz").read_bytes())},
                      "libllama": {"version": "b1", "sha256": sha256(b"llama")}}}
        (self.model / "recipe.json").write_text(json.dumps(
            {"bench": {"series": self.series, "noise": "bench/noise.json", "settings": "bench/settings.json"},
             "engine": {**e, **(engine or {})}}))
        (self.model / "bench" / "settings.json").write_text(json.dumps(
            {"src": "~/.mlx-serve/builds/src", "bin": "~/.mlx-serve/builds/1.0-model/mlx-serve", **(settings or {})}))

    def build(self, *args):
        return self.run_sh("build.sh", *args, timeout=120)

    def version(self, folder):
        b = self.d / ".mlx-serve" / "builds" / folder / "mlx-serve"
        return subprocess.run([str(b), "--version"], capture_output=True, text=True).stdout.strip() if b.exists() else None

    def fresh_log(self):
        (self.d / "log").unlink(missing_ok=True)

    def test_engine_without_webp_needs_no_brew_or_webp_files(self):
        self.env["LINKED_LIB"] = "libmlx.dylib"
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lib = self.d / ".mlx-serve" / "builds" / "1.0-model" / "lib"
        self.assertTrue((lib / "libmlx.dylib").is_file())
        self.assertFalse((lib / "libwebp.dylib").exists())
        self.assertFalse((lib / "libsharpyuv.dylib").exists())
        self.assertFalse(any(c.startswith("brew ") for c in self.calls()))

    def test_production_builds_the_pin_into_its_folder(self):
        """With no NAME it builds the recipe's tag, checked to be its commit, with the recipe's patches, Zig and
        libllama checked against its deps, into the folder settings' bin is in, whose name is the version; it holds the
        lock while it builds and frees it after. A second run changes nothing."""
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("1.0-model"), f"mlx-serve 1.0-model (patched {self.c1})")
        built = self.d / ".mlx-serve" / "builds" / "1.0-model"
        for f in ("LICENSE", "NOTICE", "lib/libllama.dylib", "lib/libmlx.dylib", "lib/libwebp.dylib"):
            self.assertTrue((built / f).is_file(), f)
        calls = self.calls()
        self.assertEqual([c for c in calls if c.startswith(("zig", "build-mlx", "curl"))],
                         ["curl -fsSL --retry 3 -o " + str(self.d / ".mlx-serve/builds/src/.zig-download/zig.tar.xz")
                          + " https://ziglang.org/download/0.17.0/zig-aarch64-macos-0.17.0.tar.xz",
                          "build-mlx src", "zig build src"])
        self.assertTrue(self.held("zig build"))
        self.assertFalse(self.lock.exists())
        self.fresh_log()
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("already built", r.stdout)
        self.assertEqual(self.calls(), [])

    def test_candidate_builds_dev_name_beside_production(self):
        """A candidate is the pin, its patches and each diff, in a clone of production's tree shared by every model
        at the tag, ~/.mlx-serve/dev-src-TAG; production's build and tree stay as they were, and MLX and Zig are
        reused from the clone."""
        self.assertEqual(self.build().returncode, 0)
        self.fresh_log()
        (self.d / "cand.diff").write_text(diff("patched", "candidate"))
        r = self.run_sh("build.sh", "cand", "../cand.diff", timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-cand"), f"mlx-serve 1.0-dev-series1-cand (candidate {self.c1})")
        self.assertIn('In a config: "bin": "~/.mlx-serve/builds/dev-series1-cand/mlx-serve"', r.stdout)
        self.assertEqual((self.d / ".mlx-serve" / "builds" / "dev-series1-cand" / "bench-series").read_text(),
                         "series1\n")
        self.assertTrue((self.d / ".mlx-serve" / "dev-src-v1.0" / ".git").is_dir())
        self.assertEqual([c for c in self.calls() if c.startswith(("zig", "build-mlx", "curl"))],
                         ["zig build dev-src-v1.0"])
        self.assertEqual(self.version("1.0-model"), f"mlx-serve 1.0-model (patched {self.c1})")
        self.assertEqual((self.d / ".mlx-serve" / "builds" / "src" / "src" / "main.txt").read_text(), "patched\n")
        self.assertFalse(self.lock.exists())

    def test_mlx_builds_mlx_again(self):
        """--mlx removes MLX's stamp before the build and after it, so this build and the next make MLX afresh."""
        self.assertEqual(self.build().returncode, 0)
        (self.d / "m.diff").write_text(diff("patched", "mlx"))
        for _ in range(2):
            self.fresh_log()
            r = self.run_sh("build.sh", "--mlx", "m", "../m.diff", timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("build-mlx dev-src-v1.0", self.calls())
        self.assertFalse((self.d / ".mlx-serve" / "dev-src-v1.0" / "lib" / "mlx" / ".version").exists())

    def test_stock_and_another_tag(self):
        """--stock leaves the recipe's patches out; --tag builds another tag, checked to be the commit given, in a
        tree of its own, keeping the Zig it was cloned with: the recipe pins no deps for it."""
        self.assertEqual(self.build().returncode, 0)
        self.fresh_log()
        r = self.build("--stock", "--tag", "v2.0", self.c2, "two")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-two"), f"mlx-serve 2.0-dev-series1-two (upstream two {self.c2})")
        self.assertTrue((self.d / ".mlx-serve" / "dev-src-v2.0" / ".git").is_dir())
        self.assertFalse([c for c in self.calls() if c.startswith("curl")])
        r = self.build("--stock", "s")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-s"), f"mlx-serve 1.0-dev-series1-s (upstream {self.c1})")
        r = self.build("--tag", "v2.0", self.c1, "bad")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v2.0 is commit {self.c2} in {self.d / '.mlx-serve' / 'dev-src-v2.0'}, not the pinned {self.c1}",
                      r.stderr)
        self.assertIsNone(self.version("dev-series1-bad"))

    def test_another_tag_with_the_same_zig_pin_refreshes_a_stale_clone(self):
        self.assertEqual(self.build().returncode, 0)
        stamp = self.d / ".mlx-serve" / "builds" / "src" / ".zig-toolchain" / ".version"
        stamp.write_text("old\n")
        self.fresh_log()
        r = self.build("--stock", "--tag", "v2.0", self.c2, "two")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(stamp.read_text().strip(), "old")
        candidate = self.d / ".mlx-serve" / "dev-src-v2.0" / ".zig-toolchain" / ".version"
        self.assertEqual(candidate.read_text().strip(), "0.17.0")
        self.assertEqual(len([c for c in self.calls() if c.startswith("curl")]), 1)

    def test_a_commit_on_a_branch_is_a_pin_like_any_other(self):
        """engine.tag may name a branch upstream rather than a tag, with engine.commit a commit no tag contains:
        production and a candidate both build that commit, fetched by its SHA since a depth-1 clone of the branch
        holds its tip alone, and the version they report starts with the branch's name as it would with a tag's."""
        self.recipe(engine={"tag": "work", "commit": self.c3},
                    settings={"bin": "~/.mlx-serve/builds/work-pin/mlx-serve"})
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("work-pin"), f"mlx-serve work-pin (patched {self.c3})")
        self.fresh_log()
        (self.d / "cand.diff").write_text(diff("patched", "candidate"))
        r = self.build("cand", "../cand.diff")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-cand"), f"mlx-serve work-dev-series1-cand (candidate {self.c3})")
        self.assertTrue((self.d / ".mlx-serve" / "dev-src-work" / ".git").is_dir())

    def test_a_tag_upstream_has_as_neither_tag_nor_branch_is_refused(self):
        """A pin whose TAG upstream has neither as a tag nor as a branch is a typo, or a tag deleted since the
        pin: the build refuses, rather than building the pinned commit under a name upstream does not know. TAG
        is the version the build reports, so a wrong one would label the build and its ledger rows."""
        self.assertEqual(self.build().returncode, 0)
        self.fresh_log()
        self.recipe(engine={"tag": "v9.9"}, settings={"bin": "~/.mlx-serve/builds/9.9-x/mlx-serve"})
        r = self.build()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("upstream has no tag or branch v9.9", r.stderr)
        self.assertIsNone(self.version("9.9-x"))
        self.assertFalse([c for c in self.calls() if c.startswith("zig")])
        self.assertFalse(self.lock.exists())

    def test_an_unreachable_remote_still_refuses_a_local_tag_that_disagrees(self):
        """With upstream unreachable, the tag the tree already holds is all there is to check, so it is checked:
        a build under a tag the tree holds at another commit refuses, as it does with upstream reachable."""
        self.assertEqual(self.build().returncode, 0)
        self.assertEqual(self.build("--stock", "--tag", "v2.0", self.c2, "two").returncode, 0)
        self.fresh_log()
        self.up.rename(self.d / "upstream-gone")
        r = self.build("--stock", "--tag", "v2.0", self.c1, "bad")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"v2.0 is commit {self.c2} in {self.d / '.mlx-serve' / 'dev-src-v2.0'}, not the pinned {self.c1}",
                      r.stderr)
        self.assertIsNone(self.version("dev-series1-bad"))
        self.assertFalse(self.lock.exists())

    def test_a_remote_that_does_not_answer_builds_a_pin_its_local_tag_agrees_with(self):
        """With upstream unreachable and the tree's own tag agreeing with the pin, the build goes on from that
        commit, and the build's log carries the failed fetch's reason instead of dropping it."""
        self.assertEqual(self.build().returncode, 0)
        self.up.rename(self.d / "upstream-gone")
        r = self.build("offline")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-offline"), f"mlx-serve 1.0-dev-series1-offline (patched {self.c1})")
        self.assertIn("Could not read from remote repository",
                      (self.d / ".mlx-serve" / "builds" / "dev-series1-offline.log").read_text())

    def test_a_candidate_replaces_only_its_own_series_build(self):
        """A rebuild of the same NAME replaces the series' own candidate; a folder of that name another series built,
        or one with no bench-series file (built before folders named their series), is refused and left whole."""
        self.assertEqual(self.build().returncode, 0)
        self.fresh_log()
        self.assertEqual(self.build("--stock", "c").returncode, 0)
        self.fresh_log()
        r = self.build("--stock", "c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version("dev-series1-c"), f"mlx-serve 1.0-dev-series1-c (upstream {self.c1})")
        for stamp in ("series2\n", None):
            with self.subTest(stamp=stamp):
                self.fresh_log()
                other = self.d / ".mlx-serve" / "builds" / "dev-series1-o"
                other.mkdir(parents=True, exist_ok=True)
                (other / "mlx-serve").write_text("another series' build\n")
                (other / "bench-series").unlink(missing_ok=True)
                if stamp:
                    (other / "bench-series").write_text(stamp)
                r = self.build("--stock", "o")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"{other} holds a build that is not series1's", r.stderr)
                self.assertEqual((other / "mlx-serve").read_text(), "another series' build\n")
                self.assertFalse([c for c in self.calls() if c.startswith("zig")])
                self.assertFalse(self.lock.exists())

    def test_refusals_build_nothing(self):
        """Each refusal names what is wrong, builds nothing and leaves no lock."""
        refusals = (
            ("a candidate before production", ("cand",), {}, "build production first"),
            ("a flag with no NAME", ("--stock",), {}, "--mlx, --stock and --tag build a candidate: give it a NAME"),
            ("a NAME with a slash", ("a/b",), {}, "a NAME takes letters"),
            ("a TAG with a slash", ("--tag", "feature/x", "0" * 40, "n"), {}, "a TAG takes letters"),
            ("a diff that is not there", ("cand", "gone.diff"), {}, "no such diff: gone.diff"),
            ("a folder not named for the tag", (), {"settings": {"bin": "~/.mlx-serve/builds/other/mlx-serve"}},
             "a build there would report other, which is not v1.0's"),
            ("a tag upstream moved", (), {"engine": {"commit": "f" * 40}},
             f"v1.0 is commit {self.c1} in {self.d / '.mlx-serve' / 'builds' / 'src'}, not the pinned {'f' * 40}. "
             "Upstream moved the tag"),
            ("a commit no branch upstream has", (),
             {"engine": {"tag": "work", "commit": "f" * 40}, "settings": {"bin": "~/.mlx-serve/builds/work-x/mlx-serve"}},
             f"could not fetch {'f' * 40}, the commit work pins"),
            ("a patch with other bytes", (), {"engine": {"patches": [{"path": "patches/a.patch", "sha256": "0" * 64}]}},
             f"patches/a.patch has SHA-256 {sha256(diff('upstream', 'patched').encode())}, not the recipe's " + "0" * 64),
            ("a Zig tarball with other bytes", (),
             {"engine": {"deps": {"zig": {"version": "0.17.0", "sha256": "0" * 64}, "libllama": {"sha256": "0" * 64}}}},
             "the Zig 0.17.0 tarball has SHA-256"),
        )
        for what, args, change, words in refusals:
            with self.subTest(what):
                self.recipe(**change)
                r = self.build(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(words, r.stderr)
                self.assertFalse(self.lock.exists())
                self.assertFalse(list((self.d / ".mlx-serve" / "builds").glob("*/mlx-serve")))
        self.recipe()
        (self.d / "state" / "badllama").write_text("")
        r = self.build()
        self.assertIn(f"the staged libllama.dylib has SHA-256 {sha256(b'other')}, not the recipe's", r.stderr)
        self.assertIsNone(self.version("1.0-model"))
        (self.d / "state" / "badllama").unlink()
        self.lock.mkdir(parents=True)
        (self.lock / "window").write_text(f"{os.getpid()}\n/elsewhere\n")
        r = self.build()
        self.assertIn(f"another GPU job holds {self.lock}: window.sh pid {os.getpid()} in /elsewhere", r.stderr)
        self.assertTrue(self.lock.is_dir())
        self.assertIsNone(self.version("1.0-model"))


# Stand-ins for Hugging Face's API (curl) and GitHub's (gh): each answers from a file in STATE/curl or STATE/gh named
# for the URL, or for `release REPO` and `api PATH`, and fails when there is none.
WATCH_SHIMS = {
    "curl": 'for a; do url=$a; done\nf="$STATE/curl/$(printf "%s" "$url" | tr -c "A-Za-z0-9" _)"\n[ -f "$f" ] && cat "$f"',
    "gh": 'case $1 in release) k="release $4" ;; api) k="api $2" ;; *) exit 1 ;; esac\n'
          'f="$STATE/gh/$(printf "%s" "$k" | tr -c "A-Za-z0-9" _)"\n[ -f "$f" ] && cat "$f"',
}


class Watch(Fixture):
    """watch.sh compares each source the recipe pins, and those settings' watch adds, with upstream."""
    A, B, C, D, E, F = (c * 40 for c in "abcdef")

    def setUp(self):
        super().setUp()
        self.shims(WATCH_SHIMS)
        (self.model / "config").mkdir()
        manifests = {"source": ["model.safetensors", "config.json"], "adapter": ["lora.gguf"], "draft": ["d.safetensors"]}
        for part, files in manifests.items():
            (self.model / "config" / f"{part}.sha256").write_text(
                "# sha256 size path\n" + "".join(f"{'0' * 64} 1 {f}\n" for f in files))
        self.recipe = {"bench": {"series": self.series, "noise": "bench/noise.json", "settings": "bench/settings.json"},
                       "weights": {"source": {"ref": f"org/source@{self.A}", "manifest": "config/source.sha256"},
                                   "adapter": {"ref": f"org/adapter@{self.B}", "manifest": "config/adapter.sha256",
                                               "file": "lora.gguf"},
                                   "draft": {"ref": f"org/draft@{self.C}", "manifest": "config/draft.sha256"},
                                   "pack": {"id": "Built-8bit", "make": "scripts/make.sh"}},
                       "engine": {"git": "https://github.com/up/engine.git", "tag": "v1.0", "commit": self.D}}
        (self.model / "recipe.json").write_text(json.dumps(self.recipe))
        self.settings({"match": "fix|spec", "hf": {"org/extra": self.E}, "commits": {"someone/patch": self.F},
                       "releases": ["other/engine"]})
        hf = "https://huggingface.co/api/models/"
        self.stub("curl", hf + "org/source", {"sha": self.A, "lastModified": "2026-11-01"})
        self.stub("curl", hf + "org/adapter", {"sha": "9" * 40, "lastModified": "2026-12-01"})
        self.stub("curl", hf + "org/extra", {"sha": "8" * 40})
        siblings = lambda blobs: {"siblings": [{"rfilename": f, "blobId": b} for f, b in blobs.items()]}
        for rev in (self.A, "main"):
            self.stub("curl", f"{hf}org/source/revision/{rev}?blobs=true",
                      siblings({"model.safetensors": "1", "config.json": "2", "README.md": rev}))
        self.stub("curl", f"{hf}org/adapter/revision/{self.B}?blobs=true", siblings({"lora.gguf": "1"}))
        self.stub("curl", f"{hf}org/adapter/revision/main?blobs=true", siblings({"lora.gguf": "2"}))
        self.stub("gh", "release up/engine", "v1.1\n")
        self.stub("gh", "api repos/someone/patch/commits", self.F + "0123 2026-12-02\n")
        self.stub("gh", "release other/engine", "v9 2026-12-03\n")
        self.stub("gh", f"api repos/up/engine/compare/{self.D}...main",
                  "3 commits ahead of the pin in all\n11111111 2026-12-01 Fix a crash\n"
                  "22222222 2026-12-02 Add docs\n33333333 2026-12-03 Speculative decoding: faster SPEC rounds\n")

    def settings(self, watch):
        (self.model / "bench" / "settings.json").write_text(json.dumps({"watch": watch} if watch else {}))

    def stub(self, kind, key, body):
        f = self.d / "state" / kind / re.sub(r"[^A-Za-z0-9]", "_", key)
        f.parent.mkdir(exist_ok=True)
        f.write_text(body if isinstance(body, str) else json.dumps(body))

    def watch(self):
        r = self.run_sh("watch.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return [l.rstrip() for l in r.stdout.splitlines()]

    def row(self, lines, name):
        """The state and the rest of the line that names name."""
        l = next(l for l in lines if l[4:].split(" ")[0] == name)
        return l[:4], " ".join(l[4:].split())

    def test_compares_each_pin_with_upstream(self):
        """The recipe's Hugging Face repos, with how many of each manifest's files changed (a pack the model repo
        builds has none), the extra repos settings' watch names, the engine's release, the pinned and the unpinned
        GitHub repos, then the engine's commits since the pin whose subject matches."""
        lines = self.watch()
        self.assertEqual(self.row(lines, "org/source"), ("    ", f"org/source pinned {self.A[:12]} latest {self.A[:12]} 2026-11-01"))
        self.assertEqual(self.row(lines, "org/adapter"), ("NEW ", f"org/adapter pinned {self.B[:12]} latest {'9' * 12} 2026-12-01"))
        self.assertEqual(self.row(lines, "org/draft")[0], "??? ")
        self.assertEqual(self.row(lines, "org/extra")[0], "NEW ")
        files = [" ".join(l.split()) for l in lines if "downloaded files changed" in l]
        self.assertEqual(files[:2], ["its files 0 of 2 downloaded files changed", "NEW its files 1 of 1 downloaded files changed"])
        self.assertEqual(len(files), 3)
        self.assertEqual(self.row(lines, "up/engine"), ("NEW ", "up/engine release pinned v1.0 latest v1.1"))
        self.assertEqual(self.row(lines, "someone/patch"), ("    ", f"someone/patch pinned {self.F[:12]} latest {self.F[:12]} 2026-12-02"))
        self.assertEqual(self.row(lines, "other/engine"), ("    ", "other/engine latest v9 2026-12-03 (no pin)"))
        tail = lines[lines.index("") + 1:]
        self.assertEqual(tail, [f"up/engine main since {self.D[:8]}, commits that match fix|spec:",
                                "  3 commits ahead of the pin in all", "  11111111 2026-12-01 Fix a crash",
                                "  33333333 2026-12-03 Speculative decoding: faster SPEC rounds"])
        names = [l[4:].split(" ")[0] for l in lines[:lines.index("")] if "downloaded files" not in l]
        self.assertEqual(names, ["org/source", "org/adapter", "org/draft", "org/extra", "up/engine", "someone/patch",
                                 "other/engine"])

    def test_without_watch_settings_only_the_recipe_and_every_commit(self):
        self.settings(None)
        lines = self.watch()
        names = [l[4:].split(" ")[0] for l in lines[:lines.index("")] if "downloaded files" not in l]
        self.assertEqual(names, ["org/source", "org/adapter", "org/draft", "up/engine"])
        self.assertEqual(len(lines[lines.index("") + 1:]), 5)
        self.assertIn("commits that match anything:", lines[lines.index("") + 1])


if __name__ == "__main__":
    unittest.main()
