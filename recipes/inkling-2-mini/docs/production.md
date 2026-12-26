# Production

## Release v26.12.20

The [v26.12.20 manifest](../../../releases/v26.12.20.json)
pins Inkling recipe `0d657e0` in the former standalone repository.
The [current recipe](../recipe.json) lives in Deep Mountain.

Both regular models returned the expected token at 262,144 tokens and
rejected 262,145. Inkling's numerical comparison with the archived
reference was unchanged. The [release notes](../../../releases/v26.12.20.md)
report conversation and tool results across both regular models.
Spellbreaker checks covered routing and basic responses. The published
throughput and two-agent replay measured Qwen4.

## Pins

The [recipe](../recipe.json) records the full digests and patch order.
The shared engine is `main-513700ca-b0154b3f`, built from mlx-serve
`513700ca` with six patches, Zig 0.17.1 and libllama b13435.
[The patch check](../../../scripts/check-patch.sh) applies the ordered patches
to that commit. See [the candidate workflow](improving.md#a-pin-bump)
before moving a pin.

| Component | Revision | Manifest |
|---|---|---|
| Thinking Machines Inkling 2 Mini | `c9d02830` | [Source files](../config/model-source.sha256) |
| Inco DFlash 2 | `4f9088ea` | [Draft files](../config/draft-source.sha256) |
| Plain 8-bit pack | Converted with the pinned engine | [Weight checksums](../config/model-pack.sha256) |

The accuracy reference in [bench settings](../bench/settings.json) is an
archive at `fcd43a42`. The ten files in the source manifest matched the
pinned release when the archive was checked.

## Flags

The shared service uses an 8-bit KV cache, an 8 GiB prefix cache,
`--warmup-full` and a [prefill ceiling](findings.md#the-prefill-chunk-ladder)
of 4,096 tokens. The resident model limit of three is an upper bound.
Each Inkling route uses [command-buffer limits](findings.md#command-buffers)
of 100 operations and 1,000,000 MB through per-model settings.

## Historical measurements

The sections below cover earlier builds through December 6, 2026. The last
standalone release was r5. The r6 measurements came from experiments on
an unreleased build. For current benchmark eligibility, see
[Inkling calibration](../bench/README.md).

## Speed

Window stock1 (December 1, 2026) compared upstream mlx-serve `v26.11.4`
with the installed r5 build on the same Mac. Stock used the release
weights at `c9d02830`, default flags and MLX's own command-buffer limits.
Three scored runs of stock alternated with three of r5 after an unscored
warm-up. The r5 ranges also include three runs in window r5base that day.
Changes compare medians.

| Workload | Stock | r5 | r5 against stock |
|---|---|---|---|
| Decode, greedy, short | 38.1-38.2 tok/s | 54.5-55.3 | +43% |
| Decode, sampled at the pack's defaults | 37.9-38.0 tok/s | 52.0-53.0 | +38% |
| Reasoning with no effort named, six asks | 33.0-34.5 tok/s | 52.8-57.8 | +64% |
| Whole-file edits, 1-4K of context | 82-85 chars/s | 352-364 | 4.4 times |
| Two requests at once | 25.2-25.5 tok/s | 62.4-70.9 | 2.8 times |
| Four requests at once | 42.6-43.4 tok/s | 70.7-87.7 | 1.9 times |
| Prompt reading at 3K | 359-389 tok/s | 440-552 | +28% |
| Prompt reading at 12K | 366-389 tok/s | 427-537 | +22% |
| Prompt reading at 38K | 362-376 tok/s | 403-481 | +14% |
| First token of a follow-up at 3K | 0.38-0.42 s | 0.27-0.28 | 30% sooner |
| First token of a follow-up at 12K | 0.46-0.47 s | 0.31-0.32 | 32% sooner |
| First token of a follow-up at 38K | 0.64-0.66 s | 0.45-0.48 | 28% sooner |
| Decode after a 36K prompt | 30.3-30.7 tok/s | 41.8-43.5 | +38% |
| Decode after a 71K prompt | 25.6-26.0 tok/s | 34.0-37.2 | +39% |
| Switching between two long conversations | 338-412 s to the first token | 0.9-1.0 s | stock re-reads the prompt |
| Start to ready | 3.3-4.4 s | 13.3-14.3 | stock is 9 s quicker |

The greedy decode gain had a 95% interval of +41.7% to +44.8%. The
edit speed ratio ranged from 4.26 to 4.46 at the same confidence level.
Stock disabled speculation and its 8.8 GB prefix cache held one long
conversation. The r5 cache held both in 16 GB. The comparison also varied
weights and reasoning effort. The r5 pack included the AtomicChat adapter.
With no effort specified, stock rendered level 0 and r5 rendered `high`.

See the [r6 comparison](findings.md#mlx-serve-26122-with-namps-patch-carried)
for the later experiments at matched effort.

## Gates and quality

The December 6, 2026 gate window `gates26122g` tested the unreleased r6
build `dev-v26122g`. All 16 graded follow-ups passed. The model retrieved
all three codes at each of 128.8K, 241.7K and 253.8K tokens and answered
every follow-up correctly. The December 5 comparison with the original
weights measured mean KLD of 0.0092 on short texts and 0.0109 on long
texts, with top-choice agreement of 96.0% and 94.8%.

The December 6 one-hour simulation used two clients based on OpenCode
and pi. All 239 requests completed, including 213 cached follow-ups.
There were no new GPU fault reports or swap writes. The longest wait
behind a cold prompt was 361 seconds. The simulation returned many shell
calls without running them, which led to retries. See the
[original measurements](https://github.com/austinfalk/inkling-2-mini-m1-max/blob/f22a42457cd1ff90ab6c631eb3890b01ec9a37c3/docs/production.md#gates-and-quality)
for workload details.

## Distance to the goal

These measurements describe the earlier builds named in the table.
The bandwidth calculation assumes a single token per plain step. Drafted
rounds can emit several tokens, so that calculation gives no ceiling for
speculative decoding.

| Quantity | Value | Label |
|---|---|---|
| Bytes a plain step reads | 4.0 GB: experts 1.84, attention and gates 1.69, head 0.50 | counted from the pack |
| Read bandwidth | about 365 GB/s: MLX's `sum` over 2-4 GB read 357-369 | measured 2026-11-29, `~/.deep-mountain/bench/inkling/decode/results/bw-20261129-2208.json` |
| Floor for a plain step | 11.0 ms | inferred |
| Ceiling at one token a step | 91 tok/s | inferred |
| Plain step on r6 | 18.5-18.8 ms at three starts | measured, the server's `[rounds]` line, window rg26122 |
| Plain step on r5 | 18.6-18.8 ms at three starts; a fourth, after a 31.5 s start, read 16.5 | measured, the server's `[rounds]` line, window effdef1's runs and gates |
| Plain step on r4 | 18.8-18.9 ms at three starts | measured, the server's `[rounds]` line, windows vchunk1 and vchunk2 |
| Plain step on r3 | 18.8 ms at each of three starts, 53.2 tok/s | measured, the server's `[rounds]` line, window base-r3 `logs/control.log` |
| Plain step on r0 | 18.6-18.8 ms | measured, `[spec-stats]` `plain_ms`, `~/.deep-mountain/bench/inkling/PLAN.md` 2026-11-28 15:09 |
| GPU busy a forward | 17.54 ms | measured, Metal System Trace of r3 at production's caps, 2026-11-30, `~/.deep-mountain/bench/inkling/decode/budget/` |
| Dispatches a forward | 1,153, of which 699 wait on a barrier for the one before | measured by kernel name, MLX's dispatch log, `~/.deep-mountain/bench/inkling/decode/fuse/results/table-named-dispatches.txt` |
| Cost of one more dependent step in a visit | 3.1-3.3 us | measured: byte-identical dummy steps added 0, 2 and 4 a visit, served plain step, two ladders, `~/.deep-mountain/bench/inkling/decode/fuse/results/probe-*` |
| Idle at the 12 command-buffer boundaries | 0.53 ms | measured, the same trace |
| Idle between steps | 0.6-0.7 ms | measured, r1's served trace: the GPU is busy 96.6% of a served window |

The served step is about 11.0 ms of bytes at the read rate, 2.2 ms for the
699 dependent steps, about 1.2 ms of idle, and about 4 ms of kernel time above
the bytes. Priced one by one, by running each kernel's pass twice a visit,
the eight small inkling2 kernels cost 5.65 ms of the step: the attention read
(`qkv`) 1.60, `oproj` 0.90, `norm` 0.70, `pre` 0.65, `mid` 0.60, `prep` and
`gate` 0.50 each, `qkv_merge` 0.20 (measured, `~/.deep-mountain/bench/inkling/decode/small/results/price-table.txt`).

## Open levers

The historical traces identified time spent in attention reads, the cost
increase at nine verified rows and the cost of a DFlash round. Recheck the
current engine before using those results to choose an experiment.
See [tried and rejected](findings.md#tried-and-rejected) for past tests
and the conditions for repeating them.

## Known issues

The r5 edit workload sometimes escaped quotes incorrectly at effort `none`
([known defects](findings.md#known-defects)). The earlier long-context
experiments did not qualify a larger window
([long context](findings.md#long-context-not-adopted)).
