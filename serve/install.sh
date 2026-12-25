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
# changed. An administrator publishes the local server separately.
set +x
set -eu
usage="usage: sh deep-mountain/serve/install.sh [--list-models | --choose | --models ID,... | --default-only | --all]"
case "$#:${1:-}" in
	0:|1:--list-models|1:--choose|1:--default-only|1:--all|2:--models) ;;
	1:--help|1:-h) printf '%s\n' "$usage"; exit 0 ;;
	*) printf '%s\n' "$usage" >&2; exit 2 ;;
esac
# Refuse elevation before using PATH or loading the checkout.
install_uid=$(/usr/bin/id -u) || exit 1
if [ "$install_uid" = 0 ]; then
	echo "Run install.sh as the serving user, without sudo." >&2
	exit 1
fi
readonly install_uid
SERVE=$(cd "$(dirname "$0")" && pwd)
DM_LOGIN_MUTATION=yes
if [ "${1:-}" = --list-models ]; then DM_LOGIN_MUTATION=no; fi
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
check_user
[ "$install_uid" = "$LLM_UID" ] || die "run this as $LLM_USER (LLM_USER), who owns the server and its key"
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
	if ! brew list --formula "$f" >/dev/null 2>&1; then
		require_login
		brew install "$f"
	fi
	ok "$(brew list --versions "$f")"
done
require_login
mkdir -p "$LLM_HOME/.mlx-serve"
# Models and builds are large and can be made again: keep them out of Time Machine.
require_login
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

# Serialize key creation and restart with builds and bench windows.
gpu_lock
check_jobs "gui/$LLM_UID/$MLX_SERVE_LABEL" "gui/$LLM_UID/$HEALTH_LABEL"
step "API key"
if [ ! -s "$KEY_FILE" ]; then
	require_login
	mkdir -p "$(dirname "$KEY_FILE")"
	# No newline after the key: a client that reads the file whole, such as
	# OpenCode, would send it.
	require_login
	( umask 077; LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 48 >"$KEY_FILE" )
	ok "generated $KEY_FILE"
else
	ok "using existing $KEY_FILE"
fi
require_login
chmod 600 "$KEY_FILE"
key | grep -Eqx '[A-Za-z0-9]{32,}' \
	|| die "$KEY_FILE does not hold a key of 32+ letters and digits. Delete it and re-run to make a new one."

step "Server"
require_login
changed=$(python3 "$SERVE/service.py" render --home "$LLM_HOME" --endpoint "$EP" "$@") \
	|| die "nothing was started: fix what is above, then re-run sh deep-mountain/serve/install.sh"
printf '%s\n' "$changed" | sed -n 's/^\([a-z]*\) \(.*\)/        \1: \2/p'
require_login
mkdir -p "$(dirname "$MLX_SERVE_LOG")"
# A job disabled with launchctl disable, as production is between studies,
# would not start.
enable_login_job "$MLX_SERVE_LABEL"
enable_login_job "$HEALTH_LABEL"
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
runs() {
	_detail=$(launchctl print "gui/$LLM_UID/$MLX_SERVE_LABEL") || return 1
	printf '%s\n' "$_detail" | awk '$1 == "runs" {print $3; exit}'
}
runs0=$(runs) || die "cannot inspect the server after launch"
crash_looping() {
	_now=$(runs) || die "cannot inspect the server during startup"
	[ "${_now:-0}" -ge $((${runs0:-1} + 2)) ]
}
# /health needs no key. It answers 503 while the model loads and 200 once
# mlx-serve can serve it.
n=0
until curl -q --noproxy '*' -s -o /dev/null -m 5 -w '%{http_code}' "http://$LLM_LISTENER/health" 2>/dev/null | grep -qx 200; do
	n=$((n + 1))
	if [ $n -ge 120 ] || crash_looping || ! job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL"; then
		tail -15 "$MLX_SERVE_LOG" 2>/dev/null | sed 's/^/        log: /'
		die "the server did not come up, so the endpoint is down. Read $MLX_SERVE_LOG, fix the cause, then re-run sh deep-mountain/serve/install.sh"
	fi
	sleep 5
done
ok "ready"
# Record the start only after checking the job, listener and authentication.
require_login
server_ready || die "check the running plan, local listener and API key before publishing. See $MLX_SERVE_LOG"
ok "local model listing returns 401 without the key and 200 with it"
require_login
python3 "$SERVE/service.py" stamp --home "$LLM_HOME" >"$SERVE_STARTED"

step "Health check"
if health_current; then
	ok "already running"
else
	start_job "gui/$LLM_UID" "$HEALTH_LABEL" "$HEALTH_PLIST" || die "the health check did not start: see $HEALTH_LOG"
	require_login
	cp "$HEALTH_PLIST" "$SERVE_STATE/health-started.plist"
	ok "every minute, it restarts $MLX_SERVE_LABEL if mlx-serve reports a lost GPU context"
fi

facts=$(python3 "$SERVE/service.py" facts --home "$LLM_HOME") || die "no plan recorded: re-run this script"
eval "$facts"
printf '\nConfigured client URL (unverified): %s/v1\nModels:   %s (default %s)\nKey:      %s\nClients:  %s (deep-mountain/serve/clients.md)\n\nNext:\n' \
	"$EP" "$SERVE_IDS" "$SERVE_DEFAULT" "$KEY_FILE" "$CLIENTS_DIR"
if [ ! -f "$SSHD_DROPIN" ] && ! launchctl print "system/$L_PF" >/dev/null 2>&1; then
	printf '    Prepare access and harden the Mac (serve/README.md, step 6).\n'
fi
printf '    Have an administrator check or publish the route (serve/README.md, step 7).\n'
printf '    Run sh deep-mountain/serve/verify.sh before connecting clients.\n'
