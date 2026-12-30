#!/bin/sh
# A measuring window: take the machine's GPU lock, stop the production server
# if it runs, and run each step in turn on the bench's port. A step that fails
# stops the window. Production starts again when the window ends, if this
# window stopped it, unless --keep-down.
#
#   sh ../../bench/window.sh NAME STEP...              in this shell
#   sh ../../bench/window.sh --detach NAME STEP...     as a launchd job, so it
#                                                              survives the terminal closing
#   sh ../../bench/window.sh --keep-down NAME STEP...  and leave production stopped
#                                                              at the end, for a study that
#                                                              needs its memory
#
# Run it from the model repo's top level. A STEP is a config (a speed run),
# CMD:CONFIG with CMD a step bench.py knows (warm, gates, kld, instrument, ...),
# grow:CONFIG:TARGET[:restart], or a step that takes no config (probe, kldref).
# bench.py check checks every step before anything stops; a path resolves
# against the folder you call from first. Example, a warm-up and a candidate
# between controls:
#
#   sh ../../bench/window.sh --detach kv4 warm:bench/configs/control.json \
#       bench/configs/control.json kv4.json bench/configs/control.json kv4.json
#
# It refuses to start from a checkout in a temporary folder, or when the model
# repo or this harness's checkout has uncommitted changes or is at a commit no
# origin branch holds (for the model repo, deep-mountain at another commit than
# it records counts): every row must name commits anyone can fetch. A commit an
# origin branch holds but origin/main does not -- a pull request's -- runs, and
# its rows carry prov.repo_ref; a squash merge plus a deleted branch makes such
# a commit unfetchable, so those rows are evidence for the merge decision and
# not for a noise series. Results and logs go to the results home
# (python3 ../../bench/bench.py where); the log is logs/window-NAME.log
# there.
#
# --detach refuses while the lock is held or the window's launchd job
# (com.llmserver.bench-window-SERIES, SERIES the recipe's bench.series) still
# runs. A failed shutdown or unverified restore keeps the lock for inspection.
# See bench/README.md for recovery. Only a completed cleanup can print WINDOW_DONE.
caller=$(pwd)
H=$(cd "$(dirname "$0")" && pwd) || exit 1
# shellcheck source=bench/lib.sh
. "$H/lib.sh"

detach=no
keep_down=no
while :; do
	case ${1:-} in
	--detach) detach=yes; shift ;;
	--keep-down) keep_down=yes; shift ;;
	*) break ;;
	esac
done
if [ $# -lt 2 ]; then
	echo "usage: sh ../../bench/window.sh [--detach] [--keep-down] NAME STEP..."
	exit 2
fi
name=$1
shift

R=$(model_repo) || {
	echo "window not started: $NO_REPO"
	exit 1
}
# Every bench.py this window starts, and the detached job, reads this repo.
export DEEP_MOUNTAIN_REPO="$R"
# in_temp DIR: whether DIR lies in a folder the system clears.
in_temp() {
	_p=$(cd "$1" && pwd -P) || return 1
	_t=$(cd "${TMPDIR:-/tmp}" 2>/dev/null && pwd -P) || _t=/tmp
	case $_p/ in
	/tmp/* | /private/tmp/* | /var/folders/* | /private/var/folders/* | "${_t%/}"/*) return 0 ;;
	esac
	return 1
}
for d in "$R" "$H"; do
	if in_temp "$d"; then
		echo "window not started: $d is in a temporary folder, which the system clears; run it from a checkout that stays"
		exit 1
	fi
done
# committed DIR WHAT: DIR's checkout is at a commit one of its origin refs
# holds, with nothing uncommitted. A branch counts, not only origin/main, so a
# window can measure a change before it merges; every row records which ref it
# came from (bench.py's repo_ref and harness_ref), so rows off main can be told
# apart. A submodule's own changes are its checkout's to report, so the model
# repo counts only deep-mountain at another commit than it records: what
# bench.py marks repo_dirty in a row.
committed() {
	if ! git -C "$1" rev-parse --verify -q HEAD >/dev/null 2>&1; then
		echo "window not started: $2 is not a git checkout with a commit"
		exit 1
	fi
	if ! git -C "$1" diff --quiet --ignore-submodules=dirty HEAD 2>/dev/null; then
		echo "window not started: $2 has uncommitted changes, so its rows would name a commit that did not run; commit or stash them"
		exit 1
	fi
	# Best effort: with no reachable origin the refs already fetched decide, which
	# still refuses a commit that was never pushed. --prune drops a branch deleted
	# on origin, whose stale tracking ref would otherwise vouch for its commit. The
	# prompt and timeout settings keep an unreachable or credential-less remote from
	# hanging a window that has already said it started.
	GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=10' \
		git -C "$1" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=20 fetch -q --prune origin 2>/dev/null || :
	# Only origin, and only its branches: ref_of records the same ref, and a commit
	# held by a fork or by a tag alone is one the next reader cannot fetch by name.
	if [ -z "$(git -C "$1" for-each-ref --contains HEAD refs/remotes/origin 2>/dev/null)" ]; then
		echo "window not started: $2 is at commit $(git -C "$1" rev-parse --short HEAD 2>/dev/null), which no origin branch holds; push it, or git fetch"
		exit 1
	fi
}
# Before any work: a window started under another's lock would run its fetches
# and checks beside that window's scored rows, then fail at the lock anyway.
if [ -d "$LOCK" ]; then
	echo "window $name not started: another GPU job holds $LOCK: $(held_by)"
	exit 1
fi
# Bind even a queued window to the login generation that submitted it.
# A later handoff must never let an old window stop or restart production.
login_owner() {
	_generation=$(/usr/bin/python3 -I "$H/../serve/ownership.py") || return 1
	case "$_generation" in
	legacy) ;;
	*[!0123456789abcdef]*) echo "invalid login generation" >&2; return 1 ;;
	*) [ "${#_generation}" = 32 ] || { echo "invalid login generation" >&2; return 1; } ;;
	esac
	[ "${DM_LOGIN_GENERATION-$_generation}" = "$_generation" ] || { echo "stale login generation" >&2; return 1; }
}
login_owner || {
	echo "A window requires login ownership. Draining the automatic service will not enable it." >&2
	exit 1
}
export DM_LOGIN_GENERATION="$_generation"
readonly DM_LOGIN_GENERATION
committed "$H" "the harness checkout ($H)"
if [ "$(git -C "$R" rev-parse --show-toplevel)" != "$(git -C "$H" rev-parse --show-toplevel)" ]; then
	committed "$R" "the model repo ($R)"
fi
cd "$R" || exit 1
out=$(python3 "$H/bench.py" where) || {
	echo "window $name not started: nothing stopped"
	exit 1
}
steps=$(python3 "$H/bench.py" check --from "$caller" "$@") || {
	echo "window $name not started: nothing stopped"
	exit 1
}
mkdir -p "$out/logs" # after check, which refuses steps in a model repo whose own bench/out is not yet migrated
# Every bench.py this window runs, its release's stop included, uses the
# results home and model repo found now, even if recipe.json changes meanwhile.
export BENCH_OUT="$out" DEEP_MOUNTAIN_REPO="$R"
nl='
'
set -f
IFS=$nl
# shellcheck disable=SC2086 # one resolved step a line
set -- $steps
unset IFS
set +f

if [ $detach = yes ]; then
	# One job a series, so a detached window of one model never boots out another's.
	series=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["bench"]["series"])' "$R/recipe.json") || exit 1
	L=com.llmserver.bench-window-$series
	P=$out/logs/$L.plist
	J=gui/$(id -u)/$L
	# Booting out a running window would leave its step server and the lock
	# behind; a finished one stays loaded and is booted out to load anew.
	job=$(launchctl print "$J" 2>/dev/null)
	case $? in
	0)
		if ! echo "$job" | grep -Eq '^[[:space:]]*state = not running$'; then
			echo "window $name not started: $L still runs a window or has unknown state; see $out/logs"
			exit 1
		fi
		;;
	113) job= ;;
	*) echo "cannot inspect $J"; exit 1 ;;
	esac
	if [ -d "$LOCK" ]; then
		echo "window $name not started: another GPU job holds $LOCK: $(held_by)"
		exit 1
	fi
	if [ -n "$job" ]; then
		login_owner || exit 1
		launchctl bootout "$J" || exit 1
		sleep 1
	fi
	{
		printf '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
		printf '<plist version="1.0"><dict><key>Label</key><string>%s</string><key>ProgramArguments</key><array>' "$L"
		printf '<string>/bin/sh</string><string>%s/window.sh</string>' "$H"
		[ $keep_down = no ] || printf '<string>--keep-down</string>'
		printf '<string>%s</string>' "$name"
		for a in "$@"; do printf '<string>%s</string>' "$a"; done
		# Interactive, like production's LaunchAgent: launchd throttles other jobs.
		# ExitTimeOut: the time a bootout's TERM leaves the window to stop its
		# step and server (bench.py stop waits up to 180 s) before KILL.
		printf '</array><key>WorkingDirectory</key><string>%s</string><key>RunAtLoad</key><true/><key>ProcessType</key><string>Interactive</string><key>ExitTimeOut</key><integer>240</integer>' "$R"
		printf '<key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>'
		# launchd passes nothing else on: the results home and model repo this
		# shell found, and probe's MLX python when check found it here.
		printf '<key>BENCH_OUT</key><string>%s</string><key>DEEP_MOUNTAIN_REPO</key><string>%s</string>' "$out" "$R"
		printf '<key>DM_LOGIN_GENERATION</key><string>%s</string>' "$DM_LOGIN_GENERATION"
		[ -z "${BENCH_MLX_PY:-}" ] || printf '<key>BENCH_MLX_PY</key><string>%s</string>' "$BENCH_MLX_PY"
		printf '</dict>'
		printf '<key>StandardOutPath</key><string>%s/logs/window-%s.log</string><key>StandardErrorPath</key><string>%s/logs/window-%s.log</string>' "$out" "$name" "$out" "$name"
		printf '</dict></plist>\n'
	} >"$P"
	login_owner || exit 1
	launchctl bootstrap "gui/$(id -u)" "$P" && echo "started $name; log $out/logs/window-$name.log"
	exit
fi

mkdir -p "$HOME/.mlx-serve"
mkdir "$LOCK" 2>/dev/null || {
	echo "another GPU job holds $LOCK: $(held_by)"
	exit 1
}
# Who holds the lock, for bench.py stop run outside this window: it refuses
# while this pid lives.
printf '%s\n%s\n' $$ "$R" >"$LOCK/window" || exit 1
export BENCH_LOCK_HELD=1 # bench.py's servers run under this window's lock
export BENCH_WINDOW="$name" # each row records the window it ran in, so noise can count windows

# Production: one LaunchAgent a machine, whichever model it serves.
D=gui/$(id -u)
L=com.llmserver.mlx-serve
P=$HOME/Library/LaunchAgents/$L.plist
# Only launchctl's service-not-found status establishes absence. A loaded
# service can relaunch even while it has no PID.
job_state() {
	launchctl print "$1" >/dev/null 2>&1
	case $? in
	0) echo loaded ;;
	113) echo absent ;;
	*) echo "cannot inspect $1" >&2; return 1 ;;
	esac
}
system_offline() {
	login_owner || return 1
	for service in "system/$L" "system/$L-trial"; do
		if [ "$(job_state "$service")" != absent ]; then
			echo "cannot confirm $service is unloaded; this window only manages the login service"
			return 1
		fi
	done
}
offline() {
	system_offline && [ "$(job_state "$D/$L")" = absent ]
}
# Allow a grace period after bootout. Before restoration any survivor blocks.
no_server() {
	tries=$1
	while :; do
		pids=$(pgrep -x mlx-serve 2>&1)
		case $? in
		1) [ -z "$pids" ] && return 0; break ;;
		0)
			if [ "$tries" -eq 0 ]; then
				echo "mlx-serve still runs as pid $pids"
				return 1
			fi
			sleep 1
			tries=$((tries - 1))
			;;
		*) break ;;
		esac
	done
	echo "cannot inspect mlx-serve processes"
	return 1
}
start_production() {
	login_owner || return 1
	launchctl bootstrap "$D" "$P" || return 1
	start=$(date +%s)
	n=0
	while [ "$n" -le 120 ] && [ "$(($(date +%s) - start))" -le 120 ]; do
		if /usr/bin/python3 -I "$H/../serve/health.py" --ready; then
			system_offline || return 1
			echo "$(date +%T) production restored, health verified"
			return 0
		fi
		sleep 1
		n=$((n + 1))
	done
	echo "production health and listener could not be verified"
	return 1
}
phase=initial
stopped=no
step=
cleanup() {
	case $phase in
	initial) return 0 ;; # refused before trying to change anything
	changing|uncertain) return 1 ;; # bootout or process inspection unresolved
	active) python3 "$H/bench.py" stop || return 1 ;;
	esac
	no_server 0 && offline || return 1
	if [ "$stopped" = yes ]; then
		if [ "$keep_down" = yes ]; then
			echo "$(date +%T) production left down (--keep-down): see bench/README.md for recovery"
		else
			start_production || return 1
		fi
	fi
}
release() {
	status=$1
	trap - EXIT
	trap '' INT TERM HUP
	if [ -n "$step" ]; then
		kill "$step" 2>/dev/null
		wait "$step"
	fi
	if ! cleanup; then
		echo "recovery required: phase=$phase stopped=$stopped keep_down=$keep_down" | tee "$LOCK/recovery" >&2
		echo "retaining $LOCK; inspect the service and bench server before clearing it (bench/README.md)" >&2
		exit 1
	fi
	rm -f "$LOCK/window" && rmdir "$LOCK" || exit 1
	if [ "$status" -eq 0 ]; then
		echo "$(date +%T) WINDOW_DONE $name"
	fi
	exit "$status"
}
trap 'release "$?"' EXIT
trap 'exit 1' INT TERM HUP

system_offline || exit 1
login=$(job_state "$D/$L") || exit 1
if [ "$login" = loaded ]; then
	login_owner || exit 1
	phase=changing
	launchctl bootout "$D/$L" || exit 1
	n=0
	while :; do
		login=$(job_state "$D/$L") || exit 1
		[ "$login" = absent ] && break
		[ "$n" -lt 60 ] || exit 1
		sleep 0.5
		n=$((n + 1))
	done
	stopped=yes
	phase=offline
	if [ $keep_down = yes ]; then
		echo "$(date +%T) window $name: stopped $L, the production server; it stays stopped (--keep-down)"
	else
		echo "$(date +%T) window $name: stopped $L, the production server; it starts again when the window ends"
	fi
fi
no_server 120 || { phase=uncertain; exit 1; }
sleep 5
while [ $# -gt 0 ]; do
	offline || exit 1
	phase=active
	s=$1
	shift
	echo "$(date +%T) step $s"
	# In the background, so a signal reaches the traps now, not when the
	# step ends: sh defers a trap until its foreground child exits.
	python3 "$H/bench.py" step "$s" &
	step=$!
	wait "$step"
	rc=$?
	step=
	if [ $rc -ne 0 ]; then
		echo "$(date +%T) FAIL $s"
		[ $# -eq 0 ] || echo "$(date +%T) window $name stopped; not run: $*"
		exit 1
	fi
	sleep 10
done
release 0
