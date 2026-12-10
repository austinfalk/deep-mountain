#!/bin/sh
# Check the machine: tailscaled, FileVault, SSH, the pf rules and the battery
# watchdog. Changes nothing. Exit status is the number of failures. A model
# repo's own verify checks its server, then runs this. From the model repo's
# top level:
#
#     sudo sh deep-mountain/serve/verify.sh
#
# Root, for the FileVault, firewall and sshd checks.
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
