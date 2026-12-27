# Deep Mountain

Deep Mountain runs an OpenAI-compatible chat server on an Apple silicon Mac.
One [mlx-serve](https://github.com/ddalcu/mlx-serve) process handles text
and images for the Qwen4 35B A3B and Inkling 2 Mini models you select.
Clients use an API key locally or over HTTPS on a private Tailscale network.

## Choose how to run it

| Deployment | Login service | Signed App Sandbox worker |
|---|---|---|
| Starts with | Regular Qwen4 (`qwen4-35b-a3b`) | Qwen4 Spellbreaker (`qwen4-35b-a3b-spellbreaker`) |
| Runs as | The signed-in user | A separate service account in the [after-login deployment](serve/controller.md) |
| Isolation | A profile for the deprecated `sandbox-exec` tool restricts outbound connections | Apple App Sandbox confines the worker. A controller supplies the listening socket. |
| What you get here | [Installer and verification tools](serve/README.md) | [Local build and trial tools](serve/app-sandbox.md) and [controller source](serve/controller.md). You supply the protected installation. |

**`sh serve/install.sh` installs the login service.** Selecting Spellbreaker
as an extra keeps the same launcher.

For a [signed trial](serve/app-sandbox.md#build-from-the-unified-checkout),
you can build the app locally with just Qwen4 Spellbreaker. The
[after-login controller](serve/controller.md) requires **all four packs**,
the regular and Spellbreaker variants of both Qwen4 and Inkling. The
recipes prepare the regular packs. You supply the Spellbreaker packs
and a signing identity. The repository ships no weights or signed app.

Already have a server? [Connect a client](serve/clients.md) and select an
ID from `/v1/models`. The model your client requests can differ from the
one the server loads first.

## Inspect the catalog offline

Run these commands from the checkout root with Python 3.9 or later.
They need no API key, model downloads or running server.

```sh
python3 scripts/check-recipe.py --registry
python3 serve/service.py models --home "$HOME"
```

The first command prints `ok` after checking the [recipes](recipes.json),
weight manifests and patches. The second lists the [catalog](serve/serve.json)
and the packs it finds for your account. A **pack** is the directory of
files the engine loads. Expect `missing` on a fresh Mac. `present` means
the directory contains `config.json`. Verify the weights with the pack's
manifest before use.

## Set up a Mac

The [installer](serve/install.sh) requires macOS 26.2 or later and Homebrew.
The [recipes](recipes/) target a 64 GB M1 Max. The [login service](serve/service.py)
checks installed memory against each selected recipe's requirement.

1. Follow [Set up the Mac](serve/README.md#steps-on-a-new-mac). Review any
   local `config.env` first. Setup scripts execute it as shell code.
2. At the pack step, [prepare regular Qwen4](recipes/qwen4-35b-a3b/README.md#prepare-the-pack).
   The login service always includes it. [Inkling](recipes/inkling-2-mini/README.md)
   and the [other variants](serve/README.md#choose-models) are optional.
3. Finish the [host and service checks](serve/README.md#verification) before
   [connecting clients](serve/clients.md). Each client controls which tools
   the model can use.

## Work on Deep Mountain

- [Trace a model ID to its recipe, change a build and check your work](CONTRIBUTING.md).
- [Compare model settings](bench/README.md) or read the [signed worker measurements](docs/app-candidate.md).
  A benchmark window can interrupt the login service.
- [Review the handoff and restart results](serve/controller.md#live-handoff)
  or [reproduce an earlier release](docs/releases.md).

## Moving from separate model repositories

The recipes now live in this checkout. Keep your previous installation
available for rollback and [transfer the machine settings](docs/releases.md#moving-from-separate-model-repositories)
before running the installer.

[Report a security issue privately](SECURITY.md) · [MIT license](LICENSE)
