#!/bin/sh
# Run from the model checkout without sudo. Only --inference sends
# prompts and changes the resident models. See README.md for host checks.
set +x
set -u
# Reject accidental elevation before looking up any command on PATH or
# loading the checkout and its shell configuration.
verify_uid=$(/usr/bin/id -u) || exit 1
if [ "$verify_uid" = 0 ]; then
	echo "Run verify.sh as the serving user, without sudo." >&2
	exit 1
fi
case $#:${1:-} in
	0:) inference=no ;;
	1:--inference) inference=yes ;;
	4:--client) inference=no ;;
	*) echo "usage: sh deep-mountain/serve/verify.sh [--inference | --client local|https SPEC CLIENT_KEY_FILE]" >&2; exit 2 ;;
esac
readonly verify_uid inference

SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
if [ "${1:-}" = --client ]; then
	# Use the system interpreter tested with the cross-account TCP report.
	exec /usr/bin/python3 -Es "$SERVE/check_client.py" "$2" "$3" "$4" "$LLM_HTTPS_PORT"
fi
[ "$verify_uid" = "$LLM_UID" ] || die "run as the configured serving user, without sudo"
check_user

FAILS=0
pass() { ok "$*"; }
fail() { bad "$*"; FAILS=$((FAILS + 1)); }
expect() {  # description actual wanted
	if [ "$2" = "$3" ]; then pass "$1: $2"; else fail "$1: $2 (want $3)"; fi
}

service_paths
EP=$(endpoint_url) || EP=

step "Tailnet"
if [ -n "$EP" ]; then pass "$EP"; else fail "Tailscale is not up"; fi
serve=$(serve_block "$EP")
# Only send credentials to a dedicated root proxy. A matching backend
# under a different path, or a more specific route, can send /v1 elsewhere.
backend="http://127.0.0.1:$LLM_PORT"
routes=$(printf '%s\n' "$serve" | awk 'NR > 1 && NF {print $2, $3, $4}')
if [ "$routes" = "/ proxy $backend" ] && [ "$(serve_urls_to "$backend")" = "$EP" ]; then
	pass "tailscale serve -> $backend"
else
	fail "expected only the root proxy to $backend on $EP and no other URL forwarding to it"
fi
# Funnel would publish the endpoint to the whole internet.
if printf '%s\n' "$serve" | grep -qi 'funnel on' || ! printf '%s\n' "$serve" | grep -q '(tailnet only)'; then
	fail "tailscale serve is not tailnet-only: Funnel may be on. Have an administrator review publication (serve/README.md, step 7)."
else
	pass "tailnet only (no Funnel)"
fi

[ "$FAILS" -eq 0 ] || die "check the tailnet route before sending credentials"

step "Server"
# What install.sh rendered, against the plan it recorded: the LaunchAgent, the
# health check, the served packs and model-settings.json; and the recipe
# commits the plan read, against the ones recipes.json pins now.
installed=$(python3 "$SERVE/service.py" installed --home "$LLM_HOME")
n_bad=$?
printf '%s\n' "$installed" | sed 's/^ok    /  ok    /; s/^FAIL  /  FAIL  /'
FAILS=$((FAILS + n_bad))
# Empty unless the plan an older install recorded gives them, so a missing
# fact fails its own check instead of breaking the script.
SERVE_IDS='' SERVE_DEFAULT='' SERVE_BUILD='' SERVE_VERSION='' SERVE_COMMAND='' SERVE_ENV_MODE='' SERVE_LIMITS='' SERVE_LISTED=''
facts=$(python3 "$SERVE/service.py" facts --home "$LLM_HOME" 2>/dev/null) && eval "$facts"
if job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL"; then
	pass "$MLX_SERVE_LABEL loaded in $LLM_USER's login session"
elif [ "$(stat -f %Su /dev/console)" != "$LLM_USER" ]; then
	fail "$MLX_SERVE_LABEL is not running: $LLM_USER is not logged in. Log in (over Screen Sharing), then re-run"
else
	fail "$MLX_SERVE_LABEL is not loaded (re-run sh deep-mountain/serve/install.sh)"
fi
if job_loaded "gui/$LLM_UID/$HEALTH_LABEL"; then
	pass "$HEALTH_LABEL loaded: it restarts the server after a lost GPU context"
else
	fail "$HEALTH_LABEL is not loaded (re-run sh deep-mountain/serve/install.sh)"
fi
version=$("$SERVE_BUILD" --version 2>/dev/null | awk 'NR == 1 && $1 == "mlx-serve" {print $2}')
expect "mlx-serve build" "${version:-none}" "${SERVE_VERSION:-the recorded one}"
# The LaunchAgent's shell execs mlx-serve, so launchd's pid is the server's.
pid=$(launchctl print "gui/$LLM_UID/$MLX_SERVE_LABEL" 2>/dev/null | awk '$1 == "pid" {print $3; exit}')
if [ -z "$pid" ]; then
	fail "no mlx-serve process"
else
	expect "mlx-serve runs as" "$(ps -o user= -p "$pid")" "$LLM_USER"
	if [ "$(ps -ww -o command= -p "$pid")" = "$SERVE_COMMAND" ]; then
		pass "mlx-serve runs the recorded plan's command line"
	else
		fail "mlx-serve runs another command line than the recorded plan's: it started before the last install, or someone changed it (re-run sh deep-mountain/serve/install.sh)"
	fi
fi
expect "key file permissions" "$(stat -f %Sp:%Su "$KEY_FILE" 2>/dev/null)" "-rw-------:$LLM_USER"

step "Sandbox"
# The server runs under sandbox-exec, which refuses every outbound connection
# but loopback, unix-domain sockets included. It execs the build in place, so
# the running process carries no trace of it on its command line and only the
# LaunchAgent shows it. The profile stops egress and nothing else: Mach IPC,
# file writes and exec stay allowed.
# ProgramArguments 0 to 3 are /bin/sh -c KEY_SH KEY_FILE, and the key shell
# execs the rest (service.py's server_plist).
arg() { plutil -extract "ProgramArguments.$1" raw -o - "$MLX_SERVE_PLIST" 2>/dev/null; }
expect "the LaunchAgent starts the server under the sandbox" \
	"$(arg 4) $(arg 5) $(arg 6) $(arg 7)" "$SANDBOX_EXEC -f $SANDBOX_PROFILE $SERVE_BUILD"
expect "sandbox profile permissions" "$(stat -f %Sp:%Su "$SANDBOX_PROFILE" 2>/dev/null)" "-rw-r--r--:$LLM_USER"
if [ -n "$pid" ]; then
	# What is installed says nothing about what is running. The stamp covers
	# the LaunchAgent and the profile it names, and install.sh writes it only
	# after a good start, so this is what catches an install that stopped
	# between render and the restart and left the server from before it
	# serving. A missing stamp must not read as a match with a missing file.
	stamp=$(python3 "$SERVE/service.py" stamp --home "$LLM_HOME" 2>/dev/null)
	if [ -z "$stamp" ]; then
		fail "could not read the installed server's state: no plan recorded (re-run sh deep-mountain/serve/install.sh)"
	else
		expect "the running server started from the installed plan and profile" \
			"$(cat "$SERVE_STARTED" 2>/dev/null || echo none)" "$stamp"
	fi
	# And the kernel's own answer for that process, which no installed file
	# shows: 1 is refused. Outside a sandbox it reads 0 0, and under a profile
	# that sandboxes without denying egress 1 0.
	expect "the kernel refuses the server's outbound connections" \
		"$(python3 "$SERVE/service.py" sandboxed --pid "$pid" 2>/dev/null)" "sandboxed=1 network-outbound=1"
fi
# Live, under the installed profile, as the account that runs the server.
under_sandbox() { "$SANDBOX_EXEC" -f "$SANDBOX_PROFILE" "$@"; }
if ! under_sandbox /usr/bin/true 2>/dev/null; then
	fail "$SANDBOX_EXEC cannot run a command under $SANDBOX_PROFILE, so the server cannot start (re-run sh deep-mountain/serve/install.sh)"
else
	# A refusal counts only where the same request answers without the
	# sandbox: sandbox-exec exits before curl runs on a profile it cannot
	# read, and a Mac with no route refuses either way.
	for target in https://example.com http://1.1.1.1; do
		if under_sandbox /usr/bin/curl -q -s -o /dev/null -m 6 "$target"; then
			fail "the sandbox let a request out to $target"
		elif ! curl -q -s -o /dev/null -m 6 "$target"; then
			info "no egress to $target, and none without the sandbox either: inconclusive"
		else
			pass "no egress to $target"
		fi
	done
	# Loopback is still allowed, and the key is still required on it.
	if [ -n "$pid" ]; then
		expect "a keyless request to the server from inside the sandbox" \
			"$(under_sandbox /usr/bin/curl -q --noproxy '*' -s -o /dev/null -m 20 -w '%{http_code}' \
				"http://127.0.0.1:$LLM_PORT/v1/models")" 401
	else
		info "no server process: the loopback check inside the sandbox needs one"
	fi
fi

step "Nothing listens beyond loopback"
# Every socket mlx-serve listens on, since by default it listens on every
# interface.
addrs=$([ -z "$pid" ] || lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN 2>/dev/null | awk 'NR > 1 {print $9}' | sort -u)
shown=$(printf '%s' "$addrs" | tr '\n' ' ')
if [ -z "$addrs" ]; then
	fail "mlx-serve is not listening"
elif printf '%s\n' "$addrs" | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then
	fail "mlx-serve listens beyond loopback: $shown"
elif ! printf '%s\n' "$addrs" | grep -qx "127.0.0.1:$LLM_PORT"; then
	fail "mlx-serve does not listen on 127.0.0.1:$LLM_PORT, where tailscale serve sends requests: $shown"
else
	pass "mlx-serve listens on $shown"
fi

step "Tailscale daemon"
# Root runs tailscaled, so no other account may be able to change it.
ts_paths=$(tailscaled_paths)
if [ "$ts_paths" = "$TAILSCALED" ] && [ ! -L "$TAILSCALED" ] \
	&& root_only /usr/local "$(dirname "$TAILSCALED")" "$TAILSCALED" && [ ! -f "$P_BREW_TAILSCALED" ]; then
	pass "tailscaled runs from $TAILSCALED with the expected ownership and modes"
else
	fail "tailscaled runs from $(printf '%s' "${ts_paths:-nowhere}" | tr '\n' ' '), not only a root-owned $TAILSCALED (re-run sudo sh deep-mountain/serve/tailscale.sh)"
fi
if cmp -s "$SERVE/config/$L_TAILSCALED.plist" "$P_TAILSCALED"; then
	pass "tailscaled restarts if it exits ($P_TAILSCALED)"
else
	fail "$P_TAILSCALED is not serve/'s, which restarts tailscaled if it exits (re-run sudo sh deep-mountain/serve/tailscale.sh)"
fi

[ "$FAILS" -eq 0 ] || die "service checks failed before key access"

step "Endpoint"
set +x  # config.env may have enabled tracing
set +a
unset KEY
KEY=$(key) || die "cannot read the server key"
[ -n "$KEY" ] || die "empty server key"
code_hdr() { curl_hdr "$1" -s -o /dev/null -m 20 -w '%{http_code}' "$2"; }
expect "with the key" "$(http_code "$EP/v1/models" "$KEY")" 200
# tailscale serve connects from loopback, which mlx-serve lets in without the
# key unless --api-key-strict is on.
expect "without a key" "$(http_code "$EP/v1/models")" 401
expect "with a wrong key" "$(http_code "$EP/v1/models" wrong-key)" 401
expect "with the key as X-Api-Key" "$(code_hdr "X-Api-Key: $KEY" "$EP/v1/models")" 200
expect "with a wrong X-Api-Key" "$(code_hdr "X-Api-Key: wrong-key" "$EP/v1/models")" 401
# "Name;" is curl for an empty header; "Name:" would not send it at all.
expect "with an empty X-Api-Key" "$(code_hdr "X-Api-Key;" "$EP/v1/models")" 401
expect "metrics without a key" "$(http_code "$EP/metrics")" 401
# /health stays open without the key, and says nothing else. A lost GPU
# context reads {"status":"gpu context lost"}.
expect "health without a key" "$(curl -q -s -m 10 "$EP/health")" '{"status":"ok"}'
# The ids clients see, the default first, each at the plan's context.
listed=$(curl_hdr "Authorization: Bearer $KEY" -s -m 20 "$EP/v1/models" | python3 "$SERVE/service.py" listed)
expect "models listed, the default first, with their context" "${listed:-none}" "$SERVE_LISTED"

step "FileVault and battery watchdog"
if fdesetup status 2>/dev/null | grep -q 'is On'; then
	pass "FileVault on"
else
	fail "could not confirm FileVault is on. Check FileVault in System Settings."
fi

if is_laptop && [ "$LLM_DISABLE_SLEEP" = yes ]; then
	if job_loaded "system/$L_WATCHDOG"; then pass "battery watchdog loaded"; else fail "battery watchdog is not loaded (run sudo sh deep-mountain/serve/harden.sh)"; fi
fi

if [ "$inference" = no ]; then
	info "Inference skipped. Use --inference to query every selected model."
elif [ "$FAILS" -ne 0 ]; then
	info "Inference skipped because prerequisite checks failed."
elif [ -z "$SERVE_DEFAULT" ] || [ -z "$SERVE_IDS" ]; then
	fail "Inference skipped because the model list is missing."
else
	step "Inference"
	# A build can answer 200 and still write nonsense, so each model answers a
	# follow-up whose answer is known, the default last so it stays loaded. It
	# reasons at its default effort first, which max_tokens counts. Each
	# switch loads a model, and logs the command-buffer limits it sets when the
	# build sets them per model.
	set --
	for i in $SERVE_IDS; do
		[ "$i" = "$SERVE_DEFAULT" ] || set -- "$@" "$i"
	done
	switched=$#
	for i in "$@" "$SERVE_DEFAULT"; do
		[ -n "$i" ] || continue
		answer=$(curl_hdr "Authorization: Bearer $KEY" -s -m 600 -H 'Content-Type: application/json' \
			-d "{\"model\":\"$i\",\"max_tokens\":8192,\"messages\":[{\"role\":\"user\",\"content\":\"What is 2+2?\"},{\"role\":\"assistant\",\"content\":\"4\"},{\"role\":\"user\",\"content\":\"And 3+3? Digits only.\"}]}" \
			"$EP/v1/chat/completions" | plutil -extract choices.0.message.content raw -o - - 2>/dev/null)
		expect "$i answers a follow-up" "$(printf '%s' "$answer" | tr -d '[:space:].')" 6
	done
	# With the limits per model, mlx-serve logs the pair a model's activation sets
	# when it differs from the last pair logged:
	# `[buffer-limits] ID: max_ops_per_buffer=N (setting) max_mb_per_buffer=N (setting)`.
	# mlx-serve sets a model's pair when it admits a request for it, and logs the
	# pair unless the same model set the same pair last. The requests above name a
	# different model each, so each model's last line since the server started
	# (log_since_boot) is the one its own request produced, whatever is resident.
	if [ "$SERVE_ENV_MODE" = per-model ] && [ "$switched" -gt 0 ]; then
		if ! run=$(log_since_boot "$MLX_SERVE_LOG"); then
			fail "no mlx-serve start line in $MLX_SERVE_LOG, so an older boot's [buffer-limits] lines cannot be told from this boot's"
		else
			while read -r i ops mb; do
				[ -n "$i" ] || continue
				o='[0-9]+ [(]default[)]'; [ "$ops" = - ] || o="$ops [(]setting[)]"
				m='[0-9]+ [(]default[)]'; [ "$mb" = - ] || m="$mb [(]setting[)]"
				if printf '%s\n' "$run" | grep -F "[buffer-limits] $i: " | tail -1 \
					| grep -Eq "^.*[[]buffer-limits[]] $i: max_ops_per_buffer=$o max_mb_per_buffer=$m"; then
					pass "$i sets its command-buffer limits ($ops, $mb)"
				else
					fail "$i's last [buffer-limits] line since the server started is not its settings: does the build carry the per-model buffer-limits patch?"
				fi
			done <<LIMITS
$SERVE_LIMITS
LIMITS
		fi
	fi
fi

printf '\n%d failure(s) in the requested checks. Host verification incomplete. Check pf and Remote Login separately (serve/README.md).\n' "$FAILS"
exit "$FAILS"
