#!/usr/bin/env python3
"""Tests for serve/: what its templates install matches where lib.sh puts things, render, the battery watchdog's
decision, the tailnet ranges sshd and pf allow, and where the settings come from. Nothing here needs root or changes
the machine: lib.sh is sourced in a scratch layout, and the watchdog runs with stubs in place of pmset, logger and
shutdown. Standard library only:

  python3 serve/test_serve.py
"""
import hashlib, os, plistlib, re, shutil, subprocess, tempfile, unittest
from pathlib import Path

SERVE = Path(__file__).resolve().parent
CONFIG = SERVE / "config"


def sh(script, env=None, serve=SERVE):
    """Runs script in sh after sourcing serve's lib.sh, with LLM_REPO set unless env sets it."""
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"),
           **({"LLM_REPO": "/nonexistent"} if env is None else env)}
    r = subprocess.run(["sh", "-c", f'SERVE="$1"; . "$SERVE/lib.sh"; {script}', "sh", str(serve)],
                       capture_output=True, text=True, env=env)
    return r.returncode, r.stdout, r.stderr


def lib(*names):
    """The values lib.sh gives names."""
    rc, out, err = sh("".join(f'printf "%s\\n" "${n}"; ' for n in names))
    assert rc == 0, err
    return dict(zip(names, out.split("\n")))


class Installation(unittest.TestCase):
    def test_no_operator_grant_or_publication(self):
        self.assertNotIn("--operator", (SERVE / "tailscale.sh").read_text())
        install = (SERVE / "install.sh").read_text()
        self.assertNotRegex(install, r"\btailscale\s+(serve|set|up|funnel)\b")
        self.assertIn('render --home "$LLM_HOME" --endpoint "$EP"', install)

    def test_root_stops_before_loading_config(self):
        with tempfile.TemporaryDirectory() as d:
            script = (SERVE / "install.sh").read_text().replace("/usr/bin/id -u", "echo 0")
            Path(d, "install.sh").write_text(script)
            Path(d, "lib.sh").write_text("touch loaded; exit 0")
            r = subprocess.run(["sh", "install.sh"], cwd=d, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("without sudo", r.stderr)
            self.assertFalse(Path(d, "loaded").exists())


class Templates(unittest.TestCase):
    def test_each_job_runs_and_logs_where_lib_installs(self):
        v = lib("TAILSCALED", "L_TAILSCALED", "P_TAILSCALED", "LLM_SBIN", "LLM_ETC", "LLM_LOGS", "L_WATCHDOG",
                "P_WATCHDOG", "L_PF", "P_PF", "PF_ANCHOR")
        load = lambda name: plistlib.loads((CONFIG / name).read_bytes())
        ts = load("com.tailscale.tailscaled.plist")
        self.assertEqual((ts["Label"], ts["ProgramArguments"], ts["KeepAlive"]), (v["L_TAILSCALED"], [v["TAILSCALED"]], True))
        wd = load("com.llmserver.batterywatchdog.plist")
        self.assertEqual((wd["Label"], wd["ProgramArguments"]), (v["L_WATCHDOG"], [f"{v['LLM_SBIN']}/llm-battery-watchdog.sh"]))
        pf = load("com.llmserver.pf.plist")
        self.assertEqual((pf["Label"], pf["ProgramArguments"]),
                         (v["L_PF"], ["/sbin/pfctl", "-E", "-a", v["PF_ANCHOR"], "-f", f"{v['LLM_ETC']}/pf-screensharing.conf"]))
        for job, path in ((ts, "P_TAILSCALED"), (wd, "P_WATCHDOG"), (pf, "P_PF")):
            self.assertEqual(v[path], f"/Library/LaunchDaemons/{job['Label']}.plist")
        for job in (wd, pf):
            self.assertEqual(str(Path(job["StandardErrorPath"]).parent), v["LLM_LOGS"])

    def test_the_tailscaled_plist_is_unchanged(self):
        """tailscale.sh and verify.sh compare the installed plist with this template byte for byte. Any edit, a
        comment's too, makes the next tailscale.sh restart tailscaled, which drops the tailnet, and verify.sh fail
        until then. Change the hash only on purpose."""
        self.assertEqual(hashlib.sha256((CONFIG / "com.tailscale.tailscaled.plist").read_bytes()).hexdigest(),
                         "91df941326a5941f5faed457f235ca0f4e5f7ae36106b958e31ca28a5b139b0a")

    def test_sshd_and_pf_allow_the_same_tailnet_ranges(self):
        """sshd refuses every address outside the tailnet, so its Match list opens with `*` (a list of negations alone
        matches nothing) and is closed by `Match all`; pf lets in the same ranges."""
        sshd = (CONFIG / "sshd-tailnet-only.conf").read_text()
        match = re.search(r"^Match Address (\S+)\n\s+DenyUsers \*$", sshd, re.M)
        self.assertTrue(match, sshd)
        first, *negated = match.group(1).split(",")
        self.assertEqual(first, "*")
        self.assertEqual(sshd.rstrip().splitlines()[-1], "Match all")
        pf = (CONFIG / "pf-screensharing.conf").read_text()
        ranges = re.search(r"^pass in quick .* from \{ ([^}]*) \} to any port", pf, re.M).group(1).split(", ")
        self.assertEqual({n.lstrip("!") for n in negated} - {"127.0.0.1", "::1"}, set(ranges))

    def test_each_template_a_script_names_is_there_and_each_template_is_named(self):
        tailscaled = lib("L_TAILSCALED")["L_TAILSCALED"]
        named = set()
        for f in sorted(SERVE.glob("*.sh")):
            for ref in re.findall(r'\$SERVE/config/([^"\s]+)', f.read_text()):
                ref = ref.replace("$L_TAILSCALED", tailscaled)
                self.assertTrue((CONFIG / ref).is_file(), f"{f.name} names config/{ref}, which is not there")
                named.add(ref)
        readme = (SERVE / "README.md").read_text()
        for t in sorted(p.name for p in CONFIG.iterdir()):
            self.assertTrue(t in named or f"config/{t}" in readme, f"config/{t}: no script installs it, nor README names it")

    def test_only_lib_calls_launchctl_bootout_or_bootstrap(self):
        """The others use start_job and stop_job, which wait for a job to go before it starts again."""
        for f in sorted(SERVE.glob("*.sh")):
            if f.name == "lib.sh":
                continue
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if not line.lstrip().startswith("#") and re.search(r"launchctl\s+(bootout|bootstrap)", line):
                    self.fail(f"{f.name}:{n}: use start_job or stop_job from lib.sh")


class Render(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.owner = f"{os.getuid()}:{os.getgid()}"

    def render(self, text, extra=""):
        (self.dir / "t.conf").write_text(text)
        return sh(f'{extra} LLM_BATTERY_SHUTDOWN_PCT=12; render "{self.dir}/t.conf" "{self.dir}/out.conf" 640 {self.owner}')

    def test_it_fills_each_name_in_render_vars_and_installs_with_the_mode(self):
        rc, _, err = self.render("pct @LLM_BATTERY_SHUTDOWN_PCT@ dir @MODEL_DIR@\n",
                                 'RENDER_VARS="$RENDER_VARS MODEL_DIR"; MODEL_DIR="/m/a b";')
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.dir / "out.conf").read_text(), "pct 12 dir /m/a b\n")
        self.assertEqual((self.dir / "out.conf").stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["out.conf", "t.conf"])

    def test_it_refuses_a_placeholder_it_does_not_fill(self):
        (self.dir / "out.conf").write_text("before\n")
        for name in ("MODEL_DIR", "PORT2"):
            with self.subTest(name=name):
                rc, _, err = self.render(f"dir @{name}@\n")
                self.assertEqual(rc, 1)
                self.assertIn(f"still contains @{name}@ after rendering", err)
                self.assertEqual((self.dir / "out.conf").read_text(), "before\n")
                self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["out.conf", "t.conf"])

    def test_it_fills_a_name_with_a_digit_and_refuses_one_that_is_no_variable(self):
        rc, _, err = self.render("port @PORT2@\n", 'RENDER_VARS="$RENDER_VARS PORT2"; PORT2=8443;')
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.dir / "out.conf").read_text(), "port 8443\n")
        for bad in ("2PORT", "port", "A-B"):
            with self.subTest(name=bad):
                rc, _, err = self.render("x\n", f'RENDER_VARS="$RENDER_VARS {bad}";')
                self.assertEqual(rc, 1)
                self.assertIn(f"RENDER_VARS names '{bad}', not a variable", err)


class Watchdog(unittest.TestCase):
    """The installed llm-battery-watchdog.sh, rendered at a threshold, with pmset, logger and shutdown swapped for
    stubs."""
    AC = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4653155)\t{}%; charging; 0:40 remaining present: true\n"
    BATTERY = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=4653155)\t{}%; discharging; 1:02 remaining present: true\n"

    def shuts_down(self, batt, pct="15"):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            rc, _, err = sh(f'render "$SERVE/config/llm-battery-watchdog.sh" "{d}/w.sh" 700 {os.getuid()}:{os.getgid()}',
                            {"LLM_REPO": "/nonexistent", "LLM_BATTERY_SHUTDOWN_PCT": pct})
            self.assertEqual(rc, 0, err)
            (d / "batt").write_text(batt)
            stubs = {"/usr/bin/pmset": f'cat "{d}/batt"', "/usr/bin/logger": f'echo "$*" >> "{d}/logged"',
                     "/sbin/shutdown": f'echo "$*" >> "{d}/shut"'}
            text = (d / "w.sh").read_text()
            for cmd, body in stubs.items():
                stub = d / Path(cmd).name
                stub.write_text(f"#!/bin/sh\n{body}\n")
                stub.chmod(0o755)
                self.assertIn(cmd, text)
                text = text.replace(cmd, str(stub))
            self.assertNotIn("/sbin/shutdown", text)  # never the real one
            (d / "w.sh").write_text(text)
            r = subprocess.run(["sh", str(d / "w.sh")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            shut = (d / "shut").read_text() if (d / "shut").exists() else None
            if shut:
                self.assertEqual(shut, "-h now\n")
                self.assertIn("shutting down", (d / "logged").read_text())
            return bool(shut)

    def test_it_shuts_down_on_battery_at_the_threshold_or_below(self):
        for pct in (15, 9, 1):
            self.assertTrue(self.shuts_down(self.BATTERY.format(pct)), pct)

    def test_it_leaves_the_mac_on_above_the_threshold_on_mains_or_with_no_reading(self):
        for batt in (self.BATTERY.format(16), self.BATTERY.format(100), self.AC.format(5),
                     "Now drawing from 'Battery Power'\n"):
            self.assertFalse(self.shuts_down(batt), batt)

    def test_it_uses_the_threshold_the_settings_give(self):
        self.assertTrue(self.shuts_down(self.BATTERY.format(20), pct="20"))
        self.assertFalse(self.shuts_down(self.BATTERY.format(21), pct="20"))


class Settings(unittest.TestCase):
    """serve/ reads the machine's settings from the config.env of the model repo that holds it as deep-mountain/."""
    SUBMODULE = '[submodule "deep-mountain"]\n\tpath = deep-mountain\n\turl = https://example.com/deep-mountain.git\n'

    def layout(self, config=None, gitmodules=SUBMODULE, top="model"):
        """A model repo, top/, holding deep-mountain/serve/lib.sh, its .gitmodules and its config.env. With top="",
        a clone of its own: deep-mountain/ in a plain folder that may hold a .gitmodules and a config.env."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name) / top
        serve = top / "deep-mountain" / "serve"
        serve.mkdir(parents=True)
        shutil.copy(SERVE / "lib.sh", serve / "lib.sh")
        if gitmodules is not None:
            (top / ".gitmodules").write_text(gitmodules)
        if config is not None:
            (top / "config.env").write_text(config)
        return serve

    def settings(self, serve, env=None):
        return sh('printf "%s %s %s\\n" "$LLM_DISABLE_SLEEP" "$LLM_BATTERY_SHUTDOWN_PCT" "$LLM_TAG"', env or {}, serve)

    def test_the_model_repo_config_env_sets_them(self):
        rc, out, err = self.settings(self.layout(config="LLM_DISABLE_SLEEP=yes\nLLM_BATTERY_SHUTDOWN_PCT=20\n"))
        self.assertEqual((rc, out), (0, "yes 20 \n"), err)

    def test_without_config_env_the_defaults_apply(self):
        rc, out, err = self.settings(self.layout())
        self.assertEqual((rc, out), (0, "no 15 \n"), err)

    def test_a_model_repo_script_names_its_repo(self):
        other = self.layout(config="LLM_TAG=tag:a\n").parent.parent
        rc, out, err = self.settings(self.layout(config="LLM_TAG=tag:b\n"), {"LLM_REPO": str(other)})
        self.assertEqual((rc, out), (0, "no 15 tag:a\n"), err)

    def test_outside_a_model_repo_it_stops(self):
        """Run from a deep-mountain clone of its own, it would apply the defaults, or a stray config.env, to the
        machine. A clone is named deep-mountain/ too, so the folder above it has to declare it a submodule."""
        for case, gitmodules in (("no .gitmodules", None),
                                 ("another submodule", self.SUBMODULE.replace("= deep-mountain\n", "= deep-mountain-old\n"))):
            with self.subTest(case=case):
                rc, _, err = self.settings(self.layout(config="LLM_DISABLE_SLEEP=yes\n", gitmodules=gitmodules, top=""))
                self.assertEqual(rc, 1)
                self.assertIn("no model repo", err)


if __name__ == "__main__":
    unittest.main()
