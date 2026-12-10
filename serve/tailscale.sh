#!/bin/sh
# Run Tailscale as a system daemon and join the tailnet, as one of your
# devices, or as a tagged server when LLM_TAG is set. Apply
# config/tailscale-policy.hujson in the admin console first (README.md).
# From the model repo's top level:
#
#     sudo sh deep-mountain/serve/tailscale.sh
set -eu
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_root
check_user

backend() { tailscale status --json 2>/dev/null | plutil -extract BackendState raw -o - - 2>/dev/null; }

step "Tailscale daemon"
# tailscaled runs as root, at boot once FileVault has unlocked the disk, so the
# tailnet is up at the login window: Screen Sharing and SSH work over it after
# a restart. It runs from a root-owned copy, not Homebrew's prefix, which the
# user owns: there, anything running as the user could swap the binary and
# become root at its next start.
[ -x "$BREW_PREFIX/bin/tailscaled" ] || die "no tailscaled in $BREW_PREFIX/bin: run sh deep-mountain/serve/install.sh first"
[ "$BREW_PREFIX" != /usr/local ] || die "Homebrew is in /usr/local, where it would own $TAILSCALED. Use Homebrew in /opt/homebrew."
mkdir -p "$(dirname "$TAILSCALED")"
root_only /usr/local "$(dirname "$TAILSCALED")" || die "/usr/local or $(dirname "$TAILSCALED") is not root's alone, so another account could replace tailscaled. Fix it with:
    sudo chown root:wheel /usr/local $(dirname "$TAILSCALED") && sudo chmod go-w /usr/local $(dirname "$TAILSCALED")"
if [ -f "$P_BREW_TAILSCALED" ] || job_loaded "system/$L_BREW_TAILSCALED" \
	|| ! job_loaded "system/$L_TAILSCALED" \
	|| [ -L "$TAILSCALED" ] || ! cmp -s "$BREW_PREFIX/bin/tailscaled" "$TAILSCALED" \
	|| ! cmp -s "$SERVE/config/$L_TAILSCALED.plist" "$P_TAILSCALED"; then
	# The tailnet is down until the new daemon answers. Ignore the hangup of an
	# SSH session that drops with it, so the script finishes the switch.
	trap '' HUP
	SWITCHING=yes
	trap '[ "${SWITCHING:-}" != yes ] || printf "\nThe tailnet is down: tailscaled did not come back. Re-run this script, or bring back the Homebrew daemon:\n    sudo brew services start tailscale\n" >&2' EXIT
	if [ -f "$P_BREW_TAILSCALED" ] || job_loaded "system/$L_BREW_TAILSCALED"; then
		stop_job "system/$L_BREW_TAILSCALED" || :
		rm -f "$P_BREW_TAILSCALED"
		# `sudo brew services` left these root-owned, which blocks brew cleanup.
		chown -R -h "$LLM_USER:admin" "$BREW_PREFIX/Cellar/tailscale" "$BREW_PREFIX/opt/tailscale" "$BREW_PREFIX/var/log/tailscaled.log" 2>/dev/null || :
	fi
	stop_job "system/$L_TAILSCALED" || :
	n=0
	while pgrep -x tailscaled >/dev/null && [ $n -lt 40 ]; do sleep 0.5; n=$((n + 1)); done
	! pgrep -x tailscaled >/dev/null || die "the old tailscaled did not stop"
	install -S -o root -g wheel -m 755 "$BREW_PREFIX/bin/tailscaled" "$TAILSCALED" || die "could not copy tailscaled to $TAILSCALED"
	render "$SERVE/config/$L_TAILSCALED.plist" "$P_TAILSCALED" 644 root:wheel
	start_job system "$L_TAILSCALED" "$P_TAILSCALED" || die "tailscaled did not start"
fi
n=0
until case $(backend) in Running | NeedsLogin | NeedsMachineAuth | Stopped) true ;; *) false ;; esac; do
	n=$((n + 1))
	[ $n -lt 30 ] || die "tailscaled did not answer. Check: sudo launchctl print system/$L_TAILSCALED"
	sleep 1
done
[ "$(tailscaled_paths)" = "$TAILSCALED" ] || die "tailscaled runs from $(tailscaled_paths | tr '\n' ' '), not only $TAILSCALED"
SWITCHING=no
ok "tailscaled runs from $TAILSCALED and restarts if it exits (state: $(backend))"

step "Tailnet membership"
if [ "$(backend)" != Running ]; then
	info "Logging in. Open the URL it prints. If device approval is on, approve"
	info "the machine in the admin console as well."
	tailscale up --advertise-tags="$LLM_TAG" --operator="$LLM_USER"
fi
# --operator lets $LLM_USER run `tailscale serve` and friends without sudo.
tailscale set --operator="$LLM_USER"
status=$(tailscale status --json)
tags=
count=$(json_value "$status" Self.Tags)
i=0
while [ "$i" -lt "${count:-0}" ]; do
	tags="$tags $(json_value "$status" "Self.Tags.$i")"
	i=$((i + 1))
done
tags=${tags# }
if [ -n "$LLM_TAG" ]; then
	case " $tags " in
		*" $LLM_TAG "*) ok "joined as $(endpoint_host), tagged $LLM_TAG (tagged devices do not expire)" ;;
		*) die "joined as $(endpoint_host) but NOT tagged $LLM_TAG, so the tailnet policy will not grant access to it.
Check the policy's tagOwners, then:
    sudo tailscale up --advertise-tags=$LLM_TAG --operator=$LLM_USER --force-reauth" ;;
	esac
elif [ -n "$tags" ]; then
	# autogroup:self, which config/tailscale-policy.hujson grants, leaves out
	# tagged devices.
	die "joined as $(endpoint_host), tagged $tags, but LLM_TAG is empty, so this machine
should be one of your own devices. Either set LLM_TAG in config.env to match
the policy, or remove the tags by logging in again as yourself, at the Mac (the
tailnet drops while it does):
    sudo tailscale up --advertise-tags= --operator=$LLM_USER --force-reauth"
else
	expiry=$(json_value "$status" Self.KeyExpiry)
	if [ -n "$expiry" ]; then
		warn "joined as $(endpoint_host), your device, but its key expires $expiry, and the
        endpoint drops off the tailnet then. Disable key expiry for this machine
        on the admin console's Machines page, then re-run to check."
	else
		ok "joined as $(endpoint_host), your device, key expiry disabled"
	fi
fi

step "HTTPS certificates"
domain=$(tailscale status --json | plutil -extract CertDomains.0 raw -o - - 2>/dev/null) || domain=
[ -n "$domain" ] || die "HTTPS certificates are not enabled for this tailnet.
Enable MagicDNS and HTTPS Certificates at https://login.tailscale.com/admin/dns, then re-run."
ok "certificates available for $domain"

printf '\nNext, as yourself (not sudo): start the model server, as its repo says.\n'
