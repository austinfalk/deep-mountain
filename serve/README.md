# Set up the Mac

This guide installs the **login service**. Two LaunchAgents run the model
server and its health monitor while the serving user is signed in. The
server starts with regular Qwen4. A separate Tailscale daemon handles
remote access. An administrator publishes the HTTPS route.

For Qwen4 Spellbreaker under Apple App Sandbox, see the
[signed app trial](app-sandbox.md) and [after-login controller](controller.md).
If that controller owns the listener, follow its [rollback procedure](controller.md#routing-and-recovery)
before you use the login installer.

- **New installation** · [Prepare the Mac](#steps-on-a-new-mac), including
  the [engine and weights](#prepare-the-packs).
- **Existing installation** · [Change the model selection](#choose-models),
  [verify the service](#verification) or [troubleshoot a failure](#troubleshoot-the-login-service).
- **Older model repositories** · [Transfer the machine settings](../docs/releases.md#moving-from-separate-model-repositories)
  before running setup. Missing overrides can change sleep and battery settings.

## Steps on a new Mac

Run service commands from the checkout root. Review the checkout and any
local [`config.env`](#settings) before running a script. The scripts execute
that file as shell code, including when you use `sudo`.

Start with Git, Python 3 and [Homebrew](https://brew.sh/) available.
For a local engine build, verify `xcrun -sdk macosx metal --version`.
If the Metal compiler is missing, install the Xcode Metal toolchain with
`xcodebuild -downloadComponent MetalToolchain`.

1. **Prepare the tailnet.** In the
   [Tailscale admin console](https://login.tailscale.com/admin), check these settings.
   - In **DNS**, turn on **MagicDNS** and **HTTPS Certificates**.
     Certificates are public, so the machine's tailnet name appears in
     Certificate Transparency logs.
   - In **Access controls**, keep the existing policy and grant the intended
     clients TCP access to the server's HTTPS port (`LLM_HTTPS_PORT`, normally
     443). Keep management access separate. Grants are additive, so check
     for broader rules that already allow other ports or clients. The
     [sample policy](config/tailscale-policy.hujson) lets each member's
     devices reach that member's other devices on **all ports**. Pasting
     it replaces the whole policy. For a tagged server, review the example
     at the end of the file and set `LLM_TAG`.
   - In **Settings > Device management**, turn on **Device approval**.
2. **Install the software** as your normal user with
   `sh serve/install.sh`. It checks the Mac (Apple Silicon,
   macOS 26.2 or later), installs Homebrew's `tailscale`, `cmake` and
   `webp`, and warns if the Tailscale app is installed, which you should
   quit and remove. The installer also asks Time Machine to exclude the
   model and build directory (`~/.mlx-serve`). Without a tailnet name it
   stops before model selection. **On a Mac already on the tailnet, it
   can proceed to step 5 on the first run.**
3. **Join the tailnet** with `sudo sh serve/tailscale.sh`. It runs
   a root-owned copy of `tailscaled` as a system daemon, so the tailnet is up
   at boot. It leaves existing operator permissions alone. The first time,
   it prints a login URL. Approve the machine on the admin console's **Machines** page, and
   **disable key expiry** for it there. A `sudo brew services` tailscaled is
   replaced, and the tailnet drops while it restarts.
4. [Prepare the packs](#prepare-the-packs) and build the engine as the
   serving user. Return to the Deep Mountain root.
5. **Start the server** with `sh serve/install.sh` in your
   login session. Press Enter for the default on a fresh install or select
   [extras by number](#choose-models). Wait for the local
   model listing to return 401 without a key and 200 with it. The installer
   prepares client files but leaves Tailscale routes alone.
6. [Prepare access and harden](#harden) with
   `sudo sh serve/harden.sh`. Review the separate
   [macOS application firewall](#macos-application-firewall) at the Mac.
7. **[Check or publish the HTTPS route](#publish-the-endpoint)** as an
   administrator. Skip publication if the route is already correct.
8. **Verify** as the serving user in the Mac's login session. Run
   `sh serve/verify.sh` for routine checks. For a new install,
   also [test inference and verify the host](#verification). Once these
   checks pass, [test access from an approved client](#check-client-access).

After upgrading Tailscale, rerun `sudo sh serve/tailscale.sh`
to refresh the daemon. Expect a brief disconnect. Recheck the daemon's
firewall entry and verify HTTPS from a client after the replacement.

## Prepare the packs

List the catalog as the serving user from the Deep Mountain root.

```sh
sh serve/install.sh --list-models
```

The list shows the required default, optional model IDs, selected extras
(`[x]`) and pack folders. `present` checks only for `config.json`. Verify
each pack against its own manifest. The login service defaults to
`qwen4-35b-a3b`. The [signed worker](app-sandbox.md) defaults to
`qwen4-35b-a3b-spellbreaker`. For a private trial, prepare the variant
separately and include it in the installed selection. The
[after-login controller](controller.md) requires all four packs.
See [release limitations](../docs/releases.md#what-a-release-does-not-pin).

Before building, check that `src` in the recipe's `bench/settings.json`
points to a dedicated build tree. **Preserve local work before running
`sh ../../bench/build.sh`.** A rebuild forces a checkout and cleans
untracked files there.

- **Required for login** · In the [Qwen4 recipe directory](../recipes/qwen4-35b-a3b/README.md#prepare-the-pack),
  follow the three-argument download and move the verified pack into
  `Qwen4-35B-A3B-8bit` as shown there. A bare `sh scripts/fetch.sh`
  downloads source weights.
- **Optional** · In the [Inkling recipe directory](../recipes/inkling-2-mini/README.md#build-the-inkling-pack),
  check the source tree and converter before fetching weights. The
  converter needs its own checkout even if Qwen4 already uses the shared
  engine binary.

### If the builder reuses an existing binary

The builder can skip the source checkout when the installed binary matches.
For a conversion, run these commands in the recipe directory. They prepare
a missing source tree and check the revision without changing an existing tree.

```sh
(
  set -e
  src=$(python3 -c 'import json, os; print(os.path.expanduser(json.load(open("bench/settings.json"))["src"]))')
  upstream=$(python3 -c 'import json; print(json.load(open("recipe.json"))["engine"]["git"])')
  pin=$(python3 -c 'import json; print(json.load(open("recipe.json"))["engine"]["commit"])')
  if [ ! -e "$src" ] && [ ! -L "$src" ]; then
    git clone --no-checkout "$upstream" "$src"
    git -C "$src" checkout --detach "$pin"
  fi
  test "$(git -C "$src" rev-parse HEAD)" = "$pin" || exit 1
  echo "Source revision matches the recipe"
)
```

If the revision differs, inspect the existing tree and preserve it before
preparing a fresh one. A build can leave applied recipe patches. Check the
converter path in the model guide. Finish each pack's own verification,
then return to the Deep Mountain root and repeat the inventory.

## Choose models

After joining the tailnet, run from the Deep Mountain root as the serving user.

```sh
sh serve/install.sh --choose
```

Enter comma-separated numbers for the extras you want to keep. The default
is always included. Press Enter to keep the marked choices, `none` to clear
the extras or `all` to select the current catalog. Use IDs for scripts
because menu numbers can change.

| Option | Effect |
|---|---|
| No option | A fresh interactive install offers the menu. A fresh unattended install uses only the default. Later runs keep the last rendered selection. |
| `--list-models` | Show available models and local pack status without installing anything |
| `--choose` | Show the menu again |
| `--models ID1,ID2` | Replace the extras with these model IDs |
| `--default-only` | Serve just the default |
| `--all` | Select all entries currently in the catalog |

The installer saves the selection in `launch.json` on this Mac, including
when upgrading from the earlier full installation. New catalog entries
stay off until selected. A changed default is always included.

If the menu shows **No longer listed**, pressing Enter retries the retired
IDs and fails. Enter the numbers you want to keep, `none` or `all`.
A missing selected pack stops the plan before changing served links or
restarting the service. Prepare the pack or run `--choose` again.

Changing the selection can restart the server. Removing an extra removes
its served link and generated client entry. The weights stay on disk.
Rerun verification and [refresh client settings](clients.md). The exact
[release comparison](../docs/releases.md) expects the entire release.

## Harden

Turn on FileVault first (`sudo fdesetup enable`) and store the recovery key
off the Mac. Plan for local unlock after a restart before relying on
Screen Sharing. The server runs in the serving user's login session. If
you need Screen Sharing, open its details in System Settings > General >
Sharing. Choose **Only these users**. Add and verify your account before
removing broader groups. Turn off **Anyone may request permission to
control screen** and **VNC viewers may control screen with password**. If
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

On a dedicated Mac that doesn't receive AirPlay streams, turn off AirPlay
Receiver in System Settings > General > AirDrop & Continuity.

### macOS application firewall

The [application firewall](https://support.apple.com/guide/mac-help/change-firewall-settings-on-mac-mh11783/mac)
is separate from the pf rules above. Neither `harden.sh` nor `verify.sh`
manages its app list. Arrange local access before changing it.

1. In System Settings > Network > Firewall, turn on the firewall. In
   **Options**, leave **Block all incoming connections** off when using
   sharing services. Review the allowed apps.
2. For the daemon installed by `tailscale.sh`, allow incoming connections
   to `/usr/local/bin/tailscaled`. Use **+** and **⇧⌘G** to enter the path.
   Keep `mlx-serve` on loopback. It needs no LAN firewall exception.
3. Test a new management connection while you still have local access.
   Wait for [service verification](#verification) before sending an API key.

On macOS 27.3 with Tailscale 1.106.7, enabling the firewall left local
health checks working while HTTPS timed out before TLS. Adding the daemon
to the allow list restored HTTPS. If a client still times out, check
`tailscale serve status`, the daemon's firewall entry and the client's
[tailnet grants](https://tailscale.com/docs/reference/syntax/grants).
Use [policy tests](https://tailscale.com/docs/reference/syntax/policy-file#tests)
to check each intended address family and keep administration ports
closed to inference-only clients.

## Publish the endpoint

From a trusted administrator session on the Mac, inspect
`tailscale serve status`. Keep an existing tailnet-only root proxy to
the local server if it is the only route on the configured HTTPS port.
Stop if Funnel is enabled or another service uses that port.

For a new installation, confirm the local checks in step 5 passed and the
port is free. With the default settings, run
`tailscale serve --bg --https=443 8000`. For a custom `LLM_HTTPS_PORT`,
replace 443 and check the corresponding tailnet grants. Review
`tailscale serve status` again. [Background Serve](https://tailscale.com/docs/reference/tailscale-cli/serve)
persists across restarts.

When changing ports, account for the old route. Only after confirming it
belongs exclusively to this server, remove it with
`tailscale serve --https=OLD_PORT off`, substituting its port number.
Verification requires exactly one URL for this backend. After any change,
[verify the route and service](#verification) before reconnecting clients.

Earlier versions granted Tailscale operator access to the serving login.
Review that grant separately on upgrades. Removing it alone cannot restrict
a macOS administrator. [Tailscale 1.106.7](https://github.com/tailscale/tailscale/blob/v1.106.7/ipn/ipnauth/ipnauth.go#L184-L212)
also grants administrators write access to the standalone daemon.
Enforcing separate permissions requires a non-admin serving account
without operator access. These steps do not migrate the running account.

### Before logout or maintenance

The background HTTPS route can outlive the login service. While the
server is down, another local process could bind its port and receive
requests intended for the server. Pause clients and automatic retries.
If you cannot keep control of the listener, have an administrator
withdraw the dedicated route before stopping the service. Check the
listener and route again before resuming traffic.

## Verification

Run these commands from the Deep Mountain root. Use a trusted checkout and
review its local `config.env`, which is shell code. The verifier refuses
root before loading the shared library or configuration. The installation
and hardening steps above still have their own privilege requirements.

- `sh serve/verify.sh` checks the installed plan and recipe
  pins, running jobs, sandbox, listener, tailnet route, authentication and
  model listing. It also checks the Tailscale daemon, FileVault status and
  the battery watchdog when configured. It probes outbound access with
  network requests. It sends no model prompts.
- `sh serve/verify.sh --inference` runs the same checks
  first. If they pass, it asks each selected model a follow-up question
  and checks per-model buffer limits when switching. This can load
  weights and affect other requests. The default model runs last.

Use a dedicated HTTPS endpoint for this server. Before reading the key,
the verifier requires a single tailnet-only root proxy to the local server,
checks the listener and confirms the running job matches the installed plan.
An extra path on that endpoint stops verification. Check
`tailscale serve status` and review the routes before making changes.

A zero exit status covers the requested checks only. Review any inconclusive
network probes. Neither command verifies the host firewall or SSH policy.

### Administrator checklist

After setup, after network or security changes, and during release
qualification, verify the host separately. Keep a local recovery path.
Run the following read-only system commands directly in a trusted terminal.

```sh
/usr/bin/sudo /sbin/pfctl -s info
/usr/bin/sudo /sbin/pfctl -a com.apple/250.llm-server -sr
/usr/bin/sudo /usr/sbin/lsof -nP -iTCP:22,88,5900 -sTCP:LISTEN
```

1. Check that pf is enabled. Compare the loaded anchor with
   [the rules](config/pf-screensharing.conf). For TCP and UDP ports 88
   and 5900, the tailnet exceptions must precede the blocks.
2. For each listening sharing port, check that a LAN connection fails
   and a new connection from an authorized tailnet client succeeds.
   Check the [application firewall](#macos-application-firewall) separately.
3. Confirm Remote Login is off and port 22 has no listener if SSH is
   unused. If SSH is enabled, use the command below with the login name
   and source address substituted. Repeat for a LAN client and for each
   tailnet address family. Confirm password and keyboard-interactive
   authentication are disabled. Compare `denyusers` with the
   [SSH policy](config/sshd-tailnet-only.conf). The LAN client must be
   denied and the intended tailnet clients must be eligible for key login.

```sh
/usr/bin/sudo /usr/sbin/sshd -T -C 'user=LOGIN,host=verify,addr=SOURCE'
```

Treat missing output or a failed command as an unresolved check. An empty
listener list can be expected when all three services are off. Confirm
their state in System Settings.

### Check client access

After the server and host checks pass, [list the models](clients.md#discover-the-models)
from an approved client. Expect HTTP 200 with the selected IDs when
authenticated and HTTP 401 without a key. If the request times out,
check the [application firewall](#macos-application-firewall). If the
catalog differs, confirm the route and the installed selection before
sending prompts.

## Troubleshoot the login service

Keep clients paused if you cannot verify who owns the listener. As the
serving user, run `python3 serve/service.py paths --home "$HOME"` to locate
the plan and logs. Keep the output private.

| Symptom | Next check |
|---|---|
| Setup stops after installing packages | Check the tailnet connection. Without a tailnet name, the installer saves no model choice. Repeat your selection after joining. |
| A pack is missing | Compare the exact folder in [the catalog](serve.json) with the recipe's output. [Prepare the pack](#prepare-the-packs) before retrying. |
| Login ownership is unclear | Check for a registered system job or an interrupted handoff. Follow [login ownership](#login-ownership) even if the job has no running process. |
| A new launch fails | Check the serving user's desktop session, `mlx-serve.log` and ownership of port 8000. Correct the cause before rerunning the installer. |
| Verification rejects the route | Review [the dedicated proxy](#publish-the-endpoint) before sending a key. The installer leaves publication to an administrator. |
| The GPU context stays lost | Check `mlx-serve-health.log` and the [recovery marker](#recovery). A failed restart request also counts as an attempt. |
| A benchmark left `window.lock` behind | Follow [benchmark recovery](../bench/README.md#a-window). Leave the lock in place until you know which jobs and listeners remain. |

## Login ownership

Run `/usr/bin/python3 -I serve/ownership.py` to check whether
login tools may proceed. It reads local state and prints a generation, a
public identifier for one period of login ownership. It never needs a key.
On macOS, a registered system server, trial or controller, a corresponding
LaunchDaemon plist, or an inconclusive check blocks admission. A job can
restart even when it has no PID.

A machine without a control directory uses `legacy`. Once enrolled, keep
`/private/var/db/deep-mountain-control` in place, including through rollback.
The directory must be owned by root and group wheel with mode 0755.
Only a regular, single-link `mode` file owned by root and group wheel with
mode 0444 containing `1 login `, 32 lowercase hexadecimal digits and a
newline permits login work. Any other state, including a missing file,
puts it on hold. Never delete this directory to clear a refusal.

The installer records the generation in both LaunchAgents. A stale server
stops before reading the key. The monitor checks again under the benchmark
lock before requesting recovery. After a handoff, discard old queued work.
If login ownership has been restored, rerun the installer from the updated
checkout and verify both jobs. The uninstaller also stops if it cannot
confirm an empty Serve configuration or the single dedicated mapping.

These checks detect stale work. They cannot serialize a transition across
accounts. This checkout supplies no system ownership writer. Before any
transfer, coordinate the transition under an administrator lock, drain old
jobs and account for every installed copy, including older model
repositories with their own scripts.
Publish a hold before changing owners and use atomic replacement with a
fresh generation when returning to login mode. The private system gate
stays private.

## The server

[service.py](service.py) reads each selected recipe from this checkout.
[recipes.json](../recipes.json) records the local paths and content digests.
Selected models share an engine and patch set. Adding a model requires a compatible
recipe, a distinct pack and an entry in `models`. The current client format
expects text, optional images and a reasoning map that includes `high`.
Map each supported level to the effort the model accepts. Include `off`
only if the model supports disabling reasoning.

| Field | Effect |
|---|---|
| `build` | Engine folder under `~/.mlx-serve/builds` |
| `env` | `none` ignores launch variables. `process` rejects conflicting values. `per-model` writes individual command-buffer limits and requires engine support. |
| `args` | Server-wide overrides. Resolve flags here when recipes differ or only some specify a flag. |
| `default` | Login model loaded at startup, listed first and selected by generated clients |
| `app_default` | First model for the signed App Sandbox build, required when preparing its plan |
| `models` → `app_sha256` | Digest of a model's served link and reviewed pack and drafter contents for the signed app |
| `models` | Each client ID maps to a recipe, pack folder, display name, input types and thinking levels. |

The served directory contains links to the selected packs. An entry for
each link in `model-settings.json` prevents it from inheriting settings
from the underlying pack. A model can appear in `/v1/models` while unloaded.
Switching may involve loading weights. Check memory, latency and switching
before expanding the configuration.

The LaunchAgent reads the key at startup and requires it even on loopback.
Tailscale Serve forwards to `127.0.0.1:8000`. The
[sandbox profile](config/mlx-serve.sb) denies outbound connections except
loopback. File writes, process execution and Mach IPC remain possible.
The serving account can replace the profile. Verification checks the
installed files, running plan and kernel egress policy.

The login job and the earlier restricted system trial both depend on
`sandbox-exec`. Apple
[deprecated this command](https://developer.apple.com/forums/thread/661939).
The separate [signed trial](app-sandbox.md) uses
[App Sandbox](https://developer.apple.com/documentation/security/app-sandbox).
Changing the default or installing a login job does not enable it.

A failed plan leaves the running service alone. Rerunning `install.sh`
updates the record and restarts the server if the running command, key,
packs, settings or installed launch files require it. After a configuration
change, rerun installation and verification from the same checkout.

### Recovery

A crash ends mlx-serve, and launchd starts it again, at most
once every 30 s. A lost GPU context does not end it. The server logs
`GPU context lost`, refuses every request, and answers `/health` with 503
`{"status":"gpu context lost"}`. `com.llmserver.mlx-serve-health` checks
`/health` every minute. Only that exact response from the expected login
job triggers a restart request. The monitor checks the command and sole
listener before polling, takes `~/.mlx-serve/window.lock` for the decision
and verifies the same process again. A held lock suppresses recovery.
An out-of-memory error or a GPU timeout fails only its request.

The monitor writes `~/.deep-mountain/serve/health-recovery` before requesting
a restart. Even a failed request leaves that marker in place. Inspect the
server and health logs if the service stays down. Two healthy observations
of the same process at least a minute apart clear the marker and allow a
future restart. A benchmark window with a retained lock requires
[manual recovery](../bench/README.md#a-window).

### Health after a model switch

An inference request can finish while the engine still has background
work pending. After switching models, including the final switch back to
the default in `verify.sh --inference`, check readiness again before
restoring a route or measuring latency. A loaded catalog entry alone
does not confirm readiness.

With the same verified owner and listener, HTTP 503 from `/health` with
only `{"status":"warming"}` means wait and recheck health within a bounded
interval. Require HTTP 200 with only `{"status":"ok"}` before proceeding.
Do not resend the chat. A lost GPU context has a different response and
follows the recovery procedure above. If ownership changes or the result
is unclear, stop and investigate.

## Before uninstalling

Work from the Mac or arrange a fallback login first. Uninstall removes
the battery watchdog but leaves power settings in place. On a laptop with
sleep disabled, set `LLM_DISABLE_SLEEP=no` in the machine's `config.env`
and rerun `sudo sh serve/harden.sh` to restore sleep first.

Secure or disable Screen Sharing and Remote Login before proceeding.
Uninstall removes the firewall restrictions and SSH configuration that
limit access to the tailnet and require SSH keys. Sharing can remain on.

Review `tailscale serve status` first. The uninstaller accepts an empty
configuration or a single dedicated mapping to the server. It stops if it
cannot confirm that withdrawing the route leaves no handlers. Run
`sudo sh serve/uninstall.sh` only after reviewing the configuration.
It lists what remains, including the API key, packs, client files and
`launch.json`. A reinstall reuses the saved selection. Use `--choose`
to change it.

## Settings

Place machine overrides in `config.env` at the Deep Mountain root.
Use [config.env.example](../config.env.example) as a reference. Review
this file as shell code before running administrative commands.

| Setting | Default | What it sets |
|---|---|---|
| `LLM_USER` | current user or original caller under `sudo` | The account that runs the server and owns its key |
| `LLM_TAG` | empty: one of your devices | A tag, such as `tag:llm-server`, to join as a tagged device |
| `LLM_DISABLE_SLEEP` | `no` | `yes` keeps a laptop serving with the lid shut |
| `LLM_BATTERY_SHUTDOWN_PCT` | `15` | Where the watchdog shuts a laptop down |
| `LLM_HTTPS_PORT` | `443` | The tailnet HTTPS port of the endpoint |

## What it installs

| Path | Installed by | What |
|---|---|---|
| `/usr/local/bin/tailscaled`, `/Library/LaunchDaemons/com.tailscale.tailscaled.plist` | `tailscale.sh` | The daemon, restarted if it exits |
| `/etc/ssh/sshd_config.d/200-llm-server.conf` | `harden.sh`, with Remote Login on | Keys only, from the tailnet only |
| `/usr/local/etc/llm-server/pf-screensharing.conf`, `/Library/LaunchDaemons/com.llmserver.pf.plist` | `harden.sh` | The pf anchor `com.apple/250.llm-server`, loaded at boot |
| `/usr/local/sbin/llm-battery-watchdog.sh`, `/Library/LaunchDaemons/com.llmserver.batterywatchdog.plist` | `harden.sh`, on a laptop with `LLM_DISABLE_SLEEP=yes` | The battery watchdog, every 60 s |
| `/Library/Logs/llm-server/` | `harden.sh` | The pf job's and the watchdog's errors |
| `~/Library/LaunchAgents/com.llmserver.mlx-serve.plist` | `install.sh` | The server, in your login session, restarted if it crashes |
| `~/Library/LaunchAgents/com.llmserver.mlx-serve-health.plist`, `~/.deep-mountain/serve/mlx-serve-health.sh` | `install.sh`, from `health.py` | The health check, every 60 s |
| `~/.deep-mountain/serve/ownership.py`, `health-started.plist` | `install.sh` | Login check and the last successfully loaded monitor definition |
| `~/.deep-mountain/serve/mlx-serve.sb` | `install.sh`, from `config/mlx-serve.sb` | The sandbox profile the server runs under: no network egress but loopback, mode 644 |
| `~/.config/llm-server/api-key` | `install.sh`, once | The API key, mode 600 |
| `~/.mlx-serve/served/`, `~/.mlx-serve/model-settings.json` | `install.sh` | A link to each served pack, and their per-model settings |
| `~/.deep-mountain/serve/launch.json`, `started`, `clients/` | `install.sh` | The plan it installed, the server's state at its last good start, and the client configs |
| `~/Library/Logs/llm-server/` | launchd | The server's and the health check's logs |

## Prepare an App Sandbox candidate

The [signed trial guide](app-sandbox.md) covers the optional engine build,
local signing, private catalog and inference checks, and rollback.
It requires a unified installation with the selected packs available.
The trial tools never install a service. Pause clients and withdraw the
dedicated route before draining requests. Stop the monitor and then the
live service before starting a trial worker.

For a separate service account, review the
[after-login controller](controller.md). The system job reserves
the port while a Background job starts the worker and an Aqua job supplies
the credential. After a [planned restart](controller.md#planned-restart)
and FileVault login, the supervisor started both jobs automatically.
Qwen4 Spellbreaker answered over HTTPS with the screen locked.
The login installer does not load these jobs.

## Rehearse a model copy

This optional tool checks an existing per-model installation against
its recorded recipe inputs. Run it as the serving user from the Deep
Mountain root. It works offline and does not read the key, start the
engine or install jobs.

```sh
python3 serve/layout.py --model inkling-2-mini
```

The inventory lists relative asset paths, logical sizes, recipe hashes,
settings and proposed links. It checks file types and link targets without
reading the weights. Repeat `--model` for more IDs or omit it for the full
installed selection. A trial may select a single extra without the default.
The current build layout and converted pack metadata are explicit allowlists.
Review unexpected files before changing those lists.

To rehearse a copy, allow space for a full independent copy. Choose an
unused destination in a trusted private directory outside the installation.
Hashing reads all selected files. It checks pinned regular packs and
drafters against the recipe manifests. The remaining hashes, including the
build, converted metadata and local variants, describe the local files.
Check their provenance independently before trusting them.

```sh
umask 077
scratch=$(mktemp -d) || exit 1
scratch=$(cd "$scratch" && pwd -P) || exit 1
python3 serve/layout.py --model inkling-2-mini --hash >"$scratch/review.json"
```

Review the manifest before proceeding. Keep it private. Use the same
selection for the copy.

```sh
python3 serve/layout.py --model inkling-2-mini \
  --manifest "$scratch/review.json" --stage "$scratch/release"
```

The tool verifies each digest, rebuilds relative links and writes
`model-settings.json` keyed to the final served paths. It publishes the
complete tree with an atomic rename that refuses an existing destination.
A repeat verifies the existing tree, copies zero assets and stops on drift.
After an interruption, inspect any leftover `.stage-*` directory before
removing your own scratch files.

The copy remains owned by the caller. A separate administrator step would
be needed to install protected assets for another identity, regenerate
settings for that location and verify ownership. Never run this checkout
with sudo to create a protected release.

## File credentials for a separate system job

The optional `file-launch` command checks a credential as the unprivileged
serving account. It emits a launch specification for review and leaves
the login job and installed files alone. It starts no processes. Use a
trusted copy of the installed `launch.json` as `PLAN`, the absolute path
to a reviewed release as `ASSETS` and an absolute server key path.
Keep the key outside the release. Supply a clean environment and protect
the specification from changes by the service before client use.

    python3 serve/service.py file-launch --plan "$PLAN" \
        --asset-root "$ASSETS" --key-file "$SERVER_KEY_FILE" >"$SPEC"

The command uses the release's `builds` and `served` directories, disables
plugins and sets `--api-key-file` and `--api-key-strict`. It accepts only
reviewed recipe flags and no process-wide recipe environment. Check the
assets, job ownership, sandbox, settings and launch evidence separately.
The specification contains paths and arguments. Keep it local.

Use separate regular files for the server and client, each owned by its
reader with mode 0600 and a single link. Keep each file under 4096 bytes,
including whitespace, with one nonempty bearer token. Never put the
credential in shell arguments, environment variables, job definitions
or logs. Check that process listings and logs stay clear during qualification.

For a [restricted trial](#prepare-a-restricted-trial), use its reviewed
`client.json` as the specification. When checking the command separately
with `file-launch`, append `--port "$TRIAL_PORT"` for either trial mode.
Add `--model "$MODEL_ID"` only for a single-model trial. Provision a fresh
throwaway credential privately for both sides. Trial ports reject the
default key path and support only
local checks. They cannot detect a copy of a production key at a different
path. Keep the original personal key intact for clients and rollback.
Copying it to the service for cutover requires separate approval.

From an ordinary client login on the serving Mac, run the local check.
Check HTTPS separately for a production service only.

    time sh serve/verify.sh --client local "$SPEC" "$CLIENT_KEY_FILE"
    time sh serve/verify.sh --client https "$SPEC" "$CLIENT_KEY_FILE"

These checks expect the system job `com.llmserver.mlx-serve` or its
`-trial` counterpart. They stop before reading the key if the login cannot
confirm the job's identity, exact command and sole loopback listener.
The client check uses `/usr/bin/python3` and the macOS `netstat -anv -p tcp`
report. In a system-job trial, the ordinary login could see the listener
owner in that report on both launches. The same login could not confirm
the listener with `lsof`. The report was empty when invoked through
Homebrew Python on the test machine. An unfamiliar report format, missing
ownership data or another listener on the port stops verification.
Keep the verifier unprivileged and inspect the job separately if it stops.

HTTPS also requires the dedicated tailnet route. Both modes check health,
401 responses for missing and wrong keys, protected metrics and a 200
response listing the expected models and contexts. They send no prompts
and skip administrative checks. Record startup and verification times
separately for comparison with the login job.

## Prepare a restricted trial

This earlier system job uses `sandbox-exec`. The
[signed app](app-sandbox.md#protected-copy-checks) has a separate
controller and runs the worker under Apple App Sandbox.

This opt-in path prepares a temporary system job for **one model** by default.
An explicit second mode prepares **the full installed selection** for testing
model switches. Both modes use one engine, one gate and one trial port. The
login installer, health job, model selection and client routes stay in
place. Neither command registers or starts a job. Keep the trial files
private and outside the checkout. Do not run checkout code as root.

From the login that owns the existing installation, use the reviewed
single-model manifest and physical private scratch directory from
[the copy rehearsal](#rehearse-a-model-copy). Set `TRIAL_ACCOUNT` to a
dedicated local account with a matching primary group, a disabled shell
(`/usr/bin/false`) and a separate home directly under `/private/var/db`.
Check group membership, effective access and disabled login separately.

```sh
cc -Wall -Werror -O2 serve/trial-exec.c -o "$scratch/trial-exec"
python3 serve/trial.py prepare --account "$TRIAL_ACCOUNT" \
  --manifest "$scratch/review.json" --tag first --launcher "$scratch/trial-exec" \
  --out "$scratch/candidate"
```

To test switching after checking the individual models, generate a separate
manifest with `layout.py --hash` and no `--model` arguments. Review it before
continuing. The selection must include the catalog default and at least one
other installed model. Check the space needed for the complete release.

```sh
python3 serve/trial.py prepare --installed-selection \
  --account "$TRIAL_ACCOUNT" --manifest "$scratch/all-reviewed.json" \
  --tag shared --launcher "$scratch/trial-exec" --out "$scratch/shared"
```

The shared job uses the catalog default and scans its own served directory.
Check every per-model settings entry and the combined recipe flags. Use
`trials/shared/` in the procedure below and a fresh disposable credential.
Keep each earlier trial disabled. In the live check, confirm the full catalog,
request each model by ID, verify which model answered and switch back to
the default last. Wait for readiness after each switch. Passing separate
single-model trials alone does not establish switching or memory behavior.

For a separate [two-start cache trial](cache-trial.md), add the cache
option **during preparation**. The default profiles above deny file
writes. The optional profiles allow a dedicated Metal cache on both
starts and completion file creation on the first start only. None of
these trial profiles changes the installed login service.

Review `trial.json` against the pinned recipe, catalog, release contents
and independently checked launcher. The record includes the expected
engine command, IDs, hashes, links and settings. Keep its SHA-256 separately.
Check the job, profile and `client.json` against that record. Preparation
reads the existing inventory and hashes the launcher. Verification reads
all staged assets. A local hash alone cannot establish provenance.

### Separate administrator preparation

Staging and startup require a separate maintenance procedure. The
verifier expects the following layout under `/private/var/db/deep-mountain`.
Keep every ancestor physical and under administrator control. A writable
parent permits replacement of a read-only child. See Apple's [secure
file operations guide](https://developer.apple.com/library/archive/documentation/Security/Conceptual/SecureCodingGuide/Articles/RaceConditions.html).

- Keep one stable, root-owned `gate` file at the base. Use the service
  group and mode 0640. Never replace its inode during coordination.
- Under `trials/first/`, put the reviewed `trial-exec`, `job.plist`,
  `trial.sb` and `runtime-home/.mlx-serve/model-settings.json`. Populate
  `release/` with exactly the manifest's files and relative links.
  Omit the scratch copy's top-level settings file. Each served path gets
  its own entry, including an empty object when no override applies.
- Use root ownership, the service group, directories and executables
  0750, data 0640, no extra ACLs and no hard links. Keep review records
  and the client's specification elsewhere. Supply a fresh disposable
  `secrets/trial-key` owned by the serving account, mode 0600. Follow the
  [file credential rules](#file-credentials-for-a-separate-system-job).
  Leave the `enabled` marker absent during verification.

Check backup coverage for the release and disposable secrets separately
before writing either. Use an account that can inspect the protected paths.
Keep configuration and recovery records backed up. If you exclude a
reproducible release, retain its reviewed manifest and verified sources.
Generate a fresh trial credential after a restore.

Run the following from a trusted read-only copy of the verification
tools under the **serving identity**, in a clean environment. Supply the
independently recorded digest and the reviewed record on standard input.

```sh
python3 -B trial.py verify --sha256 "$REVIEW_SHA256" < "$REVIEW"
```

Include `cache_trial.py` and `cache_inventory.py` with the trusted verifier.
Verification covers the files at that point in time. Keep them protected
afterward. Check the live job, sandbox, listeners, host policy and available
memory separately. The default trial profile denies file writes, forks and network
access except for the trial loopback listener. It limits reads of personal
homes. It leaves other capabilities, including Mach IPC, available.

### Maintenance boundary

Do not start alongside a login server, a benchmark or another GPU owner.
Arrange exclusive maintenance before registering the temporary job. Existing
benchmarks check job registration but do not acquire this gate. Keep client
traffic paused and the trial off the network. Never put the trial plist in
a startup directory.

For a live rehearsal, keep local recovery and independent management
available. Record the original job states and any dedicated Serve mapping.
Check for active requests. If the route is shared or its ownership is
unclear, stop. With network authorization, withdraw only the dedicated
mapping **before** releasing the backend port. A persistent proxy can
forward real requests to a replacement listener. Confirm the mapping is
absent and the requests have drained. Stop the login health monitor first,
then the server. Prevent automatic relaunch and verify both jobs, the
listener and the GPU workload are gone before starting the trial.

The job requires an explicit start. The launcher takes the exclusive gate,
checks a root-owned `enabled` file in the trial directory containing exactly
`trial` and a newline, then replaces itself with the sandboxed engine.
Use the same ownership and mode as the gate. Create or remove the marker
only while holding the gate. It permits another explicit start until removed.
There is no automatic restart. For an authorized trial, check the exact
listener and use the local client verifier with the reviewed client spec
and separate disposable client key. On exit, unload the trial job, confirm
the gate is free, remove the marker under lock and check the listener is
gone before restoring the login service. A stopped, registered job still
blocks a benchmark.

On success or failure, confirm the trial is unloaded and its ports and
gate are free. Restore the original login server and check the exact
process, sole loopback listener, health, authentication and loaded model.
Restart the monitor. Restore only the saved mapping after local checks
pass. Repeat [verification](#verification) and check the monitor's next
run. If listener ownership or authentication is uncertain, keep the route
closed and recover locally.

## Tests

    python3 serve/test_serve.py
    python3 serve/test_service.py
    python3 serve/test_health.py
    python3 serve/test_ownership.py
    python3 serve/test_guard_shell.py
    python3 serve/test_verify.py
    python3 serve/test_credentials.py

No root, and nothing on the machine changes. The battery watchdog runs with
stubs in place of `pmset`, `logger` and `shutdown`. The server renders into a
scratch home with test recipes, and the health check runs
with simulated jobs, sockets and HTTP responses.
