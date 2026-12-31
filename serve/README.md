# Set up the Mac

Use the [root command](../deep-mountain) as your normal user. It builds
and starts a local server. You need no existing server, model directories,
API key, tailnet or `config.env`. The foreground command leaves accounts
and login jobs alone. For a persistent server, follow the
[automatic startup guide](controller.md).

## Prerequisites

- Apple silicon running macOS 26.2 or later. Both [recipes](../recipes.json)
  specify 64 GiB of unified memory. Run a native arm64 terminal.
- A local APFS home directory. Setup uses copy-on-write clones for staging.
  Budget for the downloads below, the engine build, temporary conversions
  and the finished app. Allow space beyond the initial download.
- Xcode with the Metal compiler and a valid **Apple Development** identity
  with its private key available to the signing user. Use Xcode's account
  settings to manage certificates. The first signature can prompt for
  Keychain access. No certificate or private key belongs in the checkout.
- Git, Python 3.9 or later and CMake. Inkling conversion also needs
  `python3.12` on `PATH`. The Qwen4 build uses no Python ML packages.

Check the tools from the repository root.

```sh
python3 --version
git --version
xcrun -sdk macosx metal --version
cmake --version
./deep-mountain plan
```

If the Metal compiler is missing, run `xcodebuild -downloadComponent MetalToolchain`.
With [Homebrew](https://brew.sh/), install CMake with
`brew install cmake`. For Inkling, add `brew install python@3.12`.

## Choose models

To serve only Qwen4 Spellbreaker, run `./deep-mountain start`. To add a
model, specify its [ID](../README.md#choose-models) on the **first** build.
For example, the following pair previews and then serves both Qwen4 variants.

```sh
./deep-mountain plan --model qwen4-35b-a3b
./deep-mountain start --model qwen4-35b-a3b
```

Repeat `--model` for additional IDs or use `--all` for all four. The
default is always included. Setup rejects duplicates and unknown names.
`plan` previews a fresh selection with no downloads or Keychain access.
`build` accepts the same selection and stops after signing and verification.
`install` accepts the same selection for automatic startup.

| Selection | Downloads for the model |
|---|---|
| Qwen4 Spellbreaker | [Pinned 8-bit Qwen4](../recipes/qwen4-35b-a3b/config/model-pack.sha256) and [edited attention tensors](../docs/releases.md#pack-verification) |
| Add regular Qwen4 | Reuses the same base download |
| Add either Inkling | [Source weights](../recipes/inkling-2-mini/config/model-source.sha256) and [drafter](../recipes/inkling-2-mini/config/draft-source.sha256), about 19.7 GiB together |
| Add Inkling Spellbreaker | Also fetches its edited attention tensors. Both Inkling variants share one conversion and drafter. |

Setup checks the [source pins](spellbreaker.py), verifies each downloaded
file or tensor and checks the finished pack against its [catalog digest](serve.json).
It uses anonymous HTTPS. You can keep the default or install both Qwen4
variants without downloading Inkling.

## Start and verify

If you installed [automatic startup](controller.md#manage-the-service),
`./deep-mountain start` manages the installed service. It uses the enrolled
models and asks for administrator approval when resuming a stopped worker.

For a foreground session on an unenrolled Mac, run `./deep-mountain start`.
Wait for `Ready` before connecting a client.
The controller checks the worker, sandbox, authentication, model IDs,
loaded default and context. It does not generate an answer at startup.
In another terminal, run `./deep-mountain ask "What is 3 + 3? Reply with one digit."`
or [use a client](clients.md). Stop with **Ctrl-C** and wait for the
worker to exit. Close clients when the session ends.

The first build creates `~/.deep-mountain-app/current/`. It contains the
signed app, build inventory, inspection receipt, signing identifiers and
source bindings. Keep the whole directory private. A subsequent `start`
uses that selection, including any extras. To change the foreground
selection, stop the server,
move `current` out of the setup directory and start with your new selection.
Remove the old copy when you no longer need it. Editing files in a signed
bundle invalidates verification. An automatic installation has a separate
protected copy. Moving `current` does not update it.

## If setup stops

- **Multiple signing identities** — Run `security find-identity -v -p codesigning`
  locally. Pass the desired 40-character fingerprint with `--identity`.
  Keep the output private.
- **Engine build failure** — If the compiler produced a log, setup
  saves it under `~/.deep-mountain-app/` and prints its final location.
  Keep that log private. It can contain local paths.
- **Interrupted download** — Repeat the same command. Setup resumes
  partial base files under `~/.deep-mountain-app/downloads/` and checks
  completed files. It may repeat the build or conversion. Successful
  assembly removes the input downloads it used.
- **An engine or controller is active** — Use that service or stop it
  through its owner first. Setup never takes over another server.
- **Interrupted session** — Check for a running worker, build or benchmark
  before clearing any stale state. The shared GPU lock is
  `~/.mlx-serve/window.lock`. Follow the [window checks](../bench/README.md#a-window).
  The local session socket is `~/.deep-mountain-app/session.sock`.
  Never remove another process's lock, socket or model settings.
- **Source or signature mismatch** — Check that the app and checkout
  belong together. Use the [source checks](../docs/releases.md) and
  rebuild from a trusted revision. Keep the failing app offline.

## Prepare the packs

The local command handles serving packs. For a benchmark, prepare
separate working files using the [Qwen4](../recipes/qwen4-35b-a3b/README.md)
or [Inkling](../recipes/inkling-2-mini/README.md) recipe. Keep benchmark
paths outside the signed app.

For remote access see [private HTTPS](controller.md#private-https).
The [sample network policy](config/tailscale-policy.hujson) permits broad
access between a member's devices. Local setup never applies it.
