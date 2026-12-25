#!/bin/sh
# Tighten the machine around the server (README.md, "Harden"). Safe to re-run.
# From the model repo's top level:
#
#     sudo sh deep-mountain/serve/harden.sh
set -eu
SERVE=$(cd "$(dirname "$0")" && pwd)
DM_LOGIN_MUTATION=yes
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user
check_jobs "system/$L_WATCHDOG" "system/$L_PF"

# The battery watchdog and the pf job log here. Root's, so that no ordinary
# account can swap a log root writes for a link to somewhere else.
require_login
mkdir -p "$LLM_LOGS"
chown root:wheel "$LLM_LOGS"
chmod 755 "$LLM_LOGS"
require_login
mkdir -p "$LLM_ETC" "$LLM_SBIN"
root_only /usr/local "$LLM_ETC" "$LLM_SBIN" || die "/usr/local, $LLM_ETC or $LLM_SBIN is not root's alone, so another account could change what root runs from it. Fix it with:
    sudo chown root:wheel /usr/local $LLM_ETC $LLM_SBIN && sudo chmod go-w /usr/local $LLM_ETC $LLM_SBIN"

step "FileVault"
# Turning it on asks for the account password and prints a recovery key, so it
# is a step for a person, not this script.
if fdesetup status 2>/dev/null | grep -q 'is On'; then
	ok "on"
	info "After a restart the Mac waits for the password at the Mac itself, with"
	info "no network. 'sudo fdesetup authrestart' unlocks the next boot once."
else
	warn "off: anyone holding the Mac can read its disk. Turn it on:"
	warn "    sudo fdesetup enable"
	warn "and keep the recovery key it prints somewhere other than this Mac."
fi

step "SSH"
DROPIN=$SSHD_DROPIN
# The backup lives outside sshd_config.d, which sshd_config includes whole.
PREVIOUS=/etc/ssh/200-llm-server.conf.previous
if nc -z -G 2 127.0.0.1 22 >/dev/null 2>&1; then
	keys=$(grep -cE '^(ssh-|ecdsa-|sk-)' "$LLM_HOME/.ssh/authorized_keys" 2>/dev/null) || keys=0
	[ "$keys" -gt 0 ] || die "Remote Login is on, but $LLM_USER has no key in ~/.ssh/authorized_keys.
Disabling passwords now would lock you out. Add a public key there first, then re-run."
	require_login
	[ -f "$DROPIN" ] && cp -p "$DROPIN" "$PREVIOUS"
	render "$SERVE/config/sshd-tailnet-only.conf" "$DROPIN" 644 root:wheel
	if ! /usr/sbin/sshd -t; then
		if [ -f "$PREVIOUS" ]; then mv -f "$PREVIOUS" "$DROPIN"; else rm -f "$DROPIN"; fi
		die "sshd rejected the new configuration; SSH was left as it was"
	fi
	rm -f "$PREVIOUS"
	# No restart needed: launchd starts a fresh sshd for every connection.
	# sshd keeps the first value it reads, so an earlier drop-in, or a macOS
	# whose sshd_config does not include the drop-in directory, would quietly
	# override this one. Check what sshd will actually apply.
	for opt in passwordauthentication kbdinteractiveauthentication; do
		v=$(/usr/sbin/sshd -T 2>/dev/null | awk -v o="$opt" 'tolower($1) == o {print $2}')
		[ -n "$v" ] || die "could not read sshd's effective settings (sshd -T)"
		[ "$v" = no ] || die "sshd still allows $opt: another setting in /etc/ssh overrides $DROPIN"
	done
	ok "keys only, and only from the tailnet ($keys authorized key(s) for $LLM_USER)"
else
	ok "Remote Login is off"
fi

step "Power"
if is_laptop; then
	require_login
	pmset -c sleep 0
	ok "never sleeps on mains power with the lid open"
	if [ "$LLM_DISABLE_SLEEP" = yes ]; then
		require_login
		pmset -a disablesleep 1
		ok "disablesleep 1: keeps serving with the lid shut, on battery too (deep-mountain/serve/README.md)"
		# Never sleeping on battery, it would run flat and lose what is in memory.
		render "$SERVE/config/llm-battery-watchdog.sh" "$LLM_SBIN/llm-battery-watchdog.sh" 755 root:wheel
		render "$SERVE/config/com.llmserver.batterywatchdog.plist" "$P_WATCHDOG" 644 root:wheel
		start_job system "$L_WATCHDOG" "$P_WATCHDOG" || die "battery watchdog did not start"
		ok "battery watchdog: clean shutdown at ${LLM_BATTERY_SHUTDOWN_PCT}% on battery"
	else
		require_login
		pmset -a disablesleep 0
		stop_job "system/$L_WATCHDOG"
		require_login
		rm -f "$P_WATCHDOG" "$LLM_SBIN/llm-battery-watchdog.sh"
		ok "closing the lid sleeps the Mac, and the server with it"
	fi
else
	require_login
	pmset -a sleep 0
	ok "never sleeps"
fi

step "Screen Sharing: tailnet only"
# Installed whether or not Screen Sharing is on, so turning it on later is safe.
render "$SERVE/config/pf-screensharing.conf" "$LLM_ETC/pf-screensharing.conf" 644 root:wheel
render "$SERVE/config/com.llmserver.pf.plist" "$P_PF" 644 root:wheel
# The job enables pf and loads the rules at every boot. Load them here too, so
# the check below sees this file's rules, not whatever the anchor held before.
start_job system "$L_PF" "$P_PF" || die "the pf job did not start"
pf_off="the firewall rules did not load. Screen Sharing, if on, is reachable from the local network. Turn it off (System Settings > General > Sharing) until this passes."
require_login
pfctl -a "$PF_ANCHOR" -f "$LLM_ETC/pf-screensharing.conf" 2>/dev/null || die "$pf_off"
n=0
until pf_loaded; do
	n=$((n + 1))
	[ $n -lt 10 ] || die "$pf_off"
	sleep 1
done
if lsof -nP -iTCP:5900 -sTCP:LISTEN >/dev/null 2>&1; then
	ok "Screen Sharing is on, reachable from the tailnet only"
else
	ok "rules loaded; Screen Sharing is off (deep-mountain/serve/README.md, to turn it on)"
fi

step "In the Tailscale admin console (cannot be checked from here)"
info "- the policy from deep-mountain/serve/config/tailscale-policy.hujson is applied"
info "- Device approval is on"

printf "\nNext, check or publish the route as an administrator (serve/README.md, step 7).\nThen verify as the serving user and follow the host checklist:\n    sh deep-mountain/serve/verify.sh\n"
