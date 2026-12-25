#!/bin/sh
# Remove the model server that install.sh installed, then what harden.sh
# installed. From the model repo's top level:
#
#     sudo sh deep-mountain/serve/uninstall.sh
#
# Deliberately leaves the models, the builds, the API key, the served links,
# model-settings.json, the client configs, the logs, the packages,
# tailscaled, the tailnet membership, the power settings and FileVault. The
# list is printed at the end.
set -eu
SERVE=$(cd "$(dirname "$0")" && pwd)
DM_LOGIN_MUTATION=yes
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user

service_paths
check_jobs "gui/$LLM_UID/$HEALTH_LABEL" "gui/$LLM_UID/$MLX_SERVE_LABEL" "system/$L_WATCHDOG" "system/$L_PF"

step "Model server"
# An HTTPS off operation removes the entire port. Only withdraw the one
# configured mapping, and stop if any other listener or handler is present.
route_state() {
    _routes=$(tailscale serve status --json) || return 1
    _host=$(endpoint_host) || return 1
    printf '%s' "$_routes" | /usr/bin/python3 -I -c '
import json, re, sys
def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        sys.exit(1)
    return dict(pairs)
try:
    config = json.load(sys.stdin, object_pairs_hook=unique)
except ValueError:
    sys.exit(1)
host, port, backend = sys.argv[1:]
if config == {}:
    print("absent")
    sys.exit(0)
if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
    sys.exit(1)
proxy = {"Proxy": "http://127.0.0.1:" + backend}
expected = {"TCP": {port: {"HTTPS": True}}, "Web": {host + ":" + port: {"Handlers": {"/": proxy}}}}
if config != expected or config["TCP"][port]["HTTPS"] is not True:
    sys.exit(1)
print("dedicated")
' "$_host" "$LLM_HTTPS_PORT" "$LLM_PORT"
}
route=$(route_state) || die "cannot confirm a dedicated Serve route. Check tailscale serve status"
case "$route" in
    dedicated)
        require_login
        tailscale serve --https="$LLM_HTTPS_PORT" off >/dev/null || die "could not stop the Serve route"
        ok "withdrew the configured Serve route" ;;
    absent) ;;
    *) die "unknown Serve route state" ;;
esac
route=$(route_state) && [ "$route" = absent ] || die "cannot verify Serve route removal"
# The health check first, so it cannot restart the server as it goes.
stop_job "gui/$LLM_UID/$HEALTH_LABEL"
stop_job "gui/$LLM_UID/$MLX_SERVE_LABEL"
require_login
rm -f "$HEALTH_PLIST" "$MLX_SERVE_PLIST" "$HEALTH_SH" "$SERVE_STATE/ownership.py" "$SERVE_STATE/health-started.plist" "$SANDBOX_PROFILE" "$SERVE_STARTED"
ok "$MLX_SERVE_LABEL and $HEALTH_LABEL removed"

step "Hardening"
stop_job "system/$L_WATCHDOG"
stop_job "system/$L_PF"
require_login
rm -f "$P_WATCHDOG" "$P_PF" "$LLM_SBIN/llm-battery-watchdog.sh"
require_login
rm -rf "$LLM_ETC"
ok "battery watchdog and firewall jobs"
# Only this anchor's rules: pf itself stays as macOS left it.
require_login
if pfctl -a "$PF_ANCHOR" -F rules 2>/dev/null; then
	ok "firewall rules (Screen Sharing, if on, is reachable from every network again)"
else
	warn "could not flush pf anchor $PF_ANCHOR: run 'sudo pfctl -a $PF_ANCHOR -F rules'"
fi

DROPIN=$SSHD_DROPIN
# Set aside outside sshd_config.d: sshd_config includes every file in it, so a
# renamed copy there would still be read by the check below.
ASIDE=/etc/ssh/200-llm-server.conf.removed
if [ -f "$DROPIN" ]; then
	require_login
	mv "$DROPIN" "$ASIDE"
	if /usr/sbin/sshd -t; then
		rm -f "$ASIDE"
		ok "SSH hardening (passwords are allowed again, per macOS defaults)"
	else
		mv "$ASIDE" "$DROPIN"
		warn "sshd rejected its config without the drop-in; left it in place"
	fi
fi

cat <<LEFT

== Left in place by serve/, on purpose
  models, builds   $LLM_HOME/.mlx-serve/models, $LLM_HOME/.mlx-serve/builds
  API key          $KEY_FILE
  served packs     $SERVED_DIR   (links, and their settings in $MODEL_SETTINGS)
  plan, clients    $LAUNCH_JSON, $CLIENTS_DIR
  logs             $LLM_LOGS, $(dirname "$MLX_SERVE_LOG")
  packages         sudo $TAILSCALED uninstall-system-daemon, then brew uninstall tailscale cmake webp
  tailnet          sudo tailscale logout
  power settings   pmset -g custom   (these are ordinary macOS settings)
  FileVault        left as it is
LEFT
