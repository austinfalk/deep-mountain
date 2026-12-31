# Deep Mountain

Run **Qwen4 35B A3B Spellbreaker** on an Apple silicon Mac. One
[mlx-serve](https://github.com/ddalcu/mlx-serve) process serves an
OpenAI-compatible API. The model runs inside Apple App Sandbox.

## Start here

Use a Mac with **64 GiB of unified memory**, macOS 26.2 or later, APFS,
Xcode with the Metal compiler, a valid Apple Development signing identity,
Git, Python 3.9 or later and CMake. See [Mac setup](serve/README.md)
for tool checks, disk use and signing.

Run this from the checkout root as your normal user.

```sh
./deep-mountain start
```

The first start builds the pinned engine, prepares **one model**, signs
the app and checks its local API. The [base download](recipes/qwen4-35b-a3b/config/model-pack.sha256)
alone is 56.7 GiB. Setup uses regular Qwen4 data to build Spellbreaker.
Only Spellbreaker stays in the app.

When you see `Ready`, try a question in another terminal in the checkout.

```sh
./deep-mountain ask "What is 3 + 3? Reply with one digit."
```

Expect `6`. Press **Ctrl-C** in the server terminal to stop. The next
`start` verifies and reuses the signed app. Each run gets a new local port
and key. [Connect a client](serve/clients.md) without copying the key.

## Start automatically after login

On a fresh Mac, run `./deep-mountain install` from the serving login.
It prepares the same signed app, asks for administrator approval and
installs a restricted service. After `Ready` you can close the terminal.
Check it with `./deep-mountain status`. Use `./deep-mountain restart` to
drain requests and replace the worker without rebooting. To pause
service until a manual start or the next boot, use `./deep-mountain stop` and
resume with `./deep-mountain start` from the same login.

Read the [installation guide](serve/controller.md) first. The service
uses loopback by default. Private HTTPS is optional. The installer
still needs end-to-end verification on a clean Mac.
For an existing installation, follow the [signed upgrade procedure](serve/controller.md#upgrade).

## Choose models

`./deep-mountain plan` shows the fresh selection offline. To include
other models, [choose them on the first start](serve/README.md#choose-models).
The same worker can serve up to four IDs.

| Model | ID |
|---|---|
| Qwen4 Spellbreaker · default | `qwen4-35b-a3b-spellbreaker` |
| Qwen4 | `qwen4-35b-a3b` |
| Inkling 2 Mini | `inkling-2-mini` |
| Inkling 2 Mini Spellbreaker | `inkling-2-mini-spellbreaker` |

## Go further

- [How the signed worker runs](serve/app-sandbox.md) covers the sandbox, credentials and trust boundaries.
- [Contributing](CONTRIBUTING.md) covers recipes, [benchmarking](bench/README.md) and [release checks](docs/releases.md).
- [Engine comparison](docs/engine-2026-12-29.md) covers the new upstream pin and its limits.
- [Measurements](docs/app-candidate.md) describe the tested worker and its limits. The new setup command still needs a full build and launch on a clean Mac.

[Report a security issue privately](SECURITY.md) · [MIT license](LICENSE)
