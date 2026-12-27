# Inkling 2 Mini

To add Inkling to the [signed server](../../serve/README.md#choose-models),
install Python 3.12 and choose `--model inkling-2-mini` or
`--model inkling-2-mini-spellbreaker` on the first build. You can choose
both. Qwen4 Spellbreaker stays the default.

[Setup](../../serve/prepare_models.py) verifies the [source](config/model-source.sha256)
and [drafter](config/draft-source.sha256) at the revisions in the
[recipe](recipe.json). It takes the converter from the pinned engine,
installs its dependencies in a temporary environment and runs one
conversion. The two variants share a DFlash 2 drafter. The Spellbreaker
variant gets its own [edited tensors](../../serve/spellbreaker.py).
Each final pack must match its [catalog digest](../../serve/serve.json).

## Build the Inkling pack

**Only for benchmarking regular Inkling.** Run the following from
`recipes/inkling-2-mini` with no active server or benchmark. Review any
local `config.env` first. The recipe scripts can execute it as shell code.
`scripts/1-install.sh` can replace an existing working pack and drafter
link. Use a dedicated benchmark directory and preserve work you need.

Check the recipe and build the shared engine.

**Preserve local work first.** A rebuild forces checkout and removes
untracked files in the engine source directory named by `src` in
`bench/settings.json`. Use a dedicated directory.

```sh
python3 ../../scripts/check-recipe.py --repo . recipe.json
sh ../../bench/build.sh
```

The build script can reuse a binary without updating the source tree.
Check the source directory named by `src` in [bench/settings.json](bench/settings.json)
for the pinned commit and `tests/convert_inkling2.py`. Then run the converter.

```sh
sh scripts/1-install.sh
```

Routed experts retain their NVFP4 and MXFP8 formats. The remaining
weights use 8 bits. The [benchmark guide](bench/README.md) covers the
working files and the [candidate workflow](docs/improving.md) explains
how to evaluate a change. See the [contributor guide](../../CONTRIBUTING.md)
before changing shared settings or recipe pins.
