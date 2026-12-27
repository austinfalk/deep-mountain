# Qwen4-35B-A3B on M1 Max

This recipe prepares the regular [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B)
8-bit pack for a 64 GB M1 Max. Deep Mountain runs the shared mlx-serve
service. [serve.json](../../serve/serve.json) lists the packs, client
model IDs and default model.

## Prepare the pack

Start with the [Mac setup guide](../../serve/README.md). From the
Deep Mountain root, list the available models without starting the
service, then enter the recipe directory.

```sh
sh serve/install.sh --list-models
cd recipes/qwen4-35b-a3b
```

Run the pack commands below from this directory as the serving user.
For the login service, the destination is `Qwen4-35B-A3B-8bit`. Use the
three-argument download in this guide. A bare `sh scripts/fetch.sh`
downloads source weights. The [local converter](scripts/convert.sh)
writes a separate comparison pack with a `-local` suffix.

The download and manifest below cover regular Qwen4, the login service's
default. The [signed app](../../serve/app-sandbox.md) defaults to
`qwen4-35b-a3b-spellbreaker`. To use that model, prepare and verify
`Qwen4-35B-A3B-Spellbreaker-8bit` separately under `~/.mlx-serve/models`
and include it in the installed selection. See the
[release limitations](../../docs/releases.md#what-a-release-does-not-pin).

Check the recipe and build the engine.

**Preserve local work first.** A rebuild forces checkout and removes
untracked files in the engine source directory named by `src` in
`bench/settings.json`. Use a dedicated directory.

```sh
python3 ../../scripts/check-recipe.py --repo . recipe.json
python3 ../../bench/bench.py check
sh ../../bench/build.sh
```

For a **new pack**, fetch the [pinned MLX weights](https://huggingface.co/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit)
and move the verified directory into place. The [manifest](config/model-pack.sha256)
covers 25 files totaling 56.7 GiB. If the destination already exists, inspect
it before downloading another copy. Leave a pack in use untouched.

Fetching, conversion and the GPU stream check require the same login
ownership as Deep Mountain. If a handoff interrupts an operation, confirm
the login service owns the machine again and restart the command from a
fresh shell. The converter records its source hash, so its next run can
rebuild a local conversion made with an older script.

```sh
(
  set -e
  guard=../../serve/ownership.py
  DM_LOGIN_GENERATION=$(/usr/bin/python3 -I "$guard")
  export DM_LOGIN_GENERATION
  models="$HOME/.mlx-serve/models"
  target="$models/Qwen4-35B-A3B-8bit"
  if [ -e "$target" ] || [ -L "$target" ]; then
    echo "Pack destination already exists" >&2
    exit 1
  fi
  sh scripts/fetch.sh ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit \
    dd863408fa326a58cb2ee17611d85a2a25a81aac config/model-pack.sha256
  current=$(/usr/bin/python3 -I "$guard")
  [ "$current" = "$DM_LOGIN_GENERATION" ] || exit 1
  [ ! -e "$target" ] && [ ! -L "$target" ] || exit 1
  mv "$models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit" "$target"
)
```

Return to the checkout root with `cd ../..` and run
`sh serve/install.sh --list-models`. Look for `qwen4-35b-a3b` marked
`present`. This checks the folder location. A fresh download checks each
file against the manifest. A repeat can reuse a verification stamp and
matching file sizes. For an existing pack, follow the [manifest's checksum
instructions](config/model-pack.sha256) to verify its contents again.
Continue with [server startup](../../serve/README.md#steps-on-a-new-mac).

For benchmarking, prepare the [source and corpus](bench/README.md) separately.
The build script reuses a matching binary even when the Qwen4 engine
source tree is missing.

## Recipe and results

[Deep Mountain v26.12.20](../../releases/v26.12.20.md)
shipped this [recipe](recipe.json) with mlx-serve `513700ca` and six
[patches](../../patches/). It used regular Qwen4 by default and exposed Spellbreaker
as a separate route. The launch used a 262,144-token context, 8-bit KV,
an 8 GiB prefix cache and 4,096-token prefill chunks.

The [release manifest](../../releases/v26.12.20.json)
records qualification. Correct answers per minute on the repeated Qwen4
panel were within noise of v26.12.12 at both one and four clients.
The recipe's own evidence fields are empty. The historical benchmark
noise applies to earlier builds.

- [Bench notes](bench/README.md) cover the streamed BF16 reference, calibration
  and historical noise series.
- [Performance model](THEORY.md) derives memory traffic from the pack.
- [Refusal evaluation](docs/refusals.md) describes how to compare an edited
  pack with the regular one.

## Contributing

When the recipe changes, run `shasum -a 256 recipe.json` in the recipe
directory and update its digest in [recipes.json](../../recipes.json).
For each changed weight manifest, update the corresponding `manifests`
digest too. At the root, run `python3 scripts/check-recipe.py --registry`
and `sh scripts/check.sh origin/main` before
each commit. Include a `## Tradeoffs` section in the pull request.
