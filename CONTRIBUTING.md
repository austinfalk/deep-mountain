# Contributing to Deep Mountain

Run service and repository commands at the checkout root. Run manual pack preparation
and benchmarks in the appropriate directory under [recipes/](recipes/). Use a feature branch and open a pull request.

## Trace a model ID

Suppose a client asks for `qwen4-35b-a3b-spellbreaker`. Find the ID in
[serve/serve.json](serve/serve.json). Its `recipe` points to the same
[Qwen4 recipe](recipes/qwen4-35b-a3b/recipe.json) as regular Qwen4.
Its `pack` points to a different directory of weights.

The [setup command](serve/app_setup.py) starts with `app_default` and adds
only the requested IDs. [Preparation](serve/prepare_models.py) groups them
by recipe. Both Qwen4 variants use the same base download. Only the edited
copy receives [Spellbreaker tensors](serve/spellbreaker.py). The resulting
[pack digest](serve/app_assets.py) includes its data files and relative links.

The [signed launch plan](serve/app_plan.py), inspection receipt and
[controller readiness checks](serve/controller_health.py) must agree on
the selected IDs, loaded default and context. The
[Qwen4 benchmark control](recipes/qwen4-35b-a3b/bench/configs/control.json)
uses the regular Qwen4 pack and its own executable.

A control result for regular Qwen4 cannot establish Spellbreaker's speed
or accuracy. Check the pack, executable and effective flags before you
compare results. For example, the service's [`merge_args`](serve/service.py)
uses the catalog's `args` first. For every remaining shared flag, the
selected recipes must agree on both its presence and its value.

## Change a recipe

1. For an engine change, update the `engine` block in **both** recipes.
   They share one process and must agree on the commit, dependencies,
   patch order and [patch](patches/) digests. Check `MLX_SERVE_PATCHSET`
   in each `scripts/pins.sh`, the build in `serve/serve.json` and the
   binary in each `bench/settings.json`.
2. For a weight change, check the recipe's `weights` against the manifests
   in its `config/` directory. [Inkling](recipes/inkling-2-mini/recipe.json)
   also pins a drafter. A new variant needs its own pack.
3. If `engine`, `weights` or `launch` changed, run
   `python3 ../../scripts/check-recipe.py --hash` in each affected recipe
   directory. Put the result in `launch_sha256`. Collect fresh evidence
   for the changed launch.
4. Update [recipes.json](recipes.json) last. Run
   `shasum -a 256 recipe.json config/*.sha256` in the recipe directory.
   The registry pins the exact bytes of the recipe and each manifest.
   Even reformatting the recipe changes its file digest.

Back at the root, run both checks. The first covers every recipe, even
if your Mac serves a subset. The second checks the service catalog.

```sh
python3 scripts/check-recipe.py --registry
python3 serve/service.py check
```

For changes to the [signed app or controller](docs/releases.md#check-the-checkout),
review the candidate inputs separately. Preserve the measurements with
the revision they describe. A successful source check cannot verify a
local signature or a running worker.

## Evaluate a change

For a running signed service, use `./deep-mountain ask` from the checkout
root or [run a trusted client](serve/clients.md) with `./deep-mountain client`.
These commands use the existing worker. A benchmark window is for comparing
separate builds or configurations.

Keep [benchmark code changes](scripts/check-scope.py) in a separate pull
request from changes to what you measure. To test a flag, start with a
[candidate configuration](bench/README.md#running-it). Declare `targets`
before the run if you want a gain to count.

In the recipe directory, check the setup without starting a model.

```sh
python3 ../../bench/bench.py check
python3 ../../bench/bench.py where
```

The first command checks the settings, noise data and configurations.
The second prints the results directory. Once you have the required assets,
[check the resolved steps and manifest](bench/README.md#before-a-window-the-manifest)
for both the control and the candidate.

Before scheduling downtime on macOS, run `/usr/bin/python3 -I ../../serve/ownership.py`
from the recipe directory. A window requires login ownership. **Draining
automatic startup does not grant it.** If the check fails, leave the service
alone. Use an eligible machine for the [window](bench/README.md#a-window).

## Submit a change

Stage new files so the scans include them. Run `sh scripts/check.sh origin/main`
from the root before each commit. The [patch check](scripts/check-patch.sh)
fetches the pinned upstream engine commit. The [release check](docs/releases.md#cutting-one)
allows this checkout to advance beyond the last release. Keep historical
manifests and their evidence intact.

Use the [pull request template](.github/pull_request_template.md). State
the tradeoffs and repeat any verification item that starts with `Pending`
in the `Tradeoffs` section. Keep credentials, machine identifiers, private
paths and raw results out of the repository and pull request.
[Report security issues privately](SECURITY.md).
