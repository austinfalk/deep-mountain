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

# --- the model repo -------------------------------------------------------------
if [ -z "${LLM_REPO:-}" ]; then
	LLM_REPO=$(cd "$SERVE/../.." && pwd)
	{ [ "$(cd "$LLM_REPO/deep-mountain/serve" 2>/dev/null && pwd)" = "$SERVE" ] \
		&& grep -Eq '^[[:space:]]*path[[:space:]]*=[[:space:]]*deep-mountain[[:space:]]*$' "$LLM_REPO/.gitmodules" 2>/dev/null; } \
		|| die "no model repo: run serve/ from a model repo that holds deep-mountain as a submodule, as sudo sh deep-mountain/serve/$(basename "$0")"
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
	[ "$LLM_USER" != root ] || die "LLM_USER resolved to root. Run via sudo from your own account, or set LLM_USER in config.env."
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
job_loaded() { launchctl print "$1" >/dev/null 2>&1; }

stop_job() {  # domain/label
	launchctl bootout "$1" 2>/dev/null
	_n=0
	while job_loaded "$1" && [ $_n -lt 40 ]; do sleep 0.5; _n=$((_n + 1)); done
}

start_job() {  # domain label plist
	stop_job "$1/$2"
	_n=0
	while [ $_n -lt 5 ]; do
		launchctl bootstrap "$1" "$3" 2>/dev/null && return 0
		_n=$((_n + 1)); sleep 2
	done
	launchctl bootstrap "$1" "$3"   # once more, unmuted, to show the error
	return 1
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

# --- templates ----------------------------------------------------------------
# render TEMPLATE DEST MODE OWNER:GROUP
# Fills @NAME@ in the file TEMPLATE with $NAME, for each NAME in RENDER_VARS,
# an upper-case shell name such as LLM_PORT, and installs it atomically.
# Refuses to install anything with a placeholder left unfilled, and lints
# plists. A model repo's lib.sh adds its own names to RENDER_VARS.
RENDER_VARS=LLM_BATTERY_SHUTDOWN_PCT
render() {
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
	if ! { chown "$_owner" "$_tmp" && chmod "$_mode" "$_tmp" && mv -f "$_tmp" "$_dest"; }; then
		rm -f "$_tmp"
		die "could not install $_dest"
	fi
	case $_dest in
		*.plist) plutil -lint "$_dest" >/dev/null || die "$_dest is not a valid plist" ;;
	esac
}
