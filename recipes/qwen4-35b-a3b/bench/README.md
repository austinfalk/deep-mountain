# Qwen4 benchmark notes

Run the [shared benchmark setup](../../../bench/README.md#once-per-machine)
from `recipes/qwen4-35b-a3b`. A benchmark window takes the GPU lock and stops
the service while it runs.

## Source and corpus

[settings.json](settings.json) names the Qwen4 engine source tree
(`~/.mlx-serve/builds/qwen4-src`) and the Python environments. A matching
shared binary can already exist without that source tree. Stage the engine
source and fetch the frozen corpus revision before running `corpus.py`.
The gate, growth and accuracy texts all use `c05df81c`, independently of
the recipe's engine pin. The edit tasks use [frozen text fixtures](frozen/index.json)
from the former Qwen4 repository at `5c73812b`. They require no separate
recipe checkout.

## Python environments

The regular pack download installs neither environment. From the Qwen4
recipe directory, create the missing ones with Homebrew Python 3.12. These commands
skip existing paths. Check any existing environments against the same pins.

```sh
(
  set -e
  py="$(brew --prefix python@3.12)/bin/python3.12"
  tok="$HOME/.mlx-serve/builds/venv-qwen4-bench"
  if [ ! -e "$tok" ] && [ ! -L "$tok" ]; then
    "$py" -m venv "$tok"
    "$tok/bin/python" -m pip install --no-deps --require-hashes -r ../../bench/requirements.txt
  fi

  . ./scripts/pins.sh
  venv="$HOME/.mlx-serve/builds/venv-qwen4-convert"
  if [ ! -e "$venv" ] && [ ! -L "$venv" ]; then
    "$py" -m venv "$venv"
    "$venv/bin/python" -m pip install "mlx==$MLX_VERSION" "mlx-metal==$MLX_VERSION" \
      "transformers==$TRANSFORMERS_VERSION" "mlx-lm @ git+$MLXLM_GIT@$MLXLM_COMMIT"
  fi
)
```

Prompt counts use the tokenizer environment. MLX and the streamed BF16
reference use the [converter's](../scripts/convert.sh) environment.
[Reference preparation](../docs/refusals.md#the-bf16-anchor) covers the
separate BF16 weights.

## Workloads

The `qwen4-1` panel sends `none` for greedy, temperature-1, edit, concurrent,
follow-up and depth requests. It sends `low` for `think` and omits the
effort for `thinkdef` and prefill. The v26.12.20 client mapping translates
thinking off to `none` on both Qwen4 routes.

Needle sizing uses 0.957 tokens per target token before the chat template.
The original corpus cuts used 3.1 characters per token, while Qwen4's
tokenizer measured 3.24 on this corpus. Use actual token counts for
comparisons. The timing and cache bounds remain provisional in
`settings.json`.

## Accuracy and repeatability

`kldref` streams the original BF16 weights one layer at a time. `kld` captures
teacher-forced log probabilities from the served pack. The capture exercises
prefill, so assess speculative decoding separately with generated answers
and tool calls. `instrument` repeats the capture, changes the prefill chunk
to 128 tokens by default to measure numerical variation, and reports which
greedy outputs repeated.

The [v26.12.20 qualification](../../../releases/v26.12.20.json)
compared unambiguous shared token labels against archived original weights.
Qwen4 perplexity rose 0.0147% on short texts and 0.0183% on long texts,
both within calibration. For a new comparison, use the
[shared accuracy procedure](../../../bench/README.md#accuracy)
and the instrument record for each binary.

## Historical noise, December 8–10, 2026

None of the four series in [noise.json](noise.json) covers
`main-513700ca-b0154b3f`. The standard `compare` command marks unmatched
metrics `NOISE OUT OF SERIES`. Collect at least five clean runs over two
windows for each setup before judging a change. The release's repeated
question panel measures a different workload.

| Series | Build and pack | Workload | Runs |
|---|---|---|---:|
| 0 · `q8` | Stock 26.12.2, regular | Full panel, automatic prefix cache size | 9 |
| 1 · `q8m8pf` | Stock 26.12.2, regular | Prefill and follow-ups, 1,024-token chunks | 5 |
| 2 · `q8m8c4pf` | Stock 26.12.2, regular | Prefill and follow-ups, 4,096-token chunks | 5 |
| 3 · `sb8shared` | `26.12.2-inkling2-m1-f41f9a73`, Spellbreaker | Full panel after a model switch | 5 |

Series 0 omits launch flags and environment from its key. It can match rows
with different cache settings. Series 1 and 2 ran in two windows only 47
minutes apart, so their low prefill variance says little about longer drift.
Partial prefix hits drove the 73.1% variation in series 2's 30K follow-up
and 61.3% in series 3's 10K follow-up. Compare retained tokens as well as
latency.

The [original study notes](https://github.com/austinfalk/qwen4-35b-a3b-m1-max/blob/67ae7fafb3c47ade57c831e0a5be24fd05f0bbf8/bench/README.md)
list the individual runs, exclusions and timing resolution for these builds.
