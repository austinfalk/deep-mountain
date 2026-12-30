"""Exercise the login guards using a fake ownership checker and launchd in a scratch tree."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SERVE = Path(__file__).resolve().parent
CHECKER = """\
import os
from pathlib import Path
home = Path(os.environ["HOME"])
current = (home / "owner").read_text().strip()
with (home / "checks").open("a") as f:
    print(os.environ.get("DM_LOGIN_GENERATION", "initial"), file=f)
if current == "blocked" or current != os.environ.get("DM_LOGIN_GENERATION", current):
    raise SystemExit(1)
print(current)
"""
# Only these shell functions see job commands. Sleep is stubbed for timeout tests.
CONFIG = """
id() { echo 501; }
dscl() { echo "NFSHomeDirectory: $HOME"; }
sleep() { :; }
launchctl() {
    echo "$1" >> "$HOME/calls"
    case "$1" in
        print) return "$(cat "$HOME/state")" ;;
        bootout)
            case "$FAULT" in
                bootout) return 5 ;;
                stuck) return 0 ;;
                unknown) echo 5 > "$HOME/state" ;;
                switch) echo second > "$HOME/owner" ;;
            esac
            if [ "$FAULT" != unknown ]; then echo 113 > "$HOME/state"; fi ;;
        bootstrap)
            if [ "$FAULT" = retry ]; then echo second > "$HOME/owner"; return 5; fi
            if [ "$FAULT" = ambiguous ]; then echo 5 > "$HOME/state"; return 5; fi
            echo 0 > "$HOME/state" ;;
        *) exit 99 ;;
    esac
}
"""


class ShellOwnership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.serve = self.home / "serve"
        self.serve.mkdir()
        self.env = dict(HOME=tmp.name, PATH=os.environ["PATH"], LLM_REPO=tmp.name, FAULT="")
        shutil.copy(SERVE / "lib.sh", self.serve)
        (self.serve / "ownership.py").write_text(CHECKER)
        (self.home / "owner").write_text("legacy")
        (self.home / "config.env").write_text(CONFIG)

    def shell(self, script, **env):
        return subprocess.run(["/bin/sh", "-eu", "-c", script], cwd=self.home,
                              env={**self.env, **env}, capture_output=True, text=True, timeout=10)

    def test_mutations_refuse_before_config(self):
        (self.home / "config.env").write_text("touch loaded; exit 99\n")
        for name in ("install", "harden", "tailscale", "uninstall"):
            with self.subTest(name=name):
                text = (SERVE / f"{name}.sh").read_text().replace("/usr/bin/id -u", "echo 501")
                (self.serve / "entry.sh").write_text(text)
                result = self.shell("/bin/sh serve/entry.sh", DM_LOGIN_GENERATION="stale")
                self.assertEqual(result.returncode, 1, result)
                self.assertFalse((self.home / "loaded").exists())
        self.assertEqual((self.home / "checks").read_text().splitlines(), ["stale"] * 4)

    def test_malformed_generation_blocks_configuration(self):
        (self.home / "config.env").write_text("touch loaded\n")
        for value in ("", "a" * 31, "g" * 32, "legacy\nextra"):
            with self.subTest(value=value):
                (self.home / "owner").write_text(value)
                result = self.shell('SERVE="$HOME/serve"; DM_LOGIN_MUTATION=yes; . "$SERVE/lib.sh"')
                self.assertEqual(result.returncode, 1, result)
                self.assertFalse((self.home / "loaded").exists())

    def test_read_only_lib_does_not_require_ownership(self):
        result = self.shell('SERVE="$HOME/serve"; . "$SERVE/lib.sh"; check_user')
        self.assertEqual(result.returncode, 0, result)
        self.assertFalse((self.home / "checks").exists())

    def test_uninstall_refuses_unknown_jobs_or_route_changes_before_stopping(self):
        # Cut off before any file removal. Both route and job calls are local stubs.
        script = (SERVE / "uninstall.sh").read_text().split('rm -f "$HEALTH_PLIST"', 1)[0]
        script = script.replace("\nneed_root\n", "\n").replace("\nservice_paths\n", """
LLM_PORT=8000 HEALTH_LABEL=health MLX_SERVE_LABEL=server
endpoint_host() { echo node.example.com; }
tailscale() {
    if [ "$2" = status ]; then
        if [ "$FAULT" = status ]; then return 2; fi
        if [ "$FAULT" = switch ]; then echo second > "$HOME/owner"; fi
        if [ "$FAULT" = empty ]; then return 0; fi
        if [ "$FAULT" = malformed ]; then echo malformed; return 0; fi
        if [ "$FAULT" = absent ]; then echo '{}'; return 0; fi
        path=/
        if [ "$FAULT" = nonroot ]; then path=/v1; fi
        extra=
        if [ "$FAULT" = shared ]; then extra=',"/other":{"Text":"other"}'; fi
        printf '{"TCP":{"443":{"HTTPS":true}},"Web":{"node.example.com:443":{"Handlers":{"%s":{"Proxy":"http://127.0.0.1:8000"}%s}}}}' "$path" "$extra"
    else
        echo route >> "$HOME/calls"
        [ "$FAULT" != withdrawal ]
    fi
}
""")
        (self.serve / "uninstall.sh").write_text(script)
        for fault in ("unknown", "status", "empty", "malformed", "nonroot", "shared", "switch", "withdrawal", "still-published"):
            with self.subTest(fault=fault):
                (self.home / "state").write_text("5" if fault == "unknown" else "0")
                (self.home / "owner").write_text("a" * 32)
                (self.home / "calls").write_text("")
                result = self.shell("/bin/sh serve/uninstall.sh", FAULT=fault)
                self.assertEqual(result.returncode, 1, result)
                calls = (self.home / "calls").read_text().splitlines()
                self.assertNotIn("bootout", calls)
                self.assertEqual("route" in calls, fault in ("withdrawal", "still-published"))

    def test_changed_under_gpu_lock_blocks_work_and_releases_lock(self):
        scripts = self.home / "scripts"
        scripts.mkdir()
        lock = (SERVE.parent / "scripts/gpu-lock.sh").read_text()
        (scripts / "gpu-lock.sh").write_text(lock + 'echo second > "$HOME/owner"\n')
        result = self.shell('SERVE="$HOME/serve"; DM_LOGIN_MUTATION=yes; . "$SERVE/lib.sh"; gpu_lock; touch ran')
        self.assertEqual(result.returncode, 1, result)
        self.assertFalse((self.home / "ran").exists())
        self.assertFalse((self.home / ".mlx-serve/window.lock").exists())
        self.assertEqual((self.home / "checks").read_text().splitlines(), ["initial", "legacy", "legacy"])

    def launch(self, status, fault="", success=False):
        (self.home / "state").write_text(str(status))
        (self.home / "owner").write_text("legacy")
        (self.home / "calls").write_text("")
        result = self.shell('SERVE="$HOME/serve"; DM_LOGIN_MUTATION=yes; . "$SERVE/lib.sh"; '
                            'start_job system fixture fixture.plist || exit 1', FAULT=fault)
        self.assertEqual(result.returncode, 0 if success else 1, result)
        return [action for action in (self.home / "calls").read_text().splitlines() if action != "print"]

    def test_enable_skips_an_enabled_job_and_rechecks_before_mutation(self):
        script = r"""
SERVE="$HOME/serve"; DM_LOGIN_MUTATION=yes; . "$SERVE/lib.sh"
launchctl() {
    case "$1" in
        print-disabled)
            if [ "$FAULT" = changed ]; then echo second > "$HOME/owner"; fi
            echo '"health" =>' "$STATE" ;;
        enable) touch enabled ;;
    esac
}
enable_login_job health
"""
        for state, fault, code in (("enabled", "", 0), ("disabled", "changed", 1), ("unknown", "", 1)):
            result = self.shell(script, STATE=state, FAULT=fault)
            self.assertEqual(result.returncode, code, result)
            self.assertFalse((self.home / "enabled").exists())
            (self.home / "owner").write_text("legacy")
        self.assertEqual(self.shell(script, STATE="disabled").returncode, 0)
        self.assertTrue((self.home / "enabled").exists())

    def test_interrupted_monitor_upgrade_reloads_once_even_when_render_is_unchanged(self):
        script = (SERVE / "install.sh").read_text().split('step "Health check"', 1)[1].split("facts=", 1)[0]
        script = ('SERVE="$HOME/serve"; DM_LOGIN_MUTATION=yes; . "$SERVE/lib.sh"; '
                  'HEALTH_PLIST=health.plist HEALTH_LABEL=health HEALTH_LOG=log SERVE_STATE=. '
                  'MLX_SERVE_LABEL=server changed=""\n' + script)
        (self.home / "state").write_text("0")
        (self.home / "health-started.plist").write_text("old")
        (self.home / "health.plist").write_text("new")
        for actions in (["bootout", "bootstrap"], []):
            (self.home / "calls").write_text("")
            result = self.shell(script)
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual((self.home / "health-started.plist").read_text(), "new")
            self.assertEqual([a for a in (self.home / "calls").read_text().splitlines() if a != "print"], actions)

    def test_confirmed_presence_and_absence(self):
        self.assertEqual(self.launch(0, success=True), ["bootout", "bootstrap"])
        self.assertEqual(self.launch(113, success=True), ["bootstrap"])

    def test_unknown_state_and_failed_stop_never_bootstrap(self):
        self.assertEqual(self.launch(5), [])
        for fault in ("bootout", "stuck", "unknown", "switch"):
            with self.subTest(fault=fault):
                self.assertEqual(self.launch(0, fault), ["bootout"])

    def test_retry_rechecks_generation_and_job(self):
        for fault in ("retry", "ambiguous"):
            with self.subTest(fault=fault):
                self.assertEqual(self.launch(113, fault), ["bootstrap"])


if __name__ == "__main__":
    unittest.main()
