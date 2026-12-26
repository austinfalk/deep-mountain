# Benchmarking Inkling 2 Mini

## The recipe's build and launch have no series

The [recipe](../recipe.json) uses `main-513700ca-b0154b3f`, an 8 GiB prefix
cache and a resident model limit of three. No entry in [noise.json](noise.json)
covers this setup. The standard Inkling ledger had no runs of this build
as of December 20, 2026. Rows 281 and 282 in window `r2i-s` measured
`main-b0e52437-r7-pmenvladpin`. Keep those rows with the earlier build.

For a new series, collect five clean runs of the same setup across at least
two windows. Use `bench.py noise` with the selected row numbers. A branch
build may have no release tag, so key it by build and omit `release` when
that field is unknown. Include the launch and environment. Check both arms
with `bench.py manifest` before using `bench.py plan`. A comparison that
reports `NOISE OUT OF SERIES` cannot establish a gain on that metric.

## Run the checks

Start with the [shared bench setup](../../../bench/README.md#once-per-machine).
Inkling uses one environment for the tokenizer, MLX and
mlx-lm. The pack converter creates a different environment. If the
bench environment is missing, run this from `recipes/inkling-2-mini`.

```sh
(
  set -e
  venv="$HOME/.mlx-serve/builds/venv-mlxlm"
  test ! -e "$venv" && test ! -L "$venv" || exit 1
  "$(brew --prefix python@3.12)/bin/python3.12" -m venv "$venv"
  "$venv/bin/python" -m pip install -r ../../bench/requirements-mlxlm.txt
)
```

The frozen gate text uses Inkling commit `754d87d`. The growth and accuracy
corpora use mlx-serve `2fe9be8`, with Inkling patches at `7f56c5d` for
accuracy. The edit tasks use Inkling commit `355ab4e`. This recipe includes
the historical Inkling files as [frozen text fixtures](frozen/index.json).
Only the engine source tree needs Git history. Make sure it contains
`2fe9be8` before running `corpus.py`.

Run these checks from the Inkling directory with the pinned binary and pack
installed. A benchmark window stops production while it runs.

```sh
python3 ../../bench/bench.py check bench/configs/control.json
python3 ../../bench/bench.py where
```

[Settings](settings.json) select the pack, binary, Python environments,
workloads and accuracy reference. [The control](configs/control.json)
uses the recipe launch on the bench port. The shared service applies
Inkling's buffer limits per model. The control runs with those limits
in the process environment.

[Recipe tests](test_recipe.py) check local paths on macOS. If the pack is
installed, the configured `reference` directory must contain the original
weights listed in [the source manifest](../config/model-source.sha256).
The tests check every size and hash files up to 64 MiB. A null reference
skips that check and leaves `kldref` unavailable.

If the archive is absent, you can link the configured path to the source
verified by `scripts/1-install.sh`. Keep that source in place while the
link is in use. This leaves an existing archive untouched.

```sh
(
  set -e
  src="$HOME/.mlx-serve/sources/Inkling-2-Mini"
  ref=$(python3 -c 'import json, os; print(os.path.expanduser(json.load(open("bench/settings.json"))["reference"]))')
  test -d "$src" && test ! -e "$ref" && test ! -L "$ref" || exit 1
  mkdir -p "$(dirname "$ref")"
  ln -s "$src" "$ref"
)
```

## Historical series

The following studies cover December 5–11, 2026. The [shared keep rule](../../../bench/README.md#the-keep-rule)
describes current scoring. Today's harness reads explicit ledger exclusions,
floors small positive variation at 0.1% and treats a constant measure as
`flat` when generating a series. The older entries retain their original
keys, omissions and manual adjustments.

### Inkling's noise and the keep rule's error rates

Series 0 covers six panels of the unreleased r6 build
(`26.12.2-inkling2-m1-f41f9a73`) on the AtomicChat pack. Its key omitted
build, launch and environment. The 12K follow-up time was identical across
all six runs, so series 1 retained the earlier estimate for this metric.
Across 20 ways to split those six panels into groups of three, the
contemporary rule returned 16 `NEUTRAL` and four `CONFIRM` results.
These were in-sample comparisons.

### Each arm's own series, 2026-12-09 and 2026-12-10

Each series below measured five runs on r6. Only the last two switched
to Qwen4 and back before the panel.

| Series | Pack | Workload | Prefix cache |
|---|---|---|---|
| 2 · `inkpf` | Regular | Prefill and follow-ups, 4,096-token chunks | 16 GiB |
| 3 · `inkdefchunk` | Regular | Prefill and follow-ups, automatic chunk size | 16 GiB |
| 4 · `ink8` | Regular | Full panel | 16 GiB |
| 5 · `inksb` | Spellbreaker | Full panel | 16 GiB |
| 6 · `inkshared` | Regular | Full panel with raised buffer limits | 8 GiB |
| 7 · `inksharedne` | Regular | Full panel with default buffer limits | 8 GiB |

The first disk load in row 227 raised the variation in Spellbreaker
startup time to 45.4%. Rows 228 and 229 were excluded for concurrent
disk activity.

### Both packs on the per-model environment build, 2026-12-10 and 2026-12-11

Series 8 (`inkpmenv`, regular) and 9 (`inksbpmenv`, Spellbreaker) each
measured five runs of `dev-inkling-pmenv` after a switch to Qwen4 and
back. Logs confirmed Inkling's raised buffer limits on all 28 regular
loads and 14 Spellbreaker loads. Qwen4 used its defaults on all 21 loads.
The series keys omitted the settings file, so reproducing those limits
requires checking the server log.

The [original study notes](https://github.com/austinfalk/inkling-2-mini-m1-max/blob/f22a42457cd1ff90ab6c631eb3890b01ec9a37c3/bench/README.md)
preserve the individual rows, exclusions, noise tables and timing caveats
for series 0–9.
