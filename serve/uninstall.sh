#!/bin/sh
# Remove what harden.sh installed. A model repo's own uninstall removes its
# server, then runs this. From the model repo's top level:
#
#     sudo sh deep-mountain/serve/uninstall.sh
#
# Deliberately leaves tailscaled, the tailnet membership, the logs, the power
# settings and FileVault. The list is printed at the end.
set -u
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user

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
  logs             $LLM_LOGS
  packages         sudo $TAILSCALED uninstall-system-daemon, then brew uninstall tailscale
  tailnet          sudo tailscale logout
  power settings   pmset -g custom   (these are ordinary macOS settings)
  FileVault        left as it is
LEFT
