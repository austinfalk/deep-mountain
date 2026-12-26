# Qwen4 memory traffic on the M1 Max

The [recipe](recipe.json) serves the regular 8-bit pack with an 8-bit KV
cache. [Deep Mountain v26.12.20](../../releases/v26.12.20.md)
verified the 262,144-token boundary for a single regular Qwen4 request and
rejected 262,145. Memory arithmetic alone cannot establish a usable context
limit or simultaneous capacity.

## Reproduce the counts

From `recipes/qwen4-35b-a3b`, run the [calculator](scripts/ceilings.py) on
the installed pack. It reads `config.json` and the tensor headers without loading the weights
or running inference.

```sh
python3 -I scripts/ceilings.py "$HOME/.mlx-serve/models/Qwen4-35B-A3B-8bit"
```

The calculator uses decimal GB. Revision `dd863408` has 60.82 GB of tensor
data. The n-gram embedding table accounts for 21.76 GB. The calculator
counts the remaining 39.05 GB as resident weights and treats the table
as memory-mapped. Actual memory use also includes cached pages, model
state, prefix entries and temporary allocations.

## One token without drafting

Qwen4 has 40 layers, including 30 Gated DeltaNet layers and 10 sparse
attention layers. Each token selects 8 of 256 routed experts per layer.
The calculator counts one read of each active weight and a read and
write of the recurrent state. Before attention cache reads, that gives
the following traffic per step.

| Component | GB per step |
|---|---:|
| Gated DeltaNet projections | 1.076 |
| Routed experts | 1.070 |
| LM head | 0.540 |
| Hyper-connections | 0.365 |
| Sparse attention projections | 0.304 |
| Shared expert | 0.134 |
| Recurrent state | 0.126 |
| Routers | 0.042 |
| Other projections and norms | 0.022 |
| **Total before rounding components** | **3.678** |

At the calculator's 365 GB/s reference rate, 3.678 GB takes 10.08 ms,
or about 99 plain steps per second. This is a bandwidth calculation. It
excludes scheduling, kernel overhead and cache reads. The reference rate
comes from a [November 29, 2026 memory probe](https://github.com/austinfalk/inkling-2-mini-m1-max/blob/0d657e09937c7c3fccfc2babf6c562f44f07bef8/docs/production.md#L225)
on the M1 Max. Measure the machine again with the shared harness's `probe`
step before comparing hardware.

## Context and memory

Each sparse attention layer stores two key heads and two value heads of
256 elements each. Across ten layers that adds 10,240 elements per token.
The pooled indexer adds 640 bytes per token. With quantization overhead,
the calculator gives the following storage for one sequence.

| KV format | Bytes per token | GB at 262,144 tokens |
|---|---:|---:|
| BF16 | 21,120 | 5.54 |
| 8-bit | 11,520 | 3.02 |
| 4-bit | 6,400 | 1.68 |

Only the 8-bit row describes this recipe. A decode step reads up to
2,048 selected positions per attention layer plus the pooled indexer
keys at long context. At 262,144 tokens the calculator adds 0.190 GB
of reads per step with 8-bit KV.

## Speculation, concurrency and prefill

The built-in multi-token prediction (MTP) head can draft several tokens
before verification. One modeled draft reads 0.624 GB, including 0.540 GB
for the LM head. Verification can share dense weights across rows. Its
expert traffic depends on which experts those rows select. The calculator
assumes independent routing and fixed acceptance probabilities. Measure
accepted tokens and elapsed time per round on the same prompts to test
those assumptions.

Concurrent requests can also share work. Report aggregate output over
wall time and each client's time to a correct answer. Dividing speculative
or aggregate throughput by the single-step figure above cannot measure
hardware utilization.

The calculator models prefill using active linear weights, sparse
attention, the indexer and the recurrence. Its default 10.6 TFLOP/s input
is a hardware specification and its 50% efficiency is an assumption.
Supply a measured FP16 matrix multiplication rate with `--tflops` and
report actual prompt throughput separately.

## Historical repeatability, December 5–6, 2026

On stock 26.12.2 with the original pack, three processes with MTP disabled
produced identical outputs for six greedy prompts and three whole-file
edits. With MTP enabled, each greedy prompt produced at least three distinct
answers across seven processes. One process stopped after the edits because
of a GPU fault. These runs predate changes to the harness and engine.
Repeat the check on the build under evaluation before drawing a conclusion.

The [original calculations and observations](https://github.com/austinfalk/qwen4-35b-a3b-m1-max/blob/67ae7fafb3c47ade57c831e0a5be24fd05f0bbf8/THEORY.md)
include the older draft-depth scenarios.
