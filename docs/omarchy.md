# Evaluating Omarchy Linux on the M1 Max

**Decision as of 2026-12-20** — Keep serving on macOS. A Linux trial is
deferred. The open question is whether [mlx-serve](https://github.com/ddalcu/mlx-serve)
with [omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx) can match
the service on this 64 GB M1 Max at full context under real client load.
No Linux run here has established that.

Use the [macOS setup and verification guide](../serve/README.md) to operate
the server. The [release manifest](../releases/v26.12.20.json) records
the qualified build, launch settings and tests. For that release, both
regular models returned the expected token at 262,144 tokens. During the
two-agent Qwen4 replay, a cached follow-up waited 95.63 seconds for its
first token. A useful comparison needs both agents' completion times as
well as single-stream speed.

## What the earlier research established

The [December 11 research notes](https://github.com/austinfalk/deep-mountain/blob/47568d6f5c5688934eb9cada47886ecc542582eb/docs/omarchy.md)
preserve the original sources and calculations. The observations below
are historical. Recheck the exact kernel, driver and engine revisions
before using them to design a trial.

| Observation | Implication for a trial |
|---|---|
| [Earlier macOS gate runs](https://github.com/austinfalk/deep-mountain/blob/47568d6f5c5688934eb9cada47886ecc542582eb/docs/omarchy.md#the-gpu-memory-ceiling) with the `8GB` prefix cache setting peaked at 40.3 GiB GPU memory for Inkling and 50.8 GiB for Qwen4 across the tested builds and packs. | Start with Inkling to test memory accounting. Measure each pack again on both platforms. Disk size and macOS GPU usage cannot establish Linux fit. |
| The [M1 Max Linux trials](https://github.com/austinfalk/deep-mountain/blob/47568d6f5c5688934eb9cada47886ecc542582eb/docs/omarchy.md#what-has-been-measured-on-linux) on December 6 for Qwen4 and December 10 for Inkling used 4-bit packs and mlx-lm. | Compare the same weights and serving engine first. A separate mlx-lm run can help isolate a backend difference. |
| [mlx-serve #820](https://github.com/ddalcu/mlx-serve/pull/820) changed Metal kernel and speculative decoding behavior on Vulkan. [Aurora Mesa #2111](https://github.com/aurora-silicon/mesa/pull/2111) documented incorrect GPU results without an obvious speed change. | Verify which kernels and drafter actually run. Check outputs and probabilities even when throughput looks normal. |

## Proposed trial

1. **Establish a fresh macOS control.** Record the release, pack revision,
   patches, context, KV precision, prefix cache, reasoning effort and
   sampling settings. Capture cold prompts, cached returns and a short
   follow-up while a second client processes a long prompt. Keep inputs
   and scoring identical across platforms.
2. **Keep the trial reversible.** Before changing the machine, confirm
   the installation and recovery procedure for this hardware and obtain
   approval. Preserve a bootable macOS system. Record the Linux kernel,
   Vulkan driver, MLX backend and engine revisions separately from the
   macOS build. Verify that inference reaches the intended GPU.
3. **Test memory and switching.** Read the Vulkan heap, per-client and
   device-wide limits and determine which allocations the driver can
   reclaim. Track resident GPU memory, refused allocations, host memory
   pressure, swap and GPU faults through full-context requests. Switch
   between packs and back repeatedly. Check whether memory returns to
   its previous level and whether each follow-up retains its prefix.
4. **Compare the two platforms.** Test Inkling first, then regular Qwen4.
   Measure decode, prefill, time to first token at 30K and full context,
   and time to a correct answer for each client. Use the [bench method](../bench/README.md)
   to measure noise separately for each setup and calibrate numerical
   variation on each backend. Treat a different weight format or drafting
   mode as a separate experiment.
5. **Qualify the service.** Apply the [release criteria](releases.md)
   to each proposed configuration. Include retrieval, tool results,
   vision, model switches and a sustained multi-client run. Verify the
   Linux equivalents of the macOS controls for authentication, network
   access, process recovery and power management. Test a real client
   against the trial endpoint. A launch-time pi configuration overlay
   could keep that endpoint separate from the [working client setup](../serve/clients.md).

## Decision after the trial

Keep macOS in production if either model loses required context, accuracy,
reliability or access controls. Report any timing changes alongside the
noise measured for each setup. If a test fails, isolate the driver,
engine, pack or workload involved before trying a different configuration.
A production switch requires a separate decision and a tested rollback.
