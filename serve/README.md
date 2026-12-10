# serve/

Sets up the Mac that serves a model: Tailscale as a system daemon, the
tailnet's policy, the hardening (SSH, pf rules for Screen Sharing, power)
and the battery watchdog. None of it depends on the model. A model repo's own
scripts install and start its server, and run these for the machine.

Building the engine a recipe pins, installing its LaunchAgent and switching
models are planned ([README](../README.md#serve)).

Run each script from the model repo's top level. Each checks its own result,
stops with the fix if something is wrong, and is safe to run again.

## Steps on a new Mac

1. **Prepare the tailnet.** In the
   [Tailscale admin console](https://login.tailscale.com/admin):
   - In **DNS**, turn on **MagicDNS** and **HTTPS Certificates**.
     Certificates are public, so the machine's tailnet name appears in
     Certificate Transparency logs.
   - In **Access controls**, paste
     [`config/tailscale-policy.hujson`](config/tailscale-policy.hujson) if
     the tailnet has no policy of its own. The file **replaces** the whole
     policy, so to keep rules you need, add only its grant. For a tagged
     server, follow the comment at the end of the file and set `LLM_TAG`.
   - In **Settings > Device management**, turn on **Device approval**.
2. **Install Tailscale**, as your normal user:
   `sh deep-mountain/serve/install.sh`. It installs Homebrew's `tailscale`
   and warns if the Tailscale app is installed, which you should quit and
   remove. A model repo's install runs it.
3. **Join the tailnet:** `sudo sh deep-mountain/serve/tailscale.sh`. It runs
   a root-owned copy of `tailscaled` as a system daemon, so the tailnet is up
   at boot, and makes your account Tailscale's operator, so the model's
   server needs no sudo to publish itself. The first time, it prints a login
   URL. Approve the machine on the admin console's **Machines** page, and
   **disable key expiry** for it there. A `sudo brew services` tailscaled is
   replaced, and the tailnet drops while it restarts.
4. **Start the model's server,** as its repo says.
5. **Harden:** `sudo sh deep-mountain/serve/harden.sh`. See below.
6. **Verify:** `sudo sh deep-mountain/serve/verify.sh`, or the model
   repo's own verify, which runs it after checking the server. It checks
   `tailscaled`, FileVault, SSH, pf and the watchdog, and exits with the
   number of failures.

After a `brew upgrade tailscale`, run `tailscale.sh` again: it copies the
new `tailscaled` and restarts it. `sudo sh deep-mountain/serve/uninstall.sh`
removes what `harden.sh` installed and lists what it leaves on purpose.

## Harden

Turn on FileVault first (`sudo fdesetup enable`) and keep the recovery key
it prints. Turn on Screen Sharing, which is how you log in after a restart:
System Settings > General > Sharing > **Screen Sharing**. Allow only your
account, and turn off **VNC viewers may control screen with password**. If
you use Screen Sharing over the local network, reconnect over
`<machine>.<tailnet>.ts.net` first, because the pf rules drop it.

`harden.sh` limits Screen Sharing (port 5900) and Kerberos (port 88) to the
tailnet with pf rules that load at boot. If Remote Login is on, SSH accepts
keys only, from the tailnet only, and the script stops first if
`~/.ssh/authorized_keys` holds no key. It keeps the Mac awake on mains power.

**Laptops.** A closed lid sleeps the Mac, which stops serving. To serve with
the lid shut, set `LLM_DISABLE_SLEEP=yes` and run `harden.sh` again. A
watchdog then shuts the Mac down at 15% battery
(`LLM_BATTERY_SHUTDOWN_PCT`). This mode was tested on mains power only.

## Settings

serve/ reads the `config.env` of the model repo that holds it as
`deep-mountain/`, and stops when run from a checkout of its own. Each
setting has a default. The names keep their `LLM_` prefix, so an existing
`config.env` still applies.

| Setting | Default | What it sets |
|---|---|---|
| `LLM_USER` | whoever ran `sudo` | The account that runs the server and owns its key |
| `LLM_TAG` | empty: one of your devices | A tag, such as `tag:llm-server`, to join as a tagged device |
| `LLM_DISABLE_SLEEP` | `no` | `yes` keeps a laptop serving with the lid shut |
| `LLM_BATTERY_SHUTDOWN_PCT` | `15` | Where the watchdog shuts a laptop down |

The settings are the machine's, and each model repo has its own
`config.env`. Run serve/ from the repo whose `config.env` holds this Mac's
settings: from another, that repo's settings apply, and `harden.sh` sets
the power settings to match.

## What it installs

| Path | Installed by | What |
|---|---|---|
| `/usr/local/bin/tailscaled`, `/Library/LaunchDaemons/com.tailscale.tailscaled.plist` | `tailscale.sh` | The daemon, restarted if it exits |
| `/etc/ssh/sshd_config.d/200-llm-server.conf` | `harden.sh`, with Remote Login on | Keys only, from the tailnet only |
| `/usr/local/etc/llm-server/pf-screensharing.conf`, `/Library/LaunchDaemons/com.llmserver.pf.plist` | `harden.sh` | The pf anchor `com.apple/250.llm-server`, loaded at boot |
| `/usr/local/sbin/llm-battery-watchdog.sh`, `/Library/LaunchDaemons/com.llmserver.batterywatchdog.plist` | `harden.sh`, on a laptop with `LLM_DISABLE_SLEEP=yes` | The battery watchdog, every 60 s |
| `/Library/Logs/llm-server/` | `harden.sh` | The pf job's and the watchdog's errors |

`lib.sh` holds these paths, and `test_serve.py` checks that the templates in
`config/` match them. `tailscale.sh` and `verify.sh` compare the installed
tailscaled plist with its template byte for byte, so an edit to the
template, even to a comment, restarts `tailscaled` on the next run. The test
pins its hash.

## Tests

    python3 serve/test_serve.py

No root, and nothing on the machine changes. The battery watchdog runs with
stubs in place of `pmset`, `logger` and `shutdown`.
