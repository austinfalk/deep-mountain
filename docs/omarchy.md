# A dual-platform deep-mountain: macOS and Omarchy Linux

This machine (M1 Max, 64 GB) serves two models from macOS today. This plan
says what deep-mountain would look like if it also ran on Omarchy Linux on
Apple Silicon, what speed to expect there, and which measurement decides
each step. It keeps MLX and mlx-serve as the engine and treats
[omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx) as the Linux
backend. Other engines appear only as fallbacks.

It also sets Omarchy 4.6's local-AI setup and security practices as the bar
for **both** platforms, not just the Linux one. That part does not wait for
Linux. Most of it is work on the macOS server we run today, and
[the security section](#security-and-setup-modeled-on-omarchy) says which
pieces transfer and which cannot.

Nothing here starts before macOS production is stable. The plan is written
now so the measurements that cost nothing can run early and the rest can be
sequenced.

**Status: a plan, not a decision.** Every figure below is labelled
**measured** (a run on named hardware), **stated** (a constant or a default
read out of source), or **inferred** (arithmetic or judgment from the other
two). The go/no-go gates in [the roadmap](#the-roadmap) are the only place
this plan commits to anything.

If you read two sections, read [the memory ceiling](#the-gpu-memory-ceiling),
which holds the figures that could stop the whole plan, and
[Stage 0](#stage-0-needs-no-machine-change), which is the work that can
start today. One model is resident at a time, so the memory test is per
model rather than a sum, and the open risk is whether an unload on Linux
gives its memory back. If you are about to quote a number from somewhere
else about Apple Silicon on Linux, read
[the two contradictions](#the-two-contradictions-and-what-to-do-about-them)
first.

## What stays the same

Most of deep-mountain does not know what operating system it runs on. The
parts that would not change:

| Part | Why it is portable |
|---|---|
| `bench/bench.py` workloads, the keep rule, `compare`, `noise`, `plan` | They talk to an OpenAI-compatible endpoint over HTTP and do arithmetic on the replies |
| `bench/soak.py` | Same, plus reading a log file |
| The accuracy chain: `kldref`, `kld`, `kldcompare`, `instrument` | `mlx-lm` and logprob capture, no platform calls |
| The gate steps `gates`, `longgates`, `grow` | Prompts and replies only |
| `schema/recipe.v1.json`, `scripts/check-recipe.py` | JSON |
| `scripts/check-public.sh`, `scripts/check-old-paths.sh` | Both say in their headers that they are POSIX sh and run on Linux |
| The GPU lock in `bench/lib.sh` and `scripts/gpu-free.sh` | A `mkdir` lock plus `kill -0` |
| CI | It already runs on `ubuntu-latest` |

That is the whole reason this plan is worth writing. The platform-specific
code is small and it is concentrated.

## What is platform-specific today

Every call site in the repository at the commit that adds this file. The
command that regenerates the list is below the table.

| Where | What it uses | Linux equivalent |
|---|---|---|
| `serve/service.py:58` `paths()`, `:320` `server_plist()`, `:334` `health_plist()` | `~/Library/LaunchAgents/*.plist` | `~/.config/systemd/user/*.service` |
| `serve/service.py:227` `ram_gb()` | `sysctl -n hw.memsize`, guarded by `sys.platform != "darwin"` | `/proc/meminfo` `MemTotal` |
| `serve/lib.sh:114-133` | `launchctl print`, `bootout`, `bootstrap` | `systemctl --user is-active`, `stop`, `start` |
| `serve/install.sh:24-29` | `sysctl hw.optional.arm64`, `sw_vers` | `uname -m`, the distro release file |
| `serve/install.sh:86-89` | `launchctl enable` | `systemctl --user enable` |
| `serve/config/mlx-serve-health.sh` | `launchctl print`, `launchctl kickstart -k` | `systemctl --user is-active`, `restart`, driven by a timer unit |
| `serve/harden.sh:50-90` | `pmset`, pf anchors, a `LaunchDaemon` for pf | `systemd-logind` sleep settings, nftables, a system unit |
| `serve/config/llm-battery-watchdog.sh:9` | `pmset -g batt` | `/sys/class/power_supply/*/status` and `capacity` |
| `serve/lib.sh:106` `is_laptop()` | `pmset -g batt` holding `InternalBattery` | the same sysfs tree |
| `serve/lib.sh:263` | `plutil -lint` | `systemd-analyze verify` |
| `serve/tailscale.sh` | A root-owned `tailscaled` copy and a `LaunchDaemon` | The distro's `tailscaled` package and its system unit |
| `bench/window.sh:152-250` | A rendered `.plist` plus `launchctl bootstrap` for `--detach`, and the same to stop and start production | `systemd-run --user --unit=...` with `TimeoutStopSec=240` |
| `bench/build.sh:99-103` `need_tools()` | `brew --prefix webp`, `xcrun -sdk macosx metal` | the distro's packages and no Metal compiler |
| `bench/bench.py:1489` `parse_vm_stat()` | `vm_stat` wired plus compressor pages | `/proc/meminfo`, which has no "wired" class (see [the memory ceiling](#the-gpu-memory-ceiling)) |
| `bench/bench.py:1497` `parse_swap()` | `sysctl vm.swapusage` | `/proc/meminfo` `SwapTotal` and `SwapFree` |
| `bench/bench.py:1508-1516` `parse_ioreg()` | `ioreg -r -c AGXAccelerator` in-use system memory | the DRM driver's own accounting |
| `bench/bench.py:1521-1553` `disk_moved()` | `ioreg -c IOBlockStorageDriver` | `/proc/diskstats` |
| `bench/bench.py:1541` `gpu_faults()` | `gpuEvent-*.ips` reports under `/Library/Logs/DiagnosticReports` | kernel log lines from the GPU driver |
| `bench/bench.py:1629` `host_busy()` | `host_statistics` through `libSystem.dylib` | `/proc/stat` divided by `getconf CLK_TCK` |
| `bench/bench.py:2030` `env1` | `pmset -g batt`, `pmset -g therm` | power-supply sysfs. There is no thermal-pressure equivalent |
| `bench/bench.py` `VOID_FLAGS` `VIDEO_ENCODING`, `BACKUP_RUNNING` | macOS video encoders and Time Machine | no equivalent, so drop them on Linux |
| `scripts/check-metal.py` | Keeps MLX out of the tests | keep it, rename nothing |

```sh
git grep -nE 'launchctl|LaunchAgent|launchd|\.plist|ioreg|pmset|vm_stat|sysctl|sw_vers|xcrun|brew |host_statistics' -- '*.sh' '*.py' | grep -v '/test_'
```

Two things are not in that list because the repository does not do them.
There is no `taskpolicy` call, and the fault watcher does not read `log
show`. `gpu_faults()` globs crash report files by modification time, which
is why the Linux equivalent is a log scan with a since-time rather than a
file glob.

The CPU slot that runs heavy jobs
at background priority beside a window is machine-local and not in this
repository, as `scripts/gpu-free.sh` says. On Linux its equivalents are
`nice`, `ionice` and a `systemd-run --nice` scope.

## What the GPU gives you on Linux

This machine's GPU is generation 13, variant C, with the `AGX2` instruction
encoding. Aurora's Mesa maps it to `AGX_CHIP_G13X` and omarchy-mlx's
receipts call it G13C. Several capability claims turn on that exact
identity, because the base M1 (`G13G`) and the newer parts behave
differently. All of the following was read out of the Aurora Mesa and kernel
sources on 2026-12-11 and is stated in code, not measured.

A note on names, because they are used loosely elsewhere. Honeykrisp is the
Mesa Vulkan driver, Borealis is the name Aurora renamed it to, and Aurora
Silicon is the organisation. They are not three drivers.

| Capability | On this chip | Why it matters |
|---|---|---|
| Vulkan version | 1.4, driver name `Borealis`, integrated GPU, subgroup size 32 | the baseline |
| `VK_KHR_cooperative_matrix` | yes, and upstream Mesa exposes it on no Apple chip at all | this is the prefill path |
| Cooperative matrix shapes | 8x8x8 only, for FP32, f16 and bf16, at subgroup scope | quantized weights must be dequantized to f16 or bf16 to use it |
| Cooperative matrix, int8 | **no.** The int8 configurations are 16x16x16 and gated on an M5-only feature | an int8 prefill path on this chip is not available at any effort |
| Hardware op | `simd_matrix_fmadd32` and `simd_matrix_fmadd16` | the two ops the extension is built on |
| `VK_KHR_shader_integer_dot_product` | exposed and functional, with **no** accelerated path. Every `integerDotProduct*Accelerated` field is false | an int8 dot-product fast path is not available either |
| Queues | one family, one queue. Independent queues need a kernel feature the G13 and G14 backend never sets | a second GPU client contends for the only queue |
| `compute_preempt` | module parameter, default `-1`, which means on for G14X or under a debug flag. This chip is G13X, so it is **off** | a long compute job cannot be preempted |
| `VK_EXT_memory_budget` | off on this chip, on for the base M1 and the newer parts | nothing reports a budget to the allocator |

Two of those cells are worth saying out loud, because they shape the whole
performance picture:

- **Cooperative matrix is the one thing Linux has that macOS's MLX does not
  reach this way, and it is floating-point only.** Prefill on a quantized
  pack has to dequantize into f16 or bf16 to use it. That is a real cost,
  but it is also why Vulkan prefill numbers on this hardware can beat Metal
  ones rather than merely approach them.
- **Compute preemption is off, and there is one queue.** A long prefill
  holds the GPU. With a compositor running, that is a frozen desktop. The
  code says nothing about compositors, so "run headless and the problem goes
  away" is an inference from the single-queue structure, not a documented
  guarantee. It is also the reason `GPU_SHARED` has to stay a void flag on
  Linux.

A figure doing the rounds, that cooperative matrix gates prefill by about 7
times, is **not supported** by any of these sources. Do not repeat it until
someone measures it.

## The Neural Engine is out of scope, and here is why

Joshua Warren, who wrote omarchy-mlx, also ships a Linux Neural Engine
stack, [omarchy-ane](https://github.com/joshuaswarren/omarchy-ane), and
mlx-serve has both an ANE prefill seam and a whole ANE-only engine on macOS.
It would be easy to assume there is speed there. There is not, for our two
models, and the reasons are in code rather than opinion.

Three gates close it, all read 2026-12-11:

| Gate | Where | What it does |
|---|---|---|
| On Linux the ANE does not exist in the build | `build/linux.zig`, `src/ane_stub.c` | the ANE offload C ABI becomes compile-time stubs. Not gated at run time, absent |
| On macOS `--ane-prefill` refuses both our models by name | `src/engines/mlx/ane_prefill.zig` | it requires `model_type == "qwen3_5_moe"` as a string compare. Our Qwen4 pack is served by the `qwen4_exp` plugin and Inkling is `inkling2_loop` |
| The ANE-only engine refuses MoE and refuses images | `docs/reference.md` | both our models are MoE, and `serve/serve.json` declares `image` input for both |
| omarchy-mlx's own ANE path cannot carry 8-bit weights | its program I/O is fp16, bf16 and bool only, its bundle set is fixed to pre-compiled speech islands, and no graph partitioner exists in its source | so even the Linux side's own ANE work does not reach our packs |

The SoC gate, by contrast, would admit this machine: ANE prefill is meant
for chips without a NAX-class GPU, so an M1 Max qualifies. The old 96 GB
memory gate is also gone, replaced by a per-model admission test. So the
family gate is the only thing in the way, and it is the one that matters.

**Even with every gate open, the prize for a model like ours is small and
measured.** A MoE checkpoint's routed experts are data-dependent and cannot
ride a fixed-shape ANE graph, and the shared-expert MLP measured a 5% FLOPs
ceiling on a 35B-A3B, so MoE gets coverage of the input projections only.
The realised figure upstream records is **+3.9% prefill at 16K**. For
contrast, the same seam on a dense 27B on an M4 Max measured +18.7% at 16K
and +26.0% at 32K. ANE prefill is a dense-model result, and both our models
are MoE.

There is also one directly comparable end-to-end experiment rather than a
kernel microbenchmark, and it went the wrong way: placing dense linear
layers on the ANE measured **2.3 times slower** on this chip, from weight
re-streaming and lost fusion. A later pipeline reached 99.4% device
efficiency with about 20 microseconds of per-layer overhead on Qwen4's own
gate, up and down shapes, which attacks exactly that staging cost, so the
older loss may be obsolete. Nobody has published the experiment that settles
it, which is the honest reason to watch rather than to plan.

Warren himself wrote the MoE half of that seam
([ddalcu/mlx-serve#1646](https://github.com/ddalcu/mlx-serve/pull/1646),
merged 2026-12-11), and the pull request is explicit that it is a mechanism
with a correctness receipt and no throughput number, and that it leaves the
native `qwen3_5_moe` path alone.

On the Linux side the ANE stack's own numbers argue against planning around
it too. On this chip the Parakeet encoder runs bit-exact but at 199.04 ms
against macOS's 137.39 ms, 0.69 times, over medians of 20 calls. The clock
ladder that got it there is exhausted at its top level, the project says the
remaining gap is "not known", and the stack is slower in absolute terms on
this chip than on a 13-inch M1, which is backwards and also unexplained.

Two operational reasons seal it for this machine specifically:

- The top clock level needs a PMP firmware module that **cannot be
  unloaded** once loaded, and the project's own guidance is to keep it out
  of boot "if you also run GPU work on the machine". This machine is a GPU
  server.
- The bring-up path "can hard-reset the machine" without a panic or a log,
  and the project says not to run that work "on a machine that must stay
  available".

**So the ANE changes no stage, no gate and no recipe field in this plan.**
The one result that would reopen the question is a hybrid speculative-draft
receipt on Qwen4-35B-A3B where the ANE did a draft head's compute in 4.49 ms
against the GPU's 13.47 ms. It was taken on a base M1, its wall time of
14.905 ms captures almost none of that win, and an M1 Max's wider GPU makes
the comparison worse rather than better. Worth watching, not worth planning
on.

One thing the ANE does do well here, and it is a different workload. Speech
to text: the whole Parakeet pipeline runs on this chip bit-exact at a
real-time factor of 0.0856. If that is ever wanted, it is independent of
the model server and should stay independent of it.

### Where to watch

This whole area moves weekly, and most of it is published by one person in
places a future agent will not find by accident. The sources worth checking
before acting on anything in this document:

| Source | What it carries |
|---|---|
| `joshuaswarren/omarchy-mlx` receipts and `docs/bench-rows.tsv` | the per-chip decode and prefill numbers, with method. This is the primary source for anything about Linux MLX speed |
| `joshuaswarren/omarchy-mlx` `docs/compatibility.md` | the kernel routing rules, which decide which quantizations are fast |
| `aurora-silicon/alarm-aurora` releases | the kernel and driver packages, and therefore what `target.driver` can pin |
| `omacom/omarchy-local-ai` open pull requests | whether Apple support has landed, and on what terms |
| `joshuawarren.com` field notes and its local AI results page | narrative write-ups that sometimes carry numbers before the repositories do |

The field-notes archive was not read in full for this document. Its index
lists entries on the ANE pipeline on a 13-inch M1, a 2.2 times Linux ANE
speed-up, an M5 and M6 hybrid draft, day-zero Qwen4 benchmarks across
hardware, and running one large model across several Macs. Any of those
could carry a number that changes a row here.

## The GPU memory ceiling

This is the part of the plan most likely to stop it, so it comes before the
speed numbers.

On macOS the GPU shares one pool with everything else, and the system
compresses or swaps what is not wired, so a launch whose GPU memory peaks at
49 GiB on a 64 GB machine still runs. On the Asahi stack the GPU's backing
is pinned shmem on the unevictable list and cannot be swapped out
(`memacct.rs:5-7`, read 2026-12-11). What is over the ceiling does not get
slower. It gets killed.

**The commonly quoted figure for this is wrong, and wrong in kind.** The
number going round, a 47.08 GiB cap from `aurora.mem_limit_pct=75` on a
64 GB machine, rests on a premise the driver does not hold.
`aurora.mem_limit_pct` is an eviction threshold, not an admission limit.
Past it, idle GPU backing is reclaimed first and the allocation proceeds
anyway.
The driver's own test is named for it
(`past_the_ceiling_idle_backing_is_evicted_and_population_proceeds`,
`memacct.rs:1227-1256`, asserting `refused == 0`). The 0.75 fraction is
upstream Mesa's generic heap heuristic
(`os_gpu_heap_size_calculate`, `mesa-up/os_misc.h:168-187`), and Aurora's
Mesa replaces that path. There is also no 32 GiB constant anywhere in the
driver. The "32 GiB soft cap" is half of RAM, rounded.

What the code actually does, all of it stated in source read on 2026-12-11.
Every percentage is taken of Linux `MemTotal`, never of the 64 GB nameplate.

| Knob | Kind | Default | Does it refuse? |
|---|---|---|---|
| `aurora.mem_limit_pct` | module parameter | `0`, meaning half of RAM | no. Evicts idle backing, then proceeds |
| `aurora.client_mem_limit_pct` | module parameter | `0`, meaning 50 and only for unreclaimable memory | yes, with `ENOMEM`, on that path only |
| `gpu_mem_limit_pct` | sysfs attribute | unset | yes. The only device-wide knob that refuses |
| `UNRECLAIMABLE_PCT` | constant, device-wide | `67` | yes, on unreclaimable memory |
| `CLIENT_UNRECLAIMABLE_PCT` | constant, per client | `50` | yes, on unreclaimable memory |
| `BRL_SYSMEM` (legacy `HK_SYSMEM`) | Mesa environment variable, bytes | unset | sets the advertised heap and the allocation limit |
| `aurora.oom_attribution` | module parameter | `1` | no. Charges held GPU bytes to the creating process's `RssShmem` |

At the defaults, the advertised Vulkan heap is all of `MemTotal`, Mesa's
advisory allocation limit is half of it, and nothing enforces either:
`VK_EXT_memory_budget` is off on this chip, because it is gated on
`agx_chip_has_memory_budget`, which excludes `AGX_CHIP_G13X`
(`hk_pd_aurora.c:345`, `agx_chip.h:1792-1797`). So the first hard failure at
the defaults is `ENOMEM` from the page allocator, or an `oomd` kill, not a
clean refusal from the driver.

Taking `MemTotal` as about 62.8 GiB on this machine, which is an inference
from the figure others quote and has to be measured on the box, the hard
ceilings that are always on come out at about 31.4 GiB per client and about
42.1 GiB device-wide, both only for memory that idle reclaim never releases.

Measured peaks on this machine, from the two ledgers under the results home.
Each figure is the maximum over every row that records a GPU peak, a full
scan of both ledgers and of the gate files, not a sample.

| Launch | Step | Rows | Peak GPU in use | Peak wired plus compressed |
|---|---|---|---|---|
| Inkling 2 Mini 8-bit, 262,144 ctx, 8-bit KV, 8 GB prefix cache | speed panel | 24 | 40.1 GiB | 45.8 GiB |
| Inkling 2 Mini 8-bit, 262,144 ctx, 8-bit KV, 16 GB prefix cache | speed panel | 166 | 42.8 GiB | 46.8 GiB |
| Inkling 2 Mini 8-bit, 262,144 ctx, 8-bit KV, 16 GB prefix cache | `gates` | 14 | 49.5 GiB | 55.9 GiB |
| Qwen4-35B-A3B 8-bit, 262,144 ctx, 8-bit KV, 8 GB prefix cache | `gates` | 4 | 48.8 GiB | 53.2 GiB |
| Qwen4-35B-A3B 8-bit, as served | ledger peak, any step | 118 | 51.8 GiB | 56.9 GiB |

The Qwen4 gate figure is the one its recipe records in `needs.measured`.
The packs themselves are **17.5 GiB** (Inkling 2 Mini 8-bit) and **56.7
GiB** (Qwen4 8-bit) on disk, measured on this machine on 2026-12-11 with the
command below. Qwen4's recipe carries the same pack size in
`needs.disk_gb`.

```sh
du -sk ~/.mlx-serve/models/local/Inkling-2-Mini-8bit \
	~/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit \
	| awk '{printf "%.1f GiB\t%s\n", $1/1048576, $2}'
```

So for Inkling most of the peak is the KV cache and the prefix cache. For
Qwen4 the arithmetic runs the other way and the gap is worth naming. The
51.8 GiB ledger peak is 4.9 GiB **under** the pack on disk, so either part
of the pack is never resident or the `ioreg` reading does not count all of
it. Part of it is accounted for. The pack carries a 0.9 GiB MTP head, and no
launch of ours passes `--mtp`, so that head may never be resident. The rest
is unexplained and it is on
[the unmeasured list](#open-questions-and-the-unmeasured-list).

That gap matters in one direction. On macOS the system can drop clean
file-backed pages, and on the Asahi stack the GPU's backing is pinned and
cannot be dropped. So read every macOS peak in this document as a **floor**
for the Linux figure rather than an estimate of it (inferred).

Put those peaks against the ceilings and the picture is sharp. Each model
wants more GPU memory than the per-client unreclaimable ceiling of about
31.4 GiB. Inkling at production's 8 GB prefix cache, 40.1 GiB, sits under
the device-wide 42.1 GiB and over the per-client 31.4 GiB. Qwen4's 48.8 GiB
is over both.

So whether Inkling serves at all on Linux turns on one unmeasured fact,
which allocation path MLX's buffers take. The driver has two,
`admit` (bounded by those percentages) and `admit_reclaimable` (bounded by
nothing at the defaults), and the call sites that choose between them are
not in the sources read for this plan. Answering that is the first Stage 0
item, because it decides everything after it.

### Three measured facts move the ceiling, and one of them is a lever

The driver's percentages are not the whole story, and three published
numbers from this machine class change the arithmetic in our favour:

| Fact | Consequence |
|---|---|
| One Vulkan process on these laptops maps only about **60 GB** | a hard per-process ceiling well below the 64 GB of installed memory, and it binds on the **sum** of everything that process holds at one instant: the loaded pack, its KV cache and its prefix cache |
| The Omarchy graphics driver defaults a program to **90% of memory**, and `HK_SYSMEM` set to a byte size lifts that | so about **57 GB** is what one process gets without asking, which is more than the 42.1 GiB device-wide figure the kernel percentages imply, and the author's own fit calculations are done on that basis |
| Host-RAM PLE offload cut GPU memory for Qwen4-35B-A3B on this exact machine class from **over 33 GB to 21.7 GB** | a real lever that does not exist on our macOS side, and the single largest memory saving available on Linux |

**The 57 GB default and the 60 GB map are one pair, and they need converting
before anything is compared against them.** 57 GB is the default budget,
which `HK_SYSMEM` or `BRL_SYSMEM` raises. 60 GB is the map ceiling, which
nothing raises. Both reach us in decimal GB, and every peak measured on this
machine is in GiB, so the comparison takes one conversion. The default budget
is about **53.1 GiB** and the map ceiling about **55.9 GiB**. Read the two
published figures as binary instead and they become 57 GiB and 60 GiB, which
is 3 to 4 GiB more room. That difference is larger than Qwen4's headroom, so
the reading decides the answer. Stage 1 measures the real numbers on the box.
Until it does, this document uses the conservative decimal reading, and it
names the two figures the same way everywhere.

The author's own fit page carries the clinching datapoint for the format
question: a **27B dense model at 8-bit fits on Omarchy to about 190,000
tokens**, and in MXFP8 to about 207,000. So an 8-bit pack holding a large
context on Omarchy is a measured fact, not a hope.

### One model is resident at a time, and that is what has to fit

An earlier draft of this section said an 8-bit Qwen4-35B-A3B is 35 to 40 GB
of weights, and concluded that the two models cannot both be resident in one
process, so Linux would need two processes, one model per boot, or Qwen4 at
4-bit. Both halves were wrong, and the correction changes the plan rather
than a figure. The number was the **4-bit** pack's 35.22 GB read as the
8-bit pack's weights. The design never holds two models resident.

What the design does. One mlx-serve process lists every pack it serves, each
under the id clients use, and a request's `model` field picks one. The server
loads a pack when a request first names it. `serve/verify.sh` exercises that
path on every install by asking each listed model a follow-up and leaving
the default loaded last. `--max-resident-models` sits at its default of 3,
and memory allows one, so a request for the other model unloads the loaded
one and loads the one it asked for. The two models share a budget by taking
turns in it, not by occupying it together.

So the Linux question is not whether two packs fit. It is whether one pack
fits, with its KV cache and its prefix cache, inside the per-process
ceiling. Against the conservative 53.1 GiB default budget, using the peaks
measured on this machine:

| Loaded model, as served | Peak GPU in use | Under the 53.1 GiB default budget by |
|---|---|---|
| Inkling 2 Mini 8-bit, 8 GB prefix cache, speed panel | 40.1 GiB | 13.0 GiB |
| Inkling 2 Mini 8-bit, 16 GB prefix cache, `gates` | 49.5 GiB | 3.6 GiB |
| Qwen4-35B-A3B 8-bit, 8 GB prefix cache, `gates` | 48.8 GiB | 4.3 GiB |
| Qwen4-35B-A3B 8-bit, as served, ledger peak over any step | 51.8 GiB | 1.3 GiB |

Every row is at 262,144 tokens with 8-bit KV. So both models fit, one at a
time, at the full served context. Inkling fits with room. Qwen4's worst
recorded step leaves 1.3 GiB, which is 2.4% of the budget, and that is the
real memory finding of this plan. Qwen4 has a headroom problem rather than a
fit problem.

Three things make that headroom tighter than it reads. The macOS peak is a
floor for the Linux figure, because Linux cannot drop the pages macOS can.
Inkling's `gates` peak at production's 8 GB prefix cache is still
unmeasured, and the one gate figure we have is at 16 GB. And the budget
itself is an inference until `MemTotal` and the ceilings are read on the box.

Two of the three levers need no new pack. `HK_SYSMEM` or `BRL_SYSMEM` lifts
the 90% default toward the map ceiling, which is worth about 2.8 GiB.
Host-RAM PLE offload cut Qwen4's GPU memory from over 33 GB to 21.7 GB on
this machine class, which is far more than the gap and is the largest memory
lever on Linux. The third lever is a smaller pack, and
[the format strategy](#model-format-strategy) says what it costs in work and
in accuracy.

### What a switch costs, and what Linux has to prove about it

One resident model makes every model change an unload and a load, so the
switch is what this design has to carry to Linux. Measured on macOS on
2026-12-11: a switch into Qwen4 takes about **8 s**, and a switch into
Inkling about **13.5 s**. The asymmetry runs against pack size, since Qwen4
is three times Inkling on disk. Both figures include releasing the model
that was loaded, and whether that release dominates is unmeasured. So the
macOS figures do not predict the Linux ones even in their ordering.

A switch also drops Qwen4's prefix cache, measured the same day. Refilling a
33K prompt costs about 59 s of prefill at Qwen4's 564 tok/s median, so on a
client that alternates models the lost cache costs more than the load does.
`--prefix-cache-disk` would keep a tier across a switch and it is untested on
either platform.

**The Linux question is whether an unload gives the memory back.** On macOS
it does, and the evidence is that production alternates models all day
without the server being killed for memory. On the Asahi stack the GPU's
backing is pinned shmem, Vulkan allocators commonly keep freed device memory
in a pool of their own, and a process's map does not have to shrink when the
driver's accounting does. If a freed pool is retained, the second switch has
to find another 50 GiB inside a map that still holds the first model's, and a
60 GB map has room for exactly one of our packs. Fragmentation inside the map
can fail a switch even when the totals look fine. A retained pool is also
charged to `RssShmem`, which is what makes it the memory-accounting problem
the next paragraph describes.

Testing that is cheap, and it splits across two stages because the server
unloads a pack only when a request names a different one. So the test needs
two packs, and Stage 1 has one model. Run it in Stage 1 on two Inkling packs,
which measures whether an unload returns memory at all. Repeat it in Stage 2
with Qwen4 in the loop, which is the case that has to free 50 GiB and then
allocate 50 GiB inside a 60 GB map.

The procedure is the same both times. Load one pack, switch to the other,
switch back, and repeat for 10 cycles. After each step read the driver's
`gpu_memory` attribute, including `user_resident`, `user_committed`,
`held_limit` and `refused`, and read the server's `RssShmem` and `VmSize`
from `/proc/PID/status`. The gate is that every reading returns to its value
after the first load of the same pack, within a stated tolerance, that
`refused` stays zero, and that the switch time does not grow across cycles. A
reading that climbs cycle over cycle is the single-process design failing on
Linux. Two processes and one model per boot remain the fallbacks for that
case. They are no longer the starting position.

One more consequence, and it is the likeliest way a Linux deployment dies.
`aurora.oom_attribution` is `1` by default, so the server's pinned GPU bytes
are charged to its own `RssShmem` and `VmRSS`. Omarchy 4.6 on Apple Silicon
halves zram and has no swapfile to overflow into
([omacom/omarchy#21310](https://github.com/omacom/omarchy/issues/21310),
opened 2026-12-02, open on 2026-12-11). A 40 GiB `RssShmem` is the largest
figure in the machine's memory accounting, so `systemd-oomd` scores the
inference server first.
Any Linux install needs an `oomd` exclusion for the server's slice, a
swapfile, or both, and a `gpu_mem_limit_pct` low enough that the driver
refuses before the kernel starts killing.

## What performance to expect

### The macOS baseline

What this machine does today, from the two ledgers under the results home.
Each figure is the median over every unflagged row that records the metric,
across builds, so it describes the machine rather than one launch. The
counts say how many rows each median is over, which is a full scan of both
ledgers, not a sample.

| Model | Metric | Rows | Median | Best row |
|---|---|---|---|---|
| Inkling 2 Mini 8-bit | `greedy` decode, tok/s | 22 | 53.5 | 55.9 |
| Inkling 2 Mini 8-bit | `thinkdef` decode, tok/s | 11 | 57.7 | 60.2 |
| Inkling 2 Mini 8-bit | `p3k` prefill, tok/s | 22 | 473 | 554 |
| Inkling 2 Mini 8-bit | `p30k` prefill, tok/s | 22 | 415 | 482 |
| Qwen4-35B-A3B 8-bit | `greedy` decode, tok/s | 62 | 60.0 | 70.4 |
| Qwen4-35B-A3B 8-bit | `thinkdef` decode, tok/s | 72 | 57.1 | 68.8 |
| Qwen4-35B-A3B 8-bit | `p3k` prefill, tok/s | 77 | 719 | 783 |
| Qwen4-35B-A3B 8-bit | `p30k` prefill, tok/s | 77 | 564 | 603 |

Inkling's rows are control rows at the full 262,144 context only, so there
are fewer of them. Both models serve 262,144 tokens with 8-bit KV and an
8 GB prefix cache.

### What has been measured on Linux

Every row below was read from its source on 2026-12-11. The strength column
is the point. Two of these measurement sets are careful and the rest are
single runs.

| Model and quant | Chip | Stack | Decode, tok/s | Prefill, tok/s | Date | Strength |
|---|---|---|---|---|---|---|
| Qwen3-4B-4bit, ctx 512 | M1 Max 16-inch | omarchy-mlx against macOS MLX | 98.51 against 104.53, so 94.2% | 877.84 against 660.26 | 2026-11-27 | strong. 5 interleaved pairs, 25 runs, same machine both sides, greedy output checked by SHA-256 on every run |
| Qwen3-4B-4bit, ctx 2048 | M1 Max 16-inch | the same | 89.52 against 87.20, so 102.7% | 710.84 against 638.54 | 2026-11-27 | strong, same method |
| Qwen3.5-9B-4bit, ctx 512 | M1 Max 16-inch | the same | 58.54 against 57.77, so 101.3% | 442.46 against 388.31 | 2026-11-27 | strong, same method |
| Qwen3.5-9B-4bit, ctx 2048 | M1 Max 16-inch | the same | 57.74 against 57.05, so 101.2% | 378.80 against 388.44, so 97.5% | 2026-11-27 | strong, same method. The one prefill cell where Linux loses |
| the same four cells, with the `apple_pmp` kernel | M1 Max 16-inch | the same | 102.5% to 110.9% of macOS | | 2026-12-01 | strong. A three-boot A-B-A reversal on one build |
| Qwen3-4B-4bit, ctx 512 | M1 Max 16-inch | the decode leaderboard's row | 74.15 against 105.16, so 70.5% | | 2026-11-24 | measured, and the file itself says the drift receipts supersede it |
| Inkling-2-Mini-4bit, plain greedy | M1 Max 16-inch | omarchy-mlx | 53.9 to 54.7 (18.274 to 18.542 ms a token) | | 2026-12-10 | strong. 4 processes, 3 prompts, 3 rounds of 64 tokens each, medians with ranges, after cooling to 80 C |
| Inkling-2-Mini-4bit, plain greedy | M1 Max 16-inch | omarchy-mlx, before the kernel work | 5.35 | 47.8 | 2026-12-01 | strong. Decode step median held within 1.7% over three prompts |
| Qwen4-35B-A3B-oQ4e, 4-bit group 64 | M1 Max 16-inch | omarchy-mlx | 21.12 then 22.63 | | 2026-12-06 | strong. Medians of interleaved arms, token-identical output, no faults |
| Qwen4-35B-A3B oQ4e-mtp, 4-bit | M1 Max 16-inch, 64 GB | omarchy-mlx on Borealis | **24.41** | | 2026-12-04 | measured, no repeat count or variance given. The newest published figure for this model on this chip, and the one to plan against. Host-RAM PLE offload on the same run cut GPU memory from over 33 GB to 21.7 GB |
| Qwen4-35B-A3B-oQ4e, 4-bit | M1 Ultra | omarchy-mlx | 13.30 then 14.14 plain, 30.61 with unmerged patches | | 2026-12-05 | measured, different chip |
| Qwen3.6-35B-A3B, 4-bit MoE, 3B active | M1 Max | omarchy-mlx | 13.62 | 116.37 | 2026-10-10 | weak. The mean of two runs, started at load averages of 1.11 and 0.98 against a target below 0.5, and before the December kernel work |
| Qwen3-4B-Instruct-2507-4bit | M1 Max | mlx-serve on Vulkan against mlx-lm | 57.4 against 68.4, so 83.9% | 96.9 against 102.9 | 2026-10-07 | weak. One prompt, 64 tokens, no repeats. The control is good, the sampling is not |
| 7B 4-bit | M1 Max | mlx-serve at the Linux port | about 5.7 | | 2026-09-19 | the port's own baseline, before any kernel work. The oldest figure here and the most likely to be stale |
| Qwen4-35B-A3B UD-Q3_K_XL | M1 Max 64 GB | llama.cpp Vulkan | about 30 | 179 at 31.7K, first token after 177 s | 2026-12-09 | the fallback's floor, measured for this plan's purposes |
| Qwen4-35B-A3B | M2 Max 96 GB | ds4 Vulkan | 47.9 | 680 at 31.7K, first token after 46.6 s | | measured, different chip |
| 2B to 9B, 4-bit, 17 matched pairs | M1 Max 16-inch | omarchy-mlx against macOS | geomean **53%** of macOS, range 48 to 57 | geomean **76%**, range 68 to 80 | 2026-11-06 | strong for its date. Medians of 3, same machines both sides. **Omarchy won 0 of the 17 decode pairs.** Nothing above 9B was measured, and see the two epochs below |
| the same four 4-bit cells, with the PMP bit | M1 Max 16-inch | omarchy-mlx v0.7.36 | **+25 to +29%** over plain Linux | +7.5 to +11.5% | 2026-11-03 | strong. 3 control and 2 treatment processes alternated, spread under 1%. Lifts the read roof from 241.2 to 368.2 GB/s against macOS Metal's 361. **Proposed, not merged** |
| Qwen3.8-35B-A3B-Distill Q4_K_M | M1 Max 16-inch, 64 GB | llama.cpp Vulkan | 31 at 8K, 24 at 32,768 | 231 at 8K, 196 at 32,768 | 2026-10-27 page | measured, and the page says most of its rows are over 30 days stale. This is the fallback's published figure, close to the 30 measured for this plan |
| Qwen3.6-35B-A3B, 4-bit | M2 Max 96 GB | omarchy-mlx | 21 at both 512 and 2048 | 222 and 229 | 2026-11-06 | measured, median of 3, different chip. The closest same-class 35B MoE datapoint |
| Qwen3.5-9B-4bit, long context | M1 Max 16-inch | omarchy-mlx | | first token after **223.95 s** at 16,383 tokens, 54.26 s at 4,095, 13.82 s at 1,023 | 2026-12-08 | measured, median of 3 rotated. The most important row in this table for us, and the worst |

**The two epochs, and why no single ratio is the answer.** Two of those rows
disagree by a factor of two on the same chip. In November a 4-bit 4B model at
512 tokens of context measured 54 against macOS's 105, and three weeks later
the same model on the same machine measured 100.69 against 104.53. Nothing
about the hardware changed. Targeted kernel work happened.

So neither number is the prediction. The 53% geomean is what an
**un-optimised** model gets, and it is a broad, carefully matched result
across 17 pairs. Parity is what a model gets **after** someone has cut its
dispatch count, and so far that has happened for a handful of small dense
models and for Inkling. The author says plainly not to average the two, and
this plan does not. What decides which end of that range our models land at
is the next subsection, and it is also what makes the roadmap's Stage 1 a
measurement rather than a guess.

### Why Linux decode lands where it does

The project has profiled its own decode and named the limiter, which makes
this the best-supported claim in the whole set. On this chip, decode is
GPU-bound: 97.1% GPU busy, with the submit path at 3% of the span, over the
last 288 submissions of a run. Decode time per token is the dispatch count
times about 18 microseconds of GPU time per dispatch.

The dispatch count is a property of the build, and the December work was
spent cutting it. Dated counts for Inkling: 1,181 on 2026-12-07, 1,014 to
1,110 on 2026-12-09, and 1,094 to 1,142 on 2026-12-10. At 18 microseconds
each, 1,142 dispatches is 20.6 ms a token, or 48.6 tok/s, against the 18.27
to 18.54 ms a token measured on 2026-12-10. The model and the measurement
agree inside about 12%, which is as good as this kind of arithmetic gets,
and it explains the trajectory from 5.35 tok/s to about 54 in nine days. The
work removed dispatches, not bandwidth.

That matters for predicting a model we have not run. Linux decode improves
by cutting kernel launches per token, so it scales with a model's kernel
count rather than with how many bytes it reads. A model whose kernels have
not been fused yet gets the un-optimised number, whatever its size.

The same arithmetic explains why the September port figure should not be
quoted today. A 7B 4-bit pack is about 4 GB, so at this machine's 400 GB/s
the bandwidth roofline is near 100 tok/s, and 5.7 tok/s is about 6% of it.
That is a kernel-bound result, not a bandwidth-bound one, which is exactly
what the port's own note says. A kernel-bound gap closes with kernel work,
and three months of kernel work is what happened next.

**Two figures in circulation have no source and should not be used.** A
Geekbench GPU compute result of 0.57 times macOS on this chip, and a
per-submit cost of 36 to 50 microseconds on Linux against 2 on macOS, appear
nowhere in omarchy-mlx's repository, and no external source for either was
found. The project's own profile points the other way in magnitude, with
inter-submission gaps at 0.194 ms median and 2.9% of the span. If someone
wants to use them, they need their own citation first.

### Inkling 2 Mini: parity is plausible and unproven

Our macOS 8-bit greedy decode is 53.5 tok/s median and 55.9 at best.
omarchy-mlx's Inkling 4-bit on Linux is 53.9 to 54.7. Those numbers are the
same size, and that is all that can be said, because they are not a
comparison: different quantization, different serving code, different
prompts, different token counts, no shared control.

The author's own figures for this pack on this chip move faster than any
comparison can keep up with. **19 to 20 tok/s on 2026-12-01**, after a
single day that took it from 5 by cutting dispatches from 11,044 to 1,418 a
token. **About 36 on 2026-12-05**, which he flags himself as soft and from a
different stack epoch. **53.9 to 54.7 on 2026-12-10**, from the most careful
method of the three. That is a 2.8-times improvement in nine days on
unchanged hardware, so any figure here is a snapshot of kernel work in
progress rather than a property of the platform.

A further measurement makes the comparison problem plain. Sybil's registry
records mlx-serve serving `Inkling-2-Mini-4bit` on **Metal** at 43.0 tok/s
(2026-11-28, at 131,072 context). If that is comparable, Linux 4-bit at
about 54 beats macOS 4-bit on mlx-serve at 43. Four setups, four numbers, no
controlled pair among them.

There is also a reason our own pack cannot simply be dropped onto Linux and
timed. Inkling's 8-bit affine experts miss the fast gather path, which is
4-bit only, so our pack would run its MoE layers on the scalar kernel. The
comparison that matters is therefore between two different packs, and
[the format strategy](#the-accuracy-rule-and-the-fast-path-pull-against-each-other)
says what that costs.

Expect Inkling decode on Linux somewhere between 45 and 55 tok/s on a 4-bit
or native-format pack, which is 0.85 to 1.0 times our macOS 8-bit figure.
Treat any tighter claim as unmeasured until our own A/B runs. Note that this
is the optimistic end of the platform's range precisely because Inkling is
the one model whose kernels got attention. The broad 2026-11-06 result across
17 matched pairs, geomean 53% of macOS with Omarchy winning none of them, is
what a model looks like before that work.

Prefill is the more interesting half:
every strong parity cell has Linux prefill ahead of macOS, by 11% to 33% on
the three cells it wins, because cooperative matrix exists on Vulkan here
and not in MLX's Metal path.

### Qwen4-35B-A3B: a real number, and it is not close

Qwen4 at 4-bit has been measured on this exact chip, three times in a
fortnight: 21.12 then 22.63 tok/s on 2026-12-06 from interleaved arms with
token-identical output, and **24.41 tok/s** on 2026-12-04 in the model's
day-zero write-up, which is the newest published figure and the one to plan
against. Against our macOS 8-bit median of 60.0 tok/s that is 0.41 times,
and against the 70.4 best row it is 0.35. The llama.cpp Vulkan fallback, at
about 30 tok/s measured for this plan and 31 published at 8K context, is
still faster than the MLX path today.

For scale, the same author's closest same-class datapoint is a 35B-A3B at
4-bit on an M2 Max reaching 21 tok/s at both 512 and 2048 tokens of context,
so 24 on an M1 Max is in line with the family rather than an outlier either
way.

Our 8-bit pack is not the Linux pack, and the reason is the kernel rather
than the memory. Affine 8-bit misses the fast gather path, so the MoE experts
fall to the scalar kernel. On memory the pack is tight rather than excluded.
It is 56.7 GiB on disk, its worst measured step on this machine peaks at
51.8 GiB, and only one model is resident at a time, so it fits the 53.1 GiB
default budget with 1.3 GiB to spare and the Linux figure can only be
higher. A 27B at 8-bit is published as fitting to about 190,000 tokens of
context. The 4-bit pack that was measured is 35.22 GB on disk, which is 32.8
GiB, and nobody has published what it needs resident, so what a 4-bit pack
leaves for a 262,144-token KV cache is unmeasured too. Headroom is the open
question at both widths, and
[the memory section](#one-model-is-resident-at-a-time-and-that-is-what-has-to-fit)
says which levers close it.

The llama.cpp fallback is also worse than it looks on Linux, and this is
easy to get wrong. mlx-serve's Linux graph links llama.cpp's **CUDA**
release, and the Linux build serves "MLX safetensors only". So GGUF cannot
be served through mlx-serve on Apple Silicon Linux at all. Falling back to
llama.cpp there means a **second server process** with its own weights and
its own memory, on a machine that is already at its memory ceiling, and it
gives up the single-process design where one request's `model` field picks
the model. The fallback is not a flag. It is a different architecture.

So Qwen4 on Linux is a project, not a port. The honest expectation is 20 to
25 tok/s on the measured 4-bit path today, against 60 on macOS, with the
gap closing only as far as the kernel work closes it.

### Prefill, first token and long context

This is the largest gap in the evidence and it is the part our clients feel
most, because pi sends long prompts.

| Reading | macOS, measured here | Linux, published |
|---|---|---|
| Qwen4 prefill at about 33K tokens | 564 tok/s median, so a first token after about 59 s | llama.cpp Vulkan 179 tok/s, so 177 s. ds4 on an M2 Max 680 tok/s, so 46.6 s. No omarchy-mlx figure at any length |
| Inkling prefill at about 38K tokens | 415 tok/s median | none |
| Anything above 100K tokens | the gates run the full 262,144 | nothing. The deepest published omarchy-mlx context is 32,768, and that is a pass-or-fail qualification, not a throughput figure |

omarchy-mlx says so itself: long-context admission "still needs measured
workspace and latency curves for each chip/runtime". So 262,144 tokens on
Linux is not slow or fast. It is untested.

**One published figure makes this the plan's sharpest risk.** On this
machine class, a 4-bit 9B model's first token arrived after **223.95
seconds at 16,383 tokens**, median of three rotated runs, against 54.26
seconds at 4,095 and 13.82 at 1,023. A 4B dense model at 16,382 tokens took
71.16 seconds, an effective prefill of 230 tok/s. Our macOS medians at
roughly the same depth are 415 and 564 tok/s.

Read the shape of that curve rather than the single number. From 4,095 to
16,383 tokens the wait grew by 4.1 times for a 4 times longer prompt, which
is roughly linear and therefore survivable. The problem is the constant: at
230 tok/s, a 262,144-token prompt is about 19 minutes, and we serve a client
that sends long prompts.

So the long-context question is not whether it works. It is whether prefill
is fast enough to be used at all, and the honest expectation is that it is
not, at today's kernels, for the deep contexts we serve. That is why Stage 1
gates on time to first token at 30K rather than on decode alone, and why a
Linux deployment may have to serve a smaller context than macOS does even
when the memory fits.

### The two contradictions, and what to do about them

**The parity card against the decode leaderboard.** The card reads 94.2% for
Qwen3-4B-4bit at 512 context on this chip. The leaderboard reads 70.5% for
the same cell. The macOS arms agree, 104.53 against 105.16. The Linux arms
differ by a third, 98.51 against 74.15. So this is a Linux-side measurement
difference, not a macOS one, and the dates differ by three days. The
leaderboard file names the problem itself and does not resolve it. The M1
Max drift is "named, not resolved", and the drift receipts supersede the
table "for any parity claim".

**The unsourced third-party results.** Two figures circulate as independent
confirmation that Linux is much slower on this chip: a Geekbench GPU compute
result of 0.57 times macOS, and a per-submit cost of 36 to 50 microseconds
against 2 on macOS. Neither appears in omarchy-mlx's repository, and no
external source for either was found. They are not evidence of anything
until someone produces the source.

What to do is the same in both cases. The project's own strongest numbers,
the interleaved parity cards, say Linux decode is at or near macOS on small
dense 4-bit models. Its own weaker numbers say worse. Neither set used our
models, our engine, our contexts or our quantization. The only evidence this
plan should act on is the A/B in [Stage 1](#stage-1-one-disk-one-model-one-ab).

### Speculative decoding does not come with you

mlx-serve's Linux port
([ddalcu/mlx-serve#473](https://github.com/ddalcu/mlx-serve/pull/473),
merged 2026-09-19) compiles out ds4, the embedded llama.cpp and the ANE
offload behind a `macos_engines` build flag. They become compile-time stubs
that fail on open rather than build errors, and the pull request says Linux
"serves MLX safetensors only", the same set as the iOS build. It also
records the port's own baseline, about 5.7 tok/s on a 7B 4-bit model over
128 greedy tokens and 8 interleaved rounds.

[ddalcu/mlx-serve#820](https://github.com/ddalcu/mlx-serve/pull/820)
(merged 2026-10-14) then made the custom Metal kernels Metal-only, because
on Vulkan they went through a translator and every request failed with a
500. The same change turned MTP off by default wherever the Metal verify
kernels cannot run, because on Vulkan a 9B Qwen3.5 with MTP decoded at a
third of plain speed. So mlx-serve on Vulkan runs generic MLX ops, with no
custom kernels and no MTP unless `--mtp` forces it.

omarchy-mlx has its own bit-exact Inkling MTP, and it loses too. It is slower
than plain decode on 7 of 8 prompts, and its own gate exists to stop using it,
which brings MTP mode from 1.23 times plain down to 1.04. So the gate works
by mostly not drafting.

The consequence for this plan is specific. Any part of our macOS decode
figures that comes from speculative decoding does not transfer, and a Linux
A/B is a comparison of macOS with drafting against Linux without it. Stage 1
has to measure a macOS arm with drafting off as well, or the comparison
quietly credits Linux with a loss it did not cause.

## Architecture

### Recipes gain a target

A Linux build of the same mlx-serve tag is a different engine: a different
backend, different kernels, different numerics. If two platforms share one
`launch_sha256`, the keep rule compares a Linux row against a macOS noise
series as though they were one setup, and every verdict after that is
wrong. The platform has to be part of the recipe's identity.

Add a required `target` object to the recipe, and put it in the
`launch_sha256` preimage beside `engine`, `weights` and `launch`:

```json
"target": {
	"os": "linux",
	"backend": "omarchy",
	"min_os": "...",
	"driver": {"package": "...", "version": "...", "icd": "..."}
}
```

- `os` and `backend` name the platform and the MLX GPU backend. On this
  machine today they are `macos` and `metal`.
- `driver` pins the Vulkan driver on Linux, where the driver is as much
  part of the result as the engine commit. It is `null` on macOS, where the
  OS version covers it.
- `min_os` replaces the hard-coded macOS version check in
  `serve/install.sh:26`.

Three consequences, all of them wanted:

1. Every existing recipe's `launch_sha256` changes once. That is a
   migration, with `scripts/check-recipe.py` printing the new hash and both
   model repos landing it in one commit each. Rows already in the ledger
   keep the old hash, which is correct. They ran a launch whose identity did
   not record its platform.
2. `bench/noise.json` needs `platform` as a key dimension, and `bench.py
   check` has to require it. A series key leaves out any dimension that
   should match every row, so a key that names `build` already separates the
   platforms, because a Linux build is a different build folder. A key that
   names `release` instead does not, since both platforms build the same
   mlx-serve tag. That key would hold a Linux row and judge it against a
   macOS noise floor.
3. `serve/service.py` reads the running platform from `sys.platform`, not
   from `serve.json`, and refuses to install when it does not match the
   recipe's `target.os`. The recipe states the intent and the machine states
   the fact, so the install stops when they disagree.

### The server: one platform module

`serve/service.py` already separates planning from rendering. `plan()`
builds what to install, `argv()` builds the command line, `client_files()`
writes the client configs, and `server_plist()` and `health_plist()` render
launchd. Only the last two and `paths()` are platform-specific, and
`ram_gb()` already guards on `sys.platform`.

The split that needs no new abstraction:

- `serve/platform_macos.py` and `serve/platform_linux.py`, each exporting
  the same four names: `paths(home)`, `server_unit(plan, paths)`,
  `health_unit(paths)` and `verify_cmds()`. `service.py` picks one by
  `sys.platform` and refuses on anything else.
- `serve/lib.sh` grows `job_start`, `job_stop`, `job_loaded` and
  `job_restart`, one definition per platform behind a `case $(uname -s)`.
  `serve/test_serve.py:81` already asserts that only `lib.sh` calls
  `launchctl bootout` or `bootstrap`, so this rule is enforced today and
  the Linux verbs inherit it.
- The Linux unit is a `systemd` user service with `Restart=always` and
  `RestartSec=30`, matching launchd's throttle, plus a `.timer` unit every
  60 s for the health check that `serve/config/mlx-serve-health.sh` does
  today.
- `loginctl enable-linger` for the serving account. This is a real gain
  over macOS. A LaunchAgent needs a login session, which is why the macOS
  setup documents Screen Sharing as the way back in after a restart.
  Lingering removes that requirement, and the machine can boot headless
  into a serving state.

Keep this to two files and four names. Two platforms do not earn a
registry, a plugin loader or a capability table.

### The bench's machine plumbing

The sampler and the void flags are the work here. Each line is one function
in `bench/bench.py` with one Linux reading.

| Reading | macOS now | Linux |
|---|---|---|
| Host CPU busy | `host_statistics` | `/proc/stat`, first line, user + nice + system + irq + softirq + steal, over `getconf CLK_TCK` |
| Memory level | `vm_stat` wired plus compressed | `/proc/meminfo`. There is no wired class, so record `MemAvailable` and its low-water mark over the run instead, as Sybil's registry measures needs |
| Swap | `sysctl vm.swapusage` | `/proc/meminfo` `SwapTotal` minus `SwapFree`. Omarchy uses zram, so this measures compressed RAM, not disk |
| GPU in use, per process | `ioreg -r -c AGXAccelerator` | `RssShmem` in `/proc/PID/status`. Held GPU pages are charged there while `aurora.oom_attribution` is non-zero |
| GPU in use, device-wide | the same `ioreg` reading | the sysfs `gpu_memory` attribute, whose fields include `user_resident`, `user_committed`, `held_limit`, `unreclaimable_limit` and `refused`. Record `refused`, which counts allocations the driver turned down |
| Disk moved | `ioreg -c IOBlockStorageDriver` | `/proc/diskstats`, sectors read and written times 512 |
| GPU faults | `gpuEvent-*.ips` newer than the run's start | kernel log lines since the run's start (below) |
| Power | `pmset -g batt` | `/sys/class/power_supply/*/status` |
| Thermal | `pmset -g therm` | no equivalent. Record the thermal zone temperature and treat it as context, not a void flag |
| Another process using the GPU | processes mapping MLX's library | processes mapping the omarchy-mlx library, or the driver's client list |

Two caveats on the right-hand column. The sysfs attribute names
`gpu_memory` and `gpu_mem_limit_pct` are in the driver source, but the
directory they are registered in is not, so Stage 1 has to find the path on
the machine. The per-client DRM fdinfo keys `drm-total-system` and
`drm-resident-system` appear only in a comment, with no emitting code in the
sources read, so confirm them before a watchdog depends on them. `RssShmem`
is the per-process reading that is fully traced.

The fault watcher has exact strings to match. The driver logs each fault
class through `dev_err!`, so they land in the kernel log:

| Line | Meaning |
|---|---|
| `GPU fault nya~!!!!!` | a fault, followed by `Fault info:` |
| `** GPU timeout nya~!!!!! **` | a timeout, followed by the event slot and timeout count |
| `GPU channel error nya~!!!!!` | a channel error, followed by the error and pipe type |
| `GPU firmware crashed, failing all jobs` | the hard one. Every job fails after it |
| `Cannot recover.` | recovery gave up |
| `(+N suppressed GPU fault/timeout reports)` | the rate limiter coalesced reports |

Matching `nya~!!!!!` catches the three fault classes in one pattern, and the
last two lines are the escalations. The reports are rate-limited, so a
watcher must not assume one line per fault, which is a difference from the
macOS reading, where one report file means one event.

Two void flags lose their meaning on Linux. `VIDEO_ENCODING` and
`BACKUP_RUNNING` name macOS subsystems, and a Linux run should not carry a
flag it never sets. `CPU_BUSY`, `IO_BUSY`, `ON_BATTERY`, `GPU_SHARED` and
`GPU_FAULT` all keep theirs.

`GPU_SHARED` matters more on Linux than on macOS, not less. With one GPU
queue and compute preemption off, a second GPU client does not just add
noise, it can stall the first.

The GPU lock and the CPU slot need no change. `window.sh` needs its
`--detach` path rewritten to `systemd-run --user`, and its stop path to
`systemctl --user stop`, both already isolated in the two blocks the table
above names.

### Building from the recipe pins

`bench/build.sh` builds mlx-serve from `recipe.json`'s `engine` pin: the
git commit, the patches by SHA-256, and the dependencies its build
downloads, each pinned by checksum in `engine.deps`. That design carries to
Linux without change. What changes is what gets pinned.

| Pin | macOS | Linux |
|---|---|---|
| Backend selection | the default Metal build | `MLX_BACKEND=omarchy`, which the build script turns into `-DMLX_BUILD_CUDA=OFF -DMLX_BUILD_OMARCHY=ON`. The option defaults to `OFF`, so it has to be set |
| Build script | upstream's release path | `scripts/build-mlx-linux.sh` and `build.zig`'s target-gated Linux graph. Do not confuse it with `scripts/build-linux.sh`, which is the CUDA build |
| MLX | the engine's vendored MLX | omarchy-mlx, an overlay on upstream MLX, pinned in its own `mlx.lock` (`MLX_VERSION=0.32.3` at the commit read 2026-12-11) |
| The MLX build artefact | built from source | either the sha256-locked wheel from omarchy-mlx's releases, or a source build. The wheel belongs in `engine.deps`, which already takes a version and a checksum |
| Packages | Homebrew's `cmake` and `webp` | the `[omarchy]` pacman repository's `omarchy-mlx` and `omarchy-mlx-vulkan`, which publish together as one `pkgbase` and depend on each other at `=$pkgver-$pkgrel` so the wheel and the driver it was qualified against cannot skew. They are not in the AUR |
| GPU compiler | the Metal toolchain, checked by `need_tools()` | none. The Vulkan driver compiles at run time |
| Driver | implied by the macOS version | `target.driver`, pinned by package version and by the Mesa commit the wheel was built against |

The driver pin is the new idea and it is the important one, and omarchy-mlx
has already built the check for it. The overlay records the Mesa commit it
expects and throws on a mismatch, with `MLX_OMARCHY_EXPECTED_HK_SHA`
overriding the expected value. Use that rather than writing our own
comparison.

What it does not catch is worse than a mismatch. omarchy-mlx documents it
directly: after any system `mesa-aurora` or `vulkan-aurora` upgrade, the
pinned driver must be rebuilt or re-pinned, and until it is, "the device
vanishes from enumeration rather than erroring". A vanished device is an
engine that starts, serves, and is not using the GPU. So:

- `target.driver` pins the package version and the Mesa commit.
- The recipe's `launch.env` sets `MLX_OMARCHY_EXPECTED_HK_SHA`, so the
  engine refuses rather than us noticing later.
- `serve/verify.sh` on Linux reads the device the running server actually
  got and fails when there is none or it is the wrong one.
- `prov` in every ledger row records the device and driver version, so a
  row that ran on the wrong driver is identifiable afterwards.
- The package manager holds both packages, and the plan treats a driver
  bump like an engine bump: a candidate, measured, then adopted.

The ICD file name is not stable. It may be the Honeykrisp name or the
Borealis one after Aurora's rename, so pin the path from the installed
package rather than hard-coding either.

Two more things the Linux build changes about a recipe, and both are the
kind of detail that breaks a build quietly:

- **The engine patches may not apply.** `engine.patches` pins each patch by
  SHA-256 and `build.sh` fails when one does not apply. A patch against
  Metal kernels has nothing to apply to in a Linux tree, so the Linux
  `target` needs its own patch list rather than the macOS one. This is a
  second reason `target` belongs in the recipe and not in `serve.json`.
- **`MLX_SERVE_F16_NARROW_1D` defaults off on Linux**, because the Vulkan
  backend capability-gates bf16 operations and throws on a shape miss. A
  recipe that sets it in `launch.env` on macOS must not carry that value
  across.

### CI

CI runs `scripts/check.sh` on `ubuntu-latest` today, which already proves
the shell and Python checks run on Linux x86_64. Three additions:

1. A second job on an arm64 Linux runner, `ubuntu-24.04-arm`. It catches
   architecture-specific breakage with no GPU and no new hardware.
2. Platform renderer tests that run on both operating systems. Several
   tests are guarded by `@unittest.skipUnless(sys.platform == "darwin")`,
   and `bench/test_window.py` stubs `launchctl`. A Linux job that silently
   skips the platform code proves nothing. The unit renderers must be pure
   functions tested from fixtures on either OS, and the stub pattern in
   `serve/test_serve.py` extends to `systemctl` and `loginctl`.
3. A check that fails when a new `sys.platform` or `uname -s` branch
   appears outside the platform module, so the two-file split cannot leak
   back into the rest of the code. This is the same shape as
   `scripts/check-metal.py` and `serve/test_serve.py:81`, both of which
   already keep one rule by scanning the tree.

GPU work stays out of CI. It belongs in a window, under the lock, on this
machine.

### What to take from Omarchy's own engine

Omarchy 4.6 ships a local AI engine,
[omacom/omarchy-local-ai](https://github.com/omacom/omarchy-local-ai)
(v0.25.0, 2026-12-08, with Omarchy v4.6.0 on 2026-12-05 and v4.6.1 on
2026-12-10). It is Python, and it runs each model as a rootless Podman
container under a
`systemd` user Quadlet unit at
`~/.config/containers/systemd/omarchy-agent-local-model-<recipe>.container`.
It is worth reading because it solves the same problem and because
integrating with it is how our server would appear in Omarchy's own user
interface.

Where its design and ours already agree, which is most places:

| Idea | Omarchy local AI | deep-mountain |
|---|---|---|
| A recipe is data | `recipes/<id>.toml` plus `runtimes/<id>.toml` | `recipe.json` against `schema/recipe.v1.json` |
| Weights pinned by revision | `[[artifacts]]` with `repo` and a 40-hex `revision`, and `recipes/weights.lock.json` | `weights.source` and `weights.pack` as `repo@commit` plus a file manifest |
| Per-hardware measurements, not guesses | `[[hardware]]` with `gpu` and a `measured` path into `measurements/` | `needs.measured` and the ledger |
| A recommendation that cites its evidence | `best.toml` | `docs/default-model.md` |
| One loopback endpoint behind a key | `http://127.0.0.1:<port>/v1`, key in `~/.config/omarchy/agent-local/key` at mode 600 | `--host 127.0.0.1 --port 8000`, key in `~/.config/llm-server/api-key` at mode 600 |
| Published over a tailnet, never bound wide | `tailscale serve` through a proxy on port 11430 | `tailscale serve` |

Two things it has that we lack and should copy outright. Its recipes carry a
`[[variant]]` block with `ctx`, `peak_ram_gib` and `peak_gpu_gib` per
context size, which is exactly the budget table that
[the memory section](#the-gpu-memory-ceiling) had to reconstruct from
ledger rows. And its recipe layer separates the recipe from the runtime, so
a recipe does not name its own image. Our `recipe.json` folds the engine
into the recipe, which is why adding `target` to it is a schema change
rather than a new runtime file.

**How to integrate, and it is not by writing `status.json`.** The engine
writes `~/.local/state/omarchy/agent-local/status.json` and `list.json`, and
Omarchy's Quickshell panel reads them
(`shell/plugins/local-models/Models.qml` and `shell/plugins/agents/Panel.qml`,
and there is no Waybar module). Writing those files from outside the engine
means matching an undocumented shape. The code's `status.json` has `share_error`
and three `vram_*` keys that neither repository's own documentation lists.
Do not do it.

The engine has a second entry point meant for exactly our case.
`omarchy models pair https://<name>` pairs a non-Omarchy gateway that
publishes `/local-ai/models.json` and `/local-ai/<recipe>/v1`. Serving those
two paths is a small, documented contract, it leaves the state files to
their owner, and it keeps our server's lifecycle ours. That is the
integration to plan for.

What not to expect from upstream. The engine has no Apple vendor, runtime or
device class: `VENDORS` is `("amd", "intel", "nvidia")` and the words
`apple`, `asahi`, `aurora`, `mlx` and `metal` do not appear in it. Of eleven
Apple-support pull requests, four are open (#49, #230, #234, #239), seven
are closed unmerged, and none has ever merged. Issue #143 reports that
Apple Silicon GPUs are not enumerated at all.
[omacom/omarchy#22268](https://github.com/omacom/omarchy/pull/22268), which
picks Ollama's Vulkan build on an Apple Silicon Mac, is open. So is
[omacom/omarchy#14805](https://github.com/omacom/omarchy/pull/14805), which
would add an MLX row to Omarchy's install menu. omarchy-mlx is not wired
into Omarchy anywhere today.

The bar for getting Apple support merged is stated, by DHH, on
[omacom/omarchy-local-ai#115](https://github.com/omacom/omarchy-local-ai/pull/115)
(2026-12-03): clean `aurora` and `asahi` detection with accurate SoC
mapping, no bloated custom images but "a slim container image that actually
accelerates on `vulkan-aurora` without silent CPU fallback", and "strong,
measured recommendations" paired with agent-grade `best.toml` recipes, "not
2B/4B/8B". Earlier, on #49 (2026-11-19), he set the model size: "Need to get
at least to qwen36 35B style model, if we're going with a general model."
He has not asked for Inkling by name. That framing comes from other
contributors. Read against our situation, those three asks are a measured
35B-class recipe, a driver that is provably not falling back to software,
and detection that names the driver correctly. All three are things this
plan has to produce for its own sake.

### What to take from Sybil's registry

[sybil-solutions/local-ai-registry](https://github.com/sybil-solutions/local-ai-registry)
has four ideas worth borrowing and one component worth avoiding. Read
2026-12-11.

| Idea | How they do it | What we would change |
|---|---|---|
| A launch hash | `launch_sha256` is sha256 over canonical JSON of the entire rendered launch. A separate `pin()` hashes a host launcher's command, install, pip, environment, port, weights, context, sequences and config text, plus topology, and recipes cite its first 12 hex | Ours hashes `{engine, weights, launch}`. Theirs covers the installer and the config text too, which catches a change ours would miss. Worth widening when `target` goes in |
| Withdrawal with proof | A proof entry prepended to the recipe with `withdrawn: true` plus `src` and `reason`. It is exempt from the gates, dropped from the published catalogue, and kept in source. Requalifying needs a fresh passing proof | Our `withdrawn` already takes `src` and `reason`. Add the rule that requalifying needs a fresh window, not an edit |
| Measured needs, not file sizes | `host_ram_gb` is the measured fall in `MemAvailable` from before the start to its lowest point while the gates run, rounded up with headroom. A helper script samples `/proc/meminfo` once a second | This is the Linux reading our sampler needs anyway. Take the definition verbatim |
| Named gates and a floor | `GATES` is `load, chat, reasoning, tools, context, speed`, with `MIN_TPS = 15.0`, a context gate that fills to 85% of the window and requires the server to report at least 60% of it, and a KV floor of 131,072 tokens for any setup with more than 8 GB of GPU memory | Our gates are stricter and our context is twice their floor. Their `tools` gate, which plants a random code in a tool reply and requires it in the follow-up, is a good shape our gates do not have |

Their Apple card is also a datapoint. `registry/recipes/apple/apple-m1-max-64gb/`
holds exactly 17 recipes, all host-pinned, counted by listing the directory.
On the 32 GB card, `inkling-2-mini.mlx-serve.128k.json` records mlx-serve
v26.11.4 serving `mlx-community/Inkling-2-Mini-4bit` on Metal at 131,072
context: 43.0 tok/s decode and 281 tok/s prefill, all six gates passed,
2026-11-28.

The component to avoid is their application, not their registry.
`sybil-solutions/local-ai-app` starts Claude Code with
`--dangerously-skip-permissions` and Codex with
`--dangerously-bypass-approvals-and-sandbox`
(`server/agents.js`, and they say so themselves in `README.md` and
`SECURITY.md`). Its `gateway/gateway.py`, which lives in
`sybil-solutions/local-ai-images` and is Python standard library only, is
reusable on its own terms. Its host-recipe eligibility check
(`server/recipes.js:49`) requires `backend == metal`, `darwin` and `arm64`,
so Asahi Linux never gets a host recipe from it. That is an eligibility
filter rather than a refusal to run, and it is strict enough that their own
mlx-serve recipe fails it.

## Security and setup, modeled on Omarchy

Both platforms should meet Omarchy 4.6's local-AI security bar, adapted to
mlx-serve. This section is longer than it looks like it should be, because
the comparison turns up one thing we cannot copy, five things we should, and
two places where we are already ahead and should not regress while fixing
the rest.

### The one structural fact

Omarchy's local AI gets almost all of its protection from a single control:
every model runs in a rootless Podman container on an internal network with
no external egress, a read-only root and model mount, all capabilities
dropped, and `NoNewPrivileges`. Its API is published on loopback only, and
the host downloads the weights before launch so the server never fetches
anything.

It is worth being precise about where that comes from, because it is easy to
assume it is `systemd` hardening and it is not. Omarchy's model units carry
**no** `ProtectSystem`, `PrivateTmp`, `NoNewPrivileges`, `ProtectHome` or
`RestrictAddressFamilies`. The only drop-in on them sets `Slice`, `Nice`,
IO priority and `OOMScoreAdjust`, which are availability controls for
keeping the desktop responsive. Everything protective rests on Podman.

**And we cannot copy it on macOS.** Not as a matter of effort: the engine's
own Apple pull requests say so in code. `apple_gpus()` carries the same
docstring in both #49 and #230:

> "The Apple Silicon GPU on Linux (the Asahi/AGX driver): one render node
> with unified memory, Vulkan through Mesa. Machines running macOS have no
> such node, and their Podman VM has no GPU either, so this only ever fires
> on Apple Silicon Linux."

So the honest comparison is not our host process against Omarchy's
container. It is our host process against Omarchy-on-Linux, with the
container foreclosed on macOS rather than merely skipped. What transfers is
the set of controls that do not depend on containment: unprivileged
execution, no egress, loopback binding, read-only weights, a key that never
enters a process list, an argument allowlist, and a post-start check that
refuses a server which came up wrong.

On every one of those that we already attempt, we are at parity or ahead.
The gaps are specific and short.

### Control by control

| Control | Omarchy | deep-mountain today | Verdict |
|---|---|---|---|
| Confinement of the serving process | rootless container, read-only root, all capabilities dropped, a four-device allowlist | none. A LaunchAgent with the login user's full rights | **the largest gap, and the hardest** |
| Egress from the serving process | an internal network with no route out, plus `--offline` on the engine itself | the full user network | **large gap** |
| Listen address | loopback publish only | `--host 127.0.0.1`, pinned by the service and not settable by a recipe | parity. Note mlx-serve's own default is every interface |
| Key enforced, and verified after start | the start is refused if the server answers without the key | `--api-key-strict`, and `verify.sh` checks 200 with the key, 401 without, 401 with a wrong key, 401 on `/metrics` | **parity.** Ours checks more cases |
| Key at rest | mode 600 in a 700 directory, re-applied on every run so a loosened mode heals | mode 600 in a 700 directory, asserted by `verify.sh` | parity. The self-heal is missing |
| Key out of the process list | delivered as a container secret, never in a unit | read from the file by the job's shell, never in the plist or argv. Clients use `curl -K -` | parity |
| Key rotation, and one key for everything | no rotation anywhere, one key for every model and every paired peer | the same | **equal gap,** and ours is reachable from the whole tailnet rather than one machine's loopback |
| Remote reach | `tailscale serve`, path-scoped to one recipe | `tailscale serve`, tailnet-only, but proxying `/` | **gap.** Ours exposes every route a future build adds |
| SSH | keys only, but rate-limited on every network the machine is on | keys only **and** tailnet-only, both confirmed against `sshd -T` | **we are ahead** |
| Argument allowlist | each runtime declares `reserved`, and the dangerous surface is named flag by flag | `OWNED` is nine flags, and **any other flag is accepted** | **gap, and concrete** |
| Environment allowlist | reserved names include environment variables | a recipe's `env` passes through | **gap** |
| Engine and weight pinning | an image digest plus a review record, and per-file hashes | git URL, tag, commit, patch digests, pinned dependencies, per-file manifests, all gating | comparable. Neither is signed |
| Installer integrity | the package builds the engine from a mutable git **tag** with checksums skipped | a submodule at an immutable commit, and `build.sh` fails when upstream moves a tag | **we are ahead** |
| The log | journald, capped | world-readable in a world-readable directory, and uncapped | **gap** |
| Disk encryption | not addressed | `harden.sh` checks FileVault | **we are ahead** |

### The gaps worth closing, in order

**1. Finish the argument and environment allowlist.** This is the cheapest
large win on the list and it is a lint rather than a runtime change, so CI
can hold it. `service.py` accepts any flag that looks like a flag and is not
one of nine names it owns. So a recipe can set `--lan-share all`, which
advertises the server over mDNS and opens an inference surface to
non-loopback clients. Or `--lan-discover`. Or `--recall`, whose own help
says in capitals that the record stores every prompt and reply. Or
`--cache-transfer`, `--metrics`, `--skip-mem-preflight`,
`--config-overrides`, `--hf-overrides` or the `--dist` family. None of those
is anything we serve, and two of them undo the loopback design using the port
the service is supposed to own.

`--prefix-cache-disk` is a separate case and the split has to get it right.
It is a candidate under test, because
[a model switch drops the prefix cache](#what-a-switch-costs-and-what-linux-has-to-prove-about-it),
so it belongs with the flags the service sets rather than with the flags a
recipe may never set.

Split `OWNED` into flags the service sets and flags a recipe may never set,
and replace the environment pass-through with an allowlist. Today's real
need is the two per-model buffer-limit variables.

**2. Fix the log.** It is mode 644 in a 755 directory and it grows without
a cap. The plist's umask does not retrofit a file launchd already created,
so `install.sh` has to create the directory at 700 and the file at 600 and
add rotation. Twenty minutes, and the only reason it is not first is that it
leaks less than an open flag does.

**3. Rotate the key, and make its mode self-heal.** Both projects lack
rotation, so copying Omarchy does not fix it. It is worth doing anyway
because our key reaches the whole tailnet, and it is nearly free: every
client config already names the key **file** rather than holding the value,
which is exactly the property that makes rotation a restart instead of a
migration. That is the payoff of a design we already have.

**4. Scope `tailscale serve` to a path.** We publish `/`, so every mlx-serve
route is tailnet-reachable, including the unauthenticated health route, the
index page, and `/v1/load-model`. Serving `/v1` instead is half a day.
Omarchy's fuller shape, a loopback proxy that forwards only intended routes
and requires the key itself, buys a second enforcement point. Note that
Omarchy's own proxy is an unhardened Python HTTP server and is the one
component terminating tailnet connections, so that shape is not free either.

**5. Deny egress, and measure first.** This is Omarchy's single most
valuable control and macOS has no clean equivalent. The attack it closes is
the clearest one on the list: a parsing bug or a malicious weight file in a
process holding the user's whole prompt history, on a machine with a live
tailnet. Two routes, and the first needs a measurement before it can be
planned:

- A `sandbox-exec` profile around mlx-serve. The binary exists on this
  version of macOS and accepts a profile containing `(deny
  network-outbound)` with a loopback exception. **Whether Metal still
  initialises under one is unmeasured, and it is the pivotal unknown.**
  Metal needs Mach lookups, IOKit classes and the GPU device files, so a
  deny-by-default profile will almost certainly break it and the realistic
  shape is an allow-by-default profile with targeted denials. It is also a
  formally deprecated interface, so it is defence in depth and not a
  boundary.
- A pf rule keyed on the uid or gid that runs the server. We already own a
  pf anchor, so the mechanism and the repository knowledge are both in
  place. This is the fallback if the measurement above says no.

The application firewall is not an answer, because it filters inbound only.
Whatever the rule, it has to keep weight downloads in `install.sh` and
`build.sh` and out of the serving process, which is what Omarchy does
deliberately.

### A dedicated service account is cheap on Linux and probably not available on macOS

`LLM_USER` is already a setting, so pointing the server at a non-admin
account that owns nothing but the pack, the key and the log is configuration
rather than code. What stops it on macOS is in our own repository:
`install.sh` records that mlx-serve runs in the login session "where macOS
gives it the GPU". A LaunchDaemon needs no session, but on that evidence it
probably cannot get Metal, and a real second console-capable account on a
single machine is awkward enough that it should not be attempted before the
egress measurement above says it is the only route to a boundary.

On Linux the same thing is a `systemd` user unit with lingering enabled. No
graphical session, no auto-login, no second desktop. So this is a place
where the Linux platform is genuinely the better one, which is worth
recording because almost everything else here points the other way.

### If we write our own Linux unit, we go past Omarchy

Omarchy's model units carry no hardening directives, so a unit of ours
should add what they omit: `NoNewPrivileges`, `ProtectSystem=strict`,
`ProtectHome=read-only`, `PrivateTmp`, `ReadWritePaths` limited to what is
needed, `RestrictAddressFamilies`, `RestrictNamespaces`, `LockPersonality`
and `DevicePolicy=closed` with an allowance for the render node, while
keeping their slice, `Nice` and `OOMScoreAdjust`. Two details decide whether
it works:

- **`MemoryDenyWriteExecute` must stay off.** A JIT-ing inference engine
  needs writable executable pages.
- **Use an internal network, not `none`.** Omarchy's serving containers are
  on an internal network so that loopback publishing still works, and
  `--network none` appears only in a prepare step.

On the GPU, pass one render node and add the render group. All four Apple
pull requests pass exactly one render node, and none adds `/dev/dri`
wholesale, a `card*` node, `/dev/accel` or `--privileged`.

### Containment on Linux collides with the driver pin, and the cost is measured

Running mlx-serve in a container on Linux sounds like the obvious win. It
has a specific cost, and for once the cost is a number rather than a worry.

The Vulkan driver inside the image has to match the host, because
[the driver pin](#building-from-the-recipe-pins) is a correctness
requirement and not packaging taste. There are two ways to satisfy that and
the engine's own pull requests have now tried both. Pull requests #49 and
#230 bind-mount the host's ICD files, `drirc` and the driver shared object
with its whole library closure, which works and gives up most of the
isolation the container was for. Pull request #239 instead bundles the
driver in the image, which keeps the isolation and measures **roughly four
times lower decode throughput with a context ceiling of 8,192 tokens**.

Read that against this plan's own numbers. We are already looking at a
Linux decode figure that has to claw its way to parity through kernel work,
and a 262,144-token context is a requirement rather than a nicety. A
four-times penalty and an 8K ceiling is not a trade this plan can make.

So the position is settled rather than deferred. Take the unit-level
protections, which cost nothing and work with or without a container. Treat
the container as a later option that needs somebody to solve the slim
accelerated image upstream, which is exactly the bar DHH stated and exactly
why those pull requests are still open.

### The share and pair contract

Omarchy's engine can pair with a server that is not an Omarchy engine.
`omarchy models pair https://<name>` expects two paths,
`/local-ai/models.json` and `/local-ai/<recipe>/v1`. Serving those behind
our existing key and `tailscale serve` is the whole integration, and it is
better than writing the engine's state files: the contract is documented, it
leaves those files to their owner, and our server's lifecycle stays ours.

If we ever pair over SSH, write a forced command into `authorized_keys`.
Omarchy's pairing key is an unrestricted interactive shell key, which means
a compromised client gets a shell rather than an API call, and its own
interface admits that a first contact is trusted with no prompt.

For our own clients almost nothing changes. Our generated configs already
match Omarchy's shape and its invariant, reached independently: the client
names the key file and never holds the key. pi reaches
`https://<machine>.<tailnet>.ts.net` with the key, as it does today.

One design idea there is worth taking. Omarchy wires pi through a
**launch-time overlay**, printed per recipe and consumed by the launcher,
rather than by editing the user's own pi configuration in place. Its stated
reason is that simultaneous launches cannot then overwrite each other's
configuration, and the side effect is that the user's own config is never a
file our tooling owns. It also keeps a standing extension separate and only
writes it where pi's directory already exists. We write configs directly
today, which is simpler and fine for one machine, and the overlay shape is
the better one as soon as a second server or a second model variant exists.
Worth adopting when `serve/` next touches that code, not before.

Three small things are worth fixing while we are here. Quote the path and stop
option parsing in the `cat` idiom. Write the client configs at 600 rather
than 644, since they carry the endpoint and the model list. And say in
`serve/clients.md` that mlx-serve's own agent-launcher wiring is not what we
use, so nobody reaches for it.

One honest limit belongs in the documentation rather than being implied
away. pi runs unconfined as the user on both platforms, Omarchy does not
change that and neither do we, and the key is readable by anything running
as the user including pi and every tool pi runs. What this section builds
protects the machine from the model server. It does not protect the user's
files from their own agent.

One thing not to adopt from the Linux side. The omarchy-mlx author ships
his own OpenAI-compatible server for this exact backend, and it binds
loopback by default, serves one model per process, and has **no
authentication at all**. It is a good reference for the Vulkan path and it
is not a model for ours. Our key handling, which both Omarchy and this plan
treat as a baseline, is the thing that makes publishing over a tailnet
defensible.

### What the checks already cover, and what to add

`serve/verify.sh` is further along here than a gap list suggests, which is
worth saying before proposing more. It already fails when `tailscale serve`
is not tailnet-only, so Funnel cannot be on unnoticed. It already fails when
mlx-serve listens beyond loopback, which matters because the server's own
default is every interface. It already fails on 200 without the key, on a
wrong key, and on an open `/metrics`, which is Omarchy's post-start check
plus three cases Omarchy does not make. It already fails when the running
command line differs from the plan `install.sh` recorded. And
`check-recipe.py` with the pack manifests already binds the weights to the
recipe by digest.

So the additions are a short list:

| Check | Fails when |
|---|---|
| No denied flag and no unlisted environment variable is set | a recipe or `serve.json` holds one |
| The log directory is 700 and the log is 600 | either is wider |
| The key file is 600, and the check repairs it rather than only reporting | the mode is wider |
| The service has no outbound route | an outbound connection from its pid succeeds |
| `tailscale serve` publishes a path, not `/` | the whole surface is published |
| **The server did not fall back to the CPU** | the GPU path is not the one serving |

The last row is the one this plan should care about most, and it comes from
an independent tester on the engine's own Apple pull request: a model
printed "Running" and "Loaded" in six seconds and served on fourteen CPU
threads, and "readiness and auth both pass on CPU, so nothing flags it". A
health check that only asks whether the server answers cannot see that. On
Linux this is the same requirement as "no silent software fallback" in
[the reliability section](#reliability-requirements), and it is worth having
on both platforms.

Two more rules for both platforms, both cheap:

- **Keep every hash check in a gating position.** Ours already are:
  `build.sh` fails the build on a bad digest for the engine, the toolchain
  and the staged library, and it fails when upstream moves a tag. The
  cautionary tale is real and nearby: another local-AI registry renders a
  hash check into a shell script with newlines instead of `&&` and no
  `set -e`, so a mismatched archive prints FAILED and is extracted anyway.
  A lint that rejects a digest check not followed by `&&` or `|| die` is
  worth having.
- **Say what is not protected.** Both projects we read state their own
  limits plainly and both are better documents for it. Ours should say that
  the engine and weights are pinned but unsigned, that the server is
  unconfined on macOS, and that one key is shared by every client.

## Model format strategy

The accuracy rule does not change: KLD, top-1 agreement and perplexity
against the original weights, within a per-model numerics band that
`instrument` measures, plus the gates. One thing about it does change, and
it is easy to get wrong.

**The numerics band has to be re-measured on Linux.** The band is the
spread a build shows against itself under its own numerics. Metal kernels
and Vulkan kernels are different numerics. A Linux KLD score judged against
the macOS band is a comparison between two different things, and the
`instrument` step exists precisely to stop that. So the first accuracy work
in Stage 1 is `instrument` on Linux, before any KLD verdict.

### The gather kernel gap is narrower than it looks

The commonly stated version of this, that omarchy-mlx has no fast 8-bit MoE
gather kernel, is wrong in a way that changes the plan. The fast affine
gather path is **4-bit only**, and narrowly so. It applies at the routed-MoE
decode shape with affine 4-bit weights, group size 64, transposed packed
weights, and f16 or bf16 activations. The scalar kernel stays "for every
other layout (f32, 8-bit, groups 32 and 128, non-transposed)".

But MXFP8 is eight bits a weight and has its own dedicated shader,
`gather_qmm_mxfp8_w4.comp`, bit-exact with the floating-point word path.
NVFP4 and MXFP4 have theirs. So the accurate statement is that there is no
fast path for **affine** 8-bit, which is what our packs are, while 8-bit
floating point has one.

That changes what Inkling could be served as. Inkling 2 Mini's original
weights are NVFP4 and MXFP8, and omarchy-mlx has a gather shader for both.
Serving Inkling in its native formats on Linux would mean serving the
original numerics, which is the best possible result against our own
accuracy reference, and on a fast path. On macOS we quantize to 8-bit affine
instead. It is the most attractive outcome in this plan, and whether
mlx-serve can load those weights on this backend at all is unchecked. That
check is cheap and belongs in Stage 0.

This applies to Inkling too, and that is easy to miss. Both our packs are
affine 8-bit, and Inkling has routed MoE layers, so Inkling's experts fall
to the scalar kernel on Linux exactly as Qwen4's do. Every published Linux
number for either model is a 4-bit number. There is no measurement of our
actual packs on Linux, and the routing rule says there is no fast path for
them.

### Eight bits costs less than it looks, and the reason matters

The intuitive arithmetic says 8-bit doubles the weight bytes a token reads,
so halve the tok/s. On this backend that is probably wrong, and the
published numbers say why.

Qwen4-35B-A3B activates about 3B parameters a token. At four bits that is
roughly 1.7 GB read per token, and at the Linux read roof of 241 GB/s the
bandwidth ceiling is near 140 tok/s. The measured figure is 24.41. So the
4-bit arm runs at roughly **17% of its own bandwidth roofline**, which means
it is dispatch-bound rather than bandwidth-bound. That is exactly the
limiter the author names for Inkling, where cutting dispatches from 11,044
to 1,418 a token moved decode from 5 to 19 tok/s in a day.

A workload that is not bandwidth-bound does not pay the full penalty for
doubling the bytes it reads. So the cost of 8-bit here is **not the bytes.
It is the kernel.** Which is the same conclusion the routing rule reaches
from the other direction, and it is why MXFP8, at eight bits a weight with
its own fast shader, is the most interesting option on the list rather than
a compromise.

It also explains why the PMP bit is worth more than its size suggests. It
lifts the read roof from 241 to 368 GB/s and buys 25 to 29% decode, on a
workload that is not bandwidth-bound, with the GPU's power state unchanged.
The gain is in the memory path and the fabric's operating point, not the
clock.

### Two problems, two different answers

| Problem | Fixed by | Not fixed by |
|---|---|---|
| The experts fall to the scalar kernel | MXFP8 experts, which keep eight bits a weight and get a fast shader | staying on affine 8-bit |
| Qwen4's resident peak leaves 1.3 GiB under the default per-process budget, and the Linux figure can only be higher | PLE offload, which is worth far more than the gap, or `HK_SYSMEM` toward the map ceiling, or a four-bit expert format, which halves the expert weights | MXFP8, which is the same size |

So MXFP8 buys speed at the same size, and a four-bit format buys speed and
headroom. Those are not equal candidates, and they stopped being equal when
the both-resident premise went. MXFP8 attacks the limiter the project itself
named, it keeps eight bits a weight, and it is the only one of the two that
can pass a numerics-only accuracy band. A four-bit format buys headroom that
PLE offload buys more of, and it fails the accuracy rule as written. So try
MXFP8 first and hold four bits as the fallback for the case where Stage 1
measures a Linux footprint the levers cannot fit. Either re-quantization has
to hit the fast path's exact layout rather than merely be the right width.

Formats, in the order worth trying:

| Pack | Why | Cost |
|---|---|---|
| Inkling in its native floating-point formats | omarchy-mlx has gather shaders for both, and serving the original numerics is the best accuracy outcome available | a converter path we do not have |
| Inkling 4-bit | the only Inkling quantization with a published omarchy-mlx number on this chip | its own KLD verdict against the original |
| Qwen4 with MXFP8 experts | fixes the named limiter at eight bits a weight, and it is the only Qwen4 candidate that can pass the accuracy rule as written | it adds no headroom, and no Linux number is published at this width |
| Qwen4 with NVFP4 or 4-bit group-64 experts, attention and dense layers at 8-bit | fixes the kernel and buys headroom, and four bits is the only width with a measured Linux decode figure for this model | a new pack, a new KLD run, a new noise series, and it fails a numerics-only band |
| Qwen4 8-bit unchanged | no work | the scalar gather path, and 1.3 GiB of measured headroom before Linux adds its own cost |

Mixed precision is the interesting cell either way. The kernel gap and most
of the size are both in the MoE expert weights, so keeping attention and the
dense layers at 8-bit holds most of the accuracy while moving the part that
is slow, and at four bits the part that is also large.

Nothing converts an MLX quantization to GGUF, so a pack is never shared
between the MLX path and the llama.cpp fallback. Each format is its own
pack, its own `launch_sha256` and its own noise series.

### The accuracy rule and the fast path pull against each other

Put the last two sections together and a constraint appears that neither
shows alone.

1. The fast affine gather path is 4-bit only, so an affine 8-bit pack is
   slow on Linux.
2. Our accuracy rule is a **numerics-only** band. It asks whether a build
   reproduces the original weights to within the spread the numerics
   themselves cause.

A 4-bit pack cannot pass a numerics-only band, because 4-bit is a precision
change and not a numerics difference. So on Linux the two rules exclude
each other for an affine pack. You can serve 8-bit and be slow, or serve
4-bit and fail the accuracy rule as written.

There are three ways out, and they should be considered in this order:

| Way out | What it costs |
|---|---|
| Serve Inkling in its native NVFP4 and MXFP8 | nothing, if mlx-serve can load those weights on this backend. The formats have fast gather shaders and they *are* the original numerics, so both rules are satisfied at once. This is why the Stage 0 load check matters more than its one line suggests |
| Give a quantization change its own band, measured against the 8-bit pack rather than the original | an honest widening of the accuracy rule, with a written reason. It is a change to the rule, so it is the user's decision, not an agent's |
| Keep affine 8-bit on Linux and accept the scalar gather path | a speed result that makes the whole move pointless |

The second row is the one to be careful about. Widening an accuracy rule to
let a result through is exactly how a rule stops meaning anything. If it
happens, it happens in `docs/` with a measured band and a date, not
silently inside a window.

## Reliability requirements

Each line is a requirement with the check that holds it. None of them is
optional, and the first one is not negotiable at all.

| Requirement | Why | The check |
|---|---|---|
| Pin `mesa-aurora` at or past [aurora-silicon/mesa#2111](https://github.com/aurora-silicon/mesa/pull/2111) | Before it, a dependent compute dispatch on this exact chip read stale data from the previous one, silently. The pull request's own evidence, on a 16-inch M1 Max: maximum absolute logit difference 39.6 to 40.7 over three runs, the argmax changed in 23 or 24 of 24 rows, and zero of both after the fix. Speed was unchanged, 86.7 to 87.3 tok/s prefill, so nothing about the symptom tells you it is happening | `target.driver.version` is at or past the merge, and `check-recipe.py` refuses a recipe below it |
| Refuse to serve on a driver other than the pinned one | omarchy-mlx documents what happens after a system `mesa-aurora` or `vulkan-aurora` upgrade: the pinned driver must be rebuilt or re-pinned, and until then "the device vanishes from enumeration rather than erroring". DHH's review of the Omarchy pull requests names the same class of failure, "silent CPU fallback". Either way the server starts, serves, and is not using the GPU | the recipe sets `MLX_OMARCHY_EXPECTED_HK_SHA` so the engine throws. `serve/verify.sh` reads the device the running server got and fails when there is none or it is wrong. Every ledger row records the device and driver in `prov` |
| Hold the driver package in the package manager | Same reason, one step earlier | the install records the held package, and `verify.sh` fails when the hold is gone |
| Run headless, with no compositor | Compute preemption is off on this chip and there is one GPU queue, so a long prefill holds the GPU. With a desktop running, that is a frozen desktop | the serving account has `loginctl enable-linger` and no graphical session. `GPU_SHARED` stays a void flag and the sampler records any second GPU client |
| Exclude the server from `systemd-oomd`, and give the machine swap | GPU memory is pinned, unswappable, and charged to the server's `RssShmem`. Omarchy 4.6 on Apple Silicon halves zram with no swapfile to overflow into ([omacom/omarchy#21310](https://github.com/omacom/omarchy/issues/21310), open) | the soak runs for its full budget with no kill, and the sampler records the `MemAvailable` low-water mark |
| Set a real GPU memory ceiling | At the defaults nothing refuses, so the failure is an out-of-memory kill rather than an error. Only the sysfs `gpu_mem_limit_pct` refuses device-wide | the install writes it, `verify.sh` reads it back, and the sysfs ledger's `refused` counter is recorded in every row |
| Never sleep | Suspend to RAM passed 20 cycles on a preview kernel, but only with GPU acceleration turned off ([aurora-silicon/linux#4305](https://github.com/aurora-silicon/linux/pull/4305), 2026-12-04). With the GPU driver loaded it is untested, which is the configuration this plan needs | the Linux equivalent of `harden.sh` sets `systemd-logind` to ignore sleep, and `verify.sh` checks it |
| Boot unattended | A locked disk that waits for a passphrase cannot come back from a power cut on its own, and FileVault's Linux equivalent has the same problem | state the choice explicitly: an unattended boot without full-disk encryption, or encryption with manual unlock over the tailnet. `verify.sh` reports which one is in force |
| Keep the CPU quiet during a window, and keep `CPU_BUSY` a void flag | This matters more on Linux than on macOS. On this machine class a 4-bit 3B model that averaged 27 tok/s swung between **15 and 37 tok/s** across 124 legs with a parallel compile loading the CPU, and the author attributes the slow legs to CPU lock contention rather than heat: "neither run throttled thermally" at a 96.3 C die average. So the spread is a scheduling artefact, and our existing CPU slot discipline is the right answer rather than an inherited habit | the sampler records load average and sets `CPU_BUSY` as it does today, and the Linux reading uses `/proc/loadavg` |

One dependency is worth naming because it is easy to omit and it pays for
itself on a MoE. When `liburing` is present, omarchy-mlx uses `io_uring`
automatically for expert reads, and on this machine class that measured
7,544 MB/s against 5,234 for plain `pread`, with CPU time per gigabyte
falling from 512 to 110 ms. Both our models stream routed experts, so
`liburing` belongs in the recipe's dependency pins rather than being left to
whatever the image happens to carry.

Two facts about getting the system onto the machine at all, both read
2026-12-11. There is no aarch64 installer image. Installation runs from a
macOS application, the same shape as Asahi's installer, and the packages
come from a pacman repository. The current packages are
`linux-aurora-7.3.0.aurora1-58` and a `mesa-aurora` built from a late-2026
Mesa snapshot, in `aurora-silicon/alarm-aurora`, release `testing-20261211.3`
published 2026-12-11. A separate `vulkan-aurora` package exists on the older
channel, so check which package carries the driver on the channel you pin.

## The roadmap

Every stage ends in a measurement that says go or no-go. A stage does not
start before the stage above it passes.

### Stage 0 needs no machine change

No new disk, no reboot, no risk to macOS production. Four of these items are
free. Three of them want GPU windows on this machine, so they queue behind
production work like any other study.

| Step | Gate |
|---|---|
| Add an arm64 Linux job to CI | `scripts/check.sh` passes on an arm64 Linux runner |
| Commit the platform inventory as a regenerable list, with a check that fails on a macOS call outside the platform module | the check fails on a planted call and passes on the tree |
| Measure Inkling's `gates` peak at production's 8 GB prefix cache | a gate peak under the device-wide ceiling. This is the one number that decides whether Stage 1 is worth doing, and it is a macOS measurement |
| Measure GPU memory against context size and prefix cache for both models, with the `kvmem` step | a budget table that says, per model, the largest context that fits a given ceiling |
| Read which allocation path MLX's buffers take in omarchy-mlx and Aurora Mesa | a named answer: `admit` or `admit_reclaimable`. A source read, not a measurement, and it decides whether the per-client 50% ceiling applies |
| Measure a macOS arm with speculative decoding off | a decode figure the Linux arm can be compared against without crediting it for a drafter it does not have |
| Check whether mlx-serve on omarchy-mlx can load Inkling's native NVFP4 and MXFP8 weights | a yes or a no. A yes makes the best accuracy outcome in this plan reachable, and both formats already have fast gather shaders |
| Ask upstream two questions: is a fast affine 8-bit MoE gather path planned, and what does the measured Qwen4 4-bit pack need resident | answers, or a dated record that there are none |
| Close the flag and environment allowlist, fix the log's mode and cap, and add the new rows to `serve/verify.sh`, on macOS | every row of [the security checks](#what-the-checks-already-cover-and-what-to-add) passes on this machine. This is production hardening that stands on its own, so it is worth doing whether or not Linux ever happens. The allowlist is an hour and a lint |
| Measure whether Metal initialises under a `sandbox-exec` profile that denies outbound network | a yes or a no. It decides whether macOS can have an egress boundary at all, and it needs one model load and one completion |

The security row is the one item here that pays for itself immediately. A
service account that is not an administrator, a server with no outbound
route, and a key that never reaches the process table all make today's macOS
production better, and they are the same requirements the Linux server would
have to meet.

**Stage 0 go/no-go.** Each model, on its own, fits a ceiling we can set, at
the context and prefix cache we serve. One model is resident at a time, so
this is a per-model test and never a sum of the two. Today's macOS peaks say
both pass, with 1.3 GiB to spare on Qwen4, so what this gate really decides
is whether that holds once the Linux figures replace the macOS floors. If a
model does not fit, the plan stops for that model until PLE offload or a
smaller pack closes the gap, and the work moves to
[the format strategy](#model-format-strategy).

### Stage 1: one disk, one model, one A/B

**The entry gate is the user's call, not a measurement.** macOS production
is stable, which means a soak at the release defaults ends with no failed
request, no GPU fault and no crash.

Install on an external disk rather than repartitioning. The macOS install
stays bootable and untouched, which is the whole rollback plan.

| Step | Gate |
|---|---|
| Install Omarchy on an external disk, headless, lingering, with the pinned kernel and driver | the machine boots to a serving state with no graphical session, and macOS still boots |
| Confirm the driver | the Vulkan device reports `Borealis` and the pinned version, cooperative matrix is present, and nothing fell back to software |
| Measure `MemTotal` and the real ceilings, and settle whether the 57 GB default and the 60 GB map are decimal or binary | every byte figure in the budget table is measured on the box, and `refused` stays zero while the pack loads |
| Build mlx-serve for Linux from the recipe pin | the binary serves the pack, `/v1/models` lists it, and a request answers |
| Choose the Linux Inkling pack, and write down why | one pack named, with its accuracy consequence stated. Our affine 8-bit pack has no fast gather path on Linux, and a 4-bit pack cannot pass a numerics-only band, so this choice is made before the A/B, not after it |
| Run the switch-cycle test on two Inkling packs: load one, switch to the other, switch back, 10 cycles | every `gpu_memory` and `RssShmem` reading returns to its first-load value for the same pack within a stated tolerance, `refused` stays zero, and the switch time does not grow across cycles. A reading that climbs cycle over cycle is the single-process design failing, and Stage 2 then repeats this with Qwen4 in the loop, which is the hard case |
| Time a switch in each direction, and check whether the prefix cache survives one | two figures, and a yes or no on the prefix cache with `--prefix-cache-disk` off and on. Two Inkling packs are not comparable with macOS's 8 s and 13.5 s, which are Inkling against Qwen4, so that comparison waits for Stage 2 |
| Measure noise on Linux | 5 clean runs over 2 windows for every metric the A/B judges. Without this `compare` returns no verdict, by design. For a sanity reference, the author's cleanest published series on this machine class holds **under 0.5% within-arm** across 10 alternating decode runs, so a Linux noise floor far above that means the harness or the machine is wrong, not the backend |
| Run the instrument check on Linux | a numerics band for the Linux build. The macOS band does not transfer |
| A/B Inkling, macOS against Linux | decode no worse than macOS past the noise, prefill and time to first token at 30K no worse past the noise, KLD inside the Linux band, perplexity not worse |

**Stage 1 go/no-go.** Inkling on Linux is at least as fast as Inkling on
macOS on decode, no worse on prefill, inside the accuracy rule that the pack
choice above committed to, and an unload gives its memory back over 10 cycles
between two Inkling packs. A loss on any of the four is a no-go and sends the
work upstream rather than forward. A failed cycle is the one that sends it to
two processes or one model per boot instead. A pass that needed the accuracy
rule widened is not a pass until the user says the wider rule is the rule.

### Stage 2: Qwen4

Qwen4 needs a fast gather kernel for speed, and more headroom than the 1.3
GiB its 8-bit pack leaves. An upstream kernel, a re-quantization or PLE
offload each clear part of that, and only the speed half is on the critical
path.

Start from the measured facts rather than hope. Qwen4 4-bit on this chip is
24.41 tok/s at its newest published reading, and the llama.cpp Vulkan
fallback is about 30. So the MLX path starts this stage **behind** its own
fallback, and the stage's job is to close a measured gap, not to port
something. Two levers exist before any re-quantization: the unmerged PMP bit
is worth 25 to 29% on decode, which alone would take 24.41 past 30, and
host-RAM PLE offload is worth a third of the resident footprint.

| Path | Gate |
|---|---|
| MXFP8 experts, 8 bits a weight with a fast shader | decode well clear of the llama.cpp fallback, KLD inside the Linux band, and the resident peak under the ceiling once a lever is applied. It adds no headroom, so it runs with PLE offload or a raised `HK_SYSMEM` rather than instead of them. Try this one first |
| NVFP4, MXFP4 or affine 4-bit at group 64, with attention and dense layers at 8-bit | KLD inside the Linux band, perplexity not worse, the gates pass, and the pack fits the ceiling with headroom. The re-quantization has to hit the fast path's exact layout, not merely be four bits |
| Upstream kernel work on this model's shapes | Inkling went from 5.35 to about 54 tok/s in nine days of dispatch-cutting. Whether the same is available for a 35B MoE is unknown, and it is upstream's call, not ours |
| The llama.cpp Vulkan fallback | measured on this machine, not quoted. It is the floor the MLX path has to beat |
| The switch-cycle test with Qwen4 in the loop, 10 cycles | the hard case for [the memory-return question](#what-a-switch-costs-and-what-linux-has-to-prove-about-it), since it frees about 50 GiB and allocates about 50 GiB inside a 60 GB map. The same gate as Stage 1, plus a switch time to set against macOS's 8 s and 13.5 s |

**Stage 2 go/no-go.** A Qwen4 pack that fits the ceiling, passes the
accuracy rule, beats the measured llama.cpp fallback on this machine, and
survives 10 switch cycles against Inkling with its memory returned each time.
If no path clears the fallback, the honest answer is to serve Qwen4 on
llama.cpp and Inkling on MLX, and to say so, rather than to call a 0.35
times result a port. Note what that costs: llama.cpp cannot be served
through mlx-serve on Linux, so it means two server processes sharing one
memory ceiling, and the single-endpoint design goes with it.

### Stage 3: the full qualification

The same four bars as macOS, on Linux, with the same steps. Nothing is
graded on a different scale because the platform is new.

| Bar | Gate |
|---|---|
| Speed | both models' best configs measured, each against its own Linux noise series |
| Accuracy | KLD, top-1 agreement and perplexity inside the Linux band, for every pack served |
| Gates | the full served context, the needles, the long sessions and vision. The bench has no vision gate yet, so Stage 3 either builds one or records a manual check |
| Stability | the soak at its full request budget with no failed request, no GPU fault, no crash and no out-of-memory kill |
| Security | `serve/verify.sh` passes on Linux, including the five new checks and the `systemd` privilege restrictions. A machine that is not hardened is not production, whatever its tok/s |
| The client | pi, over the tailnet, against both models, for a working week |

Add two Linux-only items: the `refused` counter stays zero for the whole
soak, and the driver version in `prov` is the pinned one on every row.

### Stage 4: switch the production OS

**Entry gate.** Stage 3 passed twice, in different weeks, with no
intervening change to the recipe or the driver.

| Step | Gate |
|---|---|
| Move the serving disk to internal storage, keeping a bootable macOS | both systems boot, and the Linux install serves after the move with no re-measurement of its launch hash |
| Point pi and the other clients at the Linux server | a working week with no fallback to macOS |
| Record the rollback | the time from a decision to roll back to macOS serving again, measured once, not estimated |

## Upstream contributions worth making

Candidates, in the order they would help this plan. The user decides
whether any of them gets posted.

| Contribution | Where | Why it is worth it |
|---|---|---|
| Testing and supporting the PMP bit | `linux-aurora` #334, in review | it is the largest single decode win published for this chip, 25 to 29%, it lifts the read roof from 241 to 368 GB/s against macOS Metal's 361, and it is **unmerged**. We would be a second machine confirming it. Nothing else on this list has that ratio of value to effort |
| An 8-bit MoE `gather_qmm` kernel | omarchy-mlx | it is the single gap between our Qwen4 pack and the Linux backend, and the project already has fast gather paths at other widths to model it on |
| A Vulkan job in mlx-serve's existing Linux CI lane | ddalcu/mlx-serve | `linux.yml` is there, but it is CUDA-only, runs as a compile-and-link gate on GPU-less runners, and covers neither the omarchy backend nor any runtime test. The Vulkan build can break in a merge and nobody finds out until someone builds it. A compile gate would cost nothing |
| A measured 35B-class Apple Silicon recipe, with driver detection | omacom/omarchy-local-ai, on the four open Apple pull requests | this is literally the bar DHH stated: accurate `aurora` detection, no silent CPU fallback, and agent-grade measured recipes. We will have produced all three for our own reasons |
| The first published long-context and vision result for mlx-serve on Vulkan | wherever the project wants it | nobody has published either, and our gates produce both as a by-product |
| A note that a system Mesa upgrade silently replaces a pinned driver | omarchy-mlx or the Aurora packaging | it is a correctness problem, not a packaging preference, and #2111 shows what a silent driver difference costs |

One of these has a clearer shape than the rest, and it is worth stating why.
Omarchy's engine ships 37 recipes and 24 runtimes, counted from a full file
listing of the repository. **Five of the recipes are already Inkling 2
Mini**, across its gufo, llama.cpp, llama.cpp-CUDA, tensorfold and basalt
runtimes, and two more are Inkling 2 Small. **None of the 24 runtimes is
MLX**, and there is no MLX recipe of any kind. So the model is already a
first-class citizen there and only the engine is missing, which means the
contribution is a runtime file plus one recipe that follows a pattern the
repository already carries five times. `stable-audio-3-vulkan.toml` shows
that a Vulkan runtime is an accepted shape in the same directory, so the
precedent is there too.

That also sets the honest expectation. The four Apple pull requests are open
rather than merged because the hard part is not the recipe file, it is the
slim accelerated image, and a recipe without one would be the sixth Inkling
recipe that does not run on this hardware.

Nothing here is on the critical path. Each one is a thing we would build
anyway, offered upstream rather than kept.

## Open questions and the unmeasured list

The unmeasured list is the honest centre of this plan. Everything in it is
a thing the plan currently assumes.

| Unmeasured | Why it matters | Who can answer it, and when |
|---|---|---|
| `MemTotal` on this machine under Linux | every ceiling is a percentage of it, so every byte figure in this document is provisional | Stage 1, one command |
| Whether mlx-serve on omarchy-mlx can load Inkling's native NVFP4 and MXFP8 weights | it is the only route that satisfies the fast gather path and the numerics-only accuracy rule at the same time, so it decides whether the accuracy rule has to be widened | Stage 0, a load attempt |
| Which allocation path MLX's buffers take | it decides whether the per-client 50% ceiling applies, and so whether Inkling serves at all | Stage 0, by reading source |
| Inkling's gate peak at an 8 GB prefix cache | the gate figure we have is at 16 GB, so the production launch's worst case is unknown | Stage 0, on macOS |
| What the measured Qwen4 4-bit pack needs resident | it is 35.22 GB on disk, which is 32.8 GiB, and no resident figure is published, so what it leaves for a 262,144-token KV cache is unknown. This is also the figure an earlier draft of this document misread as the 8-bit pack's weights | Stage 2 |
| Qwen4 at anything other than 4-bit on omarchy-mlx | 4-bit is measured, 21.12 to 24.41 tok/s across three readings. Nothing else is | Stage 2, or upstream |
| Prefill and time to first token on omarchy-mlx at 30K and above | no long-context figure is published for the MLX path on Linux at any length, and the project says its long-context admission curves are still unmeasured. Our clients send long prompts, so this matters as much as decode | Stage 1 |
| What our macOS numbers owe to speculative decoding | the Linux build has no ds4 and turns MTP off by default, so a naive A/B credits Linux with a loss it did not cause | Stage 0, by running a macOS arm with drafting off |
| Vision on Linux | mlx-serve's Linux path has no published vision result, and `serve/serve.json` lists `image` input for both models today | Stage 3 |
| The numerics band on Linux | without it no Linux accuracy verdict means anything | Stage 1 |
| Whether cooperative matrix helps a quantized prefill | it is floating-point only on this chip, so a quantized pack has to dequantize to use it. Whether that is a win is unknown | Stage 1 |
| The cost of running headless | a headless server cannot be the user's Omarchy desktop. That is a trade this plan names but does not resolve | the user, not a measurement |
| Thermal behaviour under Linux | there is no `pmset -g therm` equivalent, so a thermally throttled run may not be identifiable as one | Stage 1, by recording the thermal zone |
| What the `joshuawarren.com` field notes say | the archive was not read in full, and it is where numbers sometimes appear first | a read of the archive, any time |
| Whether unloading a model returns its memory to the driver and to the process's map | one model is resident at a time, so repeated switches are the design rather than an edge case. If a freed pool is retained, the second switch has to find another 50 GiB inside a 60 GB map, and the single-process design does not survive the move | Stage 1 on two Inkling packs for the mechanism, Stage 2 with Qwen4 in the loop for the hard case, 10 cycles each |
| What a model switch costs on Linux | it is about 8 s into Qwen4 and 13.5 s into Inkling on macOS, the asymmetry is unexplained, and a client that alternates models pays it on every change | Stage 2, since the macOS figures are Inkling against Qwen4 |
| Whether the prefix-cache disk tier works on Linux | a switch drops Qwen4's prefix cache, which costs about 59 s of prefill at 33K, and `--prefix-cache-disk` is untested on either platform | Stage 1 beside the switch timing. Worth a macOS reading first |
| Why Qwen4's resident peak is 4.9 GiB under its pack on disk | the 0.9 GiB MTP head covers part of it. The rest decides whether the macOS peak is a usable floor for the Linux figure or an underestimate of one | Stage 0, from the `kvmem` step and the pack's tensor list |
| What host-RAM PLE offload costs in speed | it cut Qwen4's GPU memory from over 33 GB to 21.7 GB on this machine class, which is the largest memory lever on Linux, and no speed figure was published beside it | Stage 2, an A/B with the offload on and off |
| Whether Inkling's published Linux decode is 19, 36 or 54 tok/s | three figures exist across ten days from the same author on the same chip, and he flags the middle one as a different stack epoch. It is the difference between parity and half | Stage 1 measures it ourselves, which is the only resolution |
| Whether Metal initialises under a `sandbox-exec` profile that denies outbound network | it decides whether macOS can have an egress boundary at all, which is the single most valuable control we do not have | one model load and one completion inside a profile, on an idle GPU |
| Whether mlx-serve's Metal path works from a LaunchDaemon | it decides whether a dedicated macOS service account is reachable. `install.sh` says the GPU comes from the login session, so the expected answer is no, and the value is in knowing rather than assuming | a load and one request from a daemon, one hour |

Two contradictions in the published evidence are also unresolved, and
[the performance section](#what-performance-to-expect) says what they are.
Until someone reconciles them, the only evidence this project should act on
is its own A/B on this machine.
