#!/bin/sh
# Install the machine's software, then the model server: one mlx-serve
# LaunchAgent that serves the default and selected extras, behind the API key, on
# the tailnet. Run as your normal user, since Homebrew refuses root and
# mlx-serve runs in your login session, where macOS gives it the GPU. From the
# model repo's top level:
#
#     sh deep-mountain/serve/install.sh
#
# The first run, before the Mac is on the tailnet, installs the software and
# stops. Run it again after sudo sh deep-mountain/serve/tailscale.sh to start
# the server. Safe to re-run: the server restarts only when what it runs
# changed, and the endpoint is checked again.
set -eu
usage="usage: sh deep-mountain/serve/install.sh [--list-models | --choose | --models ID,... | --default-only | --all]"
case "$#:${1:-}" in
	0:|1:--list-models|1:--choose|1:--default-only|1:--all|2:--models) ;;
	1:--help|1:-h) printf '%s\n' "$usage"; exit 0 ;;
	*) printf '%s\n' "$usage" >&2; exit 2 ;;
esac
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_user
check_user
[ "$(id -un)" = "$LLM_USER" ] || die "run this as $LLM_USER (LLM_USER), who owns the server and its key"
if [ "${1:-}" = --list-models ]; then
	exec python3 "$SERVE/service.py" models --home "$LLM_HOME"
fi
command -v brew >/dev/null 2>&1 || die "Homebrew is not installed: https://brew.sh"

step "This machine"
# hw.optional.arm64, not uname: a shell under Rosetta reports x86_64.
[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || die "mlx-serve runs models on Apple Silicon's GPU; this Mac has none"
os=$(sw_vers -productVersion)
major=${os%%.*}; minor=$(printf '%s' "$os" | cut -d. -f2)
[ "$major" -gt 26 ] || { [ "$major" -eq 26 ] && [ "${minor:-0}" -ge 2 ]; } || die "mlx-serve needs macOS 26.2 or later; this Mac runs $os"
ok "$(sysctl -n machdep.cpu.brand_string 2>/dev/null), macOS $os"

step "Conflicts"
# This setup runs Homebrew's tailscaled. Tailscale documents that its own app
# variants conflict with each other; running an app beside tailscaled is not
# something this setup has tested.
if [ -d /Applications/Tailscale.app ]; then
	warn "the Tailscale app is installed. This setup runs Homebrew's tailscaled"
	warn "instead; running both is untested. Quit the app and remove it before deep-mountain/serve/tailscale.sh."
fi
ok "checked"

step "Packages"
# tailscale for the tailnet; cmake and webp, from upstream mlx-serve's
# Brewfile, for deep-mountain/bench/build.sh to build the engine.
for f in tailscale cmake webp; do
	brew list --formula "$f" >/dev/null 2>&1 || brew install "$f"
	ok "$(brew list --versions "$f")"
done
mkdir -p "$LLM_HOME/.mlx-serve"
# Models and builds are large and can be made again: keep them out of Time Machine.
tmutil addexclusion "$LLM_HOME/.mlx-serve" 2>/dev/null || true

EP=$(endpoint_url) || EP=
if [ -z "$EP" ]; then
	printf '\nNext: join the tailnet with\n    sudo sh deep-mountain/serve/tailscale.sh\nthen run this script again to start the server.\n'
	[ "$#" -eq 0 ] || info "No model selection saved yet. Repeat your options after joining."
	exit 0
fi
case $LLM_HTTPS_PORT in
	'' | *[!0-9]*) die "LLM_HTTPS_PORT is '$LLM_HTTPS_PORT', not a port number: fix it in config.env" ;;
esac
tailscale status --json | plutil -extract CertDomains.0 raw -o - - >/dev/null 2>&1 \
	|| die "HTTPS certificates are off for this tailnet: turn them on in the admin console's DNS page (README.md, step 1)"
service_paths

# Prompt before taking the GPU lock. Unattended first installs use the default.
# A normal rerun reads the last rendered selection under the lock.
if [ "${1:-}" = --choose ] || { [ "$#" -eq 0 ] && [ -t 0 ] && [ ! -e "$LAUNCH_JSON" ]; }; then
	ids=$(python3 "$SERVE/service.py" models --home "$LLM_HOME" --choose) || die "no model selection applied"
	set -- --models "$ids"
fi

step "API key"
if [ ! -s "$KEY_FILE" ]; then
	mkdir -p "$(dirname "$KEY_FILE")"
	# No newline after the key: a client that reads the file whole, such as
	# OpenCode, would send it.
	( umask 077; LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 48 >"$KEY_FILE" )
	ok "generated $KEY_FILE"
else
	ok "using existing $KEY_FILE"
fi
chmod 600 "$KEY_FILE"
key | grep -Eqx '[A-Za-z0-9]{32,}' \
	|| die "$KEY_FILE does not hold a key of 32+ letters and digits. Delete it and re-run to make a new one."

step "Server"
# Held until this script ends, so no bench window or build starts beside the
# restart and the load.
gpu_lock
changed=$(python3 "$SERVE/service.py" render --home "$LLM_HOME" --endpoint "$EP" "$@") \
	|| die "nothing was started: fix what is above, then re-run sh deep-mountain/serve/install.sh"
printf '%s\n' "$changed" | sed -n 's/^\([a-z]*\) \(.*\)/        \1: \2/p'
mkdir -p "$(dirname "$MLX_SERVE_LOG")"
# A job disabled with launchctl disable, as production is between studies,
# would not start.
launchctl enable "gui/$LLM_UID/$MLX_SERVE_LABEL"
launchctl enable "gui/$LLM_UID/$HEALTH_LABEL"
# mlx-serve reads the key, its packs and model-settings.json at start and at
# each load, so a change to any of them, or a new key, needs a restart.
if server_current; then
	ok "already running with these settings"
else
	if lsof -nP -iTCP:"$LLM_PORT" -sTCP:LISTEN >/dev/null 2>&1 && ! job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL"; then
		die "something else listens on port $LLM_PORT: $(lsof -nP -iTCP:"$LLM_PORT" -sTCP:LISTEN | awk 'NR == 2 {print $1, "pid", $2}'). Stop it, then re-run this script."
	fi
	job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL" && info "restarting with new settings: the endpoint is down until it is back"
	start_job "gui/$LLM_UID" "$MLX_SERVE_LABEL" "$MLX_SERVE_PLIST" \
		|| die "the server did not start, so the endpoint is down. Read $MLX_SERVE_LOG, fix the cause, then re-run sh deep-mountain/serve/install.sh"
	ok "started $MLX_SERVE_LABEL"
fi

info "waiting for the default model to load"
runs() { launchctl print "gui/$LLM_UID/$MLX_SERVE_LABEL" 2>/dev/null | awk '$1 == "runs" {print $3; exit}'; }
runs0=$(runs)
crash_looping() { [ "$(runs)" -ge $((${runs0:-1} + 2)) ]; }
# /health needs no key. It answers 503 while the model loads and 200 once
# mlx-serve can serve it.
n=0
until curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$LLM_PORT/health" 2>/dev/null | grep -qx 200; do
	n=$((n + 1))
	if [ $n -ge 120 ] || crash_looping || ! job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL"; then
		tail -15 "$MLX_SERVE_LOG" 2>/dev/null | sed 's/^/        log: /'
		die "the server did not come up, so the endpoint is down. Read $MLX_SERVE_LOG, fix the cause, then re-run sh deep-mountain/serve/install.sh"
	fi
	sleep 5
done
ok "ready"
# What it started with, so a later run that finds anything else restarts it.
python3 "$SERVE/service.py" stamp --home "$LLM_HOME" >"$SERVE_STARTED"

step "Health check"
if ! printf '%s\n' "$changed" | grep -q '^health ' && job_loaded "gui/$LLM_UID/$HEALTH_LABEL"; then
	ok "already running"
else
	start_job "gui/$LLM_UID" "$HEALTH_LABEL" "$HEALTH_PLIST" || die "the health check did not start: see $HEALTH_LOG"
	ok "every minute, it restarts $MLX_SERVE_LABEL if mlx-serve reports a lost GPU context"
fi

step "Tailnet HTTPS"
# As the Tailscale operator (deep-mountain/serve/tailscale.sh), no sudo needed.
# Serve configures each HTTPS port separately, so after LLM_HTTPS_PORT changes,
# the old port would keep serving the endpoint, and keep it from anything else.
tailscale serve --bg --https="$LLM_HTTPS_PORT" "$LLM_PORT" >/dev/null
if serve_block "$EP" | grep -q " proxy http://127.0.0.1:$LLM_PORT\$"; then
	ok "tailscale serve: $EP -> 127.0.0.1:$LLM_PORT"
else
	die "tailscale serve did not take. See: tailscale serve status"
fi
for url in $(serve_urls_to "http://127.0.0.1:$LLM_PORT"); do
	[ "$url" != "$EP" ] || continue
	tailscale serve --https="$(url_port "$url")" off >/dev/null \
		|| die "could not stop serving the endpoint at $url as well: run 'tailscale serve --https=$(url_port "$url") off'"
	ok "no longer served at $url"
done

step "Checking"
# tailscale serve connects from loopback, which mlx-serve exempts from the key
# unless --api-key-strict is on. The 401 shows that it is.
code=$(http_code "$EP/v1/models" "$(key)" || :)
unauth=$(http_code "$EP/v1/models" || :)
if [ "$code" = 200 ]; then ok "with the key    -> 200"; else bad "with the key    -> $code (want 200)"; fi
if [ "$unauth" = 401 ]; then ok "without the key -> 401"; else bad "without the key -> $unauth (want 401)"; fi
[ "$code" = 200 ] && [ "$unauth" = 401 ] \
	|| die "the endpoint is not healthy. See: $MLX_SERVE_LOG"

facts=$(python3 "$SERVE/service.py" facts --home "$LLM_HOME") || die "no plan recorded: re-run this script"
eval "$facts"
printf '\nEndpoint: %s/v1\nModels:   %s (default %s)\nKey:      %s\nClients:  %s (deep-mountain/serve/clients.md)\n\nNext:\n' \
	"$EP" "$SERVE_IDS" "$SERVE_DEFAULT" "$KEY_FILE" "$CLIENTS_DIR"
if [ -f "$SSHD_DROPIN" ] || launchctl print "system/$L_PF" >/dev/null 2>&1; then
	printf '    sudo sh deep-mountain/serve/verify.sh\n'
else
	printf '    sudo sh deep-mountain/serve/harden.sh\n'
fi
