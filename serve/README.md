# serve/

Sets up the Mac that serves the models: Tailscale as a system daemon, the
tailnet's policy, the hardening (SSH, pf rules for Screen Sharing, power),
the battery watchdog, and the model server: one mlx-serve LaunchAgent that
serves every model [`serve.json`](serve.json) lists, each launched as its
recipe says, behind an API key on the tailnet. A model repo holds the recipe
and makes the pack; `deep-mountain/bench/build.sh` builds the engine.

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
2. **Install the software**, as your normal user:
   `sh deep-mountain/serve/install.sh`. It checks the Mac (Apple Silicon,
   macOS 26.2 or later), installs Homebrew's `tailscale`, `cmake` and
   `webp`, and warns if the Tailscale app is installed, which you should
   quit and remove. Before the Mac is on the tailnet it stops there.
3. **Join the tailnet:** `sudo sh deep-mountain/serve/tailscale.sh`. It runs
   a root-owned copy of `tailscaled` as a system daemon, so the tailnet is up
   at boot, and makes your account Tailscale's operator, so the model's
   server needs no sudo to publish itself. The first time, it prints a login
   URL. Approve the machine on the admin console's **Machines** page, and
   **disable key expiry** for it there. A `sudo brew services` tailscaled is
   replaced, and the tailnet drops while it restarts.
4. **Build the engine and make the packs** that `serve.json` names, as
   each model's repo says: `sh deep-mountain/bench/build.sh` in the repo
   whose recipe pins the build, then the repo's pack script.
5. **Start the server:** `sh deep-mountain/serve/install.sh` again. See
   [The server](#the-server).
6. **Harden:** `sudo sh deep-mountain/serve/harden.sh`. See below.
7. **Verify:** `sudo sh deep-mountain/serve/verify.sh`, logged in on the
   Mac. It checks the server, its sandbox, the recipe pins it was installed
   from, the endpoint and its key, asks
   each model a question, then checks `tailscaled`, FileVault, SSH, pf and
   the watchdog, and exits with the number of failures.
8. **Connect a client:** [clients.md](clients.md).

After a `brew upgrade tailscale`, run `tailscale.sh` again: it copies the
new `tailscaled` and restarts it. `sudo sh deep-mountain/serve/uninstall.sh`
removes the server and what `harden.sh` installed, and lists what it leaves
on purpose.

## The server

[`serve.json`](serve.json) holds what is the machine's choice, not one
recipe's. `service.py` reads it with each model's recipe, from the model's
repo at the commit [`recipes.json`](../recipes.json) pins, or at its default
branch's HEAD while it pins none, and `install.sh` renders and starts the
result. A pinned install is what a release records and what
[`docs/releases.md`](../docs/releases.md) describes; a null commit is the
development setting, which `scripts/check.sh` keeps off main.

| Field | What it chooses |
|---|---|
| `build` | The mlx-serve build, a folder under `~/.mlx-serve/builds` |
| `env` | How the recipes' `launch.env` applies: `none`, `process` (to the whole server; recipes that set a variable differently stop it) or `per-model` (each recipe's command-buffer limits as its model's settings in `~/.mlx-serve/model-settings.json`, which needs a build with the per-model buffer-limits patch) |
| `args` | Server-wide flags. Every flag a recipe sets applies to the one process, so a flag the recipes disagree on, or one sets and another leaves out, stops the install until `args` settles it. A flag here wins over the recipes, even where they agree |
| `default` | The model loaded at start, listed first, and the clients' default |
| `models` | Each served model by the id clients use: its `recipe`, its `pack` under `~/.mlx-serve/models`, and what clients show (`name`, `input`, `thinking`: pi's levels to the model's effort words) |

serve/ sets the rest itself: `--model` the default and `--model-dir` a folder
of links to the packs, so `/v1/models` lists only the served models;
`--host 127.0.0.1 --port 8000` for `tailscale serve`; `--api-key-env` and
`--api-key-strict`, so the key stays off the command line and loopback
clients, `tailscale serve` among them, need it too; `--log-file off`, since
launchd writes the log. The LaunchAgent's shell reads the key from its file
at each start. Each served link has its own entry in
`~/.mlx-serve/model-settings.json`, empty unless `env` is `per-model`:
mlx-serve falls back to an entry keyed by the pack's real path, such as a
bench step's or the mlx-serve app's, only for a link with none.

**The sandbox.** The LaunchAgent does not start the build itself. It runs
`/usr/bin/sandbox-exec -f ~/.deep-mountain/serve/mlx-serve.sb`, installed
from [`config/mlx-serve.sb`](config/mlx-serve.sb), with the build and its
flags. The profile refuses every outbound connection but loopback,
unix-domain sockets included, so the server cannot reach the network at
all, while `tailscale serve` still reaches it on 127.0.0.1. There is no
setting for it.

It stops egress and nothing else. Mach IPC, file writes and exec stay
allowed, so it is **not** containment of an attacker who can run code as
that account: `~/.deep-mountain/serve` is writable by the account the
profile confines, so such an attacker could put a profile of its own in
place of `mlx-serve.sb` and let the server restart under it. `verify.sh`
compares the installed profile and the LaunchAgent with this checkout's
byte for byte, which is **detection at the next verify, not prevention**,
and it is why a root-owned profile would buy nothing: replacing a file by
renaming needs the directory, not the file.

`sandbox-exec` execs the build in place, so the running process shows the
build alone and the wrapper appears only in the LaunchAgent. `verify.sh`
reads it there, asks the kernel whether the server's own process refuses
outbound connections, and checks that the running server started from the
plan and profile installed now. The plan installs nothing unless
`sandbox-exec` can run a command under the profile, and a change to either
the profile or the LaunchAgent restarts the server on the next
`install.sh`.

When the plan stops on a problem, `install.sh` installs and restarts
nothing. Otherwise it restarts the server unless the server runs the
recorded plan's command line, takes the key, and started with what is
installed now: the LaunchAgent, the served packs (one made again in place
counts) and their settings, as `~/.deep-mountain/serve/started` records at
each good start. It records the plan in
`~/.deep-mountain/serve/launch.json`, with each recipe's commit and whether
`recipes.json` pinned it, and writes the client configs beside it. A change
to `serve.json` lands with a deep-mountain pointer bump, then `install.sh`
again.

**Restarts.** A crash ends mlx-serve, and launchd starts it again, at most
once every 30 s. A lost GPU context does not end it: mlx-serve logs
`GPU context lost`, refuses every request, and answers `/health` with 503
`{"status":"gpu context lost"}`. `com.llmserver.mlx-serve-health` checks
`/health` every minute and then restarts the server, unless a GPU job holds
`~/.mlx-serve/window.lock`. An out-of-memory error or a GPU timeout fails
only its request.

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
| `LLM_HTTPS_PORT` | `443` | The tailnet HTTPS port of the endpoint |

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
| `~/Library/LaunchAgents/com.llmserver.mlx-serve.plist` | `install.sh` | The server, in your login session, restarted if it crashes |
| `~/Library/LaunchAgents/com.llmserver.mlx-serve-health.plist`, `~/.deep-mountain/serve/mlx-serve-health.sh` | `install.sh`, from `config/mlx-serve-health.sh` | The health check, every 60 s |
| `~/.deep-mountain/serve/mlx-serve.sb` | `install.sh`, from `config/mlx-serve.sb` | The sandbox profile the server runs under: no network egress but loopback, mode 644 |
| `~/.config/llm-server/api-key` | `install.sh`, once | The API key, mode 600 |
| `~/.mlx-serve/served/`, `~/.mlx-serve/model-settings.json` | `install.sh` | A link to each served pack, and their per-model settings |
| `~/.deep-mountain/serve/launch.json`, `started`, `clients/` | `install.sh` | The plan it installed, the server's state at its last good start, and the client configs |
| `~/Library/Logs/llm-server/` | launchd | The server's and the health check's logs |

`lib.sh` holds the machine's paths and `service.py` the server's, and
`test_serve.py` checks that the templates in `config/` match them. `tailscale.sh` and `verify.sh` compare the installed
tailscaled plist with its template byte for byte, so an edit to the
template, even to a comment, restarts `tailscaled` on the next run. The test
pins its hash.

## Tests

    python3 serve/test_serve.py
    python3 serve/test_service.py

No root, and nothing on the machine changes. The battery watchdog runs with
stubs in place of `pmset`, `logger` and `shutdown`. The server renders into a
scratch home, from recipes in scratch model repos, and the health check runs
with stubs in place of `launchctl` and `curl`.
