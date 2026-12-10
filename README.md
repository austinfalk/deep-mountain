# deep-mountain

One harness and one recipe format for serving a local model with
[mlx-serve](https://github.com/ddalcu/mlx-serve) on an Apple Silicon Mac.
Each model lives in its own repo as a recipe. This repo holds what those
repos share:

- the recipe schema and its check;
- `recipes.json`, which names the model repos and the release each serves;
- the repo checks every model repo runs in CI;
- the bench harness that qualifies a build, in [`bench/`](bench/README.md);
- [`serve/`](serve/README.md), which sets up the Mac that serves a recipe:
  Tailscale, hardening and the battery watchdog.

Its own state goes under `~/.deep-mountain/`, bench results in
`~/.deep-mountain/bench/<series>/`, and its variables start
`DEEP_MOUNTAIN_`.

## Recipes

A model repo keeps `recipe.json` at its root. It is read at a released tag,
so a recipe always describes a build that was qualified. Its schema is
`deep-mountain/recipe/v1`, in [`schema/recipe.v1.json`](schema/recipe.v1.json).

| Field | What it holds |
|---|---|
| `model`, `variant` | The model, as `recipes.json` names it, and which pack of it |
| `machine` | The chip and memory the evidence was measured on |
| `engine` | mlx-serve's git URL, tag and commit, the patches applied with their sha256, and the build's pinned downloads |
| `weights` | `source`, and optionally `adapter` and `draft`, each a Hugging Face `repo@<40-hex commit>` with the manifest of its files; `pack`, the folder served, either such a repo or one the model repo builds |
| `launch` | The engine's flags and environment. serve/ adds the model path, host, port and API key, which a recipe never holds |
| `launch_sha256` | The sha256 of the canonical JSON of `engine`, `weights` and `launch`. Every bench run records it, so a result is bound to the whole launch |
| `needs` | Memory and disk the launch takes, measured while it served, with where the numbers come from |
| `bench` | The results series (`~/.deep-mountain/bench/<series>`), the model repo's noise file, and its settings file: what the harness needs to know of the model (its panel, gates and paths) |
| `evidence` | Pointers to what qualified the build: the release, the windows, the instrument check, KLD, gates, refusals and the decision card |
| `withdrawn` | `null`, or `{src, reason}` when a release is pulled. The recipe stays as history |

Check a recipe from its repo's top level:

    python3 deep-mountain/scripts/check-recipe.py      # the schema, the hash, the files it names
    python3 deep-mountain/scripts/check-recipe.py --hash recipe.json

A changed engine, weights or launch changes `launch_sha256`, and the
evidence starts over.

## Checks

`scripts/check.sh` runs what CI runs: shellcheck, every tracked
`test_*.py`, the public scan, the recipe check and the repo's own
`scripts/check-*.sh`. A model repo runs it as
`sh deep-mountain/scripts/check.sh origin/main`.

| Script | What it checks |
|---|---|
| `check-public.sh` | No home path, tailnet name or address, private address, personal email or token in tracked files, commit messages or a PR's title and body |
| `check-old-paths.sh` | No results path from before the results home, `~/.deep-mountain/bench/<series>`, nor the one-time scripts that moved them. deep-mountain's own bench files that still carry the move are listed as exempt |
| `check-tradeoffs.sh` | A PR body has a `## Tradeoffs` section, and repeats there each Verification item that opens "Pending" |
| `decision-card.sh PR` | Prints a PR's Tradeoffs and every line that says pending, inferred, not measured, floor or provisional |
| `check-recipe.py` | A recipe against the schema, its launch hash, its patches and manifests |
| `check-default-model.py` | The default-model comparison in [`docs/default-model.md`](docs/default-model.md) against both models' ledgers |

## serve/

[`serve/`](serve/README.md) sets up the machine: Tailscale as a system
daemon, the tailnet policy, SSH and pf hardening, and the battery watchdog.
A model repo runs it from its submodule, as
`sudo sh deep-mountain/serve/harden.sh`, and its own scripts source
`serve/lib.sh`.

Planned: build the engine a recipe pins (commit, patches, deps), fetch and
verify the weights against their manifests, install the LaunchAgent from
`launch`, switch models with `pick MODEL`, and check health after a start.

## Licence

MIT. See [LICENSE](LICENSE).
