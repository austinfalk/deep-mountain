# The bench harness

Use this harness to compare a candidate with a recipe's control, check
answer quality and test reliability. Start at the Deep Mountain root and
run `cd recipes/qwen4-35b-a3b` or `cd recipes/inkling-2-mini`. Stay in that
recipe directory for all commands below unless a step says otherwise.
`bench.py` means `python3 ../../bench/bench.py`. The shared harness lives
in the root `bench/` directory. The recipe's own `bench/` holds settings,
noise measurements and configurations.

For a running signed service, try `./deep-mountain ask` or
[a trusted client](../serve/clients.md) from the checkout root.
**A window can stop the login service.** Before scheduling downtime on macOS,
run `/usr/bin/python3 -I ../../serve/ownership.py` in the recipe directory.
A registered controller blocks windows even after a drain. If the check
fails, leave the service running. Checking settings and steps does not start a worker.

## Once per machine

Repeat these steps for each model. The recipe names the settings, noise
file and results series. Read its bench notes for model-specific revisions,
Python packages and reference weights.

1. [Prepare the engine, source tree and pack](../serve/README.md#prepare-the-packs).
   Verify `bin`, `pack` and `src` in `bench/settings.json` independently.
   The builder can reuse an existing binary without fetching sources.
2. Check `panel.corpus` and `panel.edits`. Each recipe keeps frozen text
   inputs from the earlier model repository under `bench/frozen/`. Preserve
   their digests when changing the harness. Engine inputs can require
   commits older than the engine pin. In the engine source tree, verify the
   required objects with `git cat-file -e 'REV^{commit}'` after substituting
   the revision. A null engine corpus commit means the recipe's engine pin.
   If a shallow checkout lacks history, fetch the required history from its
   origin (for example, `git fetch --unshallow origin`), then check again.
   A narrow fetch may miss other branches. Resolve abbreviated IDs in a
   full clone before fetching a specific commit.
3. Create or reuse the Python environments in `settings.python`. For a
   dedicated tokenizer environment, use Python 3.10 or newer and run
   `python -m pip install --no-deps --require-hashes -r ../../bench/requirements.txt`
   inside it. Follow the model's pins for MLX and mlx-lm. For reference scoring, prepare the
   reference weights and a compatible loader. Some model tests also check
   the configured reference on disk.
4. With no running window, build the frozen prompt, growth and accuracy
   corpora. This refreshes the shared series' corpus files.

```sh
python3 ../../bench/bench.py where
python3 ../../bench/corpus.py
python3 ../../bench/bench.py check bench/configs/control.json
```

## Running it

This example asks whether 4-bit KV improves default-effort decode speed.
Use a new name for each trial. The first block refuses to overwrite a config.

```sh
bench=../../bench/bench.py
ctrl=bench/configs/control.json
out=$(python3 "$bench" where) && test -n "$out" && (
  set -eC
  mkdir -p "$out/configs"
  printf '%s\n' '{"set":{"--kv-quant":"4"},"targets":["thinkdef_med"]}' > "$out/configs/kv4-trial.json"
)
```

Stop on any error. In the same shell, inspect the resolved steps.
An absolute path avoids selecting a similarly named file in the checkout.

```sh
candidate="$out/configs/kv4-trial.json"
python3 "$bench" check "$ctrl" "$candidate"
python3 "$bench" manifest "$ctrl" "$candidate"
python3 "$bench" plan 3% thinkdef
```

### Before a window: the manifest

Verify the binary digest, pack, command, environment, workloads, commits and
noise coverage for **both** arms. Investigate `MISMATCH` and `FLAGGED` rows.
`manifest --drift` also compares saved configs with earlier runs.
`plan` sizes runs from recorded series. Use only a series that matches the
manifest. If coverage is missing, [measure noise](#benchnoisejson) and
[check the instrument](#the-instrument-check) before claiming a gain.
The [release study](../releases/v26.12.20.md) does not supply these records
for a new window.

### Run and compare

After scheduling downtime, alternate the arms. The two pairs below show
the order only. Adjust repetitions to the measured noise and target effect.

```sh
sh ../../bench/window.sh --detach kv4-trial "$ctrl" "$candidate" "$ctrl" "$candidate"
tail -f "$out/logs/window-kv4-trial.log"
```

Wait for `WINDOW_DONE`. It appears only after successful steps, cleanup and
lock release. On failure, follow [recovery](#a-window).
Stop following the log with Ctrl-C. Inspect the ledger and **replace the
example row numbers** with the clean control and candidate rows you verified.

```sh
python3 "$bench" show 12
python3 "$bench" compare 101 103 vs 102 104
```

Names select every matching row. Negative numbers count from the end.
`--window NAME` fills missing window labels on older rows. It does **not**
filter rows by window. Read exclusions and unjudged metrics before quoting
a [verdict](#the-keep-rule).

## A window

`window.sh [--detach] [--keep-down] NAME STEP...` checks the steps, takes
`~/.mlx-serve/window.lock`, stops the loaded production LaunchAgent, waits
for mlx-serve to exit and runs steps in order. A failure skips later steps.
Cleanup stops the bench server. If the window stopped production, it tries
to restore the same login service unless you chose `--keep-down`. A job
absent at the start stays absent. The window checks the login job's
identity and sole listener on both sides of a healthy response.

On macOS, [the ownership check](../serve/ownership.py) must confirm that
the login service still owns the machine. A system service, trial or
controller blocks admission even between restarts. A window records the
login generation before preflight and passes it to detached jobs and steps.
If ownership changes or becomes uncertain, the window refuses further
starts, including restoration. It can still stop its own bench server.
After an interrupted shutdown or restore, inspect the retained lock.

Direct GPU runs through `bench.py` and the refusal judge also require the
login job to be unloaded. Ownership checks and a lock in one login's home
cannot prevent a concurrent start by another user.

- Use a clean, persistent checkout at a commit reachable from an origin
  branch. One commit now identifies both the harness and the recipe.
  The best-effort fetch prunes stale refs. A failed fetch can leave stale
  local refs. Branch rows can inform review. Use main rows for noise.
- Step paths resolve from the current directory, the model's `bench/`,
  then the results home. A speed run first in line gets an unscored warm-up.
- With `--detach`, launchd runs `com.llmserver.bench-window-SERIES`,
  using the recipe's `bench.series`. Check `logs/window-NAME.log`.
  `bench.py check held` succeeds when another live process holds the lock.
- Keep unrelated CPU, disk and GPU work out of measurements. A standalone
  `bench.py serve CONFIG` takes the lock until `bench.py stop`. Arrange for
  production to be down separately when running standalone tests.

**Recovery.** Interrupt a foreground window with Ctrl-C. For a detached job
use `launchctl bootout gui/$(id -u)/com.llmserver.bench-window-SERIES`
with the actual series and allow cleanup to finish. An uncertain stop,
failed restore or hard kill can leave the lock in place.

1. Inspect `window` and any `recovery` file inside the lock, plus the window
   log. Confirm the owner has exited. Check the login and system jobs with
   `launchctl print` and inspect any surviving mlx-serve processes. An
   inspection error leaves ownership unresolved.
2. If the bench server needs stopping, run
   `python3 ../../bench/bench.py stop` from the recorded checkout
   with the original results home. Inspect incomplete `server.pid` and
   `server.pid.pending` records manually. Never signal an unverified PID.
3. Keep the lock until the bench server is gone and the intended production
   state is confirmed. If ownership changed, resolve the handoff before
   restarting anything. When the login service should run again and no
   service is loaded, check ownership immediately before bootstrap. For
   an already loaded login job, run only the readiness check.

   ```sh
   /usr/bin/python3 -I ../../serve/ownership.py &&
     launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.llmserver.mlx-serve.plist" &&
     /usr/bin/python3 -I ../../serve/health.py --ready
   ```

4. After recovery, remove only the verified stale markers and use `rmdir`
   on the empty lock directory. Investigate any unexpected files first.

## What it measures

Each scored panel adds a row to `ledger.jsonl`. Decode rates count tokens
with the pack tokenizer after the first token over the remaining time.
`_med` is the median across prompts. `_tot` pools tokens and time.

| Workload | Stands for | Prompts in one run | Score |
|---|---|---|---|
| `greedy` | Decode at the panel's low effort, temperature 0 | 6, 384 tokens | tok/s |
| `t1` | Decode at that effort and the pack's own sampling | 6, 384 tokens | tok/s |
| `edit` | Greedy whole-file edits of the files in `panel.edits` | 3, up to 12,288 tokens | chars/s |
| `think` | Coding asks at a set effort | 3, 1,024 tokens | tok/s |
| `thinkdef` | Coding asks at the server's default effort, as an agent client sends a turn | 6, 2,048 tokens | tok/s |
| `conc` | 2 and 4 requests at once, greedy | 1 batch each | total tok/s |
| `prefill` | Prompt reading at three sizes, `p3k`, `p10k` and `p30k`, cold and unique | 2 each | tok/s |
| `follow` | First token of a follow-up at those sizes | 1 each | s |
| `depth` | 300 greedy tokens behind two long prompts | 1 each | tok/s |

Read `mem_peak` over the whole run and `panel_mem` over the panel alone.
The 1 Hz sampler tracks memory and swap levels. `swapped_out_mib` is the
change in the **host** swap-out counter over the interval. Other processes
can contribute. `footprint_end_gib` is a single reading at the end.
Inspect output flags, drafting statistics, CPU use, power and GPU reports.
For interference the flags missed, `bench.py exclude ROW... WHY` records
an exclusion in `ledger.excluded.jsonl`. Recompute any affected noise.

### Other steps

Use `STEP:CONFIG` in a window. See the [command reference](bench.py)
for arguments, outputs and defaults.

| Step | Purpose |
|---|---|
| `warm` | Run the panel without scoring it |
| `gates` | Graded answers, cached follow-ups, odd characters, long sessions, needles, memory and GPU checks |
| `longgates` | Long sessions and needles only |
| `grow:CONFIG:TARGET[:restart]` | Grow a session, check recall, optionally restart and check rejection beyond context |
| `odd`, `refuse`, `seedcheck` | Screen output characters, refusals and sampling repeatability |
| `instrument`, `kld`, `kldref` | Calibrate, capture served log probabilities and score reference weights |
| `kvmem`, `probe` | Measure KV growth and hardware throughput |

`probe` and `kldref` take no config. Inspect every gate result, including
skips and provisional bounds. Graded turns must finish cleanly. Follow-ups
must retain the previous prompt within 64 tokens and meet the latency
bound. Check needle recall and ordering, at most one odd answer, at most
256 MiB of host swap-outs per memory gate and no new GPU fault report.
Test the full served context. A smaller context can skip a required test.

## The method

### The instrument check

Run `instrument:CONFIG` in a window on the control for each distinct build.
It takes two identical captures to measure repeatability and a third with
only the prefill chunk changed. The alternative defaults to 128 and must
differ from the control and stay below the 256-token echo cap. A zero
calibration band is refused. Greedy answer repeatability is reported
separately.

Each run replaces `instrument/BUILD.json`. Keep the binary hash, pack,
launch, environment and capture records together. `compare` needs a
matching instrument record for every build to issue a verdict. Treat
older rows without binary hashes as unverified unless the original binary
can be independently established.

### Accuracy

`kld:CONFIG` captures teacher-forced top-20 log probabilities over the
short and long frozen texts. `bench.py kldcompare REF NAME` compares the
candidate with a served reference. `PASS-band` requires each part's KL
movement within the reference calibration band and perplexity no worse
than that band's shift. A trade needs review. Missing calibration gives
no verdict. Run correctness gates separately and test generated output
for drafting changes.

`kldref` replaces the previous reference pair. Preserve any captures you
need first. It loads the original weights with mlx-lm and records provenance
in `release.prov.json`. `kldcompare release NAME` reports scores against
those weights without a pass verdict. A truncated distribution cannot
establish full-distribution equivalence.

### Comparing captures across a change in byte labels

Older engines rendered incomplete UTF-8 tokens with a replacement
character. Newer engines report each fragment as escaped bytes. Keep the
original files. If `kldcompare` reports that token labels differ, run this
diagnostic from the recipe directory with the engine source staged.

```sh
python3 ../../bench/kld_overlap.py REFERENCE CONTROL CANDIDATE \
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

### The keep rule

Declare `targets` before the run. Compare like workloads and inspect both
arms' series. Each metric needs at least two runs per arm. With relative
noise c and d and sample counts n₁ and n₂, the minimum detectable effect
(MDE) is 2 × √(c²/n₁ + d²/n₂). The bootstrap ratio interval widens to
cover at least the measured ratio ± MDE. Recorded precision limits gains
and losses. See [the implementation](bench.py) for pairing and rounding.

- A gain needs a declared target and measured noise. A throughput target's
  interval must clear 1. A mechanism target must improve beyond its MDE.
- A throughput loss is indicated when the median loss exceeds the largest
  of 3%, the MDE and 1.5 recorded steps, or the interval falls entirely
  below 0.97. Count every target loss. Count all off-target losses when
  two or more off-target metrics lose. A single off-target loss counts
  if it meets both tests or exceeds 1.5 times its loss bar.
- `KEEP` means gain without a counted loss. `TRADE` means both and requires
  an accepted, documented tradeoff. `REJECT` means loss without gain.
  `CONFIRM` calls for more runs when the only loss is a single weak
  off-target loss, even if a target gained. `NEUTRAL` establishes neither
  gain nor loss. `NONE` supplies no verdict.
- A verdict can cover only the judged metrics. Resolve missing, ambiguous
  or split series before relying on an omitted target. A speed verdict
  alone cannot qualify a release.

## bench/settings.json

The recipe selects the file. It defines the bench port, source, binary,
pack, optional reference, Python interpreters, workload panel and effort
map, gate bounds, drafter checks, KV theory and source watches. Keep
`panel.legacy` stable when changing a panel so older rows retain their
meaning. Streamed reference scoring requires a supported loader and a
passing collector test. See [corpus preparation](corpus.py) and
[settings validation](bench.py).

## bench/noise.json

Measure repeated clean runs of one setup across windows. Use
`bench.py noise ROW...` with verified main-branch rows and review the
generated series before adding it. Use `bench.py check` to validate it.
The noise is standard deviation divided by mean. Keep the recorded
windows, source and any interference with each series.

Key each series by release or build and the dimensions needed to identify
the setup. Include the actual launch, environment, pack, panel, workloads,
effort, switches and harness where relevant. Omitted dimensions can admit
unrelated rows. Keys for the same metric must be disjoint. A flat metric
can show loss but cannot earn a gain. Measure again after a setup change.

## A config

`bench/configs/control.json` contains `{}`. It inherits the recipe's
launch on the bench port with the configured binary and pack. The shared
service can apply additional overrides. Compare the resolved manifest
with the intended service before drawing conclusions.

| Key | Meaning |
|---|---|
| `name`, `decision` | Row and file name (defaults to the filename stem), and the decision this test informs |
| `bin`, `model` | Alternative executable named `mlx-serve` or pack folder |
| `set`, `drop` | Override flags (null means a bare flag) or remove flags |
| `env` | Add or override environment variables. Null removes an inherited setting. |
| `workloads`, `conc`, `depths` | Panel subset, concurrency levels and depth prompt sizes |
| `sampler` | Enable memory sampling (default true) |
| `drafting` | False skips the drafting check and adds `--no-mtp` for MTP. Verify other drafting mechanisms separately. |
| `targets` | Metrics eligible for gain |
| `request_model` | Listed ID for the configured pack, which must be the server default at boot |
| `switch` | With `request_model`, load another listed model and return before timing. The row records both legs. |

For a plain decode baseline, confirm the actual engine flags and server log.
Disabling the check alone cannot turn off DFlash. For a build with prompt
lookup, check whether `--no-pld` is also needed.

## Checking a tool call and its result

The `followtools` gate measures cache reuse with tools declared. To check
whether a model actually calls the right tool and uses the result, run
this screen against a running bench server with a listed model ID, a
supported effort and a new output path.

```sh
python3 ../../bench/tool_roundtrip.py --model MODEL_ID --effort low --out FILE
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
python3 ../../bench/mixed.py --model MODEL_ID --out FILE --priority --rounds 2
```

Compare a cached follow-up alone and during a cold prompt. Check matched
prefixes and uncached token counts. Repeat on a fresh server with
`--match FILE`. For isolation, replace `--priority` with `--recall high`
or another supported recall mode. See [mixed.py](mixed.py) for exact
conditions. Client timings include queueing.

## Diagnosing a Metal timeout

Keep the [diagnostic patch](experiments/metal-status.patch) in a separate
candidate build. Check its MLX revision first. Follow the
[diagnostic procedure](https://github.com/austinfalk/deep-mountain/blob/a6466da1101140d045eed9aeef550a7b2f1d8c0f/bench/README.md#diagnosing-a-metal-timeout)
for evidence collection. Keep diagnostic timings separate from production.

## Vision and model switches

Start a single-resident bench server with `bench.py serve CONFIG`. Use
the listed model IDs in request order. A single `--model` tests just
that pack. To check a switch and a return, use a fresh output file and run

```sh
python3 ../../bench/vision.py --model FIRST --model SECOND --model FIRST --out FILE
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
`bench.py stop` gives it back.

```sh
python3 ../../bench/bench.py serve CONFIG
python3 ../../bench/soak.py --config CONFIG --captures DIR --out FILE \
    --worker pi=MODEL_A --worker opencode=MODEL_A --worker pi=MODEL_B --requests 1100 --minutes 300
python3 ../../bench/bench.py stop
```

Use a new output file and trusted local captures. `--base` sends the API
key to the chosen endpoint. Each worker replays captured requests with
read-only tool results. The built-in prompts now refer to files inside the
selected recipe. Keep soak timings separate from runs using the former
repository layout. Report counts, errors, cache reuse, nearest-rank
p95 and maximum first-token and completion times. Review GPU reports and
host swap activity. Check real interactive clients separately.

## Watching the sources

`sh ../../bench/watch.sh` compares recipe and settings pins with
public upstreams. Check `NEW` entries and retry unresolved `???` entries.
[Replay patches](../docs/releases.md#checking-an-upstream-change-before-building)
before porting a change.

## Building a candidate

`sh ../../bench/build.sh NAME [DIFF...]` builds the pinned engine
with ordered recipe patches and then the supplied diffs. Choose a fresh
name. Use the resulting executable as `bin`. `--stock` skips recipe patches,
`--mlx` rebuilds MLX and `--tag TAG COMMIT` tests a different revision.
The recipe's dependency checks apply to its pin. The [builder](build.sh)
takes the GPU lock and reuses dedicated source trees.

## Where results live

`bench.py where` prints `$BENCH_OUT` or `~/.deep-mountain/bench/SERIES`.
All checkouts of a series share a ledger by default. Keep raw results,
captures and local paths private.
Keep the default INFO level for benchmarks and soaks. Debug logging can
record prompts and multiline replies that look like measurements or errors.

For legacy results, back up both locations and wait for the lock to
clear. Unset `BENCH_OUT`. From the recipe directory run
`sh ../../bench/migrate-home.sh` for the old home first, then
`sh ../../bench/migrate-out.sh` for checkout-local results.
Inspect any destination conflict before proceeding. See the
[earlier migration and command reference](https://github.com/austinfalk/deep-mountain/blob/a6466da1101140d045eed9aeef550a7b2f1d8c0f/bench/README.md#where-results-live)
for legacy worktrees.

## Tests

From Deep Mountain run `python3 bench/test_bench.py` and
`python3 bench/test_window.py` for server-free checks. The streamed
collector test needs a compatible mlx-lm and explicit `DM_METAL_TESTS=1`.
Ordinary CI skips that execution. Streamed `kldref` requires the test.
