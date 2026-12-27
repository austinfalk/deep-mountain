# Qwen4 35B A3B

[Start Deep Mountain](../../serve/README.md) from the checkout root to
serve Qwen4 Spellbreaker. The [recipe](recipe.json) pins the engine and
regular 8-bit base. Setup checks the [25 base files](config/model-pack.sha256),
applies [pinned Spellbreaker edits](../../serve/spellbreaker.py) to a private
copy and verifies the finished pack. Adding `--model qwen4-35b-a3b` also
includes regular Qwen4 without another base download.

## Prepare the pack

**Only for benchmarking regular Qwen4.** The commands below use a
separate working pack. Run them in `recipes/qwen4-35b-a3b` with no
active server or benchmark. Review any local `config.env` before using
the recipe scripts. They can execute it as shell code.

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

Check the pack against the [manifest](config/model-pack.sha256).
A bare `sh scripts/fetch.sh` downloads the original BF16 source for
[reference work](docs/refusals.md#the-bf16-anchor). It uses a different
manifest and considerably more storage.

The [benchmark notes](bench/README.md) cover source files, the corpus,
calibration and historical noise. See also the [performance model](THEORY.md)
and [contributor guide](../../CONTRIBUTING.md).
