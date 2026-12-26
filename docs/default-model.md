# Comparing default-model performance

**No measured winner yet.** The table below is empty and the checker
exits with status 1. The active default comes from
[serve.json](../serve/serve.json). This study compares only Inkling 2 Mini
and Qwen4-35B-A3B. Adding a server entry does not enroll it in this study.

## What a row needs to count

Use each model's best configuration on the exact configured build.
Compare matching `THINKDEF` prompts and `PREFILL_CHARS` at the recorded
harness commits. Omit effort so each model uses its own default. Compare
characters per second because tokenizers differ. Exclude flagged, dirty
and high-load runs. Accuracy, refusals and memory are separate decisions.

## The metrics

| Metric | Unit | From a ledger row |
|---|---|---|
| `thinkdef_chars_med` | chars/s | `thinkdef_chars_med`: the median over the six coding asks of characters (reasoning and answer) a second after the first token |
| `p3k_chars_s`, `p10k_chars_s`, `p30k_chars_s` | chars/s | `pNk_med` × `PREFILL_CHARS[pNk]` / `pNk_tokens`: the prompt's characters over the time to its first token |

## Drift between windows

The study uses a historical 3.7% threshold from the Inkling ledger's
`c2_aggregate` and `c4_aggregate` drift. For each metric, take the gap
over the smaller median. Below the threshold, run a confirmation window.

## The confirmation window

Collect at least three `best` rows per model. To confirm a close metric,
use each best config with only the relevant workload (`thinkdef` or
`prefill`). Alternate models one scored run at a time, using each
recipe's window and warm-up under one new window name. Keep the
counts equal, at least two `confirm` runs per model. These rows decide
the close metric.

## The check

For current rows, run from the Deep Mountain root. For older rows that
used a model repository's own harness, give that repository's checkout
instead of `.` for the relevant model. The checker reads the harness
source at the recorded Git commit.

```sh
python3 scripts/check-default-model.py --repo inkling=. --repo qwen4=.
```

Use `--ledger MODEL=FILE` for an alternate ledger. Enter a row per
model, role and metric. Use `inkling` or `qwen4`, `default` effort,
the 12-character harness commit, build and pack folders, window, config,
row count and median to one decimal. The [checker](../scripts/check-default-model.py)
recomputes the values and checks the panels, provenance and run order.

## The comparison

<!-- comparison rows: one a line, between the header and the end marker -->

| model | role | metric | unit | value | build | pack | effort | harness | n | window | config |
|---|---|---|---|---|---|---|---|---|---|---|---|

<!-- end of comparison -->
