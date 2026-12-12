#!/bin/sh
# Check the model server, then the machine: tailscaled, FileVault, SSH, the pf
# rules and the battery watchdog. Changes nothing but which model is loaded:
# it asks each served model a question, the default last. Exit status is the
# number of failures. From the model repo's top level:
#
#     sudo sh deep-mountain/serve/verify.sh
#
# Root, for the FileVault, firewall and sshd checks. The server runs in your
# login session, so log in on the Mac first (over Screen Sharing after a
# restart).
set -u
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user

FAILS=0
pass() { ok "$*"; }
fail() { bad "$*"; FAILS=$((FAILS + 1)); }
expect() {  # description actual wanted
	if [ "$2" = "$3" ]; then pass "$1: $2"; else fail "$1: $2 (want $3)"; fi
}

service_paths
EP=$(endpoint_url) || EP=
KEY=$(key)

step "Tailnet"
if [ -n "$EP" ]; then pass "$EP"; else fail "Tailscale is not up"; fi
serve=$(serve_block "$EP")
if printf '%s\n' "$serve" | grep -q " proxy http://127.0.0.1:$LLM_PORT\$"; then
	pass "tailscale serve -> 127.0.0.1:$LLM_PORT"
else
	fail "tailscale serve is not forwarding $EP to 127.0.0.1:$LLM_PORT (re-run sh deep-mountain/serve/install.sh)"
fi
for url in $(serve_urls_to "http://127.0.0.1:$LLM_PORT"); do
	[ "$url" = "$EP" ] || fail "tailscale serve also forwards $url to the server (re-run sh deep-mountain/serve/install.sh)"
done
# Funnel would publish the endpoint to the whole internet.
if printf '%s\n' "$serve" | grep -qi 'funnel on' || ! printf '%s\n' "$serve" | grep -q '(tailnet only)'; then
	fail "tailscale serve is not tailnet-only: Funnel may be on. Turn it off, then re-run sh deep-mountain/serve/install.sh"
else
	pass "tailnet only (no Funnel)"
fi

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
version=$(sudo -u "$LLM_USER" "$SERVE_BUILD" --version 2>/dev/null | awk 'NR == 1 && $1 == "mlx-serve" {print $2}')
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
under_sandbox() { sudo -u "$LLM_USER" "$SANDBOX_EXEC" -f "$SANDBOX_PROFILE" "$@"; }
if ! under_sandbox /usr/bin/true 2>/dev/null; then
	fail "$SANDBOX_EXEC cannot run a command under $SANDBOX_PROFILE, so the server cannot start (re-run sh deep-mountain/serve/install.sh)"
else
	# A refusal counts only where the same request answers without the
	# sandbox: sandbox-exec exits before curl runs on a profile it cannot
	# read, and a Mac with no route refuses either way.
	for target in https://example.com http://1.1.1.1; do
		if under_sandbox /usr/bin/curl -s -o /dev/null -m 6 "$target"; then
			fail "the sandbox let a request out to $target"
		elif ! curl -s -o /dev/null -m 6 "$target"; then
			info "no egress to $target, and none without the sandbox either: inconclusive"
		else
			pass "no egress to $target"
		fi
	done
	# Loopback is still allowed, and the key is still required on it.
	if [ -n "$pid" ]; then
		expect "a keyless request to the server from inside the sandbox" \
			"$(under_sandbox /usr/bin/curl -s -o /dev/null -m 20 -w '%{http_code}' \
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

step "Endpoint"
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
expect "health without a key" "$(curl -s -m 10 "$EP/health")" '{"status":"ok"}'
# The ids clients see, the default first, each at the plan's context.
listed=$(curl_hdr "Authorization: Bearer $KEY" -s -m 20 "$EP/v1/models" | python3 "$SERVE/service.py" listed)
expect "models listed, the default first, with their context" "${listed:-none}" "$SERVE_LISTED"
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

step "Tailscale daemon"
# Root runs tailscaled, so no other account may be able to change it.
ts_paths=$(tailscaled_paths)
if [ "$ts_paths" = "$TAILSCALED" ] && [ ! -L "$TAILSCALED" ] \
	&& root_only /usr/local "$(dirname "$TAILSCALED")" "$TAILSCALED" && [ ! -f "$P_BREW_TAILSCALED" ]; then
	pass "tailscaled runs from $TAILSCALED, which only root can change"
else
	fail "tailscaled runs from $(printf '%s' "${ts_paths:-nowhere}" | tr '\n' ' '), not only a root-owned $TAILSCALED (re-run sudo sh deep-mountain/serve/tailscale.sh)"
fi
if cmp -s "$SERVE/config/$L_TAILSCALED.plist" "$P_TAILSCALED"; then
	pass "tailscaled restarts if it exits ($P_TAILSCALED)"
else
	fail "$P_TAILSCALED is not serve/'s, which restarts tailscaled if it exits (re-run sudo sh deep-mountain/serve/tailscale.sh)"
fi

step "Machine"
if fdesetup status 2>/dev/null | grep -q 'is On'; then
	pass "FileVault on"
else
	fail "FileVault is off: anyone holding the Mac can read its disk (sudo fdesetup enable)"
fi

if nc -z -G 2 127.0.0.1 22 >/dev/null 2>&1; then
	expect "SSH password authentication" "$(/usr/sbin/sshd -T 2>/dev/null | awk 'tolower($1) == "passwordauthentication" {print $2}')" no
	expect "SSH keyboard-interactive authentication" "$(/usr/sbin/sshd -T 2>/dev/null | awk 'tolower($1) == "kbdinteractiveauthentication" {print $2}')" no
	# A client cannot tell a DenyUsers refusal from a key rejection, so ask
	# sshd what it would apply to a connection from each address.
	denied() { /usr/sbin/sshd -T -C "user=$LLM_USER,host=verify,addr=$1" 2>/dev/null | grep -qi '^denyusers'; }
	if denied 192.0.2.10; then pass "SSH from outside the tailnet refused"; else fail "SSH from outside the tailnet is allowed"; fi
	for a in $(tailscale ip -4 2>/dev/null) $(tailscale ip -6 2>/dev/null); do
		if denied "$a"; then fail "SSH from tailnet address $a is refused"; else pass "SSH from tailnet address $a allowed"; fi
	done
else
	pass "Remote Login is off"
fi

if pf_loaded; then
	pass "firewall loaded: Screen Sharing (5900) and Kerberos (88) from the tailnet only"
	# From this machine to its own addresses: the local-network one must be
	# dropped, the tailnet one let through. Only for ports something listens on.
	lan=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)
	ts=$(tailscale ip -4 2>/dev/null | head -1)
	for pn in "5900 Screen Sharing" "88 Kerberos"; do
		port=${pn%% *}; name=${pn#* }
		lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1 || continue
		if [ -n "$lan" ]; then
			if nc -z -G 3 "$lan" "$port" >/dev/null 2>&1; then fail "$name reachable on the local network ($lan)"; else pass "$name from the local network ($lan) dropped"; fi
		fi
		if [ -n "$ts" ]; then
			if nc -z -G 3 "$ts" "$port" >/dev/null 2>&1; then pass "$name from the tailnet ($ts) allowed"; else fail "$name from the tailnet ($ts) is blocked"; fi
		fi
	done
else
	fail "firewall for Screen Sharing and Kerberos not loaded (run sudo sh deep-mountain/serve/harden.sh)"
fi

if is_laptop && [ "$LLM_DISABLE_SLEEP" = yes ]; then
	if job_loaded "system/$L_WATCHDOG"; then pass "battery watchdog loaded"; else fail "battery watchdog is not loaded (run sudo sh deep-mountain/serve/harden.sh)"; fi
fi

printf '\n%d failure(s) on the machine\n' "$FAILS"
exit "$FAILS"
