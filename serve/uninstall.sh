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
set -u
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user

service_paths

step "Model server"
for url in $(serve_urls_to "http://127.0.0.1:$LLM_PORT"); do
	if tailscale serve --https="$(url_port "$url")" off >/dev/null 2>&1; then
		ok "tailscale serve off for $url"
	else
		warn "could not stop tailscale serve: run 'tailscale serve --https=$(url_port "$url") off'"
	fi
done
# The health check first, so it cannot restart the server as it goes.
stop_job "gui/$LLM_UID/$HEALTH_LABEL"
stop_job "gui/$LLM_UID/$MLX_SERVE_LABEL"
rm -f "$HEALTH_PLIST" "$MLX_SERVE_PLIST" "$HEALTH_SH" "$SANDBOX_PROFILE" "$SERVE_STARTED"
ok "$MLX_SERVE_LABEL and $HEALTH_LABEL removed"

step "Hardening"
stop_job "system/$L_WATCHDOG"
stop_job "system/$L_PF"
rm -f "$P_WATCHDOG" "$P_PF" "$LLM_SBIN/llm-battery-watchdog.sh"
rm -rf "$LLM_ETC"
ok "battery watchdog and firewall jobs"
# Only this anchor's rules: pf itself stays as macOS left it.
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
