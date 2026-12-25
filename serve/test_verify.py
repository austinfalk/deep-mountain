#!/usr/bin/env python3
"""Exercise verify.sh in a temporary checkout without sudo, a Mac, a key or a server."""
import json, shutil, socket, subprocess, tempfile, unittest
from pathlib import Path

VERIFY = Path(__file__).with_name("verify.sh")

# Record boundary crossings, including those inside command substitutions. Only the
# opt-in path should ever send a completion request, even when more than one model runs.
LIB = r"""
echo library >>events
LLM_HTTPS_PORT=443 LLM_UID=501 LLM_USER=fixture LLM_HOME=$PWD LLM_PORT=1234
MLX_SERVE_LABEL=server HEALTH_LABEL=health KEY_FILE=key MLX_SERVE_PLIST=agent
SERVE_STARTED=started SANDBOX_EXEC=sandbox SANDBOX_PROFILE=profile
TAILSCALED=daemon P_BREW_TAILSCALED=absent L_TAILSCALED=label P_TAILSCALED=daemon.plist
step() { :; }
info() { echo "$*"; }
warn() { echo "$*" >&2; }
ok() { :; }
bad() { echo "$*" >&2; }
die() { bad "$*"; exit 1; }
check_user() { :; }
sudo() { echo sudo >>events; exit 1; }
service_paths() { echo paths >>events; }
key() { echo key >>events; echo fixture; }
endpoint_url() { echo https://fixture.invalid; }
serve_block() {
    echo "$(endpoint_url) (tailnet only)"
    echo "|-- ${MOUNT:-/} proxy http://$LOOPBACK:$LLM_PORT"
    if [ -n "${OTHER:-}" ]; then echo "|-- /v1 proxy http://$LOOPBACK:1235"; fi
}
serve_urls_to() { endpoint_url; }
job_loaded() { return 0; }
health_current() { return 0; }
launchctl() { echo 'pid = 123'; }
ps() { case "$*" in *user=*) echo fixture ;; *) echo serve ;; esac; }
stat() { case "$*" in *profile*) echo -rw-r--r--:fixture ;; *) echo -rw-------:fixture ;; esac; }
lsof() { echo header; echo "a b c d e f g h $LOOPBACK:$LLM_PORT"; }
build() { echo 'mlx-serve 1'; }
python3() {
    case "$2" in
        facts) echo 'SERVE_IDS="first extra"; SERVE_DEFAULT=first; SERVE_BUILD=build; SERVE_VERSION=1; SERVE_COMMAND=serve; SERVE_LISTED=both' ;;
        stamp) echo current ;;
        sandboxed) echo 'sandboxed=1 network-outbound=1' ;;
        listed) echo both ;;
    esac
}
plutil() {
    case "$2" in
        *.4) echo sandbox ;; *.5) echo -f ;; *.6) echo profile ;; *.7) echo build ;;
        choices.*) cat ;;
    esac
}
sandbox() { case "$*" in *true) return 0 ;; */v1/models) echo 401 ;; *) return 1 ;; esac; }
curl() { echo '{"status":"ok"}'; }
http_code() { if [ "${2:-}" = fixture ]; then echo 200; else echo 401; fi; }
curl_hdr() {
    case "$*" in
        */chat/completions) while [ "$1" != -d ]; do shift; done; echo "$2" >>requests; echo 6 ;;
        *'X-Api-Key: fixture'*) echo 200 ;;
        *) echo 401 ;;
    esac
}
tailscaled_paths() { echo daemon; }
root_only() { return 0; }
cmp() { return 0; }
fdesetup() { echo 'FileVault is On'; }
is_laptop() { return 1; }
"""


class Verify(unittest.TestCase):
    def verify(self, *args, uid=501, fault=""):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name in "awk cat grep sed sort tr".split():
                (d / name).symlink_to(shutil.which(name))
            # A privileged run must not even consult dirname from PATH.
            (d / "dirname").write_text('#!/bin/sh\necho dirname >>events\necho .\n')
            (d / "dirname").chmod(0o755)
            (d / "lib.sh").write_text(LIB + fault)
            (d / "check_client.py").write_text(
                'import sys\nassert sys.flags.ignore_environment and sys.flags.no_user_site\n'
                'with open("events", "a") as out: print(*sys.argv[1:], file=out)\n')
            (d / "started").write_text("current")
            (d / "events").touch()
            (d / "requests").touch()
            (d / "verify.sh").write_text(VERIFY.read_text().replace("/usr/bin/id -u", f"echo {uid}"))
            env = {"PATH": tmp, "HOME": tmp, "LOOPBACK": socket.inet_ntoa(socket.INADDR_LOOPBACK.to_bytes(4, "big"))}
            result = subprocess.run(["/bin/sh", "verify.sh", *args], cwd=tmp, env=env, capture_output=True,
                                    text=True, timeout=5)
            events = (d / "events").read_text().splitlines()
            requests = (d / "requests").read_text().splitlines()
            self.assertNotIn("sudo", events)
            return result.returncode, result.stdout + result.stderr, events, [json.loads(r)["model"] for r in requests]

    def test_root_stops_before_path_or_checkout_code(self):
        rc, out, events, _ = self.verify(uid=0)
        self.assertNotEqual(rc, 0)
        self.assertIn("without sudo", out)
        self.assertEqual(events, [])

    def test_wrong_user_stops_before_service_paths_or_key(self):
        rc, _, events, _ = self.verify(uid=502)
        self.assertNotEqual(rc, 0)
        self.assertIn("library", events)
        self.assertNotIn("paths", events)
        self.assertNotIn("key", events)

    def test_client_login_never_reads_the_service_key(self):
        for mode in ("local", "https"):
            rc, out, events, requests = self.verify("--client", mode, "spec", "client", uid=502)
            self.assertEqual(rc, 0, out)
            self.assertEqual(events, ["dirname", "library", f"{mode} spec client 443"])
            self.assertEqual(requests, [])

    def test_invalid_arguments_never_trigger_inference(self):
        for args in [("--unknown",), ("--inference", "extra")]:
            with self.subTest(args=args):
                rc, out, events, requests = self.verify(*args)
                self.assertEqual(rc, 2, out)
                self.assertIn("--inference", out)
                self.assertNotIn("key", events)
                self.assertEqual(requests, [])

    def test_unverified_route_stops_before_sending_credentials(self):
        for fault in ('serve_block() { echo "Funnel on"; echo "|-- / proxy http://$LOOPBACK:$LLM_PORT"; }',
                      'serve_block() { echo "(tailnet only)"; }',
                      'MOUNT=/other', 'OTHER=yes', 'serve_urls_to() { :; }'):
            with self.subTest(fault=fault):
                rc, _, events, requests = self.verify("--inference", fault=fault)
                self.assertNotEqual(rc, 0)
                self.assertNotIn("key", events)
                self.assertEqual(requests, [])

    def test_routine_checks_skip_prompts_and_report_scope(self):
        rc, out, events, requests = self.verify()
        self.assertEqual(rc, 0, out)
        self.assertIn("key", events)
        self.assertEqual(requests, [])
        self.assertIn("Inference skipped", out)
        self.assertIn("Host verification incomplete", out)

    def test_inference_asks_each_model_default_last(self):
        rc, out, _, requests = self.verify("--inference")
        self.assertEqual(rc, 0, out)
        self.assertEqual(requests, ["extra", "first"])
        self.assertNotIn("Inference skipped", out)
        self.assertIn("Host verification incomplete", out)

    def test_failed_service_checks_stop_before_key_access(self):
        for fault in ("echo stale >started", "job_loaded() { return 1; }", "lsof() { :; }",
                      "lsof() { echo header; echo 'a b c d e f g h *:1234'; }"):
            with self.subTest(fault=fault):
                rc, _, events, requests = self.verify("--inference", fault=fault)
                self.assertNotEqual(rc, 0)
                self.assertNotIn("key", events)
                self.assertEqual(requests, [])

    def test_failed_health_prevents_inference(self):
        rc, out, _, requests = self.verify("--inference", fault="curl() { echo unavailable; }")
        self.assertNotEqual(rc, 0)
        self.assertIn("Inference skipped", out)
        self.assertEqual(requests, [])


if __name__ == "__main__":
    unittest.main()
