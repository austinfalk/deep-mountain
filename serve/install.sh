#!/bin/sh
# Install the machine's own software: Homebrew's tailscale, which tailscale.sh
# runs as a system daemon. Run as your normal user, since Homebrew refuses
# root. A model repo's own install runs it. From the model repo's top level:
#
#     sh deep-mountain/serve/install.sh
#
# Safe to re-run: a package already installed is left as it is.
set -eu
SERVE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
need_user
check_user
command -v brew >/dev/null 2>&1 || die "Homebrew is not installed: https://brew.sh"

step "Conflicts"
# This setup runs Homebrew's tailscaled. Tailscale documents that its own app
# variants conflict with each other; running an app beside tailscaled is not
# something this setup has tested.
if [ -d /Applications/Tailscale.app ]; then
	warn "the Tailscale app is installed. This setup runs Homebrew's tailscaled"
	warn "instead; running both is untested. Quit the app and remove it before deep-mountain/serve/tailscale.sh."
fi
ok "checked"

step "Tailscale"
brew list --formula tailscale >/dev/null 2>&1 || brew install tailscale
ok "$(brew list --versions tailscale)"
