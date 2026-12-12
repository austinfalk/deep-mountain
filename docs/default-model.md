# The default model: Inkling 2 Mini or Qwen4-35B-A3B

This file and `scripts/check-default-model.py`, which checks both
models' ledgers against it, live in deep-mountain, the harness both model
repos share (inkling-2-mini-m1-max and qwen4-35b-a3b-m1-max).

The question: which model the clients (pi, OpenCode) get by default on
this M1 Max. The answer sets the `default` of
[`serve/serve.json`](../serve/serve.json), the model the server loads at
start. Speed is decided here, from each model's best-config runs.
Accuracy, refusals and memory are decided in each repo's own docs and are
not repeated here.

## What a row needs to count

A number enters the comparison only as a row of the table below, and
only when all of these hold:

- both models ran on mlx-serve v26.12.2: the binary's folder starts
  `26.12.2`;
- both harnesses ran the same panel: identical `THINKDEF` prompts and
  `PREFILL_CHARS` at the rows' harness commits;
- the workload sends both models the same requests at matched efforts:
  no effort at all, so each server uses its own default, as OpenCode's
  requests do;
- the rate is characters a second, since the two tokenizers differ and
  a token rate compares nothing across them;
- the runs are the model's best config, as its own repo chose it, and
  none is void.

| Column | What it holds |
|---|---|
| `model` | `inkling` or `qwen4`: whose repo, ledger and harness |
| `role` | `best`, the model's best-config runs, or `confirm`, a confirmation window's runs (below) |
| `metric` | one of the metrics below |
| `unit` | the metric's unit below |
| `value` | the median over the rows, as the check recomputes it, to one decimal |
| `build` | the folder of the server binary, such as `26.12.2-stock` |
| `pack` | the folder of the model pack |
| `effort` | the effort the workload sends: `default` (none sent) for every metric below |
| `harness` | the harness commit the rows record, 12 characters: a deep-mountain commit for rows that record `harness_repo` `deep-mountain`, else one of the model repo, whose own `bench/` older rows ran |
| `n` | how many ledger rows the median is over: 3 or more for `best`, 2 or more for `confirm` |
| `window` | the window the rows ran in |
| `config` | the config name the rows carry in the ledger |

## The metrics

| Metric | Unit | From a ledger row |
|---|---|---|
| `thinkdef_chars_med` | chars/s | `thinkdef_chars_med`: the median over the six coding asks of characters (reasoning and answer) a second after the first token |
| `p3k_chars_s`, `p10k_chars_s`, `p30k_chars_s` | chars/s | `pNk_med` × `PREFILL_CHARS[pNk]` / `pNk_tokens`: the prompt's characters over the time to its first token |

## Drift between windows

The two models' best runs come from different windows, so a gap between
them holds only past what one setup drifts from one window to the next.
The bar is 3.7%: Inkling 2 Mini's `c2_aggregate` and `c4_aggregate`
drifted about that much between windows of one setup (measured in the
Inkling repo's ledger). A gap under it is not a result.

## The confirmation window

When a metric the decision rests on differs between the two models'
`best` rows by less than the drift bar, that metric is confirmed in one
short window before it counts:

1. both models' best configs, on the same harnesses, the run's
   `workloads` only the metric's (`thinkdef` or `prefill`);
2. alternating `A B A B`, each run its own repo's window of one run (its
   harness adds the unscored warm-up), back to back with nothing queued
   between, all under one window name;
3. 2 runs a model or more, the same count for both.

Its rows enter the table with role `confirm`, and they decide that
metric.

## The check

    python3 scripts/check-default-model.py --repo inkling=PATH --repo qwen4=PATH

`PATH` is each model repo's checkout. Its ledger is
`~/.deep-mountain/bench/MODEL/ledger.jsonl`, the bench's results folder,
unless `--ledger MODEL=FILE` names another. The check reads
`THINKDEF` and `PREFILL_CHARS` from `bench/bench.py` at the rows'
harness commit: in the deep-mountain checkout the script runs from
when the rows ran deep-mountain's harness (`prov.harness_repo` is
`deep-mountain`), else in the model repo's checkout. It fails unless every
row meets the conditions above: the build, the unit, the effort and `n`;
`n` ledger rows of that config, build, pack, harness and window (a row
that records no window matches none), none void (flagged, or started
above load 4) and none from a tree with uncommitted changes (the
harness's, or for deep-mountain's harness the model repo's); their
median is `value`; a row that records its panel's efforts sent none;
both models have `best` rows for each metric, on panels with the same
prompts; and, for a metric whose `best` rows differ by less than the
drift bar (the gap over the smaller value), `confirm` rows of both
models in one window other than their best rows', of their best
configs, alternating one for one, the same count each.

## The comparison

<!-- comparison rows: one a line, between the header and the end marker -->

| model | role | metric | unit | value | build | pack | effort | harness | n | window | config |
|---|---|---|---|---|---|---|---|---|---|---|---|

<!-- end of comparison -->
