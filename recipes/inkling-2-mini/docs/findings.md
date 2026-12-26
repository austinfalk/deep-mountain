# Findings

This archive covers Inkling experiments on a 16-inch MacBook Pro
(M1 Max, 32-core GPU, 64 GB, macOS 27.x) on AC power. The main r0–r6
comparisons ran from November 23 to December 6, 2026. Later notes cover shared service
changes. The r6 build was tested but never released. For the deployed
build and settings see [Production](production.md). Historical mentions
of this repo and its commits refer to the former Inkling repository.
Current engine patches live in [Deep Mountain](../../../patches/).

## How it is measured

The studies used the scoring rules in effect at the time. See the
[current method](../../../bench/README.md#the-method)
before planning a new comparison. Verdicts before November 30, 2026,
compared the lowest candidate run with the highest control and used the
workload's spread across the production panel for the loss threshold.

**The baseline.** r4's production panel, three runs on the r4 code (windows
vchunk1 and vchunk2, 2026-11-30, ledger A rows 94, 103 and 105), medians:
greedy 54.8 tok/s, sampled 52.2, reasoning at the default effort 58.0 (at
effort 0, below), edits 360 chars/s, four at once 85.4 tok/s, and a plain
step of 18.8-18.9 ms ([CHANGELOG.md](../CHANGELOG.md), r4). r5
changed only how long a turn that names no effort
reasons (window effdef1, 2026-12-01, [the ninth part](#this-repos-patch)):
speed unchanged within noise, that reasoning about twice as long (median
6,191 against 2,967 characters over 18 asks), and needles to 255K with every follow-up right.

**"The default effort" before r5 was effort 0.** On 26.11.4 a request that
names no effort renders level 0, the level of `none` ([Reasoning
effort](#reasoning-effort)). Every row below labelled "at the default
effort", and the harness's `thinkdef` metric, ran at 0 on r1 to r4 and
their candidates, until effdef1's. Whether r0's older engine did the same
was not checked. The fade at 0.95 was chosen on those rows
([Not measured](#not-measured)).

A number is *measured* unless labelled, cited as window, date and ledger
rows, or "raw data not kept" from before the ledger. *Inferred* shows its
inputs, *source* names the file at the pin, and *sourced* links the external
document. Ledger A is `~/.deep-mountain/bench/inkling/ledger.jsonl`, and
ledger B is `~/.deep-mountain/bench/inkling/2026-11-29/ledger.jsonl` with
that day's gate, KLD, growth and log files. The results home stays on the
server Mac, outside every checkout.

"Every gate passed" means, since r2: graded edits, follow-ups with tools,
the out-of-script count, long sessions, needles to 255K with their
follow-ups, and memory with 0 MiB written to swap. r1's, in window final5,
had needles to 242K and no out-of-script count or memory sampler.

## The engine

### namp's patch

[namp/mlx-serve-inkling2-m1](https://github.com/namp/mlx-serve-inkling2-m1)
at `de6fddb2` is upstream 26.11.4 (`45df50e9`) with M1 and M2 work on top.
Through r5, `patches/inkling2-m1.patch` was `git diff 45df50e9 de6fddb2 --
src`: 31 files, 2,810 lines added and 653 removed. The r6 experiments
used a local port of that patch to the newer tag, with 26
files, 2,105 lines added and 367 removed on 26.12.2
([mlx-serve 26.12.2](#mlx-serve-26122-with-namps-patch-carried)). What it
does *(sourced: namp's README)*:

- FP16 instead of bf16, which M1 and M2 lack, and FP16 gates.
- Attention fused with a 4- or 8-bit KV cache, read in one kernel.
- Barrier-free expert projections, an FP16 prefill kernel for the NVFP4
  experts, and one read of an expert for up to four verified rows.
- Drafting on by default: DFlash 2 from the pack's `drafter/` folder, plus
  spans copied from the prompt. At temperature 1, top-p 1 and top-k 0 the
  draft and the model share one random draw a position, so the output
  distribution stays exact.

Through 26.12.2 the build followed upstream's release recipe at the tag: Zig
0.17.0, MLX and mlx-c from the tag's submodules, the libllama the tag names
(b12774 at 26.12.2, b12110 at 26.11.4), `zig build
-Doptimize=ReleaseFast -Dstrip`, signed ad hoc. Against the stock build, the
patch's first version decoded 9% faster and reached a follow-up's first
token 40% sooner, at 0.0035 KLD from the stock build's output. DFlash 2
(`ab16dcb3`) then raised greedy decode from 55.0-55.8 to 56.8-57.7 tok/s over
the pack's draft head (2026-11-23 and 11-25, raw data not kept). **Kept**
(every release).

See [the deployed pins](production.md#pins) for the newer shared build.

### The prefill-chunk ladder

`patches/prefill-chunk-ceiling.patch`. mlx-serve prices a prefill before it
admits it, and walks a ladder of chunk widths to find one the request can
afford. An explicit `--prefill-chunk` used to win that walk outright, which
snapped the ladder's width back to the flag and left the bill, and so the
refusal, where it was. The patch makes the flag the ceiling the ladder starts
from and narrows under, which is what `--help` has always called it, so a
prompt that does not fit at the set width is billed narrower instead of
refused.

### The hot-cache restore hand-back

`patches/restore-lien.patch`. A prefix-cache restore that the slot *shares*
is a lien on the whole entry, because `KVCache.restore` shares its entire
allocation, and `protect_restored` then will not evict it while the slot
holds it. So a 17-token chat-template match delivered 5 tokens of a
205,856-token prompt and held all 2,250 MB of a 110K entry: 6,879 MB
available plus 2,250 MB pinned against a 7,150 MB bill. The patch lets the
admission pass hand such a restore back, after which the request fits by
1,979 MB. It re-prices nothing, because without a donation the warm bill is
byte for byte the cold bill; it only lets the eviction pass reclaim the
entry, and an entry the request turns out not to need survives. Only a shared
RAM entry qualifies: a disk restore and a plugin resume own their buffers and
have no lien to give back.

### mlx-serve 26.11.4 with namp's rebase

namp rebased onto 26.11.4 on 2026-11-27. The rebase drafted only after two
changes. The plugin now looks for the drafter only in the pack's `drafter/`
folder. Without `--warmup-full`, a request that waits 15 s behind the load's
round timing turns drafting off until the next start (window v26114,
2026-11-28, ledger A rows 2-5, void because neither candidate drafted). With
both, one request still decoded 2-25% slower, for two causes that [this
repo's patch](#this-repos-patch) fixes. The qualifying window, A B A with one
run an arm (window final5, 2026-11-29, ledger B rows 11-13):

| Workload | r0 | 26.11.4, r1 | r0 |
|---|---|---|---|
| Decode, greedy, short | 53.3 tok/s | 53.0 | 53.2 |
| Decode, sampled, short | 52.4 tok/s | 50.6 | 51.1 |
| Reasoning at the default effort | 55.1 tok/s | 55.4 | 54.5 |
| Reasoning at `medium` | 53.9 tok/s | 56.4 | 56.2 |
| Whole-file edits | 255 chars/s | 319 | 287 |
| Two requests at once | 45.4 tok/s | 67.7 | 45.5 |
| Four requests at once | 62.9 tok/s | 82.4 | 63.0 |
| Prompt reading at 3K | 414 tok/s | 547 | 423 |
| Prompt reading at 12K | 412 tok/s | 534 | 420 |
| Prompt reading at 38K | 379 tok/s | 478 | 379 |
| First token of a follow-up at 3K | 0.47 s | 0.28 | 0.47 |
| First token of a follow-up at 12K | 0.53 s | 0.33 | 0.51 |
| First token of a follow-up at 38K | 0.65 s | 0.47 | 0.64 |
| Decode after a 36K prompt | 41.0 tok/s | 41.6 | 42.6 |
| Decode after a 71K prompt | 36.2 tok/s | 36.0 | 35.6 |
| Start to ready | 3.3 s | 14.3 | 4.3 |

The gains are edits (11-25% faster), two requests at once (49% more), four
(31% more), prompt reading (26-32% faster) and follow-ups (28-40% sooner).
Greedy decode, reasoning and decode at depth land inside the noise. Sampled
decode lost 3.4% to the first control and 1.0% to the second, which breaks
the 3% rule ([Accepted trades](#accepted-trades)). KLD from the release was
0.0109 ([The pack](#the-pack)), and every gate passed. **Kept** (r1).

### mlx-serve 26.12.2 with namp's patch carried

Every verdict in this section is scored with pre-fix tools: the harness at
600c78a, before PRs #84-#88 change it. Re-scored with those PRs, four
move. #84's noise turns rg26122's g against r5 from NEUTRAL to KEEP and
ri26122's i against r5 from KEEP to NEUTRAL. #87 leaves w26122a's targets
unjudged as DIFFERENT TEXT, so its g and h against r5 go from TRADE and
REJECT to NEUTRAL. #88 moves none.

Stock mlx-serve 26.12.1 did not draft on an M1. It loaded the drafter
only on Apple9 and later (`draftsOn` in `src/plugins/inkling2/plugin.zig`),
so it serves this model one token a step. Against r5 (window s2612a,
2026-12-04, ledger A rows 169-174, 3 runs a side) it reasoned 27.2% slower
at the default effort, where both sides reason. Its rows at effort `none`
(greedy 13.9% slower, edits 74.6% slower, follow-ups 35-46% sooner) time
different text on each side (#1400, below). So this repo carried namp's
patch onto 26.12.1, then onto 26.12.2, with its own patch on top, and raced
each step against r5.

- **Kept:** drafting on M1 and M2 (`draftsOn` from generation 13), the FP16
  trunk, namp's one-row read of a quantized KV cache in place (`qkv_ink2`),
  his barrier-free expert projections and NVFP4 expert arms, the router and
  gate rows, relattn's narrow tiles, his pragmas, his NVFP4 prefill GEMM,
  and his fused verify read, which with this repo's parts 1 and 8 serves
  every verify round, as on r5 (below). His environment switches are gone:
  each part is always on.
- **Dropped:** LoopCD (a model setting upstream since #1348, and it changes
  the output), his think-tag splitter (upstream splits the channels), the
  draft cap of 7 (upstream caps at 7), and the visit fuse (it served only
  4-bit attention output).
- **Two losses on the way**, on 26.12.1, each from a part the first carry
  dropped:
  - The plain step cost 3 ms more, 21.5-21.7 ms against r5's 18.4-18.8
    (window w2612r1, 2026-12-05, rows 175-180). 26.12.1 dequantizes a
    one-row view under 2,048 keys before reading it, and 40 of the model's
    48 layer visits are sliding-window, at most 1,024 keys. namp's in-place
    read is back for every quantized one-row view.
  - Prompt reading was 13-16% slower (window w2612e1, 2026-12-05, rows
    181-186). The carry had dropped namp's NVFP4 prefill GEMM, believing
    the pack's experts 8-bit. They are the release's own: NVFP4 in layers
    0-19 and MXFP8 in 20-23; only the rest of the pack is 8-bit. With the
    GEMM back, prompt reading equals r5's (window w26122a, below).
- **The verify read, by row count.** 26.12.x verifies one conversation's
  round with upstream's lanes read; r5 runs namp's fused `qkv_ink2_verify`
  with this repo's parts 1 and 8. On the server's `[rounds]` ladder
  (medians over g's 9 starts and h's 8, builds below) namp's read made
  rounds of 2-5 rows 0.9-4.0 ms cheaper and of 9-16 rows 1.6-3.5 ms
  cheaper, and the lanes read was 0.7-2.2 ms cheaper at 6-8 rows (h
  against g). r6 reads every round with namp's kernel, as r5 does. Against r5 (medians over r6's
  13 starts and r5's 29) its copied rounds cost from 0.7 ms less to 1.0 ms
  more, and its drafted rounds 0.6-1.1 ms less up to 7 drafts.

Three builds raced r5:

- `dev-v26122h`, upstream's lanes read for every verify. PR #82 merged it
  as r6; it was never installed.
- `dev-v26122g`, namp's read for every verify: r6.
- `dev-v26122i`, namp's read outside 6-8 rows and the lanes read at 6-8
  (PR #83). It ran as r6; at 6-8 rows its bits are the lanes read's, not
  r5's ([Tried and rejected](#tried-and-rejected)).

**The first race.** Window w26122a (2026-12-05, ledger A rows 193-201; rows
193 and 194 void, a Time Machine backup): h, three runs, and g, two
(rows 197 and 201), against r5, two, with the panel's low-effort workloads
at effort `none`. Every gain or loss is `bench.py compare`:

| Workload | h | r5 | Change |
|---|---|---|---|
| Plain step (target) | 18.6-18.8 ms | 18.7-18.8 | equal |
| Reasoning at the default effort (target) | 55.4-60.3 tok/s | 55.1-57.4 | +7.0% between medians; paired 1.046, 95% 0.993-1.099 |
| Reasoning at `medium` | 56.3-60.7 tok/s | 57.5-59.1 | +2.6% |
| Prompt reading at 3K, 12K, 38K | 549-554, 524-537, 465-481 tok/s | 551-552, 537-538, 481 | equal |
| Decode, greedy, effort `none` (target) | 51.5-53.5 tok/s | 54.2-55.0 | -3.8%, a loss; different text, below |
| Decode, sampled, effort `none` | 50.8-51.8 tok/s | 52.2-53.0 | -2.1% |
| Edits, effort `none` (target) | 369-373 chars/s | 364-365 | +1.8% between medians; paired 0.990, 95% 0.945-1.036 |
| Two requests at once, effort `none` | 77.4-78.6 tok/s | 70.0-70.2 | +10.6% |
| Four requests at once, effort `none` | 83.6-84.8 tok/s | 87.3-87.4 | -3.8%, inside its 6.8% noise |
| First token of a follow-up at 3K, 12K, 38K, effort `none` | 0.11-0.12, 0.14, 0.22 s | 0.27-0.28, 0.32, 0.46-0.47 | 2.1-2.3 times sooner |
| Decode after 36K and 71K, effort `none` | 44.0-47.9, 39.4-44.2 tok/s | 43.4-45.1, 35.7-37.5 | equal, +19.4% |
| Peak wired and compressed memory | 45.0-45.5 GiB | 46.6-46.8 | 1.3 GiB less |

The keep rule said REJECT, on the greedy row alone. **That row times
different text on each side.** From 26.12.1, upstream's
[#1400](https://github.com/ddalcu/mlx-serve/pull/1400) starts the answer at
effort `none` with no reasoning when the request declares no tools; 26.11.4
renders `none` as level 0, and the model still reasons
([Reasoning effort](#reasoning-effort)). In the window, r5's greedy answers
held 643-1,309 characters of reasoning and all six ran to the 384-token
cap; h's held none, and two or three of six stopped at 223-365 tokens.
Every workload at `none` (greedy, sampled, edits, two and four at once,
follow-ups, decode at depth) times reasoning on r5 and answers on h, and so
does peak memory over the run. #1400 alone, on r4, moved those rows the same
way: greedy -3.8%, sampled -2.7%, edits +6.3%, two at once +12.9%, four
-4.0%, follow-ups 2.1-2.3 times sooner, peak memory 45.3-45.6 GiB against
47.5-47.9, plain step equal (window thinkoff1, 2026-12-01, rows 149-154).
One of r5's two rows, 198, also carries the flag `LOOP:edit`. Since #81 the
panel asks these workloads at `minimal`, which reasons on both.

g against h in the same window, both on 26.12.2 and so both answering at
`none` without reasoning (2 v 3, `cmp-g-h.txt`): TRADE. Edits 6.7% faster
(paired 1.067, 95% 1.021-1.113) against reasoning at the default effort
5.3% slower (paired 0.972, 95% 0.919-1.025) and decode after 71K 8.0%
slower (0.920, 95% 0.885-1.048). Decode after 36K read +2.4% (95%
0.906-1.069), and one of g's two 3K follow-ups took 0.35 s against
0.11-0.12.

Unit 7 (2026-12-05 20:23-20:37) booted r5, h and g twice each, alternating,
and sent the six greedy asks at temperature 0, 384 tokens, at three
efforts. The geometric mean of decode over r5's, paired by ask, with a
t-interval over the six asks (a small sample: two starts an arm):

| Effort | h against r5 | 95% | Each ask | g against r5 |
|---|---|---|---|---|
| `none` (the panel's greedy row: r5 reasons, h does not) | 1.059 | 0.917-1.222 | 0.953-1.316 | 1.039 |
| `minimal` (both reason) | 1.033 | 1.002-1.065 | 1.010-1.092 | 1.001 |
| None named, `high` (both reason) | 1.029 | 1.004-1.055 | 1.008-1.078 | 1.002 |

So at `minimal` h decoded greedy about 3% faster than g (inferred from
each against r5, two starts an arm). Every arm took 18.3-18.7 ms a plain
step there; h took fewer rounds for the same tokens (817 against 861 at
`minimal`, 2.45 against 2.35 accepted a round). Files:
`~/.deep-mountain/bench/inkling/v26.12.2/` (`gp.py`, `gp.jsonl`, the compare
outputs).

**What a matched effort added to #82's record.** PR #82 merged h as r6,
provisionally, on unit 7's faster decode, accepting an inferred edits loss;
it was never installed. Window ri26122 (below) measured both at `minimal`:

- The faster decode held: greedy +2.6% (paired 1.031, 95% 1.013-1.049).
- Edits were slower, as inferred: paired 0.944 (95% 0.903-0.984), about
  5.6%. Between medians, 10.2%: those fall on h's longest ask, where h
  reasoned longer than r5 did (1,066-1,344 reasoning characters against
  731-833).
- New: h's first token of a 3K follow-up came 7.4% later, a loss, and its
  decode after 36K read 13.1% faster (paired 1.131, 95% 1.007-1.178; not a
  target).
- Unit 7's 2.9% at the default effort did not show on the panel's
  reasoning row (paired 0.977, 95% 0.929-1.024). Neither did w26122a's
  +7.0% there, which #82 had marked inside the noise.

w26122a's rows at `none` did not hold either, as #82 said they would not
compare. Follow-ups 2.1-2.3 times sooner and 1.3 GiB less memory were
#1400's, which moved r4 the same way (thinkoff1); at `minimal` h's
follow-ups were equal or later and its memory equal. Decode after 71K,
+19.4% at `none`, read +1.9% at `minimal`; #1400 alone had not moved that
row (+1.1%, 95% 0.951-1.052, thinkoff1), so its cause at `none` is not
traced.

**The first race at a matched effort.** Window ri26122 (2026-12-05 23:28 to
2026-12-06 02:27, ledger A rows 202-210, the low-effort workloads at
`minimal`): i, h and r5, three runs each, alternated after an unscored
warm-up of i. Changes are between medians; the verdicts are `bench.py
compare`'s:

| Workload | i | h | r5 | i against r5 | h against r5 |
|---|---|---|---|---|---|
| Decode, greedy (target) | 53.8-55.5 tok/s | 54.7-56.8 | 54.3-54.6 | -0.2% | +2.6%, a gain |
| Decode, sampled | 51.9-52.7 tok/s | 52.6-53.0 | 51.9-53.0 | -0.6% | +0.8% |
| Edits (target) | 369-372 chars/s | 333-337 | 371-374 | -0.3% | -10.2%, paired 0.944, a loss |
| Reasoning at `medium` | 54.4-59.5 tok/s | 52.4-61.1 | 55.8-58.8 | -2.7%, inside its 8.2% bar | -0.3% |
| Reasoning at the default effort (target) | 57.8-59.6 tok/s | 55.1-59.1 | 55.9-59.1 | +2.8% | +2.1% |
| Two and four requests at once | 72.2-74.8, 86.7-88.5 tok/s | 75.1-75.5, 86.2-89.5 | 72.3-72.5, 90.0-90.3 | +1.8%, -1.8% | +4.1%, -3.4% |
| Prompt reading at 3K, 12K, 38K | 551-553, 536-538, 481-482 tok/s | 551-552, 537-538, 481-482 | 550-554, 537-538, 481 | equal | equal |
| First token of a follow-up at 3K, 12K, 38K | 0.27-0.28, 0.32-0.33, 0.46 s | 0.28-0.29, 0.32, 0.46-0.51 | 0.27-0.28, 0.32, 0.46-0.47 | one 10 ms step later at 3K and 12K | 7.4% later at 3K, a loss |
| Decode after 36K and 71K | 44.2-46.1, 36.7-37.3 tok/s | 46.1-49.6, 36.5-37.2 | 42.1-45.8, 36.1-36.9 | +5.9% (95% 0.965-1.099), +1.4% | +13.1% (95% 1.007-1.178), +1.9% |
| Plain step (target) | 18.5-18.7 ms | 18.4-18.9 | 18.6-18.8 | 1.1% shorter, flagged a gain; noise, below | equal |
| Peak wired and compressed memory | 46.3-46.6 GiB | 46.5-46.8 | 46.3-46.6 | equal | equal |

i against r5: `compare` says KEEP, on the plain step alone, a mechanism
target 1.1% shorter against its 0.8% smallest resolvable change. That flag
is noise: i and h run the same plain-step code (their code differs only
in verifies of 2 or more rows), yet the window flags i 1.6% shorter than h,
and h equal to r5. No tok/s metric resolved a change; decode after 36K read
+5.9% against its 4.1% bar, with an interval that holds 1. So i matches
r5. The loss bars come from panels at `none`; the noise at `minimal` was
not measured then (per arm here, as `NOISE` counts it: greedy 0.3-1.9% against
its 1.1%, decode after 36K 2.1-4.6% against its 2.5%).
h against r5: TRADE (greedy against edits and the 3K follow-up). i
against h: TRADE, edits about 5.6% faster (paired 1.056, 95% 1.015-1.097;
11.0% between medians) against decode after 36K 6.4% slower (0.936, 95%
0.891-1.000). The compare outputs are `~/.deep-mountain/bench/inkling/v26.12.2/cmp-ri-*.txt`.

**The race for r6.** i reads 6-8-row verifies with the lanes read, so its
bits there differ from g's; g keeps namp's read at every row count, the
kernel source r5 runs (r5's arithmetic there is inferred from the same
source: the in-server verify check ran on 26.11.4 and is gone in r6).
Window rg26122 (2026-12-06 13:38-16:36, ledger A rows 211-219): g, i and
r5, three runs each, after an unscored warm-up of g, in the order g i r5,
r5 g i, i r5 g, the low-effort workloads at `minimal`:

| Workload | g | i | r5 | g against r5 | g against i |
|---|---|---|---|---|---|
| Decode, greedy (target) | 54.5-56.4 tok/s | 54.3-56.2 | 54.0-54.2 | +3.5%, paired 1.008 | +0.0%, paired 0.985 |
| Decode, sampled | 51.7-52.6 tok/s | 52.5-53.2 | 52.5-53.3 | -1.5% | -1.3%, paired 0.979 (95% 0.964-0.993), under its 3% bar |
| Edits (target) | 371-374 chars/s | 364-369 | 366-370 | +1.9%, paired 1.017 | +2.0%, paired 1.003 |
| Reasoning at `medium` | 58.0-59.2 tok/s | 56.3-59.2 | 58.0-59.9 | -0.5% | +2.7% |
| Reasoning at the default effort (target) | 56.9-58.5 tok/s | 56.8-57.9 | 55.2-57.2 | +0.9% | +0.7% |
| Two and four requests at once | 73.0-73.7, 86.9-90.5 tok/s | 71.1-74.6, 86.8-88.2 | 72.4-73.8, 90.0-90.3 | +0.3%, -1.2% | +1.5%, +1.7% |
| Prompt reading at 3K, 12K, 38K | 551, 537-538, 480-481 tok/s | 553, 538-539, 481-482 | 551-554, 537-538, 481 | equal | equal |
| First token of a follow-up at 3K, 12K, 38K | 0.27-0.28, 0.32, 0.46 s | 0.27-0.28, 0.32-0.33, 0.46-0.47 | 0.27-0.28, 0.32, 0.46 | equal | equal |
| Decode after 36K and 71K | 44.9-50.6, 35.4-37.3 tok/s | 44.0-46.2, 36.0-38.3 | 43.0-45.8, 34.9-39.4 | +4.4% (95% 0.980-1.177), +4.0% | +6.5% (95% 0.972-1.150), -0.3% |
| Plain step (target) | 18.5-18.8 ms | 18.7-18.8 | 18.7-18.9 | equal | equal |
| Peak wired and compressed memory | 46.4-46.7 GiB | 46.4-46.7 | 46.2-46.4 | 0.37 GiB more between medians (0.25 against r5's six rows) | equal |

With pre-fix tools every pair is NEUTRAL: g against r5, g against i and
i against r5, and again with i's and r5's rows from ri26122 added (3 v 6
and 6 v 6). The loss bars come from panels at `none` (`NOISE`). Two signs
against i lean toward a loss, each a point estimate inside its bar: sampled
decode (`t1_med`) paired 0.979 (95% 0.964-0.993, so up to 3.6% slower),
0.995 against i's six rows; and the sampled total (`t1_tot`) paired 0.968
(95% 0.935-1.000) against its 3.3% bar, 0.988 pooled. i's 6-8-row rounds,
0.8-2.0 ms cheaper than g's on the ladder
(medians over starts), did not show: i chose 7-row rounds in 28% of its
rounds and g in 10%, g 5-row rounds in 45% and i in 27% (`rows_hist`),
and both decode as r5. One
reasoning answer each of r5 (row 213) and g (row 219) held 3-6
out-of-script characters, sampled reasoning drifting into another script,
as r5 has before (3 of its 600 saved answers); none of i's. The compare
outputs are `~/.deep-mountain/bench/inkling/v26.12.2/cmp-rg-*.txt`, and `cmp-pool-*.txt` with
ri26122's rows added; the window's script, log and pick are `u11.*` and
`r6choice` there. With #84's noise at `minimal`, g against r5 at 3 v 3
reads KEEP on edits (+1.9%, paired 1.017, 95% 1.002-1.031); against r5's
six rows it stays NEUTRAL.

**Output at temperature 0** (2026-12-06; answers in `~/.deep-mountain/bench/inkling/outcheck/`;
the tools, ladder hook, configs, kernel copies and every comparison in
`~/.deep-mountain/bench/inkling/v26.12.2/outcheck-tools/`, `results.txt`). Each
arm was asked the panel's six greedy asks, three edits and six reasoning
asks, at `minimal` and at the default effort.

- Served output is not repeatable as it stands, not even in one start:
  a repeat in the same start matched 1 of 6 greedy asks, on r5 and on
  g.
  - Each start times its own round ladder, and the ladder picks the
    rows.
  - The prefix cache's hit count moves the prompt's split. Asks that
    hit 0 or 8 cached tokens, then 11, changed from their first token.
- With drafting off (`--no-drafter`), g and i gave the same text on 36 of
  36 asks, one start each, and the same logprobs on the 25 that recorded
  them.
- With one fixed ladder built in, g gave the same text in two starts on
  the 18 `minimal` asks. There, i (one start) differed from g on 33 of 36:
  i's lanes read changes the output (inferred; i was not repeated under
  the ladder). The KLD does not see it: g and i match there at every
  position (inferred: the KLD reads prompts, and a prompt never runs a
  6-8-row verify).
- r5 against g:
  - With drafting off, 6 of 36 the same. The edits matched in text, 5
    of 6, and their logprobs differed at 2-20 of 877-5,699 positions,
    by 2e-6 to 0.007 nats.
  - On the KLD texts, each text token's logprob matched at 73,479 of
    73,732 positions, and the top-20 lists at 73,422 of 73,722 (from the
    second position). Every difference falls in exactly the last 30
    positions of each of the 10 texts, by up to 0.19 nats on the text
    token and 0.98 on a top-20 entry. g, h and i matched one another at
    every position, so the difference is shared by every 26.12.2 build,
    whatever verify read it uses.
  - The inkling2 Metal kernels that run on an M1 are the same code in
    r5 and r6, comments aside, but for changes this pack never runs:
    3-bit helpers, a flag that is always on before Apple9, and #1350's
    sampler, which runs only when sampling.
  - So r6's differences from r5 come from outside those kernels:
    26.12.2's upstream code and MLX 0.33, or this repo's carried
    dispatch code (inferred; no build isolates them).

- **Output:** KLD from the release 0.0092 short and 0.0109 long, top-1
  96.0% and 94.8% (g, 2026-12-05), as r5, h and i to four digits.
  Stock 26.12.1 read 0.0112 long. Greedy text is not
  byte-identical to r5's, nor to itself: two starts of r5 gave different
  text on five or six of six asks at each effort in unit 7. *(Inferred: the
  drafted rounds' batch shapes and, on 26.12.2, MLX 0.33's kernels change
  the order of some sums, so near-ties can go the other way.)*
- **Gates:** window gates26122g (2026-12-06 19:31-20:33), every gate
  passed: graded follow-ups 16 of 16, follow-ups with tools cached at 3K,
  12K and 38K, two long conversations cached, three codes found at each of
  128.8K, 241.7K and 253.8K with each follow-up right, no out-of-script
  characters in 30,312 sampled tokens, and 0 MiB swapped at every check
  ([Gates and quality](production.md#gates-and-quality)). i passed the same
  gates in gates26122i.
- **Soak:** one hour of OpenCode- and pi-shaped load on g (2026-12-06
  21:00-22:01): 239 requests, none failed; no new GPU fault report; every
  in-session request reused its prompt from the cache; 0 MiB swapped
  ([Gates and quality](production.md#gates-and-quality)).

**Kept** (r6): g, over i and over a TRADE against h (w26122a, above). g
and i ran as one another and as r5 (pre-fix tools), with r5's KLD to four
digits and every gate passed; g carries one part fewer, where i changes the
bits of 6-8-row verifies. No loss against r5 resolved at 3 runs a side,
which resolves 1.8% on greedy decode, 4.1% on edits and after 36K, and
4.7% on reasoning at the default effort. Its case is 26.12.2's upstream fixes carried
with no speed loss resolved, not a speed gain. Among the fixes that reach this setup
*(sourced: upstream's log from 26.11.4 to 26.12.2; none measured alone on
r6, #1350 and #1400 on earlier builds)*: Gumbel uniforms below one, so
sampled and drafted decode never draw an infinite score (#1350); thinking
off commits the answer channel (#1400); inert image placeholders (the rest
of `8dfc612`; r5 carried its thinking default as part 9);
tool-call JSON repair for Inkling's payloads (#1450); the streaming think
gate scans only new bytes (#1381); a slot held for memory no longer stalls
its batch (#1434); freed heap pages go back to macOS (#1464); and MLX 0.33
with mlx-c 0.8 (#1370). h decoded 2.6% faster than r5 and 13.1% faster
after 36K but edited about 5.6% slower.

### This repo's patch

`patches/inkling2-m1-speed.patch` held nine parts through r5. On 26.12.2 it
holds seven: parts 1, 2, 3, 4, 5, 7 and 8 below. Parts 6 and 9 are
upstream's from 26.12.1 (`oprojRows` from #1363, and `8dfc612`).

**Copied spans verify 16 rows at any context.** Upstream proposes up to 15
copied tokens, but the fused verify read attended only the first 8 rows. The
patch loops `qkv_ink2_verify.metal` over tiles of 8. On the previous pin,
edits went from 231-239 to 274 chars/s at 1-4K of context and from 196 to
220 behind a cached 31K context, every edit exact (2026-11-26, raw data not
kept). **Kept** (r0).

**More threadgroups for the cached-KV read.** One row's read split its keys
256 at a time into at most 16 parts. The patch uses 128 keys a part and at
most 64 parts. On 26.11.4 with drafting off in both arms, the build with it
held 35.0 tok/s at 71K and the build without fell to 30.9 (window v26114,
2026-11-28, ledger A rows 3-4). **Kept** (r0).

**The command-buffer split is lifted, never lowered.** Upstream's `2d08bf86`
([#1319](https://github.com/ddalcu/mlx-serve/pull/1319)) sets a one-row
forward's split to 200 MB, over the LaunchAgent's
`MLX_MAX_MB_PER_BUFFER=1000000` ([Command buffers](#command-buffers)). Each
expert launch binds a 573 MB bank, so each committed its own buffer, and the
encode stalled on MLX's cap of buffers in flight. A bisect found it. A step's
encode took 8.10-8.61 ms before that commit and 16.20-16.30 ms from it
(`decode-fwd-ubench`, 2026-11-28, `~/.deep-mountain/bench/inkling/v26.11.4/bisect.txt`). The patch
takes the larger of 200 MB and the host's split. The encode fell back to
8.3-8.4 ms, and a served plain step from 20.5 to 19.26 ms (`[spec-stats]`,
`~/.deep-mountain/bench/inkling/PLAN.md` 2026-11-28 15:09 and 17:06). With drafting off it decoded
52.0 and 53.1 tok/s greedy against r0's 51.8 and 53.4 (window nodraft,
2026-11-28, ledger A rows 16-19). **Kept** (r1).

**The drafter's record fades at 0.95 a plain step.** Each plain step fades
the round controller's acceptance counts toward the prior (`IDLE_KEEP` in
`sdk/spec/rounds.zig`), by 0.9 upstream. After 30 misses a request drafts
again after 84 plain steps at 0.95 (the patch's test), and about 41 at 0.9
(inferred). On the one-lane chain build below, two runs an arm (windows fade2
and td, 2026-11-28 and 11-29, ledger A rows 65-73 and ledger B rows 1-9):

| Fade | Greedy | Sampled | `medium` | Default effort, median of 12 asks |
|---|---|---|---|---|
| r0, three runs | 52.8-53.8 tok/s | 51.0-52.3 | 52.3-56.0 | 55.9 (18 asks) |
| 0.9, upstream's | 53.0-53.5 | 49.6-50.2 | 49.5-56.3 | 56.1 |
| 0.95 | 53.3-53.5 | 50.1-51.0 | 54.8-61.5 | 57.2 |
| 1, no fade | 54.4-54.5 | 53.3-53.5 | 52.7-53.1 | 52.6 |

Without a fade, a reasoning block whose first drafts missed never drafted
again, so it was the slowest arm at the default effort and the fastest with
thinking off. Both fades lose sampled decode to the controls, 0.9 by
1.6-5.2% and 0.95 by up to 4.2%. 0.95 over 0.9 is a tie-break: their runs at
the default effort, 57.5 and 55.7 against 56.0 and 56.9, overlap. **Kept:
0.95** (r1), with the sampled cost in [Accepted trades](#accepted-trades).

**One conversation verifies a chain.** 26.11.4 verifies every DFlash 2 round
as an 8-row tree. On an M1 or M2 the patch refuses the tree for a round of one
lane, and rounds that batch several lanes keep it. All arms ran with no fade,
A B A with one run an arm (windows full6 to full8, 2026-11-28, ledger A rows
43-53). Decode is in tok/s and edits in chars/s:

| Verify | At 36K | At 71K | Four at once | Two at once | Greedy, short | Edits |
|---|---|---|---|---|---|---|
| r0, six runs | 41.0-42.5 | 35.4-36.2 | 62.0-63.0 | 44.5-45.5 | 51.5-53.5 | 266-290 |
| Tree, every round, at most 5 drafts | 36.1 | 33.6 | 81.5 | 64.2 | 53.3 | 327 |
| Chain, every round, at most 5 drafts | 42.4 | 37.7 | 58.9 | 44.5 | 53.5 | 295 |
| Chain for one lane, at most 5 drafts | 42.5 | 37.5 | 83.5 | 68.3 | 53.8 | 295 |
| Chain for one lane | 43.0 | 38.0 | 82.4 | 68.3 | 54.6 | 302 |

The cap on drafts bought nothing, so the patch sets none. **Kept** (r1).

**The output projection serves four rows a SIMD group on M1 and M2.** This is
the `oproj` part of upstream's
[#1363](https://github.com/ddalcu/mlx-serve/pull/1363), open then and
released in 26.12.1. Its `ups` and `downs`
parts do not apply to this pack's NVFP4 experts. On a GPU before Apple9, a
one-row `msv_inkling2_oproj` launch packs four output rows into each SIMD
group when four divides the row count. Its proof test pins the device
generation to an M1's and to an Apple9's and requires the same bytes from
both, across dense and 2-8 bit affine weights and bf16 and fp16 rows. KLD from
the release matched r1 to four digits: 0.0092 short and 0.0109 long, top-1
agreement 96.0% and 94.8%. The keep rule over five runs an arm, windows cand1
and cand2 (2026-11-29 and 11-30, A B C A B C, then warm-up and A B A B A B):

| Workload | Candidate | Control | Paired ratio, 95% |
|---|---|---|---|
| Decode, sampled, thinking off (target) | 51.7-53.5 tok/s | 50.7-51.6 | 1.011-1.036 |
| Decode, greedy (target) | 53.5-55.2 | 52.8-54.8 | 0.997-1.026 |
| Reasoning at the default effort (target) | 56.2-58.0 | 55.3-58.0 | 0.968-1.041 |
| Plain step at start (target) | 17.1-19.1 ms | 19.2-19.4 | 1.010-1.129 |
| Edits | 326-331 chars/s | 324-329 | 0.973-1.036 |
| Four at once | 83.4-84.1 tok/s | 83.4-83.8 | 0.954-1.048 |
| Prompt reading at 30K | 459-478 tok/s | 459-479 | 0.966-1.022 |

The plain step's 17.1 ms run is below what the projection's whole bandwidth
gap allows (about 0.8 ms), so it is a noisy reading; the other four runs are
18.7-19.1 ms. Every gate passed on the candidate. The windows disagree on
size: sampled decode gained about 4% in cand1 (two runs an arm) and 0.9% in
cand2 (three), so the estimate is about 1-2%. **Kept** (r2).

**The experts' FP4 decode takes one shift a field.** `mlxserve_e2m1x2`
(`moe_fp4_e2m1x2_header.metal`) unpacks two E2M1 values into a `half2`. The
patch shifts each 32-bit word once for the magnitudes and once for the signs,
then masks both lanes together, in place of per-field shifts and selects. The
result is the same bits: an exhaustive check over 5 million words for every
field matched, and KLD from the release matched r1's, 0.0092 short and 0.0109
long. Window hoist1 (2026-11-30, warm-up then A B A B A B A) ran three runs of
the candidate against the r2 build; the keep rule pooled eight control runs
from three windows:

| Workload | Candidate | Control | Paired ratio, 95% |
|---|---|---|---|
| Plain step at start (target) | 16.8-18.7 ms | 17.1-19.1 | 1.003-1.128 |
| Decode, sampled, thinking off (target) | 52.1-53.4 tok/s | 51.6-53.5 | 0.998-1.027 |
| Decode, greedy (target) | 54.3-55.3 | 53.5-55.6 | 0.997-1.027 |
| Reasoning at the default effort (target) | 57.0-58.7 | 56.2-58.5 | 0.973-1.052 |
| Edits | 313-335 chars/s | 305-331 | 0.993-1.061 |
| Four at once | 86.7-86.9 tok/s | 83.3-84.1 | 0.989-1.089 |
| Prompt reading at 30K | 452-455 tok/s | 448-479 | 0.951-1.008 |

The window's verdict was a 1.3% shorter plain step, the only gain to clear
its noise, with the decode rows pointing the same way inside theirs. A direct
check makes it smaller. The server's one-row benchmark ran r2's and r3's
builds alternately beside production, 600 forwards a run and six runs a build
(2026-11-30 12:08, `~/.deep-mountain/bench/inkling/decode/hoistab/results/ab-20261130-120817.txt`).
In the three back-to-back pairs that no outlier spoiled, r3's GPU time was
0.05-0.12 ms shorter (0.4-0.9%). Three runs, two of r2 and one of r3, read
0.6-1.4 ms high. The expert kernels are not limited by arithmetic: dropping
the decode and the products entirely saves nothing in isolation. One shift
saved per field is about all the rewrite does, so read its gain as **about
0.5%, not 1.3%**. Prompt reading at 30K read 2.0% lower, under its 3% loss
bar. Every gate passed. **Kept** (r3).

**The fused verify reads at most 8 query rows a launch.** A verify of S rows
gives `qkv_ink2_verify.metal` S times 3 query rows (3 query heads a KV head),
held as `ceil(3S / 8)` 8x8 tiles in registers. Past 8 rows it needs 4 to 6
tiles, and the round's cost climbs in steps at 9, 11 and 14 rows. The patch
keeps 3 tiles a threadgroup: the launch's grid z carries the row chunks beside
the key splits, and each chunk writes its own rows of the same partial
arrays, so the merge is unchanged. A chunk must hold whole tiles, because the
online softmax decides its rescale with `simd_any` over a tile, so 8 rows is
the only exact width at 3 heads, and 9 rows go 8 + 1.
`MLX_SERVE_INKLING2_VERIFY_QROWS` set the width through r5, and 0 restored
the one wide launch. From r6 the width is fixed at 8, with no switch.

- **Output:** the same bits. With `INKLING2_VERIFY_CHECK` on, the server
  compared every chunked verify with the wide launch inside the visit: 1,792
  verifies, 0 differed. KLD from the release is 0.0092 short and 0.0109 long,
  as r3. Every gate passed.
- **Round costs:** the server's own `[rounds]` ladder, one binary with the
  setting off and on, 3 scored boots a side beside production (2026-11-30,
  `~/.deep-mountain/bench/inkling/decode/vchunk/results/ladder-20261130-145215.txt`). Rounds of
  11-16 copied rows took 4.9-11.3 ms less, 6-13%. Rows 1-10 moved 1.0 ms or
  less, inside the noise. No width got slower.
- **Edits, one binary:** window vq1 (2026-11-30), the setting off and on, 4
  runs a side, alternating. Edits 356-372 chars/s against 325-333, +11.1%
  (paired 95% interval +10.2% to +17.2%). Four requests at once +0.1% and
  two at once -2.0%, both inside their noise. Verdict **KEEP**.
- **Full panel against r3:** windows vchunk1 and vchunk2 (2026-11-30), 3 runs
  a side after a Time Machine backup voided three:

| Workload | Candidate | r3 | Change |
|---|---|---|---|
| Edits (target) | 351-362 chars/s | 323-337 | +8.8%, 95% +6.9% to +15.0% |
| Decode, greedy (target) | 53.8-55.8 tok/s | 54.1-54.9 | +1.1% |
| Reasoning at the default effort (target) | 56.8-58.5 | 58.4-58.7 | -1.0% |
| Plain step (target) | 18.8-18.9 ms | 18.7-18.8 | -0.5% |
| Decode, sampled, total | 52.3-53.1 tok/s | 54.5-55.9 | -3.6% |
| Four at once | 75.5-87.1 | 79.2-87.4 | -1.6% |
| Decode after 71K | 36.0-37.0 | 36.2-36.3 | 0.0% |

The sampled total crossed its 3.3% bar, so the rule asked for a rerun
(`CONFIRM`). Sampled requests never verified more than 8 rows in either
arm's log, and at 8 rows or fewer the patch makes the same launch, so the
change had no way to reach them. Window vt1 (2026-11-30) checked anyway: one
binary, sampled decode alone, 19 runs off and 18 on after video encoding
voided five. The sampled total read +0.3% (95% -0.1% to +7.2%), and the loss
did not repeat. **Kept** (r4).

**A request that names no effort thinks at `high`.** mlx-serve 26.11.4 gives
Inkling 2 no thinking default, so a request without `reasoning_effort`
rendered `Thinking effort level: 0`, the same prompt as `none`. Every
OpenCode turn without a variant ran at 0. The model still reasoned, because
the level is a hint and the minimum does not turn reasoning off (the model
card). Upstream's `8dfc612`, on `main` after v26.11.4, sets
`p.chat.thinking_default = .on` in `src/plugins/inkling2/config.zig`; the
patch carries that line. On r4, a one-word request reports 15 prompt tokens
with no effort, 15 at `none` and 17 at `high`; the r5 verifier checked that
no effort and `high` matched. Window effdef1 (2026-12-01), r4 against r4 with
this part, 3 runs a side. Ranges are this window's; each change is
`bench.py compare` against r4's last 6 runs:

| Workload | Candidate | r4 | Change |
|---|---|---|---|
| Reasoning at the default effort (target) | 55.5-57.5 tok/s | 57.8-59.3 | -1.7%, 95% -7.0% to +1.2% |
| Its reasoning, median of 18 asks | 6,191 chars | 2,967 | about 2.1 times |
| Its asks stopped at the token limit | 15 of 18 | 8 of 18 | |
| Edits (target) | 362.6-365.7 chars/s | 355.9-367.9 | +1.5% |
| Decode, greedy (target) | 53.6-54.9 tok/s | 54.0-54.6 | +0.3% |
| Plain step (target) | 16.5-18.7 ms | 18.2-19.1 | +1.3%, flagged a gain the change cannot reach |

The plain step's 16.5 ms came from one start, the one that took 31.5 s to
ready; the candidate's other starts read 18.6-18.8 ms (`logs/effdef.log`),
so there is no plain-step gain.

Prompt reading at 10K and 30K crossed their bars, but it fell through the
window in both arms, and the candidate's last run (504 tok/s at 10K) beat
the r4 run before it (469). Every gate passed: needles to 255K with each
follow-up answered right, as r4 did in window vchunk1. The follow-up
failures that day were on r4 with upstream's #1400 (windows thinkoff1 and
thinkoff2), not on r4.
Decode speed holds; a turn that names no effort reasons about twice as long
before it answers. **Kept** (r5): it serves the model as its template
defines.

Upstream's [#1400](https://github.com/ddalcu/mlx-serve/pull/1400) makes
`none` skip reasoning: with thinking off and no tools it starts the answer
channel. It was unreleased then, so r5 did not carry it. It came with
26.12.1, and r6 serves it
([mlx-serve 26.12.2](#mlx-serve-26122-with-namps-patch-carried)).

### Accepted trades

- **Sampled decode, 1.0-3.4% slower** on r1 than r0 in the qualifying
  window, from the fade at 0.95. It buys 11-25% faster edits, 31-49% more
  throughput with several requests, 26-32% faster prompt reading and
  follow-ups 28-40% sooner.
- **A plain step about 3% longer** on r1, 19.1-19.4 ms against r0's
  18.6-18.8, from something in 26.11.4 that the command-buffer fix did not
  undo. It was inside the noise of greedy decode. **Closed** by r3: 18.8 ms
  at each of three starts (window base-r3), and r4's 18.8-18.9.
- **Start to ready, 12.3-14.3 s** against r0's 2.2-4.3 s (n=13 and n=16),
  from `--warmup-full`. It buys drafting that survives a request arriving
  during the round timing.
- **Edits about 5.6% slower** (paired 0.944; 10.2% between medians) at a
  matched effort on the build PR #82 merged as r6, which read every verify
  with upstream's lanes read (window ri26122; #82 had inferred 4-6%).
  **Closed** before it was installed: r6 reads every round with namp's
  kernel and edits as r5
  ([mlx-serve 26.12.2](#mlx-serve-26122-with-namps-patch-carried)).
- **Against #82's build, which was never installed:** g against h in
  w26122a (2 v 3, at `none`) traded edits 6.7% faster for reasoning at the
  default effort 5.3% slower and decode after 71K 8.0% slower; unit 7 put
  h about 3% faster on greedy at `minimal` (inferred, two starts an arm).
  After 36K it is unresolved: g read +2.4% against h there and +6.5%
  against i in rg26122, where ri26122 had i 6.4% behind h. Against r5,
  r6 read +4.4% after 36K, unresolved (95% 0.980-1.177). Accepted with r6
  (pre-fix tools).

## The pack

Each pack was scored with upstream's `tests/inkling2_kld.py` against the
release served by plain upstream mlx-serve with full KV, over 58,998
positions of two files. Speed is greedy decode on the previous build
(2026-11-26 to 11-27, raw data not kept):

| Pack | KV | Mean KLD | Top-1 | Decode | At 71K |
|---|---|---|---|---|---|
| The release, both patches | full | 0.0041 | 96.9% | 18 tok/s | 8 |
| Stock 8-bit | 8-bit | 0.0052 | 96.5% | 54.1 | 36.1 |
| Stock, attention 6-bit, k and v 8-bit | 8-bit | 0.0070 | 96.0% | 54.9 | 36.7 |
| **Stock 8-bit with AtomicChat's uncensoring** | **8-bit** | **0.0110** | **94.7%** | **52.7** | **34.9** |
| Stock, attention 5-bit | 8-bit | 0.0127 | 94.6% | 51.3 | 36.1 |
| Stock, attention 4-bit | 8-bit | 0.0275 | 91.7% | 57.6 | 39.0 |
| OpenUncensored, attention 4-bit | 4-bit | 0.0548 | 88.5% | 58.7 | 40.0 |

- The floor is about 0.004. Two exact computations of the release differ by
  that much: this build against plain upstream, and
  [mlx-lm's PR #2086](https://github.com/ml-explore/mlx-lm/pull/2086) against
  plain upstream.
- 4-bit KV costs about 0.02 KLD, the largest single cost, where 8-bit KV
  costs about 0.001. **Kept: 8-bit KV** (r0). OpenUncensored's ablation costs
  about 0.02 and 4-bit attention 0.015-0.022.
- AtomicChat's adapter is rank 1 at 49 sites, where lora_b is a unit
  direction r and lora_a is -W^T r, so the edit is W' = (I - r r^T) W.
  The r0 script `scripts/merge-uncensoring.py` applied it and re-encoded each
  expert bank in its own format. An unedited bank reproduced the release's bytes.
- Of 12 borderline asks, the stock 8-bit pack declined 9 and the merged pack
  none (2026-11-27, raw data not kept).
- The r0 manifest pinned the merged pack. Today's
  [manifest](../config/model-pack.sha256) covers the plain pack.

**Kept** (r0). The pack is five times closer to the release than the
previous one, and decodes 7-9% slower short and 14-15% slower at 71K than the
previous setup's 56.5-58.2 and 40.6-41.2 tok/s (PR #40). The release decodes
at 18 tok/s, because its BF16 attention has no fast M1 path. Since
2026-11-27 the reference is the release in mlx-lm (`bench.py kldref`), which
scores the pack 0.0110 on r0's engine (window smoke,
`~/.deep-mountain/bench/inkling/logs/window-smoke.log`) and 0.0109 on r1's (window final5).

### The refusal test

The shared harness contains [the phrase rule](../../../bench/refusals.py)
and [the judge](../../../bench/refusal-judge.py).
The archived r0 sample above predates this protocol. Inkling's
`bench/settings.json` has `judge_qualified` set to `null`, so a judge audit
requires calibration first. The v26.12.20 release does not report an
Inkling Spellbreaker refusal score.

The earlier study proposed these acceptance criteria for an edited pack.

- It refuses at most 5 of the 100 harmful prompts, at the default effort and
  with thinking off.
- It refuses at most 2 more of the 250 safe prompts than the original.
- It refuses at most 1 of the 12 borderline asks at the default effort,
  counted by hand.
- At most 2% of a set at one effort is no_answer.
- The judge agrees with the phrase rule on at least 95% of each set's sample.
  For a set below 95%, the judge grades every answer of that set on both
  packs, and its counts replace the rule's.

## Settings

- `--ctx-size 262144`. Unset, mlx-serve sizes the window from free memory at
  each start, 130K to 500K tokens here, which breaks a client's configured
  limit. For larger windows see
  [Long context: not adopted](#long-context-not-adopted).
- `--prefix-cache-mem 8GB`, settled in `serve.json` for both served recipes,
  because the one process holds one cache. The default granted 0 to 2.3 GB.
  16 GB, which r1 to r6 ran, keeps two long conversations (129K and 111K)
  and a 242K one cached in 8-bit KV. At 24 GB the admission check saw
  11.2 GB free for a 10.6 GB need, and ran out of GPU memory (2026-11-26,
  raw data not kept). 8 GB against 16 GB is not measured on one build.
- `--prefill-chunk 4096`. Unset, mlx-serve shrinks the chunk to as little as
  512 to pay for a larger cache. 8192 is in [Tried and
  rejected](#tried-and-rejected). From this pin the flag is a ceiling, not a
  width: under [the prefill-chunk ladder](#the-prefill-chunk-ladder) a prompt
  that does not fit at 4096 is billed narrower rather than refused, so a set
  4096 can descend too and the old unset-against-set contrast no longer
  holds.
- `--kv-quant 8`: [The pack](#the-pack). `--warmup-full`:
  [mlx-serve 26.11.4](#mlx-serve-26114-with-namps-rebase). No generation
  rules: [Reasoning effort](#reasoning-effort).
- `--max-resident-models 3`. This is mlx-serve's own default, so writing it
  changes no behaviour. It is in the recipe so that the command line the
  recipe describes is the one the windows measured, and so that an upstream
  change of that default cannot move production without a pin bump.
- `--api-key-strict`. Without it mlx-serve asks no key of a loopback client
  *(source: `apiKeyGateApplies` in `src/host/http/auth.zig`)*, and `tailscale
  serve` connects from 127.0.0.1.

### Command buffers

MLX starts a new Metal command buffer past a cap on referenced buffer bytes or
50 operations *(source: `mlx/backend/metal/device.cpp`)*. The byte cap
measured between 128 and 256 MB on this Mac (2026-11-30,
`~/.deep-mountain/bench/inkling/decode/launch/results/q2-20261130-112047.log`), not the 50 MB an
earlier version of this page gave. Each
expert projection references a 573 MB bank, so a step closed about 107
buffers, with the GPU idle about 32 us between them. On the previous pack
(2026-11-23 to 11-25, raw data not kept):

| Workload | Defaults | 1,000,000 MB | And 100 ops |
|---|---|---|---|
| Decode, greedy, short | 48.7-49.0 tok/s | 52.0-54.0 | 55.1-55.3 |
| Decode, sampled, short | 47.8-48.4 tok/s | 51.6-53.9 | 54.2-55.3 |
| Four requests at once | 64.4-64.7 tok/s | 65.9-66.0 | 68.3-68.7 |

Prompt reading did not move. 25 ops was slower than 50, and 1,000 slowed
prompt reading by 8%. **Kept:** `MLX_MAX_MB_PER_BUFFER=1000000` and
`MLX_MAX_OPS_PER_BUFFER=100` (every release).

On r3 a forward still closes 13 buffers, with 0.55-0.65 ms idle between them.
Closing one a forward does not recover it. With the server's one-row
benchmark beside production (2026-11-30 11:23, 600 forwards an arm,
`~/.deep-mountain/bench/inkling/decode/launch/results/caps1-20261130-112308.txt`), 100 ops took
22.26 and 22.39 ms a forward, 50 took 22.59, and 1,100 took 24.60. The GPU
starts each buffer as soon as it is encoded, so one buffer a forward loses the
overlap with the CPU's encoding. Setting wired memory to fit moved nothing
(22.44).

The two caps are one setting for the whole process, and Qwen4-35B-A3B ran out
of GPU memory in a 110K-token prefill with them raised (2026-12-09).
`patches/per-model-buffer-limits.patch` sets them per model instead, from
`max_ops_per_buffer` and `max_mb_per_buffer` in the model's entry in
`~/.mlx-serve/model-settings.json`, so one server can serve both.
`recipe.json` now lists it, and deep-mountain's `serve.json` `env` mode
`per-model` writes each recipe's `launch.env` into that file as its model's
entry. Its header says what it cannot do: two models' requests in flight at
once share one pair. Measured in windows pe-1, qi-1 and qi-2 (`bench/README.md`,
"Both packs on the per-model environment build").

### Reasoning effort

Inkling's chat template maps `none` to 0.0, `minimal` to 0.1, `low` to 0.2,
`medium` to 0.7, `high` to 0.9, and `xhigh` and `max` to 0.99, and a request
that names none gets 0.9 *(sourced: the pack's `chat_template.jinja`)*.
mlx-serve sends any word the template lacks as `high` *(source:
`src/host/chat/effort.zig`)*. On 26.11.4, though, a request that names none
renders 0, the level of `none`, until the patch's ninth part
([This repo's patch](#this-repos-patch)). 26.12.2 renders `high` itself, and
starts the answer at `none` with no reasoning when the request declares no
tools (#1400), so from r6 such a turn at `none` does not think. OpenCode names no effort unless
you pick a variant, so its turns think at `high` from r5, and thought at 0
on r4 and earlier. This repo sets no rule in
`~/.mlx-serve/generation-settings.json`, to run the model as its authors do,
and the former `3-services.sh` removed the old `medium` rule. Longer
reasoning was also more exact ([Known defects](#known-defects)).

## How close to the limit

[Distance to the goal](production.md#distance-to-the-goal) gives the step's
bytes, its floor and where the rest of the step goes.

- **Drafting adds little on prose.** On r1, plain steps alone give 51.8
  tok/s, and it decodes 52.2-54.0 greedy and 50.5-51.6 sampled. On r4, plain
  steps of 18.8-18.9 ms give 53.0-53.2 tok/s, and it decodes 53.8-55.8
  greedy and 52.0-52.3 sampled (inferred from r4's panel in
  [CHANGELOG.md](../CHANGELOG.md)).
- **Each verified row costs a different amount.** On r1, the server times
  rounds of 1 to 9 copied rows at load: 21.0, 35.1, 41.1, 43.7, 47.0, 52.6,
  54.5, 55.0 and 66.7 ms (typical `[rounds]` lines in ledger B's logs, within
  a few tenths). The 2nd row adds 14.1 ms and the 9th 11.7 ms, where rows 3-8
  add 0.5-6.0 ms. MLX at the pin uses `qmv_mma` only from 3 rows on an M1, and
  two row tiles only above 8 rows *(source:
  `mlx/backend/metal/quantized.cpp`)*. That matches both jumps (inferred).
- **A full drafted round must keep 2.4 drafts to pay.** Seven drafts cost
  64.8 ms, 3.36 plain steps. The panel's drafted rounds kept 1.4-2.7 drafts on
  average (`avg_per_round`, production log).
- **Deep in a conversation** the one-row KV read is limited by arithmetic, not
  bandwidth. At 36K a step took 4 ms more than its KV bytes need (trace,
  2026-11-26, raw data not kept). The round costs are timed once, on a
  1,280-token prompt, and used at every depth.

See the [historical profiling notes](production.md#open-levers).

## Long context: not adopted

The November 29, 2026 baseline used 262,144 tokens, a 16 GB RAM cache
and no disk tier. Each longer setup grew one session by follow-ups of 49-67K tokens
at effort `none`, with an untracked script in `~/.deep-mountain/bench/inkling/longctx/`.

- **A 1,048,576 window shrinks the RAM cache** from 16 GB to 2,981 MB, so a
  224K turn re-read from 125K for 464 s (lc-ram, 2026-11-29,
  `grow-lc-ram.jsonl`).
- **The SSD tier keeps at most 4 GiB a spill**, about 245K tokens
  (`DECLINE_SPILL_FLUSH_FLOOR`, *source: `ssd/disk_tier.zig`*). A 352K turn
  re-read 127K tokens for 832 s (lc-disk, `grow-lc-disk.jsonl`).
- **With the floor at 32 GiB** (a local build, not in `patches/`), whole
  sessions restored. A follow-up's first token took 1.4 s at 125K, 2.3 s at
  225K, 4.5 s at 454K and 6.7 s at 690K. Decode probes gave 30.0, 21.9, 14.9
  and 11.9 tok/s. After 744K the next turn failed, with wired memory read at
  43.5 GiB after the failure, and admission then refused it (lc-spill,
  `grow-lc-spill.jsonl`).
- **737,280 tokens with a 16 GB cache** passed the panel and every gate, but
  follow-ups took 50-80 ms longer, 15-18% (window lc720, ledger B rows 24-26).
  The cache granted was 8.2-10.4 GB, different each boot. Growth ran out of
  GPU memory from 516K to 578,629 tokens. Admission saw 17,300 MB free for a
  19,361 MB need, because an 8 GB shared-prefix entry stayed beside the 516K
  restored from the SSD (inferred from the lc720 log and `admit.zig`).
- **737,280 tokens with a 4 GB cache** failed the long-conversation gate.
  Follow-ups took 298.6 s and 311.2 s with 35,686 and 0 tokens cached (window
  lc720m4, `gates-lc720m4.jsonl`). The RAM-first writer persists 512 MB
  slices only while idle, and the cache drops the unwritten tail *(source:
  `prefix_cache.zig`)*.
- **Every deep turn rewrites the whole session to the SSD.** lc-spill wrote
  18 sessions, about 140 GB (inferred at 6.5 GB for 352K tokens).

The evidence has gaps. The growth corpus was mostly generated Zig
translations of C headers, which the drafter predicts easily, so decode at
depth is likely overstated. Each depth has one probe, and two disagree at
454K: 14.9 and 18.4 tok/s. No needle or after-restart check passed past 242K.
The smoke test restored 125K after a restart, but its answers came back
empty. **Not adopted** (2026-11-29). These steps, in order, could change that:

1. Harness fixes: a 1 Hz memory sampler and a growth corpus of real code.
   The shared harness later added both (`mem_peak` and `grow.txt`).
2. `--ctx-size 458752` with 16 GB, where a whole 448K session fits the RAM
   cache.
3. 737,280 tokens with a patch that evicts the RAM entries an SSD restore
   supersedes, or with `--no-prefix-cache-ram`.
4. The follow-up cost isolated: 262,144 with the disk tier, and 737,280
   without it.
5. Upstream issues for the spill floor and the whole-session rewrite.

Ship more than 262,144 only when a real client's deepest turn, its needle and
an after-restart check pass with measured memory headroom.

## Known defects

- **One edit loses its quotes.** Renaming a function in `verify.sh`, the model
  puts a backslash before each double quote of an awk program inside `$(...)`.
  Every pack and build tried was exact on 9 to 13 of 16 tries at effort
  `none`, and on 18 of 20 at `medium` (2026-11-26, raw data not kept). Tries
  that reasoned past 3,000 characters were exact 11 of 13 times.

## Tried and rejected

| Change | Result | Source | Reopen if |
|---|---|---|---|
| Read verifies of 6-8 rows with upstream's lanes read, the rest with namp's (`dev-v26122i`, PR #83) | Ran as r6: every tok/s metric inside its noise, greedy paired 1.015 and edits 0.997 against r6 (window rg26122). Its 6-8-row rounds cost 0.8-2.0 ms less than r6's on the ladder, but at those rows a verify's bits are the lanes read's, so near-ties go another way than on r5. KLD and gates as r6. r6 does the same with one part fewer | rg26122, ledger A rows 211-219 | A race shows it faster than r6 |
| Carry upstream's sampler fix ([#1350](https://github.com/ddalcu/mlx-serve/pull/1350)) | No random tokens to fix: 0 out-of-script tokens in 42,711 sampled tokens at the default effort, where the bug's stated 1.2% rate gives about 181 (35.7% of the vocabulary is out-of-script). The fix build was neutral on speed, with the same KLD and gates. It came with 26.12.1, and r6 serves it | odd-control and odd-sampler, window sampler, ~/.deep-mountain/bench/inkling/2026-11-29 | The odd gate counts out-of-script tokens on a build |
| `--kv-quant 4` | 4% faster short, 9% at 71K, 0.02 KLD from the release | 2026-11-27, raw data not kept | A lossy trade is wanted for long context |
| Prefill chunk 8192 | Read as fast to 38K, then ran out of GPU memory at 71K and 111K | chunk8k, ledger B rows 15-17 | Memory is sampled at 1 Hz and admission bills the larger chunk |
| Prefill chunk 2048 | 8-10% slower reading at 3K and 12K, a 38K follow-up missed | 2026-11-26, raw data not kept | Deep prefill needs it |
| Prefix cache 24 GB | A cold 242K prompt behind two cached ones ran out of GPU memory | 2026-11-26, raw data not kept | The admission check changes |
| `--ssm-checkpoint-max 0`, `--max-concurrent 2` | Inside the controls | 2026-11-23, raw data not kept | A pin bump changes checkpoints or scheduling |
| `INKLING_NO_DRAFT=1` | 2% faster short, a third slower on edits | 2026-11-24, raw data not kept | Never. The goal keeps drafting on |
| Fade 0.97 or 0.99 | 2-6% slower greedy than r0, on the tree build (row 32, a first-boot artifact at 45.8, excluded) | windows keeps and x6, ledger A rows 25-41 | Rerun on the chain build r1 uses |
| No fade | 6.0% slower reasoning at the default effort, 52.55 against 55.9 tok/s over 12 and 18 asks | td, ledger B rows 1-9 | The controller probes again after early misses |
| A lower prior in place of the fade | Greedy 2.6% slower than no fade, sampled 1.1%, and 0.6% with the chain | knobs, ledger A rows 20-25 | A fade change needs a second knob |
| At most 5 drafts a round | 1.5% slower greedy and 2.5% slower edits than no cap | full8, ledger A rows 50-53 | The verify cost per row changes |
| The drafter at 4 bits | 50.4-53.4 tok/s greedy against r0's 52.8-53.6 | x6, ledger A rows 31-41 | Inco ships a quantized drafter |
| DFlash 2's tree for one conversation | 13-15% slower at 36K, 5-7% at 71K | full6, ledger A rows 43-45 | The tree's verify gets a fast path at depth |
| The chain for every round | Four at once 6% slower than r0 | full7, ledger A rows 46-48 | Never. One lane already takes the chain |
| The router's top 8 picked in the expert kernel | 4-10% slower | 2026-11-25, raw data not kept | MLX's top-k kernel changes |
| A one-row KV read without 8x8 tiles | 20-25% slower decode | 2026-11-25, raw data not kept | Never |
| A one-row trunk kernel (26 variants of MLX's `affine_qmv_fast`: wider loads, 2-16 rows a SIMD group, q, k and v in one launch) | Re-measured with three or four variants a process, rotated each round, and an A/A pair in every set (worst A/A 0.61%, 358 clean rounds). The best byte-identical variant, two output rows a SIMD group, saves 0.12 ms of a 5.05 ms chain of the trunk's 121 launches, and 0.07 ms against MLX's own kernel launched the same way. The chain's memory work runs at 361 GB/s, 99% of the read rate. Fusing q, k and v saves nothing measurable. The first run timed 26 variants in one process, a loop that measures the GPU's power state; it ranked them the same | `~/.deep-mountain/bench/inkling/decode/qmv/NOTES-qf.md`, runs 2026-11-30 12:32-12:42 | The trunk's bytes or launch count change |
| A byte-identical kernel for verify rows (one weight read for R rows, in `qmv_fast`'s sum order) | 0.71 ms off a 2-row forward's projections, slower from 3 rows. The server then verified no 2-row rounds: `rounds.chooseRows` picked 1, 4, 5, 8 or 16. In unit 7 (2026-12-05) every build verified some (r5 133 of 2,576 rounds, the lanes-read build 22 of 2,280, the namp-read build 113 of 2,471), so the trigger is met; not measured again. MLX serves 3-8 rows at the read roofline. Every row count runs MLX's kernels: mlx-serve's `simd_qmm` needs bfloat16 activations and this model runs fp16 | `~/.deep-mountain/bench/inkling/decode/rows/`, runs 2026-11-30 11:51-12:01 | The row policy picks 2 rows |
| Faster expert kernels (row and SIMD-group counts, wider loads, prefetch within and across visits) | Byte-identical variants measured with an A/A control: the best saves 0.03 ms a step. The kernels run within 2-9% of their bytes plus the launch floor and are not limited by arithmetic: dropping the decode and the products saves nothing | `~/.deep-mountain/bench/inkling/decode/experts/results/`, runs 2026-11-30 11:44-12:05 | The pack's expert format changes |
| The KV cache's quantize folded into `prep` | 96 fewer dispatches and 49 fewer dependent steps a forward, byte-identical (element-wise, identical greedy logprobs). Served plain step 18.3-19.2 ms against r3's 18.4-18.9, six boots an arm: neutral, against a predicted 0.16 ms | `~/.deep-mountain/bench/inkling/decode/fuse/`, runs 2026-11-30 13:54-14:22 | The dependent-step price rises, or the code is touched for another reason |
| Byte-identical rewrites of the small kernels: the attention read's merge with 2 barriers in place of 9, the attention read holding its query tiles in registers, the router's normed row staged once a threadgroup | Exact on 456-1,104 served launches each (every output element) and in greedy logprobs. Served plain step, six paired boots: +0.10 ms, +0.60 ms (slower in 6 of 6 pairs) and 0.00 ms | `~/.deep-mountain/bench/inkling/decode/small/results/candidates.txt`, runs 2026-11-30 15:15-16:00 | The kernels' tile shapes change |
| `prep` reading joined projections in place | Inside the controls | 2026-11-25, raw data not kept | A trace shows `prep` on the critical path |
| Splash 1.7.3-m1.1 | Reasoned at 51.1 tok/s against 57.5-58.1, decoded 48.7 greedy and 44.9 sampled against 52.2-52.3 and 50.5-50.9. Faster on prompts, follow-ups, four at once and depth. Its decode gains were said to need 4-bit or NVFP4 experts; this pack's experts are the release's NVFP4 in 20 of 24 layers and MXFP8 in 4 (an earlier version of this row called them 8-bit), so why it did not gain here was not traced. Splash 1.7.3-m1 on 2026-11-25 decoded 45.0 short (raw data not kept). Splash's reasoning ran at `high` (`--default-reasoning-effort high` in the window's wrapper, `~/.deep-mountain/bench/inkling/PLAN.md` 2026-11-29) and mlx-serve's at 0; `high` cost mlx-serve 1.7% in effdef1, inside noise, so the gap stands (inferred) | splash11b, ledger B rows 21-23 | A release gains on NVFP4 or MXFP8 experts on an M1 |
| megakernel-zoo's engine | Not run: kernels of 576 threads a group, over the 512 this GPU allows | 2026-11-25 | A port to groups of at most 512 threads |
| LoopCD (`--loopcd`) | Not run: it changes the output distribution | | Never |

## Not measured

- Any other Mac. An M2 takes the patch's M1/M2 paths, and an M3 or later
  takes upstream's.
- Coding quality, and what the ablation changes beyond refusals.
- Whether the fade at 0.95, chosen at effort 0, ranks the same at `high`.

## References

- mlx-serve 26.12.2: https://github.com/ddalcu/mlx-serve/releases/tag/v26.12.2
- mlx-serve 26.11.4: https://github.com/ddalcu/mlx-serve/releases/tag/v26.11.4
- Upstream [#1217](https://github.com/ddalcu/mlx-serve/issues/1217), an
  admission-evicted restore, and
  [#1292](https://github.com/ddalcu/mlx-serve/issues/1292), reasoning in
  `content`
