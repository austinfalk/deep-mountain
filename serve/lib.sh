# shellcheck shell=sh disable=SC2034
#
# Shared by serve/'s scripts, and by a model repo's own scripts, which source
# it from the submodule. A caller sets SERVE, this folder, first:
#
#     SERVE=$(cd "$(dirname "$0")" && pwd)
#     . "$SERVE/lib.sh"
#
# The machine's settings are the model repo's config.env: LLM_REPO, which a
# model repo's script sets, or else the repo that holds this checkout as its
# deep-mountain/ submodule, as its .gitmodules says. A clone of its own, also
# named deep-mountain/ by default, has no such repo above it, and stops.
#
# A setup script is idempotent: a second run changes nothing and says so. It
# checks its own result before it reports success, and if it stops the
# endpoint it says so and prints how to recover.

: "${SERVE:?set SERVE before sourcing lib.sh}"

# --- output -----------------------------------------------------------------
# A terminal that went away, such as an SSH session dropped while tailscale.sh
# restarts the tailnet, must not stop a script halfway under set -e.
step() { printf '\n== %s\n' "$*" || :; }
ok()   { printf '  ok    %s\n' "$*" || :; }
info() { printf '        %s\n' "$*" || :; }
warn() { printf '  WARN  %s\n' "$*" >&2 || :; }
bad()  { printf '  FAIL  %s\n' "$*" >&2 || :; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# Pin the login generation before loading model configuration. The checker
# also rejects a stale generation inherited from an enclosing operation.
if [ "${DM_LOGIN_MUTATION:-}" = yes ]; then
	DM_LOGIN_GENERATION=$(/usr/bin/python3 -I "$SERVE/ownership.py") || die "cannot confirm login ownership"
	case "$DM_LOGIN_GENERATION" in
		legacy) ;;
		*[!0123456789abcdef]*) die "invalid login generation" ;;
		*) [ "${#DM_LOGIN_GENERATION}" = 32 ] || die "invalid login generation" ;;
	esac
	export DM_LOGIN_GENERATION
	readonly DM_LOGIN_GENERATION DM_LOGIN_MUTATION SERVE
fi

require_login() {
	[ -n "${DM_LOGIN_GENERATION:-}" ] || die "missing login generation"
	_generation=$(/usr/bin/python3 -I "$SERVE/ownership.py") && [ "$_generation" = "$DM_LOGIN_GENERATION" ] \
		|| die "cannot confirm the original login generation"
}

# --- the model repo -------------------------------------------------------------
if [ -z "${LLM_REPO:-}" ]; then
	LLM_REPO=$(cd "$SERVE/../.." && pwd)
	{ [ "$(cd "$LLM_REPO/deep-mountain/serve" 2>/dev/null && pwd)" = "$SERVE" ] \
		&& grep -Eq '^[[:space:]]*path[[:space:]]*=[[:space:]]*deep-mountain[[:space:]]*$' "$LLM_REPO/.gitmodules" 2>/dev/null; } \
		|| die "no model repo: run serve/ from a model repo that holds deep-mountain as a submodule (see serve/README.md)"
fi

# --- PATH -------------------------------------------------------------------
# sudo does not reliably carry Homebrew's bin directory, so set it explicitly.
BREW_PREFIX=
for _p in /opt/homebrew /usr/local; do
	if [ -x "$_p/bin/brew" ]; then BREW_PREFIX=$_p; break; fi
done
: "${BREW_PREFIX:=/opt/homebrew}"
PATH="$BREW_PREFIX/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

# --- configuration ------------------------------------------------------------
if [ -f "$LLM_REPO/config.env" ]; then
	# shellcheck source=/dev/null
	. "$LLM_REPO/config.env"
fi
: "${LLM_USER:=${SUDO_USER:-$(id -un)}}"
: "${LLM_TAG:=}"
: "${LLM_BATTERY_SHUTDOWN_PCT:=15}"
: "${LLM_DISABLE_SLEEP:=no}"
: "${LLM_HTTPS_PORT:=443}"

LLM_HOME=$(dscl . -read "/Users/$LLM_USER" NFSHomeDirectory 2>/dev/null | sed -n 's/^NFSHomeDirectory: //p')
LLM_UID=$(id -u "$LLM_USER" 2>/dev/null)

# Installed by tailscale.sh, at the paths Tailscale's own installer uses.
TAILSCALED=/usr/local/bin/tailscaled
L_TAILSCALED=com.tailscale.tailscaled
P_TAILSCALED=/Library/LaunchDaemons/$L_TAILSCALED.plist
L_BREW_TAILSCALED=sh.brew.tailscale
P_BREW_TAILSCALED=/Library/LaunchDaemons/$L_BREW_TAILSCALED.plist

# Installed by harden.sh. Services never point into a git checkout.
LLM_SBIN=/usr/local/sbin
LLM_ETC=/usr/local/etc/llm-server
LLM_LOGS=/Library/Logs/llm-server
L_WATCHDOG=com.llmserver.batterywatchdog
L_PF=com.llmserver.pf
P_WATCHDOG=/Library/LaunchDaemons/$L_WATCHDOG.plist
P_PF=/Library/LaunchDaemons/$L_PF.plist
# pf rules for Screen Sharing live in an anchor under com.apple/, which the
# stock /etc/pf.conf already evaluates.
PF_ANCHOR=com.apple/250.llm-server
SSHD_DROPIN=/etc/ssh/sshd_config.d/200-llm-server.conf

need_root() { [ "$(id -u)" = 0 ] || die "run with sudo: sudo sh $0"; }
need_user() { [ "$(id -u)" != 0 ] || die "run as your normal user, without sudo"; }

check_user() {
	[ "$LLM_USER" != root ] || die "LLM_USER resolved to root. Set LLM_USER to the serving account in config.env."
	[ -n "$LLM_HOME" ] && [ -d "$LLM_HOME" ] || die "no home directory found for user '$LLM_USER'"
}

# The executable of every tailscaled process, one per line.
tailscaled_paths() {
	for _p in $(pgrep -x tailscaled); do ps -o command= -p "$_p" | awk '{print $1}'; done | sort -u
}

# root_only PATH...: each is owned by root and writable by nobody else, so no
# other account can swap what root runs or reads from it.
root_only() {
	for _d in "$@"; do
		[ -e "$_d" ] || continue
		[ "$(stat -f %Su "$_d")" = root ] && [ -z "$(find "$_d" -maxdepth 0 \( -perm -020 -o -perm -002 \))" ] \
			|| return 1
	done
}

# --- machine facts ------------------------------------------------------------
is_laptop() { pmset -g batt 2>/dev/null | grep -q InternalBattery; }

# The machine's name on the tailnet.
endpoint_host() {
	tailscale status --json 2>/dev/null \
		| plutil -extract Self.DNSName raw -o - - 2>/dev/null | sed 's/\.$//'
}

# --- launchd ------------------------------------------------------------------
# `launchctl bootout` returns before the job is gone. An immediate `bootstrap`
# of the same label then fails with the unhelpful
# "Bootstrap failed: 5: Input/output error". So wait, then retry.
enable_login_job() {
	_overrides=$(launchctl print-disabled "gui/$LLM_UID") || die "cannot inspect launchd overrides"
	_state=$(printf '%s\n' "$_overrides" | awk -v label="\"$1\"" '$1 == label && $2 == "=>" { print $3 }')
	case "$_state" in
		enabled) return 0 ;;
		disabled|'') require_login; launchctl enable "gui/$LLM_UID/$1" ;;
		*) die "cannot determine whether $1 is enabled" ;;
	esac
}

job_loaded() {
	if launchctl print "$1" >/dev/null 2>&1; then return 0; else _job_status=$?; fi
	# Only launchd's service-not-found status establishes absence.
	if [ "$_job_status" != 113 ] && [ "${DM_LOGIN_MUTATION:-}" = yes ]; then
		die "cannot determine launchd state for $1 (exit $_job_status)"
	fi
	return 1
}

# Check every affected job before changing any of them. Each job can be
# present or absent, but an inspection error stops the whole operation.
check_jobs() {
	for _job in "$@"; do job_loaded "$_job" || :; done
}

stop_job() {  # domain/label
	require_login
	job_loaded "$1" || return 0
	require_login
	launchctl bootout "$1" || die "could not stop $1"
	_n=0
	while job_loaded "$1"; do
		[ "$_n" -lt 40 ] || die "$1 is still registered"
		sleep 0.5
		_n=$((_n + 1))
	done
	require_login
}

start_job() {  # domain label plist
	stop_job "$1/$2"
	_n=0
	while :; do
		if job_loaded "$1/$2"; then die "$1/$2 unexpectedly registered"; fi
		require_login
		if [ "$_n" -ge 5 ]; then
			launchctl bootstrap "$1" "$3" || return 1
			break
		fi
		if launchctl bootstrap "$1" "$3" 2>/dev/null; then break; fi
		_n=$((_n + 1)); sleep 2
	done
	require_login
	job_loaded "$1/$2"
}

# pf expands the port list into one rule per port, and drops nothing unless pf
# itself is enabled.
pf_loaded() {
	_r=$(pfctl -a "$PF_ANCHOR" -sr 2>/dev/null)
	printf '%s\n' "$_r" | grep -q 'block drop in quick proto tcp.*port = 5900$' \
		&& printf '%s\n' "$_r" | grep -q 'block drop in quick proto tcp.*port = 88$' \
		&& pfctl -s info 2>/dev/null | grep -q 'Status: Enabled'
}

json_value() { printf '%s' "$1" | plutil -extract "$2" raw -o - - 2>/dev/null || :; }

# --- the model server -----------------------------------------------------------
# One mlx-serve LaunchAgent in LLM_USER's login session serves the selected
# models. service.py renders it and owns its paths and names:
# service_paths sets them (MLX_SERVE_LABEL, LLM_PORT, KEY_FILE, ...).
service_paths() {
	_v=$(python3 "$SERVE/service.py" paths --home "$LLM_HOME") || die "python3 $SERVE/service.py paths failed"
	eval "$_v"
}
# A render can finish before an interrupted install gets to the health job.
# Compare with the last successfully loaded definition, even on a no-op render.
health_current() {
	cmp -s "$HEALTH_PLIST" "$SERVE_STATE/health-started.plist" && job_loaded "gui/$LLM_UID/$HEALTH_LABEL"
}

# server_current: whether the running server is what is installed now, with
# this key: install.sh saved the installed state at its last good start
# (service.py stamp), its command line is the plan's, and the key opens it. A
# run that stopped between render and restart, or a key made since the server
# started, shows here. After service_paths.
server_current() {
	_stamp=$(python3 "$SERVE/service.py" stamp --home "$LLM_HOME" 2>/dev/null) || return 1
	[ -n "$_stamp" ] && [ "$_stamp" = "$(cat "$SERVE_STARTED" 2>/dev/null)" ] || return 1
	server_ready
}
# Only send credentials to the planned job on its dedicated loopback socket.
server_ready() {
	job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL" || return 1
	_pid=$(launchctl print "gui/$LLM_UID/$MLX_SERVE_LABEL" 2>/dev/null | awk '$1 == "pid" {print $3; exit}')
	[ -n "$_pid" ] || return 1
	_facts=$(python3 "$SERVE/service.py" facts --home "$LLM_HOME") || return 1
	eval "$_facts"
	[ "$(ps -ww -o command= -p "$_pid")" = "$SERVE_COMMAND" ] || return 1
	_sockets=$(lsof -nP -a -p "$_pid" -iTCP -sTCP:LISTEN -Fn 2>/dev/null) || return 1
	[ "$(printf '%s\n' "$_sockets" | sed -n 's/^n//p')" = "$LLM_LISTENER" ] || return 1
	_models="http://$LLM_LISTENER/v1/models"
	[ "$(http_code "$_models")" = 401 ] || return 1
	if [ "${DM_LOGIN_MUTATION:-}" = yes ]; then require_login; fi
	[ "$(http_code "$_models" "$(key)")" = 200 ]
}
# The key is read here and handed to curl on stdin, never printed or put on a
# command line: any local account can read command lines with ps.
key() { head -1 "$KEY_FILE" 2>/dev/null; }
# curl_hdr HEADER CURL-ARGS...
curl_hdr() {
	# Reject quotes, backslashes and control characters in curl's config syntax.
	case $1 in *'"'*|*\\*|*[![:print:]]*) return 1 ;; esac
	printf 'header = "%s"\n' "$1" | { shift; curl -q --noproxy '*' -K - "$@"; }
}
# http_code URL [KEY]
http_code() {
	if [ -n "${2:-}" ]; then
		curl_hdr "Authorization: Bearer $2" -s -o /dev/null -m 20 -w '%{http_code}' "$1"
	else
		curl -q --noproxy '*' -s -o /dev/null -m 20 -w '%{http_code}' "$1"
	fi
}

# log_since_boot FILE: mlx-serve's log from its last start, which it opens
# with `mlx-serve VERSION (...)`. launchd appends across restarts, so a check
# on what this boot logged has to start there; a version is not always a
# number, so only its shape is matched. Returns 1, and nothing, when the log
# holds no start line, which an older boot's lines must not pass for.
log_since_boot() {
	_n=$(grep -nE '^mlx-serve [^ ]+ \(' "$1" 2>/dev/null | tail -1 | cut -d: -f1)
	[ -n "$_n" ] || return 1
	tail -n +"$_n" "$1"
}

# The tailnet URL clients reach the server at, from LLM_HTTPS_PORT.
endpoint_url() {
	_h=$(endpoint_host)
	[ -n "$_h" ] || return 1
	if [ "$LLM_HTTPS_PORT" = 443 ]; then
		printf 'https://%s' "$_h"
	else
		printf 'https://%s:%s' "$_h" "$LLM_HTTPS_PORT"
	fi
}
# serve_block URL: the lines of `tailscale serve status` for URL, which heads
# its own block, as `https://HOST` for port 443 and `https://HOST:PORT` for
# any other port.
serve_block() {
	tailscale serve status 2>/dev/null | awk -v url="$1" '/^https?:\/\// { on = ($1 == url) } on'
}
# serve_urls_to TARGET: every URL whose root `tailscale serve` proxies to
# TARGET, such as http://127.0.0.1:8000.
serve_urls_to() {
	_status=$(tailscale serve status 2>/dev/null) || return 1
	printf '%s\n' "$_status" \
		| awk -v t="$1" '/^https?:\/\// { url = $1 } $2 == "/" && $3 == "proxy" && $4 == t { print url }'
}
# url_port URL: the HTTPS port of a URL from serve_urls_to.
url_port() {
	case ${1##*:} in
		*[!0-9]* | '') printf 443 ;;
		*) printf '%s' "${1##*:}" ;;
	esac
}

# gpu_lock: take the machine's GPU lock, ~/.mlx-serve/window.lock, which a
# bench window, a build or anything that starts mlx-serve holds, until the
# script exits. Who holds it comes from deep-mountain/bench/lib.sh.
gpu_lock() {
	require_login
	H=$SERVE/../bench
	# shellcheck source=bench/lib.sh
	. "$H/lib.sh"
	LOCK=$LLM_HOME/.mlx-serve/window.lock
	mkdir -p "$LLM_HOME/.mlx-serve"
	mkdir "$LOCK" 2>/dev/null || die "another GPU job holds $LOCK: $(held_by)"
	trap 'rmdir "$LOCK" 2>/dev/null' EXIT
	trap 'exit 1' INT TERM HUP
	require_login
	info "took $LOCK"
}

# --- templates ----------------------------------------------------------------
# render TEMPLATE DEST MODE OWNER:GROUP
# Fills @NAME@ in the file TEMPLATE with $NAME, for each NAME in RENDER_VARS,
# an upper-case shell name such as LLM_PORT, and installs it atomically.
# Refuses to install anything with a placeholder left unfilled, and lints
# plists. A model repo's lib.sh adds its own names to RENDER_VARS.
RENDER_VARS=LLM_BATTERY_SHUTDOWN_PCT
render() {
	if [ "${DM_LOGIN_MUTATION:-}" = yes ]; then require_login; fi
	_src=$1 _dest=$2 _mode=$3 _owner=$4
	_tmp=$_dest.tmp.$$
	[ -f "$_src" ] || die "missing template $_src"
	set -- -e ''
	for _v in $RENDER_VARS; do
		case $_v in '' | [!A-Z_]* | *[!A-Z0-9_]*) die "RENDER_VARS names '$_v', not a variable" ;; esac
		_val=
		eval "_val=\$$_v"
		set -- "$@" -e "s|@$_v@|$_val|g"
	done
	( umask 077
	  sed "$@" "$_src" > "$_tmp" ) || die "could not render $_src"
	if grep -q '@[A-Z0-9_]*@' "$_tmp"; then
		_left=$(grep -o '@[A-Z0-9_]*@' "$_tmp" | head -1)
		rm -f "$_tmp"
		die "template $_src still contains $_left after rendering"
	fi
	if [ "${DM_LOGIN_MUTATION:-}" = yes ] && ! (require_login); then
		rm -f "$_tmp"
		exit 1
	fi
	if ! { chown "$_owner" "$_tmp" && chmod "$_mode" "$_tmp" && mv -f "$_tmp" "$_dest"; }; then
		rm -f "$_tmp"
		die "could not install $_dest"
	fi
	case $_dest in
		*.plist) plutil -lint "$_dest" >/dev/null || die "$_dest is not a valid plist" ;;
	esac
}
