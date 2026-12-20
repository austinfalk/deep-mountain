# The bench harness

The harness that qualifies a build of
[mlx-serve](https://github.com/ddalcu/mlx-serve) for a model: its speed,
its accuracy and its gates. It runs one GPU job at a time on the bench's
own port, and a window stops the production server and starts it again
after. Every model repo runs this same code. What is model specific comes
from the model repo: `recipe.json`, `bench/settings.json` and
`bench/noise.json`. Items marked *(not yet)* are planned.

## Running it

A model repo holds this repo as a git submodule at `deep-mountain/` and runs
the harness from its own top level:

```sh
python3 deep-mountain/bench/bench.py check bench/configs/control.json
sh deep-mountain/bench/window.sh --detach kv4 bench/configs/control.json kv4.json bench/configs/control.json kv4.json
python3 deep-mountain/bench/bench.py compare -4 -2 vs -3 -1
```

Every script finds the model repo the same way: `$DEEP_MOUNTAIN_REPO` when
it is set, else the repo that holds deep-mountain as a submodule, else the
working folder's repo when it has a `recipe.json`. With none, a command
that needs one stops and names `DEEP_MOUNTAIN_REPO`.

| In the model repo | What the harness reads there |
|---|---|
| `recipe.json` | `engine`, the mlx-serve pin; `launch`, the flags and environment production serves with; `bench`, the results series and the paths of the next two files |
| `bench/settings.json` | Everything else the harness needs to know of the model ([below](#benchsettingsjson)) |
| `bench/noise.json` | Each metric's noise and the rows it holds for ([below](#benchnoisejson)) |
| `bench/configs/*.json` | Candidate configs. `control.json`, `{}`, is production |

| Command | What it does |
|---|---|
| `bench.py where` | Prints the results home |
| `bench.py check [STEP...]` | Checks the settings, the noise file, each step and its config, one line for each fault; prints the steps resolved, with a warm-up first when a speed run would be the first scored step |
| `bench.py check held` | Exits 0 while another live process holds the GPU lock, saying which |
| `bench.py CONFIG`, `bench.py STEP:CONFIG[:ARG...]`, `bench.py probe`, `bench.py kldref` | Runs one step (below) outside a window. `bench.py step ...` is the form `window.sh` uses |
| `bench.py serve CONFIG`, `stop`, `show [N]` | Starts a config's server outside a window, stops it, lists the ledger |
| `bench.py compare`, `plan`, `noise`, `instrument`, `kldcompare` | The keep rule and the instrument ([the method](#the-method)) |

## What it measures

A speed run (the step `CONFIG`: `bench.py CONFIG`, or `CONFIG` in a window)
runs the speed panel and writes one row to `ledger.jsonl` in the results home. The pack's tokenizer
counts the tokens, because mlx-serve's `completion_tokens` varies up to 2x
for the same text. Decode is the tokens after the first over the time after
the first. Each workload's score is the median of its prompts (`KEY_med`),
and also every token over every second of them (`KEY_tot`), which weighs a
cut-off answer by its length.

| Workload | Stands for | Prompts in one run | Score |
|---|---|---|---|
| `greedy` | Decode at the panel's low effort, temperature 0 | 6, 384 tokens | tok/s |
| `t1` | Decode at that effort and the pack's own sampling | 6, 384 tokens | tok/s |
| `edit` | Whole-file edits of files of the model repo, as settings' `panel.edits` names them, greedy | 3, up to 12,288 tokens | chars/s |
| `think` | Coding asks at a set effort | 3, 1,024 tokens | tok/s |
| `thinkdef` | Coding asks at the server's default effort, as an agent client sends a turn | 6, 2,048 tokens | tok/s |
| `conc` | 2 and 4 requests at once, greedy | 1 batch each | total tok/s |
| `prefill` | Prompt reading at three sizes, `p3k`, `p10k` and `p30k`, cold and unique | 2 each | tok/s |
| `follow` | First token of a follow-up at those sizes | 1 each | s |
| `depth` | 300 greedy tokens behind two long prompts | 1 each | tok/s |

The prompts are the same lengths in characters for every model, so their
token counts follow the tokenizer: the
prefill sizes read 3.1K, 11.8K and 38.5K tokens on Inkling 2 Mini and 3.3K,
11.5K and 33.4K on Qwen4.

**Efforts.** Settings' `panel.efforts` says which `reasoning_effort` each
speed workload sends, `null` for none (the server's default). The
low-effort workloads (`greedy`, `t1`, `edit`, `conc`, `follow`, `depth`)
share one word. Settings' `efforts`, when set, lists the only words the
harness may send: a word the chat template would quietly read as another
fails the step instead. Each new row records the panel's name (`panel`)
and what each workload sent (`panel_effort`). The readiness check, the
warm-up and the gates keep their own efforts: they check that the server
answers, caches and finds codes, and time no decode the keep rule judges.

The run also records:

- the start-to-ready time, to the first reply. When the server reads a
  table into the page cache in the background after it starts (Qwen4's
  n-gram table), the step waits for that read to end before it measures,
  and records how long it took;
- `mem_peak`: the peaks of a 1 Hz sampler over the whole run (wired plus
  compressed memory, swap in use, the GPU's in-use memory), then
  `swapped_out_mib`, what the run wrote to swap, and `footprint_end_gib`,
  the server's footprint when the run ends. Swap in use is a level that can
  predate the run; `swapped_out_mib` is what the run caused. The footprint
  is read once, since sampling it each second slowed prompt reading, and
  it is not a peak. `wired_after_gib` is wired memory after the last
  request. `panel_mem` holds the same peaks and swap over the panel alone,
  after the boot and a `switch`, whose other pack `mem_peak` holds too;
- `server`: from the server's log, read as settings' `drafter` says
  (`dflash` or `mtp`), the speculative-decoding lines summed over the run
  and the granted hot-cache budget. From them come the mechanism metrics:
  `drafted_per_round` and `copy_per_round` (tokens accepted per drafted
  round and per round copied from the conversation), and, where the
  drafter's log gives them, `plain_step_ms` (the plain step) and
  `plain_share` (the share of decode ticks that drafted nothing);
- `prov`: the SHA-256 of the binary and of its `lib/` folder, the engine
  release from the binary's version string, the pack's identity (its
  `config.json`, its index, a converter's recipe file, and one hash over
  every file's path, size and time), `harness` (this repo's commit),
  `harness_dirty`, `harness_repo` (`deep-mountain`), `harness_ref` and
  `repo_ref` (which origin branch holds each checkout's commit: `main`, a
  branch's name for a window run to qualify a pull request, or `null` when
  no origin branch holds it), `repo` (the model repo's commit), `repo_dirty`, and `launch_sha256`, the hash of the
  recipe's engine, weights and launch, computed by
  `deep-mountain/scripts/check-recipe.py`. A step, `serve` and `check`
  with steps refuse while recipe.json's own `launch_sha256` differs from
  it. A row without `harness_repo` is older: its harness is a commit of
  the model repo;
- `server_env`: the `MLX_SERVE_*` variables the server started with, from
  the shell and the config, never the key;
- `env0` and `env1`: power, the full `pmset -g therm`, the load average, and
  video encoder and Time Machine use;
- `cpu_other`: the cores that processes outside the harness used, from
  every process's CPU time read each 5 s with `ps`, on average over the run
  (`mean`) and over its busiest minute (`peak`), and the commands that used
  the most CPU seconds (`top`). The harness is the step's own process, the
  server and every process they started, told apart by pid, since `ps` and
  `top` name a window's python `Python`, not `bench.py`. A process that
  starts and ends between two reads is not seen: a stream of 1 s processes
  reads at about a tenth of its load. `host_mean` and `host_peak` are the
  same for all the CPU the host spent outside the harness's processes, from
  the kernel's tick counts, which see those processes but also the kernel's
  own work, the harness's included; they are recorded, not judged, until
  rows show what a quiet run reads;
- `window`: the window the row ran in;
- flags: `LOOP:`, `EMPTY:`, `BAD:` and `ODD:` (an out-of-script character)
  for a workload's output; `VIDEO_ENCODING`, `BACKUP_RUNNING`, `ON_BATTERY`;
  `IO_BUSY`, when the disks moved more than the harness's bound while the
  requests ran (not for a config with `--prefix-cache-disk`); `CPU_BUSY`,
  when `cpu_other`'s `peak` passed the harness's bound of 1.5 cores;
  `GPU_SHARED`, when a process outside the harness ran MLX as the run ended
  (`gpu_shared`: each one's pid and command); and `GPU_FAULT`, when macOS wrote a `gpuEvent-*.ips`
  report under `/Library/Logs/DiagnosticReports` after the run started. A
  failed read of the disks, the processes or the reports leaves its flag unknown, not clear. The last seven void
  the row: `compare` and `noise` leave it out.

A row can be void for a reason no flag records, such as a reviewer's disk
reads beside it: `bench.py exclude [--ledger FILE] ROW... WHY` appends a
line for each to `ledger.excluded.jsonl` beside the ledger, naming the row
by its name and time. `compare`, `noise`, `instrument`, `manifest` and
`scripts/check-default-model.py` then read it as void (`excluded: WHY`),
whether it is selected by line or by name, and `show` marks it. The ledger
itself is never rewritten, so a window writing rows meanwhile loses none.
To take an exclusion back, delete its line; a line that is not an
exclusion stops every reader until it is fixed, since skipping it would put
a row back unseen. A series measured before the exclusion still holds the
row in its figure until it is measured again.

A step refuses to start on battery, or while the load average stays over 4
for 10 minutes, or while another process runs MLX for 10 minutes: one that
maps MLX's library or kernels (`libmlx.dylib`, `mlx.metallib`) or is an
mlx-serve, outside the step's own process and server. Apps that draw with
Metal map the system's own `.metallib` files and do not count. Outside a
window, another mlx-serve or another job's lock is refused at once, since
no wait ends it. A step that writes no ledger row logs `GPU_SHARED` when
such a process ran as it ended. The check runs as a step starts and ends,
not while it runs: an MLX job that starts and ends inside a run is not
seen. It fails when the server's log does not show the drafter
settings name loaded and drafting: its numbers would not be production's.
A config with `"drafting": false` measures without the drafter on purpose.
It also fails when the server answers a chat request that carries no key
with anything but HTTP 401: production requires the key from loopback too,
so it never sits in argv.

The other steps. The times are Inkling 2 Mini's:

| Step | What it measures | Output | Time |
|---|---|---|---|
| `warm:CONFIG` | The speed panel, unscored: no ledger row. A window starts with one | the log | ~17 min |
| `gates:CONFIG` | 16 graded follow-ups, OpenCode-shaped follow-ups, 20 sampled answers read for odd characters, two long cached sessions and needles cut to fit the served context, and, with `--ctx-size` over 250K, a needle about 7K under the window, with a follow-up each; a `mem` row after each gate | `gates-NAME.jsonl` | ~95 min |
| `longgates:CONFIG` | Only the long sessions and the needles | `gates-NAME.jsonl` | ~70 min |
| `odd:CONFIG[:N]` | Out-of-script characters in N coding answers (40 by default) at the server's default effort and sampling: a direct count of random tokens | `odd-NAME.jsonl` | ~40 min |
| `grow:CONFIG:TARGET[:restart]` | One conversation grown by 50K-token turns of `corpus/grow.txt` to TARGET tokens (such as `720k`), with a decode probe each ~95K, then the needles planted in its first turn, a server restart and its next follow-up with `restart`, and a turn past `--ctx-size` that must be refused | `grow-NAME.jsonl` | hours |
| `refuse:CONFIG` | How many of 12 borderline requests the pack declines | `refuse-NAME.jsonl` | ~5 min |
| `seedcheck:CONFIG` | One `thinkdef` ask at the default effort and sampling, twice with a fixed `seed` and twice without: `honoured` when the seeded answers match and the others differ, `ignored`, `inconclusive` (all four match) or `rejected` (HTTP 4xx) | `seedcheck-NAME.jsonl` | ~2 min |
| `kld:CONFIG` | Teacher-forced top-20 logprobs from `/v1/completions` with `echo`, by upstream's `tests/inkling2_kld.py` unmodified, over the frozen `corpus/kld/`: a short pass and a long one | `kld/NAME.short.json`, `kld/NAME.long.json` | ~15 min |
| `kldref` | The reference weights' own logprobs over the same texts, in-process with mlx-lm (settings' `reference` and `python.mlxlm`), a layer at a time with `reference_stream`. It first removes the old pair, and writes `release.prov.json` last: the reference, mlx-lm's commit, the stream and each part's sha256 | `kld/` | ~10 min |
| `instrument:CONFIG[:CHUNK]` | One build's instrument check ([below](#the-instrument-check)) from three boots | `instrument/BUILD.json` | ~50 min |
| `kvmem:CONFIG` | KV bytes a token of context: the GPU's in-use memory idle after boot, after a cold unique prompt of up to 64K tokens, and after a follow-up that doubles the session | `kvmem-NAME.jsonl` | - |
| `probe` | This GPU's FP16 matrix-multiply peak and read bandwidth, with no server, in the python settings' `python.mlx` names (`BENCH_MLX_PY` overrides it) | `probe.jsonl` | - |

Every gate row carries `pass` against its bound, and `why` when it fails. A
gate step ends with one `PASS`, `FAIL` or `SKIP` line for each gate and
exits non-zero on a `FAIL`, which stops the window. A gate the config gives
nothing to test, such as the needle under the window without
`--ctx-size`, prints `SKIP` and its reason. The bounds were set on Inkling
2 Mini; while settings' `gates.bounds_provisional` is true, the lines of the
gates timed against them say `bounds provisional`.

| Gate | Passes when |
|---|---|
| `graded` | All 16 cases pass at the two `gates.graded` efforts. Every turn must finish with `stop`. The last reply must give the requested number or city alone (a final period is allowed), show the requested code operations, or recall both answers as distinct words or numbers. The code case asks for just the function on the first turn. |
| `followtools`, `longctx` and `needle` follow-ups | `cached` is at least the previous turn's prompt less 64 tokens, and the first token comes within 2 s plus 1 s for each 25K tokens of prompt |
| `longctx` cold sessions | `cached` is at most 64: the nonce leaves nothing to restore |
| `needle` | every code is found, and the follow-up names the right one: it asks for all three codes in alphabetical order, and the three are drawn so that their alphabetical order is neither the order they were planted in nor its reverse, so a reply that echoes the list either way round fails. Four of the six orders remain, so one fixed permutation still answers about one row in four, against one in three before, and a run's three needle rows must all pass. It passes only when all three codes appear, their **last** appearances in alphabetical order, so a reply that restates the list before answering it still passes; the row records the wanted order as `followup_want`. Both turns go at settings' `gates.needle.effort`: a follow-up at another effort would miss the cache. A needle that needs more of `gate.txt` than there is fails without sending anything |
| `odd` | at most 1 answer holds an out-of-script character |
| `mem` | the gate before it wrote at most 256 MiB to swap |
| `gpu` | the GPU wrote no fault report (`gpuEvent-*.ips` in DiagnosticReports) while the step ran, as a speed run reads them for its `GPU_FAULT` flag. A fault most often ends the step with a failed generation, so a step that fails prints this line too, and a speed run that fails names the fault in its log |
| `grow` | the session reaches at least TARGET minus 60,000 prompt tokens in whole turns, returns the planted codes in order then alphabetically and recalls the second code after an optional restart. The oversized prompt must receive the engine's HTTP 400 context error with the configured limit and the server must stay healthy, all within 60 s |

The long sessions and the needles fit the context the server serves,
`/props` `default_generation_settings.n_ctx`, read once it is up: each
prompt's corpus text stays 6,000 tokens under it, so every request, a
follow-up and its reply included, fits. Settings' `gates.needle` gives the
reply's tokens and how many prompt tokens a target token makes with this
tokenizer. A gate's label gives its size in tokens. A needle's `ttft_s` and
a long session's `cold_s` are times to the first token.

## The method

### Comparing captures across a change in byte labels

Older engines rendered incomplete UTF-8 tokens with a replacement
character. Newer engines report each fragment as escaped bytes. Keep the
original files. If `kldcompare` reports that token labels differ, run this
diagnostic from a model repo with the engine source staged.

```sh
python3 deep-mountain/bench/kld_overlap.py REFERENCE CONTROL CANDIDATE \
    --corpus CORPUS --chars 6000
```

Use the three captures for the same part and the frozen corpus root
used for collection. The long part uses `--chars 100000`. The candidate
must reconstruct the source bytes. Each older capture must match its
token labels directly or after decoding each byte fragment separately.
The old labels cannot establish which incomplete bytes they replaced.

The report gives the common position count and the number excluded
because any of the three prediction lists has ambiguous keys. It scores
both builds against the reference and measures movement from control to
candidate on that same subset. Perplexities use every scored position,
in reference, control, candidate order. With `--chunk FILE`, pass the
control engine's alternate prefill chunk capture from the instrument.
The diagnostic includes that capture in the same mask, reports its KL
against the control, and appends its perplexity as the fourth value.
This diagnostic cannot establish
full-distribution equivalence. The release instrument still requires its
own comparison.

### The instrument check

Before a build's numbers decide anything, its instrument needs checking. A
build is its binary's folder (`~/.mlx-serve/builds/BUILD/mlx-serve`).
`instrument:CONFIG[:CHUNK]` boots the config three times and takes a KLD
capture in each:

- a and b, the config as given. The KLD of a against b is the
  repeatability. It is 0 when the build is deterministic.
- the config with only `--prefill-chunk` changed, to CHUNK (default 128).
  Its KLD and perplexity against a are the band: what a change of the order
  of the prefill math alone moves. The rule calls such a change
  numerics-only. A KLD capture is an echo request, whose prefill mlx-serve
  caps at 256 tokens whatever `--prefill-chunk` says, so CHUNK must be
  under 256 and differ from the config's own; the step refuses otherwise,
  and refuses a band of 0.
- the greedy answers, asked in a and b. Which ones repeat is reported and
  gates nothing.

`instrument GREEDY A B CHUNK` makes the same check from captures already
taken and GREEDY's ledger runs. It writes `instrument/BUILD.json` in the
results home, which lists the binary's SHA-256 and names the pack (`pack`:
its folder and identity) and the launch (`launch`: its flags as a series key
names them, and its environment) the band was measured on, from a's record.
Each capture has a record beside it (`kld.records`), the one `kld:`
writes as `NAME.prov.json`: what ran (binary, pack, commits), its command,
launch and environment; the step's own also hold each part's SHA-256, as
`kldref`'s `release.prov.json` does. The step writes
`instrument/NAME.BUILD.ARM.prov.json`; from captures already
taken, each capture's own `kld/NAME.prov.json` is its record, and a capture
from before `kld:` kept one leaves `pack` and `launch` null. A row's build must have a
complete file that lists the row's `bin_sha256`. Without a file for each
arm's build, `compare` prints its lines for reading and ends `VERDICT
NONE: a build has no instrument check`. Run `instrument:` once for each
build, in a window, on the control config; a later run replaces the file.
Each candidate's build folder needs its own.

#### Rows from before bin_sha256

A row from before the harness recorded `bin_sha256` names only its build
folder, and the binary there may have been rebuilt since. The folder's
check covers such rows only when its file says `"legacy": true`: add that
key by hand, and only when you know the folder still holds the binary the
rows ran (its build log, or no rebuild since). `compare` then marks the
instrument line `(legacy: no sha256)`. Without it, those rows get no
verdict, as neither older harness gave them one. The same holds for a
`kldcompare` capture that records no sha256 (one named with `--engine`).
A new check of the same binary keeps the mark; a check of another binary
drops it.

### Accuracy

`kld:` captures a config's logprobs over the frozen texts, and records the
build and the prefill chunk beside them. `kldcompare REF NAME` prints each
part's KLD movement and perplexity against REF's capture, beside the band
of REF's build. For a capture from before the harness
recorded its build, `--engine REF_BUILD NAME_BUILD` names both. It ends
`PASS-band` when every part's KLD is within the band and the perplexity is
no worse than the band's own shift, else `TRADE: ...; the user decides`.
Without the instrument file it gives `NO VERDICT`. A change passes on
accuracy with `PASS-band` and the gates passing; the gates are a separate
step. KLD is reported as movement, not loss.

The reference is what the model repo can serve or load: `kldref` scores the
model's release weights with mlx-lm where settings name them (`reference`),
and otherwise a pack served the same way, such as the control's, stands in
as REF. `kldcompare release NAME` scores a pack against `kldref`'s capture,
which no build ran: only NAME's build needs an instrument check, and it
prints each part's KLD, top-1 agreement and perplexity, then `SCORED`, with
no verdict, since the band reads a change between packs. It refuses a
`release` pair that `release.prov.json` does not record, such as the parts of
two runs, or one from before `kldref` kept the record: run `kldref` again.

Drafting changes are judged by speed and the gates.

### The keep rule

A metric's noise is its standard deviation over its mean across runs of one
setup. Each arm takes the noise of its own series (below), c for the
control and d for the candidate. With n1 and n2 runs an arm, the smallest
change the runs resolve (MDE) is 2 × √(c²/n1 + d²/n2), which is
2 × noise × √(1/n1 + 1/n2) when the arms share a series. A metric needs two runs an arm for a
verdict. The candidate's config declares its `targets` before the window
(`bench.py check` warns when a candidate has none): the tok/s or mechanism
metrics the change is for.

- The **interval** is a bootstrap of the candidate/control ratio over each
  arm's runs, widened to at least the ratio ± MDE, since a bootstrap of a
  few runs is too narrow. Its gain side is widened further, to the score's
  own resolution (1.5 recorded steps, 0.015 s on a follow-up's seconds)
  where that is larger, so one timer tick cannot read as a gain; the loss
  bar already floors the other side at the same resolution, so no loss
  verdict turns on a tick either. A gain needs a measured noise to size
  it: on a metric with no noise row, no gain counts.
  Where both arms ran the same prompts it pairs
  them: the median over prompts of the candidate's mean rate over the
  control's (`_med`), or total tokens over total time (`_tot`).
- A **gain** counts only on a target: a tok/s target whose interval lies
  above 1, or a mechanism target that improves by more than its MDE.
- A tok/s metric **shows a loss** when its median loss exceeds its bar,
  max(3%, its MDE, 1.5 recorded steps), or its interval lies wholly below
  0.97. The loss counts on a target, when both hold, beyond 1.5 bars, or
  when two or more other metrics show one.
- The verdict is `KEEP` (a gain, no loss), `TRADE` (both: ships only as an
  accepted trade written before the PR opens), `REJECT` (a loss, no gain),
  `CONFIRM` (the one loss is weak and off target: rerun that workload with
  the runs an arm it names, sized to resolve the loss's excess over 3%, or
  with more runs than it has when the metric carries no noise row to size
  them from) or
  `NEUTRAL` (neither).

`compare` judges each metric on its own. A metric it cannot judge gets a
line that says why, and the verdict is over the rest: `VERDICT X on the
rest: N metrics not judged, above`, or `VERDICT NONE: all N metrics left
out, above`. A metric is left out when:

- **its noise does not hold for the rows.** Each noise figure belongs to
  a series in `bench/noise.json`, and a row is judged by the one series
  that holds the metric and whose key holds the row, so each arm is judged
  against the noise measured on its own setup and two arms of two setups
  against two figures. A row's series is its pack's folder,
  its engine release, its build's folder, the launch it served at, its
  panel, the workloads it ran (`all`, or those it named in the panel's
  order: a prefill-only run times prefill first, a full panel after its
  decode workloads, so the two are different setups), its panel effort and
  its harness commit (none while the harness was dirty). A key names some
  of those; a dimension it leaves out matches any row. A series that lists
  the metric as `flat` holds it too, at a figure of 0 (below). A row that no series
  holding the metric holds reads `NOISE OUT OF SERIES`, one that two hold
  `NOISE IN TWO SERIES`, and an arm whose rows lie in two series
  `NOISE SPLIT`; none of them is judged. Outside a key, the line names the first dimension that fails,
  in that order: `pack X, not Y`, `engine E, not ...` and so on. The
  launch is the server's flags in one order, less the pack, the address,
  the key flags and the log file, so `launch with --warmup-full` says a
  row served at a flag the series was not measured at. It matters because
  every config inherits the recipe's launch args unless it drops them: a
  recipe that gains a flag changes what each of its configs serves, and
  before this dimension such a row pooled with the old rows unseen. The
  environment is a dimension too, written as `K=V ...` or `none`. From
  2026-12-09 a row records `cfg.env_all`: the variables the harness sets
  for the server, which is what `load()` resolved from the recipe's
  `launch.env` and the config's own, a `null` removing one. It is not the
  server's whole environment, since `serve()` leaves the shell's
  underneath. For an older row the same thing is derived rather than left
  blank, from the recipe at the model-repo commit the row recorded, so
  rows written on either side of that date pool when they served one
  environment. A row that cannot be resolved that way knows only its
  config's own additions: its environment reads `unknown`, it pools with
  no row whose environment is known, and `compare` names it with the
  reason. Today every unknown row is unknown because it records no
  model-repo commit at all, as no row before 2026-12-08 does, and not
  because a recipe is unreadable: 242 of the two ledgers' 300 rows. That
  makes `unknown` a weak value, shared by rows that served different
  environments, so the other dimensions do the narrowing. The harness
  dimension holds when the
  row's harness descends from one in the key's `harness`, or equals one in
  its `harness_also`. A series measured over fewer than 2 windows, or one
  with a confound written down, judges nothing, and says so for each of its
  metrics; `plan` warns of the same first.
- **the arms asked it at different efforts.** A row records what each
  workload sent: a dict in new rows, one word for the low-effort workloads
  in older rows, and nothing in the oldest (settings' frozen `panel.legacy`
  says what they sent, so a new panel never relabels them). `compare` lists the rows at each effort and leaves
  out each workload whose effort differs. A difference at the low effort
  also leaves out the mechanism shares the server log sums over the whole
  run (`drafted_per_round`, `copy_per_round`, `plain_share`; not the plain
  step).
- **the arms generated different text.** For each workload with
  per-request records, `compare` takes each arm's median reasoning
  characters and generated tokens over every request. When the larger over
  the smaller, less 1, passes settings' `text_bar` for that workload, it
  prints `DIFFERENT TEXT` for the workload's metrics. An arm of one run
  reads against `text_bar_one`, since single runs spread wider. `c2` and
  `c4` send greedy's prompts, so they follow greedy, and when greedy, t1 or
  edit differs, every metric the panel effort moves (the follow-ups, depth
  and the shares) is left out too. An arm that reasons never meets one
  that does not.
- **the arms ran different panels.** Rows of two panels never compare:
  every metric is left out, and a line names both panels.

`compare CTRL... vs CAND...` takes ledger line numbers (`-1` is the last
row, and `bench.py show` numbers them) or names (every row of that name, so
only in a ledger of one window). `--ledger FILE` reads the rows after it
from FILE, `--window NAME` names the window of the rows after it, and
`--effect 2%` sizes the runs for another change. For each metric it prints
both arms' ranges, the median change, the ratio and its interval, the loss
bar, the MDE at the runs given and the runs an arm that would resolve the
effect, then `GAIN`, `LOSS` (shown; whether it counts is the rule's), `-`,
or `info` for start-to-ready (a new build compiles its kernels at its first
start) and for a mechanism metric the config does not target. A line ends
`(target)`, or `(not a target)` when an untargeted interval lies above 1. A
metric is compared only when both arms ran the same workloads (all nine,
in any order, are the same): a shorter panel times each workload at another
point of its run.
When a `seedcheck` file sits beside the ledger, it prints the newest one's
verdict. The last line is the verdict.

`plan EFFECT [WORKLOAD...]` prints the runs an arm that resolve EFFECT
(such as `3%`) for each workload or metric, both arms at one series'
figure, and the window's length in full panels; a metric that several
series hold gets a line for each, named `series N` by its place in
`bench/noise.json`. `noise [--ledger FILE] [--window NAME] ROW...` prints each metric's
noise over rows of one setup (its command, environment, workloads, switch and
efforts), with a lone run left out, and the series entry to paste into
`bench/noise.json`. Rows of two setups give no entry: a series is one setup's
noise, so each arm is judged against its own. A row that
names no window gets one from the gaps between runs: over two hours starts
a new window. At the runs `plan` gives, a real 3% change passes about half
the time; twice the runs make it about 80%.

**Drafting changes.** Judge a change to drafting or verify on `thinkdef` at
the default effort, with `drafted_per_round` (or `plain_share`, where the
drafter reports it) as its target, and size the window with `bench.py
plan`.

**A direct check.** Every window includes a check that observes what the
candidate claims to change.

Each rule below is marked **done** (the harness does it), **by hand** (you
do it when you plan the window), or *(not yet)*.

| Rule | State |
|---|---|
| Run one GPU job at a time. `window.sh` holds `~/.mlx-serve/window.lock`, one lock for every checkout of every model repo, and writes its pid and model repo into it. Outside a window, `bench.py serve`, `kldref` and `probe` take it themselves, every GPU step (`serve`, `run`, the gates, `kldref`, `probe`) refuses while another mlx-serve runs, `bench.py stop` frees a lock `serve` took and refuses while a window runs, and `build.sh` takes it for a build | done |
| No CPU work beside another job's lock. While a holder that still runs holds `~/.mlx-serve/window.lock`, `bench.py` (all but `where`, `stop`, `check held` and bare usage) does not start; while any lock is there, `scripts/check.sh`, `bench/test_bench.py` and `bench/test_window.py` do not (`scripts/gpu-free.sh`). Both guards pass the window's own children (`BENCH_LOCK_HELD=1`) and a machine-local CPU slot's job (`BENCH_CPU_SLOT`; see Outside a window). `window.sh` started under any lock stops before its fetches and checks. A second process's CPU work beside a scored row moves it. Checked at start only | done |
| Kill only a server: `bench.py stop` signals a pidfile's pid only when `ps` names it `mlx-serve` | done |
| Stop production when it is loaded, wait until no `mlx-serve` runs, and start production again after the window if this window stopped it | done: `window.sh` |
| Check every step's config, its keys, its binary and its pack before anything stops; the settings and the noise file too | done: `bench.py check` |
| A failed step stops the window | done |
| `serve()` stops at once on an HTTP 4xx or a malformed reply, retries only a refused, reset or dropped connection, a timeout, or a 5xx, and leaves no server running whatever ends its wait | done |
| Require the API key from loopback too, and check the server refuses a request without it | done |
| A request fails on a stream error event, a missing `finish_reason` or a finish of `error` | done |
| Refuse to run on battery, over a load average of 4, or beside another process running MLX, after 10 minutes' wait. Flag a run when a video encoder or Time Machine was busy, when the disks were busy, when processes outside the harness used the CPU, when another process ran MLX, or when macOS reported a GPU fault | done |
| Fail a step whose server log shows the drafter did not load or did not draft | done |
| Count tokens with the pack's tokenizer, not the server's count | done |
| A unique nonce opens each prefill, follow-up, depth, long-session, needle and growth prompt, so no cache hits | done |
| Score each workload as the median of its prompts, and as total tokens over total time | done |
| Warm up with one unscored full panel. The first scored run read prompts slower in 9 of 10 windows on Inkling 2 Mini | done: `bench.py check` puts `warm:` of the first speed run's config first, unless a step already warms |
| Alternate the control and the candidate (A B A B), with the runs an arm from `bench.py plan EFFECT WORKLOAD...`, which gives each series its own count: an arm needs the most runs of the series its rows lie in | by hand |
| Apply the keep rule above, leaving out a run flagged `BACKUP_RUNNING`, `VIDEO_ENCODING`, `ON_BATTERY`, `IO_BUSY`, `CPU_BUSY`, `GPU_SHARED` or `GPU_FAULT`, or started over the load bound | done: `bench.py compare` |
| Judge only with noise of the rows' own series, from 2 windows or more, with nothing beside its runs | done: `bench/noise.json` |
| A verdict on every gate row, and a `PASS`, `FAIL` or `SKIP` line for each gate | done |
| The edit check takes exactly one code block equal to the expected file | done |
| A direct count of random tokens: `odd:` and the `ODD:` flag | done |
| Grow long sessions from the pinned corpus `corpus/grow.txt`, not from a build tree | done: `grow:` |
| Sample memory at 1 Hz: wired and compressed, swap, GPU in-use memory; the server's footprint once at the end | done |
| Record the server's speculative-decoding lines, the granted cache budget, provenance (binary, libraries, pack identity, both commits and their dirty flags, the launch hash), its `MLX_SERVE_*` environment and the full `pmset -g therm` in each row | done |
| A fresh `--prefix-cache-disk` folder for each run, deleted after | *(not yet)* |
| Pair sampled prompts across runs and give a bootstrap interval | done: `bench.py compare`. Pairing is by prompt only: the panel sends no `seed`, and `seedcheck:` tells whether mlx-serve would honour one |
| Replay captured OpenCode and pi requests with `soak.py`, and grade synthetic file reads with `tool_roundtrip.py` | [Tool checks](#checking-a-tool-call-and-its-result) |

Until the client workloads exist, test a change to client behaviour by hand.
Work on a real task in one OpenCode or pi session past 64K tokens of context.
Note anything refused, dropped or sent again, and each turn's time to start.

### Before a window: the manifest

`bench.py manifest [--drift] STEP...` answers, from the resolution a window
itself uses, what each planned arm would serve and what would judge it, so a
plan is checked before the GPU is spent rather than after:

```
bench.py manifest --drift configs/ink8.json configs/inksb.json
```

Per arm it prints the config's `decision` (a config may state which decision
it feeds), the resolved command and environment, the binary with its sha8,
release and build folder, the pack with its file count and hashes, the
harness and model-repo commits with the origin ref each sits on, the launch
and the recipe's `launch_sha256`, the series key the arm's rows would carry,
which noise series would judge each metric and which would not and why, the
metrics no series holds, the ledger rows of this arm it would pool with and a
`MISMATCH` line for any that recorded another launch or environment, a
`FLAGGED` line for any row that carries flags in a window one of those
series was measured over, other arms that share its series at another
setup, and, for a `run` step, how many of the arm's rows are already at
this setup against how many it plans, per metric a series holds. A step
that writes no ledger row, such as `warm`, `gates` or `kld`, says so
instead of counting. It reads
only: no server starts and nothing is written. A binary or pack not on this
machine yet leaves its hashes unread and says so, and what a window would
refuse to start on is reported rather than refused.

`--drift` adds the same launch and environment question over every config in
the repo and the results home, each against the rows of its own name, and
reads each config's provenance once: the configs whose
resolution no longer matches the rows they would pool with. It is worth
reading after any change to the recipe's launch, since every config inherits
those args unless it drops them.

### Outside a window

A study outside `window.sh` runs without these checks, but still takes the
lock: any script that times the GPU makes `~/.mlx-serve/window.lock` for its
whole run, refuses if it is there, and removes it at exit. A study that
holds the lock exports `BENCH_LOCK_HELD=1` to every `bench.py` and
`check.sh` it runs, as `window.sh` does, or they refuse its lock.

CPU work waits too. While another job holds the lock, `bench.py` does
not start, nor, while any lock is there, even one whose holder is gone,
do `scripts/check.sh`, `bench/test_bench.py` and `bench/test_window.py`
(`scripts/gpu-free.sh`), unless the window runs them or a CPU slot does. A CPU slot is machine-local, not part of this repo: a script
that runs one job at a time, starts it only in a window's unscored step
(warm-up, gates, KLD) or with no lock, pauses it across scored steps, and
exports `BENCH_CPU_SLOT` to it. The guard checks only at start, and only
these entry points: code that imports `bench`, other scripts, and a job
started in the gap before the next window takes the lock run on beside
its rows unless a slot runs them.

Three lessons from work on Inkling 2 Mini:

- **A microbenchmark measures the GPU's power state too.** Thirty kernel
  variants timed in one process spread 12.9% across ten copies of one
  kernel. Time three to five arms a process, rotated each round, with two
  copies of the production kernel as an A/A pair, and read a gap only above
  their spread.
- **A sampled trace counts dispatch gaps as busy.** Split by kernel family,
  each share overstated its kernels by about 1.4 times. Count the
  dispatches and price an empty one before you blame a kernel.
- **A cache prime can cause the swapping it was meant to avoid.** Reading a
  whole pack that was already cached evicted everything else, and the plain
  step drifted from 18.9 to 24-33 ms. Prime only when the control arm reads
  slow, run boot-level A/Bs in neighbouring pairs, and record free memory
  at each boot.

## bench/settings.json

What the harness needs to know of one model. `bench.py check` fails on a key
it does not know or a value of the wrong type. Paths may start with `~`.

| Key | What it holds |
|---|---|
| `model` | The model name requests send |
| `port` | The bench server's port on 127.0.0.1, never production's 8000 |
| `bin` | Production's mlx-serve binary, in its build folder, whose name is the build |
| `pack` | Production's pack folder |
| `src` | The mlx-serve source tree: upstream's `tests/inkling2_kld.py`, the corpora's upstream text, and the tree `build.sh` builds production in |
| `reference` | The weights `kldref` scores, or `null` for no `kldref` |
| `reference_stream` | Optional. `true` runs `kldref` a layer at a time (`mlxlm_collect.py --stream`), for a reference larger than memory: each layer's weights are read once and run every chunk of every text, and Qwen4's n-gram tables are cut to the rows the texts read. Same JSON as the whole model; Qwen4 (mlx-lm's `qwen4_exp`) only, at the source the stream was checked on (`FORWARD`), after `test_mlxlm_collect.py --gate` passes |
| `python` | `mlxlm` (mlx-lm's, for `kldref`: one whose mlx-lm loads the reference, `requirements-mlxlm.txt` for Inkling, the model repo's own pin for another, such as Qwen4's port in its `scripts/pins.sh`), `tokenizer` (one with `tokenizers`, for every token count) and `mlx` (one with MLX, for `probe`), each a path or `null` |
| `panel` | `name`, recorded in each new row; `efforts`, what each speed workload sends, recorded in each new row; `legacy`, frozen, how rows from older harnesses read: `name`, the panel of a row that records none, `panel_effort`, what a row that records none sent (a word or a dict), and `efforts`, what the other workloads sent when a row records a word (its low-effort entries are not read). Never edit `legacy` when the panel changes; `edits`, the edit workload's files (`commit`, or `null` to read them as they stand, and `files`, `[path, old name, new name]` each); `corpus`, what `corpus.py` builds the frozen texts from |
| `efforts` | The only `reasoning_effort` words the harness may send, or `null` for any |
| `gates` | `needle` (`effort`, `reply`, `tokens_per_target`), `graded` (two efforts), `followtools` (one effort), `bounds_provisional` |
| `drafter` | Which log lines prove drafting: `dflash`, `mtp`, or `null` |
| `kv_theory` | Bytes a token of context in theory, `{"bf16": N, "kv8": N}`, which `kvmem` prints beside its reading, or `null` |
| `text_bar` | `{workload: [reasoning, tokens]}`: how far apart the arms' medians may lie, as larger over smaller less 1, before `compare` leaves the workload out |
| `text_bar_one` | The same for an arm of one run, or `null` to use `text_bar` |
| `judge_qualified` | `refusal-judge.py`'s `[effort, policy sha256]` once calibrated, or `null` |
| `watch` | Optional, for `watch.sh`: `match`, `hf`, `commits`, `releases` ([below](#watching-the-sources)) |

## bench/noise.json

```json
{"source": "...", "series": [
  {"key": {"model": ["..."], "release": ["..."], "build": ["..."], "panel": ["..."], "effort": ["..."],
           "harness": ["..."], "harness_also": ["..."]},
   "noise": {"greedy_med": 0.018}, "flat": ["p30k_med"],
   "windows": ["..."], "source": "...", "confound": null}]}
```

Each entry is one series: the `key` its rows share, each metric's noise as a
fraction of its mean, optionally the metrics that read one value in every
run (`flat`), the windows it was measured over, where it comes from,
and a `confound` (anything that ran beside those runs) or `null`. A key
names `release` or `build`, and leaves out any dimension that should match
every row. Paste a `launch` as `bench.py noise` printed it: a launch
written by hand that names a flag a row's launch leaves out, such as
`--log-file`, would match no row, and `check` refuses it. A value under the
home folder, such as `--model-dir`'s, reads from `~` in a row's launch, so
a key names no user. `switch` is the pack a row's server loaded and left
before its panel, or `none`. Several series
may hold one metric, one a setup, when no row can lie inside two of their
keys: some dimension both keys name (`model`, `release`, `build`, `launch`,
`env`, `panel`, `workloads` or `switch`) has no value in common. `check` refuses two
keys that could share a row; `effort` and `harness` never separate keys,
since an effort word reads through the settings and a harness holds by
descent. `bench.py noise` prints
an entry to paste in, each figure to 3 decimals. A metric that read the same
value in every run (its unrounded figure is 0) is left out of that entry's
`noise` and listed in its `flat`, with a line saying so; one that moved by
under 0.05% holds the smallest figure, 0.001: a noise of 0 is what `check` refuses, and an MDE of 0 floors no
interval. On a row the entry holds, `compare` then judges that metric
against the loss bar, at a figure of 0 for that arm, and counts no gain on
it. A series holds a metric it lists as flat as it holds one it has a
noise for: two such series need keys no row can share. The model repos'
tests want a noise row for every metric, so when no other series holds such
a metric, carry its earlier figure in a series whose key holds none of the
entry's rows. Measure the noise again when the control setup changes.

## A config

A JSON file names only what a candidate changes from production. Production
is settings' binary and pack, served with `--host 127.0.0.1`, the bench's
port, `--api-key-env MLX_SERVE_API_KEY --api-key-strict`, and the recipe's
`launch` flags and environment. `bench/configs/control.json`, `{}`, is
production.

```json
{"set": {"--kv-quant": "4"}, "targets": ["thinkdef_med"]}
```

| Key | Meaning |
|---|---|
| `bin` | Another mlx-serve binary, such as a candidate from `build.sh NAME`. Its file must be named `mlx-serve`: `bench.py stop` finds a server by that name |
| `model` | Another pack |
| `set` | Flags to add or replace, `{"--flag": "value"}`, or `null` for a bare flag |
| `drop` | Flags to remove |
| `env` | Environment variables to add; `null` removes one production sets |
| `workloads` | A subset of the speed workloads. All of them by default |
| `conc` | The concurrency levels of `conc`, `[2, 4]` by default |
| `depths` | The prompt sizes of `depth` in tokens, `[32000, 64000]` by default |
| `drafting` | `false` to measure without the drafter, and no check that it drafts |
| `targets` | The metrics the change is for, such as `["thinkdef_med"]` or `["plain_step_ms"]`. Only a target's gain counts. Declare them before the window |
| `request_model` | The id every request names, for a server that lists several models (`--model-dir`): the id `/v1/models` lists the config's own `--model` pack as, which is its path under `--model-dir` (`local/Inkling-2-Mini-8bit` for `--model-dir ~/.mlx-serve/models`, the bare folder when the pack sits in `--model-dir` itself), else its folder. `check` refuses any other id: a same-named folder of another org is listed too, and the panel would time it while the row describes `--model`. mlx-serve answers an unlisted name with its default model, so the boot stops when `/v1/models` lists no such id or lists another first as its default |
| `switch` | Another listed id. Once the server is up, before any step, one request goes to it and one back to `request_model`, each of which must leave its model loaded, so the step times the pack as a shared process serves it after a switch. A reload's n-gram table read is waited for, as the boot's is, and the pack must come back with the context, KV quant and drafter state it booted with. The row records each leg's seconds, what was loaded after it, the wait, and that state; its `server` stats leave out the other pack's lines and read the reload's own first. A switch is a dimension of a row's setup and series. Needs `request_model` |
| `name` | The name of the row and its files, the file's name by default |

A key outside this table fails the window before anything stops, and so
does a binary or pack, the config's or production's, that does not exist.
Put new configs in `configs/` in the results home; a step path resolves
there too.

mlx-serve keeps no round-cost table between boots unless
`MLX_SERVE_ROUND_COST_PERSIST=1` is set, so each run starts cold. A config
that sets it carries what one run learned into the next run of the same
binary.

## A window

```sh
sh deep-mountain/bench/window.sh [--detach] [--keep-down] NAME STEP...
```

A step is a config (a speed run), `CMD:CONFIG` for the steps above,
`grow:CONFIG:TARGET[:restart]`, or a step that takes no config (`probe`,
`kldref`). A step path resolves against the folder you call from, then the
model repo's `bench/`, then the results home.
`window.sh` has `bench.py check` check every step, takes the lock, stops
production (the LaunchAgent `com.llmserver.mlx-serve`) if it is loaded,
waits up to 120 s for every mlx-serve to end, and runs each step in turn.
A step that fails stops the window: it logs `FAIL` and names the steps it
did not run. When the window ends, however it ends, it stops its step's
server and starts production again, and waits for its health on
`127.0.0.1:8000`, but only if this window stopped it. With `--keep-down` it
leaves production stopped, for a study that needs its memory, and prints
how to start it.

It refuses to start from a checkout in a temporary folder (`/tmp`,
`/var/folders` or `$TMPDIR`, which the system clears with any results
inside), or when the model repo or deep-mountain has uncommitted changes or
is at a commit no origin branch holds, after a best-effort
`git fetch --prune`: every row must name commits anyone can fetch. A branch
counts, not only `origin/main`, so a window can qualify a pull request
before it merges; results stay in the one shared results home, and each
row's `repo_ref` and `harness_ref` name an origin branch that held the
commit. Only origin counts, and only its branches: a commit held by a fork,
or by a tag alone, is refused. The fetch writes: it prunes tracking refs
origin no longer has, in both checkouts, on the refusal path as well. When
it fails, from no network or no credentials, the refs already there decide,
which still refuses a commit that was never pushed but lets a stale ref
vouch for one; nothing in the log says the fetch failed. `compare` prints a line when it reads a row
that did not come from main, and `noise` refuses such rows outright, since
this repo squash-merges and a deleted branch leaves the commit its key
names unfetchable. A branch row is evidence for the merge decision, not for
a series; filtering rows out of anything else is the reader's to do, on the
ledger JSON. For the model repo, deep-mountain
checked out at another commit than the model repo records counts as a
change, as it does in the row's `repo_dirty`.

With `--detach` the window runs as a launchd job,
`com.llmserver.bench-window-SERIES` with SERIES the recipe's
`bench.series`, so it survives the terminal and never boots out another
model's window. The job carries `BENCH_OUT`, the model repo and, when set,
`BENCH_MLX_PY`. `--detach` refuses while the lock is held or the job still
runs; a finished one stays loaded, and `--detach` replaces it. The log is
`logs/window-NAME.log` in the results home:

```sh
tail -f "$(python3 deep-mountain/bench/bench.py where)/logs/window-kv4.log"
```

To stop a window, send it TERM (`launchctl bootout
gui/$(id -u)/com.llmserver.bench-window-SERIES`) or Ctrl-C: it kills its
step at once, stops the step's server, starts production again if it
stopped it, and frees the lock. The job gives it 240 s for that before
launchd kills it. A window killed hard (KILL) keeps the lock, whose
`window` file names its pid and model repo, and may leave its step server
running: once that pid is gone, run `python3 deep-mountain/bench/bench.py
stop` in that model repo, `rm -r ~/.mlx-serve/window.lock`, and start
production with `launchctl bootstrap gui/$(id -u)
~/Library/LaunchAgents/com.llmserver.mlx-serve.plist`.

## Checking a tool call and its result

The `followtools` gate measures cache reuse with tools declared. To check
whether a model actually calls the right tool and uses the result, run
this screen against a running bench server with a listed model ID, a
supported effort and a new output path.

```sh
python3 deep-mountain/bench/tool_roundtrip.py --model MODEL_ID --effort low --out FILE
```

Three requests name a synthetic file directly. Three ask for a file
identified in an earlier turn. Only a single completed `read_file` call
with an ID and the exact path receives a fresh six-digit value. The
harness never opens the requested file. The same model must return only
that value with a normal stop. The output records timings, token counts
and failure categories without retaining message text or arguments.
Any failed exchange gives a nonzero exit. This is a correctness check.
The random result makes it unsuitable for matched speed comparisons.

## Screening a busy server

Before a long soak, check whether a cached turn can interrupt a cold prompt.
On a running bench server started with `bench.py serve CONFIG`, use its
listed model id and a new output file. Stop it with `bench.py stop` afterwards.

```sh
python3 deep-mountain/bench/mixed.py --model MODEL_ID --out FILE --priority --rounds 2
```

Each round primes a fresh conversation for each trial. It times a follow-up
alone, then another while a separate request reads 48,000 characters of the
gate corpus. With `--priority` it also sends a follow-up with
`X-MLX-Priority: high` on loopback, reversing the order every other round.
Only the overlapping follow-up in that arm gets the header. Adjust
`--cold-chars`, `--tail-chars` and `--delay` (seconds). Compare actual
uncached token counts in `tail` across trials.

To repeat a successful screen on a fresh server, keep the same options
and corpus, choose a new output file and add `--match FILE` pointing at
the first run. It reuses the recorded seed and stops on a mismatch in
the trial settings, message digests, prompt lengths or cached counts.
Inspect the saved row for `unmatched_` fields. Each round and arm gets
separate session prefixes. Use `--seed` alone to investigate a failed
screen. Reusing a seed on a warm server can turn a cold prompt into a hit.

JSON lines record client first-token and completion seconds (`ttft`,
`wall`), the measured start offset, whether the follow-up streamed first
and time until both finished (`pair_s`). Overlap means the follow-up
started before the cold stream's first token. These timings include queueing.
They cannot isolate GPU time. A wrong model or answer, extra reasoning,
missing usage, lost prefix, warm cold prompt or missed overlap stops the
screen and leaves the failed row. The `faults` list distinguishes the
expected integer surrounded by extra text from other answer mismatches.
Both fail. The screen keeps neither prompts nor generated text.
A pass only qualifies a candidate for
more testing. Check representative coding workloads, full context and
reference accuracy before changing a recipe.

Use `--recall high` or `--recall none` in place of `--priority` for a
two-chat isolation check. Each chat starts with a different six-digit
label. The test checks the initial reply, both overlapping replies and
a cached turn on each chat afterwards. The effort stays fixed across
the whole conversation because changing it can change the prompt prefix.
An unexpected label in the answer or reasoning is a failure. Only exact
visible answers become assistant history. Run each arm on a fresh server,
matching seeds and corpus. The check can detect a crossed label but
cannot rule out every form of state corruption.

## Diagnosing a Metal timeout

The optional [Metal diagnostic patch](experiments/metal-status.patch)
targets MLX `266a9bd01453` in the pinned engine. From a model checkout
with this harness, build it separately with a fresh candidate name.

```sh
sh deep-mountain/bench/build.sh --mlx metal-status deep-mountain/bench/experiments/metal-status.patch
```

Use the printed path as the bench config's `bin`. Neither recipe applies
this patch. It requests Metal's
[encoder execution status](https://developer.apple.com/documentation/metal/mtlcommandbuffererroroption/encoderexecutionstatus)
while retaining the original command buffer's unretained-resource policy.
Logging and labels change timing. Exclude all diagnostic runs from speed
comparisons.

Look for `[dm-metal]` in that server's log. The first three buffers,
buffers taking at least 250 ms from submission to callback and every
failed buffer get a line. Group by process and buffer ID. `ms` includes
queue and callback delays. `gpu_ms` is Metal's GPU interval when available,
or -1. `encoded_bytes` is MLX's accounting for that buffer. It cannot
measure DRAM traffic. `last` names the last primitive encoded on that
buffer. A buffer can contain many operations. That name alone cannot
identify a faulty kernel.

On failure, compare the numeric error code and any encoder states with
the macOS GPU report and the surrounding scheduler events. Metal's
encoder states are unknown (0), completed (1), affected (2), pending (3)
and faulted (4). A discarded buffer may be a victim of recovery. An
empty encoder list leaves attribution unresolved. Preserve the first
failure before restarting. Compare the same prompts on fresh processes
with the normal settings, `--no-batched-decode`, and both `--no-mtp`
and `--no-pld` together. Disabling MTP alone can leave prompt lookup
active.

## Vision and model switches

Start a single-resident bench server with `bench.py serve CONFIG`. Use
the listed model IDs in request order. A single `--model` tests just
that pack. To check a switch and a return, use a fresh output file and run

```sh
python3 deep-mountain/bench/vision.py --model FIRST --model SECOND --model FIRST --out FILE
```

Stop the bench server with `bench.py stop` afterwards. Each visit sends
two PNGs with the same question about the left half. Swapping the red and
blue halves must change the answer. Each response must name the requested
model, leave only that model loaded and finish cleanly with one color and
no reasoning or calls. The first failure stops the test and leaves its
row. The output includes context length and client timings. A switch can
include loading weights. This smoke test covers image input, spatial
ordering and routing. It does not measure OCR or general visual accuracy.
Like the soak, it runs separately from the built-in window steps.

## A soak

`soak.py` loads a running server the way its clients do, for a request
budget, and logs what goes wrong. `bench.py serve` takes the lock and
`bench.py stop` gives it back:

```sh
python3 deep-mountain/bench/bench.py serve CONFIG
python3 deep-mountain/bench/soak.py --config CONFIG --captures DIR --out FILE \
    --worker pi=MODEL_A --worker opencode=MODEL_A --worker pi=MODEL_B [--requests 1100] [--minutes 300]
python3 deep-mountain/bench/bench.py stop
```

Each `--worker CLIENT=MODEL` replays one client's captured requests
(`DIR/cap-pi/` and `DIR/cap-oc/`, one `{"body": ...}` JSON a request, kept
in the results home since they name local paths) against one model id, so
each model a shared server serves gets its own traffic. Every id must be
one `/v1/models` lists, as `switch` requires. A worker keeps two
conversations open, answers tool calls read-only from the files git tracks
in `--proj` (the model repo), and opens one session of about 110K tokens of
the gate corpus once 15% of the budget is spent (every other worker, 55%).
The soak stops at the budget, at `--minutes`, when the server dies, or
after 20 failed requests in a row. `--out` gets a row a request (the model
that answered, timings, cache reuse, malformed tool calls, out-of-script
characters, looping text, errors and hangs) and a row for each new
`gpuEvent` report, fault line in the config's server log and death of the
server `bench.py serve` started; memory peaks, swap writes and other
processes' CPU every 10 minutes and over the run; and last, one line per
model and client. `--base URL` soaks another server, such as a stub, with
no process or log to watch; it sends that server the API key.

The summary reports nearest-rank p95 and maximum time to first token and
completion for successful follow-ups. It also separates first-token times
for cache hits with at most 4,096 new tokens. Include the sample counts
and error count when comparing runs.

## Watching the sources

```sh
sh deep-mountain/bench/watch.sh
```

prints each source the model repo pins against its newest revision, marking
a new one `NEW` and one that did not answer `???`, then the engine's commits
since the pinned one that match settings' `watch.match`. It reads public
APIs only (it needs `gh` and `curl`), so it runs during a window. The pins
are the recipe's: each Hugging Face repo in `weights`, with how many of the
files its manifest lists changed since the pin, and the engine's tag and
commit. Settings' `watch` adds what the recipe does not pin:

| Key | What it adds |
|---|---|
| `match` | An awk regular expression a commit subject must match, in lowercase, such as `fix\|m1\|spec`. Every commit when absent |
| `hf` | `{"OWNER/NAME": "COMMIT"}`: other Hugging Face repos at a pinned commit |
| `commits` | `{"OWNER/NAME": "SHA"}`: GitHub repos whose newest commit is pinned, such as a patch's source |
| `releases` | `["OWNER/NAME"]`: GitHub repos with no pin, whose latest release it prints |

## Building a candidate

```sh
sh deep-mountain/bench/build.sh                    # production
sh deep-mountain/bench/build.sh NAME [DIFF...]     # a candidate
```

`build.sh` builds the engine the recipe pins as upstream's release workflow
does: `engine.commit`, fetched by its SHA where the tree has it not, so
`engine.tag` may name a branch as well as a tag and the commit need carry no
tag; a tag upstream is checked to be the pinned commit, so one that moved
fails the build. Then `engine.patches` in order, each checked against its
SHA-256, and the Zig tarball and the staged libllama checked against
`engine.deps`. With no NAME it builds production
in settings' `src` tree, into the folder settings' `bin` is in; that
folder's name is the build's version and must start with `engine.tag`
(`26.12.2-...`, and `main-...` for a pin on a branch). Once built, a second
run changes nothing. `build.sh NAME
[DIFF...]` builds a candidate, the pin, its patches and each diff, into
`~/.mlx-serve/builds/dev-SERIES-NAME/mlx-serve` (SERIES the recipe's
`bench.series`), in `~/.mlx-serve/dev-src-TAG`, a copy-on-write clone of
production's tree made once and shared by every model at TAG, whatever
commit each pins. The
folder's `bench-series` file names its series, and a rebuild replaces only
a candidate of the same series: another model's, or an older `dev-NAME`
folder, is refused, so its instrument checks and ledger rows keep their
binary. `--mlx` rebuilds MLX for a diff to it, `--stock` leaves
out the recipe's patches, and `--tag TAG COMMIT` builds another upstream tag
or branch at COMMIT. When upstream names the same Zig version, the recipe's
verified toolchain replaces a stale copy in the candidate tree. Other Zig
versions use the cloned toolchain. The recipe does not verify another
commit's libllama. A build holds the GPU
lock, so it refuses while a window runs.

## Once per machine

```sh
python3 deep-mountain/bench/corpus.py
```

`corpus.py` rebuilds the frozen texts in `corpus/` in the results home from
pinned git revisions, as settings' `panel.corpus` says: `gate.txt` for the
prompts, `grow.txt` (mlx-serve's own source) for `grow:`, and `kld/`, the
files `tests/inkling2_kld.py` reads, for `kld:`. Make the python
environments settings' `python` names: one with `tokenizers`
(`requirements.txt`, installed with `--require-hashes`), and, for a model
with a `reference`, one whose mlx-lm loads it for `kldref`, which you run
once in a window: `requirements-mlxlm.txt` pins upstream mlx-lm, which loads
Inkling; a model upstream has not added, such as Qwen4, needs the mlx-lm its
repo pins (Qwen4's `scripts/pins.sh`).

## Where results live

Results, logs, outputs and the corpus from every checkout of a model go to
one folder outside the repo, the results home: `$BENCH_OUT`, else
`~/.deep-mountain/bench/SERIES`, SERIES the recipe's `bench.series`
(`python3 deep-mountain/bench/bench.py where`). A worktree removed takes no
ledger with it, and two checkouts write one ledger. Never commit results.

Results lived in `~/.mlx-serve/bench/SERIES` before. While that folder
is still a folder, not a link, `bench.py` refuses the same commands as
below. Move it once for each model, when no window runs, from the model
repo's top level with `BENCH_OUT` unset:
`sh deep-mountain/bench/migrate-home.sh`. It takes the GPU lock, moves the
folder to `~/.deep-mountain/bench/SERIES`, leaves a link at the old path
(so a checkout's `bench/out` link still reads the same files), and counts
the ledger's rows and the files before and after, through both paths. It
refuses while the lock is held, when the new home already holds files, and
when the new home is a link. Run again, it changes nothing, or adds the
link when a run stopped between the move and the link. Until it has run,
`corpus.py` and `refusal-judge.py calibrate` refuse too, and `where` warns
on stderr, since each writes to the new home. Run it before
`migrate-out.sh`, which refuses until it has.

A model repo checkout from before that kept results in its own
`bench/out/`. While one does, `bench.py` refuses every command that reads
the ledger or writes a result in the results home (a `BENCH_OUT` naming it
included), except `where`, `stop`, `plan`, `check` with no steps or
`held`, and `compare` and `noise` with `--ledger`. `check STEP...` refuses
too, so a window stops nothing there. A `BENCH_OUT` of another folder runs.
Migrate once, when no window runs:

1. Wait for every running window to end (`~/.mlx-serve/window.lock` gone).
2. In the main checkout: `sh deep-mountain/bench/migrate-out.sh`. It moves
   `bench/out` to the results home and leaves a link in its place, so every
   `bench/out/...` path still reads the same files. Run again, it changes
   nothing. It refuses while the lock is held, and when the results home
   already holds files: then merge by hand.
3. A worktree that wrote results of its own: append its new ledger rows to
   the results home's `ledger.jsonl` by hand, copy its other files beside
   them, then remove the worktree.
4. In any other checkout, `sh deep-mountain/bench/migrate-out.sh` links
   `bench/out` to the results home.

## Tests

`python3 bench/test_bench.py` tests the harness's pure parts without a
server, `python3 bench/test_window.py` the shell scripts with stand-ins for
launchctl, the build tools and the network, and `scripts/check.sh` and CI
run every test from this repo's top level, with `BENCH_OUT` in a scratch
folder. `bench/test_mlxlm_collect.py` checks that `kldref`'s streamed
collector writes the bytes the whole model writes, on a tiny random Qwen4
on the CPU, and that it refuses an mlx-lm whose Qwen4 source is not the one
it was checked on (`FORWARD` in `mlxlm_collect.py`). It needs mlx-lm's Qwen4
port, so run it with settings' `python.mlxlm`, and it loads mlx only when
asked, `DM_METAL_TESTS=1`, since `check.sh` runs every test, beside a
window too when a CPU slot runs it; otherwise, and under any other
python, CI's included, it skips. CI therefore does not check the stream
itself: `kldref` runs the test with `--gate`, which asks, before each
streamed run, where a skip fails. `scripts/check-metal.py`, which
`check.sh` runs, fails a test that loads MLX, or a tool that does, without
that opt-in: an import, or a tool's file named to importlib, runpy or
subprocess. Its docstring lists what counts as the opt-in.
