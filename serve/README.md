# Set up the Mac

One mlx-serve LaunchAgent serves the models in [serve.json](serve.json).
Use **one model checkout** for machine administration. Initialize its
`deep-mountain/` submodule and run the commands below from the model
repository root. Each checkout has its own [config.env](#settings).
Running `harden.sh` from a different one can reset sleep and battery settings.

Before changing the Mac, [check pack availability](#prepare-the-packs).
The installer requires every configured pack, including any variants.
There is no per-machine subset switch.

## Steps on a new Mac

Start with Git, Python 3 and [Homebrew](https://brew.sh/) available.
For a local engine build, verify `xcrun -sdk macosx metal --version`.
If the Metal compiler is missing, install the Xcode Metal toolchain with
`xcodebuild -downloadComponent MetalToolchain`.

1. **Prepare the tailnet.** In the
   [Tailscale admin console](https://login.tailscale.com/admin), check these settings.
   - In **DNS**, turn on **MagicDNS** and **HTTPS Certificates**.
     Certificates are public, so the machine's tailnet name appears in
     Certificate Transparency logs.
   - In **Access controls**, paste
     [`config/tailscale-policy.hujson`](config/tailscale-policy.hujson) if
     the tailnet has no policy of its own. The file **replaces** the whole
     policy, so to keep rules you need, add only its grant. For a tagged
     server, follow the comment at the end of the file and set `LLM_TAG`.
   - In **Settings > Device management**, turn on **Device approval**.
2. **Install the software** as your normal user with
   `sh deep-mountain/serve/install.sh`. It checks the Mac (Apple Silicon,
   macOS 26.2 or later), installs Homebrew's `tailscale`, `cmake` and
   `webp`, and warns if the Tailscale app is installed, which you should
   quit and remove. Before the Mac is on the tailnet it stops there.
3. **Join the tailnet** with `sudo sh deep-mountain/serve/tailscale.sh`. It runs
   a root-owned copy of `tailscaled` as a system daemon, so the tailnet is up
   at boot, and makes your account Tailscale's operator, so the model's
   server needs no sudo to publish itself. The first time, it prints a login
   URL. Approve the machine on the admin console's **Machines** page, and
   **disable key expiry** for it there. A `sudo brew services` tailscaled is
   replaced, and the tailnet drops while it restarts.
4. [Prepare the packs](#prepare-the-packs) and build the engine as the
   serving user. Return to the machine checkout.
5. **Start the server** with `sh deep-mountain/serve/install.sh` in your
   login session. On a Mac already connected to the tailnet, the first
   install command can reach this step immediately.
6. [Prepare access and harden](#harden) with
   `sudo sh deep-mountain/serve/harden.sh`.
7. **Verify** with `sudo sh deep-mountain/serve/verify.sh` while logged in.
   It checks the running plan, sandbox, recipe pins, endpoint and key,
   asks each model a question and checks host security and power settings.
   Resolve failures before [connecting clients](clients.md).

After upgrading Tailscale, rerun `sudo sh deep-mountain/serve/tailscale.sh`
to refresh the daemon. Expect a brief disconnect.

## Before uninstalling

Work from the Mac or arrange a fallback login first. Uninstall removes
the battery watchdog but leaves power settings in place. On a laptop with
sleep disabled, set `LLM_DISABLE_SLEEP=no` in the machine's `config.env`
and rerun `sudo sh deep-mountain/serve/harden.sh` to restore sleep first.

Secure or disable Screen Sharing and Remote Login before proceeding.
Uninstall removes the firewall restrictions and SSH configuration that
limit access to the tailnet and require SSH keys. Sharing can remain on.

Then run `sudo sh deep-mountain/serve/uninstall.sh`. It lists what remains,
including the API key, packs, client files and `launch.json`.

## Prepare the packs

Inspect the configuration that **this checkout** will install. The check
validates the configuration against [the registry](../recipes.json).
The inventory below also looks for each pack's `config.json`.

```sh
python3 deep-mountain/serve/service.py check
python3 - <<'PY'
import json
from pathlib import Path
root = Path("deep-mountain")
service = json.loads((root / "serve/serve.json").read_text())
recipes = json.loads((root / "recipes.json").read_text())["recipes"]
for name, model in service["models"].items():
    recipe = recipes[model["recipe"]]
    pack = Path.home() / ".mlx-serve/models" / model["pack"]
    state = "present" if (pack / "config.json").is_file() else "missing"
    print("*" if name == service["default"] else "-", name, state, model["pack"],
          recipe["repo"], recipe["commit"] or "HEAD")
PY
```

The star marks the default. Verify weights against the model's own manifest.
A present configuration file alone cannot establish integrity. A recipe
describes one pack. If another entry uses the same recipe with a different
pack, arrange that variant separately before proceeding.
See [release limitations](../docs/releases.md#what-a-release-does-not-pin).

1. Keep the machine checkout on the intended Deep Mountain revision.
   When a recipe pin differs from the model checkout's commit, prepare
   that recipe in a separate checkout at the printed revision. Initialize
   its submodule with `git submodule update --init`.
2. Use the pinned README only for the engine build and pack preparation.
   Its submodule can target an older service. Ignore any server setup
   instructions there, including those printed by a converter. Run all
   `serve/` commands from the machine checkout. Before running
   `sh deep-mountain/bench/build.sh`, check that `src` in the recipe's
   bench settings points to a dedicated build tree. A rebuild forces a
   checkout and cleans untracked files there. **Preserve local work first.**
3. A matching installed binary lets the builder skip the source checkout.
   If the pack needs conversion, check that repository's source pin and
   converter before fetching weights. The following prepares a missing tree
   and checks the revision without changing an existing tree.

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
then repeat the inventory from the machine checkout.

## The server

[service.py](service.py) resolves each recipe at its pinned commit. A null
pin tracks the default branch during development and fails repository checks.
All models share an engine and patch set. Adding a model requires a compatible
recipe, a distinct pack and an entry in `models`. The current client format
expects text, optional images and a reasoning map that includes `high`.

| Field | Effect |
|---|---|
| `build` | Engine folder under `~/.mlx-serve/builds` |
| `env` | `none` ignores launch variables. `process` rejects conflicting values. `per-model` writes individual command-buffer limits and requires engine support. |
| `args` | Server-wide overrides. Resolve flags here when recipes differ or only some specify a flag. |
| `default` | Model loaded at startup, listed first and selected by generated clients |
| `models` | Each client ID maps to a recipe, pack folder, display name, input types and thinking levels. |

The served directory contains links to the configured packs. An entry for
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

A failed plan leaves the running service alone. Rerunning `install.sh`
updates the record and restarts the server if the running command, key,
packs, settings or installed launch files require it. After a configuration
change, update the machine checkout's submodule and rerun install and verify.

### Recovery

A crash ends mlx-serve, and launchd starts it again, at most
once every 30 s. A lost GPU context does not end it. The server logs
`GPU context lost`, refuses every request, and answers `/health` with 503
`{"status":"gpu context lost"}`. `com.llmserver.mlx-serve-health` checks
`/health` every minute and then restarts the server, unless a GPU job holds
`~/.mlx-serve/window.lock`. An out-of-memory error or a GPU timeout fails
only its request.

## Harden

Turn on FileVault first (`sudo fdesetup enable`) and store the recovery key
off the Mac. Plan for local unlock after a restart before relying on
Screen Sharing. The server runs in the serving user's login session. In
System Settings > General > Sharing > **Screen Sharing**, allow only your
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

Place machine overrides in the model checkout’s local `config.env`.

| Setting | Default | What it sets |
|---|---|---|
| `LLM_USER` | whoever ran `sudo` | The account that runs the server and owns its key |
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
| `~/Library/LaunchAgents/com.llmserver.mlx-serve-health.plist`, `~/.deep-mountain/serve/mlx-serve-health.sh` | `install.sh`, from `config/mlx-serve-health.sh` | The health check, every 60 s |
| `~/.deep-mountain/serve/mlx-serve.sb` | `install.sh`, from `config/mlx-serve.sb` | The sandbox profile the server runs under: no network egress but loopback, mode 644 |
| `~/.config/llm-server/api-key` | `install.sh`, once | The API key, mode 600 |
| `~/.mlx-serve/served/`, `~/.mlx-serve/model-settings.json` | `install.sh` | A link to each served pack, and their per-model settings |
| `~/.deep-mountain/serve/launch.json`, `started`, `clients/` | `install.sh` | The plan it installed, the server's state at its last good start, and the client configs |
| `~/Library/Logs/llm-server/` | launchd | The server's and the health check's logs |

## Tests

    python3 deep-mountain/serve/test_serve.py
    python3 deep-mountain/serve/test_service.py

No root, and nothing on the machine changes. The battery watchdog runs with
stubs in place of `pmset`, `logger` and `shutdown`. The server renders into a
scratch home, from recipes in scratch model repos, and the health check runs
with stubs in place of `launchctl` and `curl`.
