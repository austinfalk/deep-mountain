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

**Where this lands, in five sentences.** One model is resident at a time, so
the memory test is per model and never a sum of the two. Nothing we serve
fits a stock Omarchy install, and a Linux install therefore needs
`aurora.client_mem_limit_pct` on the kernel command line and `HK_SYSMEM` set
in bytes before anything loads. With those set, Inkling fits and clears the
one ceiling no knob raises, by 1.5 GiB, while Qwen4 8-bit is 8.3 GiB over
that ceiling at the launch we serve and needs PLE offload or a smaller
expert format. On speed, Inkling's published Linux parity came from patched
`mlx-lm` rather than from mlx-serve, so our engine's Linux decode is
unmeasured for both models. Long context is open rather than lost, but the
published arms span three times: at full depth Linux lands somewhere between
13% and 3.5 times slower than this machine already is, and only Stage 1's
30K gate narrows that.

If you read two sections, read [the memory ceiling](#the-gpu-memory-ceiling),
which holds the figures that could stop the plan, and
[Stage 0](#stage-0-needs-no-machine-change), which is the work that can
start today. If you are about to quote a number from somewhere else about
Apple Silicon on Linux, read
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
  pack has to dequantize into f16 or bf16 to use it. That cost is paid
  inside the tile load rather than ahead of it, and it has been measured as
  a win: `QmmPrefillCoopmatF16` dequantizes into 2 KiB of shared memory, and
  a paired A/B moved a 4-bit model's prefill by **1.17, 1.81 and 1.89
  times** at 30, 262 and 1,053 prompt tokens, with identical generated token
  ids and decode unchanged. The route covers affine 4-bit and affine
  **8-bit** at groups 32, 64 and 128, so our 8-bit dense and attention
  layers reach it. Read the figures with their caveat: a 0.5B model on a
  base M1 under a development ICD, not an M1 Max on the shipped driver.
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

Getting that right does not make the ceiling generous, and it is easy to
over-read this paragraph. The knob beside it, `aurora.client_mem_limit_pct`,
**does** refuse, and the driver's source says so in the same breath:
`mem_limit_pct` "sets only where idle reclaim and eviction start: it never
refuses an allocation", while the per-client limit "is the opt-in per-client
limit, which does". So the right correction to the 47.08 GiB figure is not
that nothing refuses. It is that the refusal comes from a different knob, at
a lower number.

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

**Two of those do enforce, and an earlier draft of this section said nothing
did.** Mesa's heap is not advisory. Honeykrisp sizes it at 50% of `MemTotal`
and fails every allocation past it, which omarchy-mlx records directly: on a
62 GB M1 Max the stock 31.18 GiB heap "rejects Qwen3-32B-8bit's 34.8 GB of
weights outright" (`docs/install-omarchy.md:221-225`). An MLX process raises
its own heap to `max(50% of MemTotal, MemTotal - 16 GiB)`, rounds down to
1 MiB, then clamps the result twice. Once to 62 GiB, for the per-process GPU
virtual-address window. Once to the kernel's per-client limit, which it reads
from `/sys/class/drm/renderD*/device/gpu_memory` before Vulkan loads
(`install-omarchy.md:226-229` and `:244-251`). `VK_EXT_memory_budget` is off
on this chip, gated on `agx_chip_has_memory_budget`, which excludes
`AGX_CHIP_G13X` (`hk_pd_aurora.c:345`, `agx_chip.h:1792-1797`), so nothing
reports a budget to the allocator. The refusal comes from the heap and from
the per-client limit instead.

`MemTotal` on this machine class is **62.4 GiB**, published twice. A 16-inch
M1 Max at 62.4 GiB in
[omacom/omarchy-local-ai#239](https://github.com/omacom/omarchy-local-ai/pull/239),
and `MemTotal 65397232 kB`, which is 62.36 GiB, in omarchy-mlx's
`receipts/2026-10-06-hk-sysmem-default`. Stage 1 still reads it on the box.
So the hard ceilings that are always on come out at about **31.2 GiB per
client** (50%) and about **41.8 GiB device-wide** (67%), both only for memory
that idle reclaim never releases. The driver's own module doc names the
condition that decides whether that qualifier bites. Where user VMs have no
idle reclaim, every user object counts as unreclaimable (`memacct.rs`). Two
published field reports show the per-client limit refusing with `ENOMEM`
while RAM is still free, so plan on it binding.

Measured peaks on this machine, from the two ledgers and the gate files
under the results home, as of 18:00 on 2026-12-11. Every speed-panel row
carries `--ctx-size 262144` and `--kv-quant 8`; the older gate rows record
neither, so for those the launch is read off the config rather than the row.
Each figure is the maximum over every row that records a GPU peak,
**grouped by the prefix cache the server actually built** rather than mixed:
`server.hot_cache_mb` on the row, not the flag, because a launch that passes
no `--prefix-cache-mem` gets a size the server picks. The row counts move
while the benchmark queue runs, so regenerate them rather than quoting them.

| Launch | Step | Rows | Peak GPU in use | Peak wired plus compressed |
|---|---|---|---|---|
| Inkling 8-bit packs, 8 GB prefix cache | speed panel | 27 | 40.1 GiB | 45.8 GiB |
| Inkling 8-bit packs, 8 GB prefix cache | `gates` | 2 | 40.3 GiB | 45.3 GiB |
| Inkling 8-bit packs, 16 GB prefix cache | speed panel | 122 | 42.8 GiB | 52.6 GiB |
| Inkling 8-bit packs, 16 GB prefix cache | `gates` | 11 | 49.5 GiB | 55.9 GiB |
| Qwen4-35B-A3B 8-bit, 8 GB prefix cache | speed panel | 58 | 49.2 GiB | 56.1 GiB |
| Qwen4-35B-A3B 8-bit, 8 GB prefix cache | `gates` | 6 | 50.8 GiB | 57.3 GiB |
| Qwen4-35B-A3B 8-bit, auto prefix cache | speed panel | 35 | 51.8 GiB | 56.9 GiB |

Four readings of that table need a label, and the labels matter more than
the figures. **"Inkling 8-bit packs" is plural on purpose:** 92 of the 122
rows at the 16 GB cache ran the uncensored pack, and the 40.3 GiB gate
maximum is the alternate pack rather than the one `serve.json` serves, whose
gate row reads 39.98. Taking the row label literally would give a 1.8 GiB
margin where the worst case over the packs we bench is 1.5. **The two
highest Qwen4 gate rows and the highest Qwen4 8 GB ledger rows are the r7
candidate build**, still in windows and not adopted; over the four gate runs
that are not r7 the maxima are **50.1 GiB and 55.6 GiB**, and that is the
figure the rest of this document plans against. Those four runs span three
server binaries, so it is "not the candidate" rather than "one build"; the
binary serving today has one Qwen4 gate run, at 49.0 and 54.3. **The 51.8
GiB row ran the auto prefix cache**, so read it as the envelope over
anything in the ledger rather than as production's worst case. And the 8 GB
Inkling rows are the launch served today, which is why their gate peaks sit
9.2 GiB below the 16 GB gate rows.

Every figure in that table is **GPU in use**, and the thresholds below are
compared against it rather than against wired plus compressed. That is
deliberate: `UNRECLAIMABLE_PCT` bounds allocations the GPU driver tracks,
which is what `gpu_memory` reports, while wired plus compressed is a macOS
reading that also counts non-GPU wired pages and compressed anonymous
memory. If Stage 1 finds the kernel accounting closer to the wider figure,
every margin below shrinks by about 5 GiB and Inkling's clearance goes with
it.

The packs themselves are **17.5 GiB** (Inkling 2 Mini 8-bit, 18.8 GB over 13
files) and **56.7 GiB** (Qwen4 8-bit, 60.8 GB) on disk, measured on this
machine on 2026-12-11 with the command below. Qwen4's recipe carries the
same pack size in `needs.disk_gb`. The resident weight total is a different
and smaller quantity: the server reports 18.09 GB for Inkling's shards and
39.06 GB for Qwen4's, which is what a Linux process would have to map.

```sh
du -sk ~/.mlx-serve/models/local/Inkling-2-Mini-8bit \
	~/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit \
	| awk '{printf "%.1f GiB\t%s\n", $1/1048576, $2}'
```

For Inkling the pack is the smaller half of the peak and the KV cache and
prefix cache make up the rest: 16.85 GiB resident against a 40.3 GiB peak.
For Qwen4 the arithmetic runs the other way, and the gap is large enough
that sizing anything off the pack would be wrong. **Only 36.4 GiB of the
pack's 56.64 GiB of tensors is ever resident**, the remaining 0.02 GiB on
disk being the tokenizer and the config files. Reading each shard's
`safetensors` header and grouping the 2,674 tensors by name gives 54.96 GiB
of language model, 0.85 GiB of MTP head and 0.83 GiB of vision tower,
because the pack is a multimodal checkpoint
(`Qwen4MoeForConditionalGeneration`, a 27-layer `vision_tower`, and
`language_model_only: false` in its config).

Inkling pins down what the resident figure counts. Its four model shards sum
to 18,094,487,957 bytes, and `switch.served.bytes_resident` is that number
exactly, so the figure is every shard tensor the server mapped, Inkling's
own vision tensors included, with only the separate MTP file left out. Apply
that accounting to Qwen4 and its twelve non-MTP shards, 55.79 GiB, should be
resident where 36.37 is: **19.4 GiB unexplained**. Nor is the MTP head the
missing piece, as an earlier reading of this gap supposed, because Qwen4's
gate rows record `switch.served.mtp_loaded: true` where Inkling's record
false. The residue is on
[the unmeasured list](#open-questions-and-the-unmeasured-list). Until it is
explained, size the Linux process from the resident figure, 36.4 GiB, and
treat the 56.7 GiB pack as a disk requirement only.

The macOS peaks matter in one direction. On macOS the system can drop clean
file-backed pages, and on the Asahi stack the GPU's backing is pinned and
cannot be dropped. So read every macOS peak in this document as a **floor**
for the Linux figure rather than an estimate of it (inferred).

Put those peaks against the ceilings and the picture is sharp. Each model
wants more GPU memory than the per-client unreclaimable ceiling of about
31.2 GiB. Inkling at production's 8 GB prefix cache, 40.3 GiB, sits under
the device-wide 41.8 GiB and over the per-client 31.2 GiB. Qwen4's 50.1 GiB
is over both.

So whether Inkling serves at all on Linux turns on one unmeasured fact,
which allocation path MLX's buffers take. The driver has two,
`admit` (bounded by those percentages) and `admit_reclaimable` (bounded by
nothing at the defaults), and the call sites that choose between them are
not in the sources read for this plan. Answering that is the first Stage 0
item, because it decides everything after it.

### What one process actually gets, and what lifts it

The driver's percentages are not the whole story. Three published numbers
from this machine class set the arithmetic, and an earlier draft of this
document misread two of them.

| Fact | Consequence |
|---|---|
| Honeykrisp's default Vulkan heap is **50% of `MemTotal`**, and it fails every allocation past it | about **31.2 GiB** here. That is what a stock install gives a process, and it is below both of our packs' measured peaks |
| An MLX process raises its own heap to `max(50% of MemTotal, MemTotal - 16 GiB)`, clamped to 62 GiB for the GPU virtual-address window and clamped again to the kernel's per-client limit | about **46.4 GiB** from the formula, but **31.2 GiB** in practice, because the per-client default is 50% of RAM and the driver refuses past it |
| Host-RAM PLE offload cut GPU memory for Qwen4-35B-A3B on this exact machine class from **over 33 GB to 21.7 GB** | a real lever that does not exist on our macOS side, and the single largest memory saving available on Linux |

**Two figures an earlier draft treated as ceilings are not ceilings.** The
"90% of memory, so roughly 57 GB" pair comes from a published method page,
and the backend's own documentation contradicts it. The default is 50%, not
90%, and `HK_SYSMEM` is one of two things needed to lift it rather than a
convenience. The "about 60 GB that one Vulkan process maps" is not a measured
map at all. It is
[omacom/omarchy-local-ai#230](https://github.com/omacom/omarchy-local-ai/pull/230)'s
fallback constant for older kernels that have no `gpu_memory` sysfs node,
"capped at 60 GiB to stay inside AGX VA limits when injecting `HK_SYSMEM`",
and it was used on a 96 GB machine. The real figure is the per-process GPU
virtual-address window of about **64 GiB**, measured at 63 GiB committed
before a mapping failed, which is why the heap clamps to 62 GiB.

**Raising the budget takes two separate changes, and either one alone does
nothing.** `aurora.client_mem_limit_pct` on the kernel command line, because
the per-client limit is a boot parameter. And `HK_SYSMEM` in bytes, or a
`drirc` `heap_memory_percent`, for the Mesa heap. A tester on
[#49](https://github.com/omacom/omarchy-local-ai/pull/49) hit exactly that on
a 32 GB machine: `aurora.mem_limit_pct=75` alone left each process at 50%,
and only adding `aurora.client_mem_limit_pct` and `HK_SYSMEM` let the model
run. With both set the practical ceiling is about **62 GiB**.

The author's fit page is weaker evidence than an earlier draft made it. A 27B
dense model at 8-bit is listed as fitting to about 190,000 tokens and in
MXFP8 to about 207,000, but the page defines those as budget-calculator
output, "weights + KV cache + workspace, from the same budget code the serve
CLI uses", on models tagged untested, which it defines as "a memory fit but
no qualified generation run yet". Its M1 Max section reads "No published
numbers for this chip yet". The directly comparable row runs the other way:
an 8-bit 35B-A3B reads **"Too big"** on MLX and Omarchy Linux on this machine
class, against "Fits, full 262k context" on macOS.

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

So the Linux question is not whether two packs fit. It is whether **one** pack
fits, with its KV cache and its prefix cache, inside the per-process budget.
Four thresholds matter, and which one applies is a configuration choice
rather than a property of the machine. Every row below is at 262,144 tokens
with 8-bit KV.

| Loaded model, as served | Peak GPU in use | Stock, 31.2 GiB | Device-wide 67%, 41.8 GiB | Per-client raised, 46.4 GiB | Both knobs set, 62 GiB |
|---|---|---|---|---|---|
| Inkling 2 Mini 8-bit, 8 GB prefix cache, speed panel | 40.1 GiB | over by 8.9 | **1.7 under** | 6.3 under | 21.9 under |
| Inkling 2 Mini 8-bit, 8 GB prefix cache, `gates` | 40.3 GiB | over by 9.1 | **1.5 under** | 6.1 under | 21.7 under |
| Inkling 2 Mini 8-bit, 16 GB prefix cache, speed panel | 42.8 GiB | over by 11.6 | over by 1.0 | 3.6 under | 19.2 under |
| Inkling 2 Mini 8-bit, 16 GB prefix cache, `gates` | 49.5 GiB | over by 18.3 | over by 7.7 | over by 3.1 | 12.5 under |
| Qwen4-35B-A3B 8-bit, 8 GB prefix cache, `gates`, not the r7 candidate | 50.1 GiB | over by 18.9 | over by 8.3 | over by 3.7 | 11.9 under |
| Qwen4-35B-A3B 8-bit, envelope over any launch in the ledger | 51.8 GiB | over by 20.6 | over by 10.0 | over by 5.4 | 10.2 under |

Read down the columns and the finding is sharp.

**Nothing we serve runs on a stock Omarchy install.** Not one launch, not
even Inkling at production's prefix cache, fits the 31.2 GiB a default heap
gives. That is the most important memory fact in this plan, and it replaces
both the old "both models cannot fit" claim and the interim reading that said
both fit with room to spare.

**With both knobs set, every launch fits, one model at a time, with 10 GiB or
more spare.** So the memory problem is configuration, not capacity. A Linux
install needs `aurora.client_mem_limit_pct` on the kernel command line and
`HK_SYSMEM` in bytes, and with those the 62 GiB practical ceiling clears our
worst recorded step by 10.2 GiB.

**The threshold in between is the one to watch, because it is not a knob.**
The device-wide 67% unreclaimable ceiling, 41.8 GiB, binds wherever user VMs
have no idle reclaim, and in that case only Inkling at production's 8 GB
prefix cache clears it, by 1.7 GiB on the speed panel and 1.5 GiB on the
gates. That margin is thin enough to be a design constraint rather than a
comfort: the same model at the 16 GB prefix cache we used to serve is over
the line by 1.0 GiB, so production's move to 8 GB is what puts Inkling
inside this ceiling at all. So Stage 1 reads whether `IDLE_VM_RECLAIM` is
present before anything above is safe to rely on. If it is absent, Qwen4
does not serve on this machine at 8-bit whatever else is set.

Two caveats on the peaks themselves. They are macOS figures, and macOS can
drop clean file-backed pages where Linux pins its GPU backing, so each is a
floor for the Linux number rather than an estimate of it. And the author's own
fit page puts an 8-bit 35B-A3B at "Too big" on this machine class. That is
budget-calculator output rather than a run, but it points the same way as the
41.8 GiB column.

PLE offload is the largest lever and it now matters more rather than less. It
cut Qwen4's GPU memory from over 33 GB to 21.7 GB on this machine class,
which would bring Qwen4 under the device-wide ceiling with room to spare, and
[the format strategy](#model-format-strategy) says what a smaller pack costs
in work and in accuracy.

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
to find another 50 GiB inside a map that still holds the first model's, and
the 62 GiB practical ceiling has room for exactly one of our packs.
Fragmentation inside the map can fail a switch even when the totals look
fine. A retained pool is also
charged to `RssShmem`, which is what makes it the memory-accounting problem
the next paragraph describes.

Testing that is cheap, and it splits across two stages because the server
unloads a pack only when a request names a different one. So the test needs
two packs, and Stage 1 has one model. Run it in Stage 1 on two Inkling packs,
which measures whether an unload returns memory at all. Repeat it in Stage 2
with Qwen4 in the loop, which is the case that has to free 50 GiB and then
allocate 50 GiB inside a 62 GiB ceiling.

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
Every figure is the median over the unflagged rows **at the launch served
today**: 262,144 context, 8-bit KV, an 8 GB prefix cache, every pack served
at that launch, as of 2026-12-11. One stated method for both models, because
an earlier draft of this table mixed two: Inkling's figures came from 22
rows named `control`, which all ran a different pack at a 16 GB prefix cache
on builds back to 2026-11-28, while Qwen4's came from its whole ledger. That
understated Inkling's prefill by 16%.

| Model | Metric | Rows | Median | Best row |
|---|---|---|---|---|
| Inkling 2 Mini 8-bit | `greedy` decode, tok/s | 27 | 54.9 | 58.5 |
| Inkling 2 Mini 8-bit | `thinkdef` decode, tok/s | 27 | 57.4 | 59.2 |
| Inkling 2 Mini 8-bit | `p3k` prefill, tok/s | 27 | 552 | 563 |
| Inkling 2 Mini 8-bit | `p30k` prefill, tok/s | 27 | 481 | 490 |
| Qwen4-35B-A3B 8-bit | `greedy` decode, tok/s | 29 | 60.4 | 70.4 |
| Qwen4-35B-A3B 8-bit | `thinkdef` decode, tok/s | 31 | 57.4 | 68.8 |
| Qwen4-35B-A3B 8-bit | `p3k` prefill, tok/s | 33 | 718 | 727 |
| Qwen4-35B-A3B 8-bit | `p30k` prefill, tok/s | 33 | 555 | 571 |

Three readings of that table need a label. **The best rows are mostly not
the launch we serve.** Qwen4's 70.4 greedy and 68.8 thinkdef and Inkling's
59.2 thinkdef are all the r7 candidate build, which is still in windows; over
the rows on the binary `serve.json` pins, Qwen4's best greedy is 61.7 over 15
rows. Inkling's 58.5 greedy best is the alternate pack, and the best on the
pack `serve.json` serves is 58.2. **"Every pack" pools four packs where
`serve.json` lists two**, which is the direction production is moving rather
than what it serves today; over the served packs alone the Inkling medians
read 54.8 / 57.4 / 552 / 481 over 22 rows and Qwen4's 60.5 / 57.4 / 720 /
558. And Inkling's prefill medians put its first token at 38,473 tokens after
**80 s**, not the 93 s the old 415 median implied. The counts move while the
benchmark queue runs; these are as of 18:00 on 2026-12-11.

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
| Inkling-2-Mini-4bit, plain greedy | M1 Max 16-inch | omarchy-mlx plus patched mlx-lm | candidate arm 54.3 to 54.9 (18.200 to 18.428 ms a token), the other arm 52.7 to 54.5 | | 2026-12-10 | strong. 14 processes a prompt, the first six in the order d, e, m, m, e, d, 3 prompts, 3 rounds of 64 tokens each, medians with ranges, after cooling to 80 C. **966 dispatches a token on the candidate arm and 1,006 on the control**, which is why a single figure from this receipt is always one arm |
| Inkling-2-Mini-4bit, plain greedy | M1 Max 16-inch | omarchy-mlx, before the kernel work | 5.35 | 47.8 | 2026-12-01 | strong. Decode step median held within 1.7% over three prompts |
| Qwen4-35B-A3B-oQ4e, 4-bit group 64 | M1 Max 16-inch | omarchy-mlx | 21.12 then 22.63 | | 2026-12-06 | strong. Medians of interleaved arms, token-identical output, no faults |
| Qwen4-35B-A3B oQ4e-mtp, 4-bit | M1 Max 16-inch, 64 GB | omarchy-mlx plus mlx-lm on Borealis | **24.41** | | 2026-12-04 | measured, no repeat count or variance given. The **highest** published figure for this model on this chip, not the newest: the 2026-12-06 receipt above is newer and better controlled. Host-RAM PLE offload on the same run cut GPU memory from over 33 GB to 21.7 GB |
| Qwen4-35B-A3B-oQ4e, 4-bit | M1 Ultra | omarchy-mlx | 13.30 then 14.14 plain, 30.61 with unmerged patches | | 2026-12-05 | measured, different chip |
| Qwen3.6-35B-A3B, 4-bit MoE, 3B active | M1 Max | omarchy-mlx | 13.62 | 116.37 | 2026-10-10 | weak. The mean of two runs, started at load averages of 1.11 and 0.98 against a target below 0.5, and before the December kernel work |
| Qwen3-4B-Instruct-2507-4bit | M1 Max | mlx-serve on Vulkan against mlx-lm | 57.4 against 68.4, so 83.9% | 96.9 against 102.9 | 2026-10-07 | weak. One prompt, 64 tokens, no repeats. The control is good, the sampling is not |
| 7B 4-bit | M1 Max | mlx-serve at the Linux port | about 5.7 | | 2026-09-19 | the port's own baseline, before any kernel work. The oldest figure here and the most likely to be stale |
| Qwen4-35B-A3B UD-Q3_K_XL | M1 Max 64 GB | llama.cpp Vulkan | about 30 | 179 at 31.7K, first token after 177 s | 2026-12-09 | the fallback's floor, measured for this plan's purposes |
| Qwen4-35B-A3B-DS4 Q4K-Q8-PLE4 | M2 Max 96 GB | ds4 on Vulkan | 47.9 short, **44.5 at 31.7K** | 680 at 31.7K, first token after 46.6 s | 2026-12-08 | measured, different chip. ctx 65,536, peak GPU 25 GiB, vision on, taken inside a hardened container. The fastest published non-MLX Qwen4 path on Apple Silicon Linux |
| 2B to 9B, 4-bit, 17 matched pairs | M1 Max 16-inch | omarchy-mlx against macOS | geomean **53%** of macOS, range 48 to 57 | geomean **76%**, range 68 to 80 | 2026-11-06 | strong for its date. Medians of 3, same machines both sides. **Omarchy won 0 of the 17 decode pairs.** Nothing above 9B was measured, and see the two epochs below. **Source not located on 2026-12-11**, so do not build an argument on it until someone re-sources it |
| the same four 4-bit cells, with the PMP memory vote | M1 Max 16-inch | omarchy-mlx v0.7.36 | **+25 to +29%** over plain Linux | +7.5 to +11.5% | 2026-11-03 | strong for its date. 3 control and 2 treatment processes alternated, spread under 1%. Read roof 241.2 to 368.2 GB/s against macOS Metal's 361. **Superseded:** the project's own later A-B-A on `apple_pmp` reads +9.4 to +10.6% |
| the `apple_pmp` vote, on against off | M1 Max 16-inch | omarchy-mlx, Mesa `53ad9af196f5` | **+9.4 to +10.6%** | | December | strong, and the figure to plan against. 5 pairs, 25 runs, identical greedy SHA-256, verified in a three-boot A-B-A reversal. **Merged**, so December figures may already include it |
| Qwen3.8-35B-A3B-Distill Q4_K_M | M1 Max 16-inch, 64 GB | llama.cpp Vulkan | 31 at 8K, 24 at 32,768 | 231 at 8K, 196 at 32,768 | 2026-10-27 page | measured, and the page says most of its rows are over 30 days stale. This is the fallback's published figure, close to the 30 measured for this plan |
| Qwen3.6-35B-A3B, 4-bit | M2 Max 96 GB | omarchy-mlx | 21 at both 512 and 2048 | 222 and 229 | 2026-11-06 | measured, median of 3, different chip. The closest same-class 35B MoE datapoint |
| Qwen3.5-9B-4bit, long context | M1 Max 16-inch | omarchy-mlx | | first token after **223.95 s** at 16,383 tokens, 54.26 s at 4,095, 13.82 s at 1,023 | 2026-12-08 | measured, median of 3 rotated. The most important row in this table for us, and the worst |

**The two epochs, and why no single ratio is the answer.** The same chip
reads very differently three weeks apart. In early November a 2B 4-bit model
at 512 tokens measured **96 tok/s on Linux against 184 on macOS**, which is
52%. Three weeks later a 4B 4-bit model at the same context measured **98.51
against 104.53**, which is 94%, in the matched parity card. Nothing about the
hardware changed. Targeted kernel work happened. An earlier draft of this
section wrote those as "54 against 105" and "100.69 against 104.53"; the
first figure is not in any source I could find, and 100.69 is the candidate
arm of a Linux-only kernel A/B with no macOS arm at all.

So neither number is the prediction. The low end is what an **un-optimised**
model gets. Parity is what a model gets **after** someone has cut its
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
spent cutting it. Dated counts for Inkling: 1,181 on 2026-12-07 and 1,014 to
1,110 on 2026-12-09, neither of which I could trace to a receipt, then
**966 and 1,006 across the two arms of the 2026-12-10 receipt** and **966 on
both arms on 2026-12-11**. At 18 microseconds each, 966 dispatches is 17.4
ms a token, or 57 tok/s. The 966-dispatch arm's own 18 process medians run
18.200 to 18.428 ms, median 18.343, so the model is **about 5% low** against
the arm whose dispatches it counts. Two earlier drafts put the count at 1,094
to 1,142 with a 12% agreement, then at 1,006 with 2%, against a "18.27 to
18.54 ms" range that is in no receipt I could find; both were reading one arm
of a two-arm measurement.

**The constant does not hold across the trajectory, and that is the part
this plan has to be careful with.** At 1,418 dispatches a token on
2026-12-01 the same arithmetic predicts 25.5 ms and about 39 tok/s, and 19
to 20 was measured. So per-dispatch cost fell as well as dispatch count, and
dispatch count alone predicts decode **within one build's kernel generation,
not across them**.

That bounds what this says about a model we have not run. Linux decode
improves by cutting kernel launches per token, so it scales with a model's
kernel count rather than with how many bytes it reads, and a model whose
kernels have not been fused yet gets the un-optimised number whatever its
size. But the 2x miss in the middle of the trajectory means the ratio cannot
be carried to an unmeasured model as an estimate. It is a direction, not a
number.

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

Our macOS 8-bit greedy decode is 54.9 tok/s median and 58.5 at best.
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

Our own Inkling pack, by contrast, can be dropped onto Linux as it is. Its
routed experts are not affine 8-bit: they keep the release's own bytes,
NVFP4 in layers 0-19 and MXFP8 in layers 20-23, and only the dense and
attention weights are 8-bit affine
(`README.md:51` of the Inkling model repo). omarchy-mlx has dedicated gather
shaders for both formats and already dispatches them for Inkling decode, so
the scalar-kernel problem is Qwen4's, not Inkling's. That removes the pack
mismatch this section used to describe.

**Inkling decode for mlx-serve on Linux is unmeasured, and that is the
sentence this section used to get wrong.** Every strong Linux figure above
came from `mlx-lm` carrying omarchy-mlx's patch series, not from mlx-serve.
The 53.9 to 54.7 tok/s receipt names "mlx-lm 0.32.0 with the fix tree's patch
series", the 21.12 to 22.63 Qwen4 receipt names unpatched `mlx_lm`, and the
parity card runs mlx-lm on both sides. The Inkling dispatch cutting itself
lives in paired kernels and `patches/mlx-lm-inkling2-*.patch`. Meanwhile
mlx-serve on Vulkan runs generic MLX ops with no custom kernels
([ddalcu/mlx-serve#820](https://github.com/ddalcu/mlx-serve/pull/820)), and
the only two mlx-serve-on-Vulkan datapoints anywhere are 83.9% of mlx-lm on a
4B from one prompt, and 5.7 tok/s at the port. So the engine and the backend
have never been separated in published evidence. Stage 1 adds an arm that
runs patched mlx-lm on omarchy-mlx on the same pack, so our A/B measures the
backend rather than the engine.

One caveat on the figure this section used to lean on. The broad 2026-11-06
result, 17 matched pairs at a geomean 53% of macOS with Omarchy winning none,
is in the table above but **its source was not located on 2026-12-11**. Do
not build an argument on it until someone re-sources it.

Prefill is the more interesting half. Three of the four strong parity cells
have Linux prefill ahead of macOS, by 11% to 33%, and the fourth loses by
2.5%. Cooperative matrix is the likely reason, and omarchy-mlx measures its
quantized coopmat prefill kernels at 1.17 to 1.89 times on a base M1, but no
source attributes these particular cells to it (inferred).

### Qwen4-35B-A3B: a real number, and it is not close

Qwen4 at 4-bit has been measured on this exact chip, three times in a
fortnight. The figure to plan against is **22.63 tok/s**, from the
2026-12-06 receipt's interleaved ABBA arms with token-identical output, which
is both the newest reading and the best controlled. The 24.41 tok/s in the
model's 2026-12-04 day-zero write-up is higher but older, with no repeat
count or variance given, and an earlier draft of this document called it the
newest. Against our macOS 8-bit median of 60.4 tok/s, 22.63 is 0.37 times,
and against the 61.7 best row on the build we serve it is 0.37. The
llama.cpp Vulkan fallback, at about 30 tok/s measured for this plan and 31
published at 8K context, is still faster than the MLX path today.

For scale, the same author's closest same-class datapoint is a 35B-A3B at
4-bit on an M2 Max reaching 21 tok/s at both 512 and 2048 tokens of context,
so 24 on an M1 Max is in line with the family rather than an outlier either
way.

Our 8-bit pack is not the Linux pack, and it fails on both counts rather than
one. Its affine 8-bit experts miss the fast gather path, so they would run on
the scalar kernel. On memory it is 56.7 GiB on disk, only 36.4 GiB of
which is ever resident, and its gates peak at the launch we serve is 50.1
GiB. That clears the 62 GiB ceiling two configuration changes buy, and
clears nothing below it: it is over the 41.8 GiB device-wide unreclaimable
ceiling by **8.3 GiB**, 10.0 GiB at its worst recorded step, and that
ceiling is not a knob. The 4-bit pack that was measured is 35.22 GB on disk, which is
32.8 GiB, and nobody has published what it needs resident, so what a 4-bit
pack leaves for a 262,144-token KV cache is unmeasured. Qwen4's memory
question is therefore live at both widths, and
[the memory section](#one-model-is-resident-at-a-time-and-that-is-what-has-to-fit)
says which levers close it.

The llama.cpp fallback is also worse than it looks on Linux, and this is
easy to get wrong. The Linux graph does embed both engines: in the pinned
tree `build/linux.zig` sets `llama_engine = true` and `ds4_engine =
!windows`. What it links them against is the point. The link step expects
`lib/ds4-linux/libds4.so` and `lib/llama/lib/libllama.so`, built by
`scripts/build-ds4-linux.sh` and `scripts/fetch-llama.sh`, which are the
**CUDA** backends. There is no Vulkan llama.cpp inside mlx-serve, so neither
embedded engine runs on Apple Silicon Linux. Falling back to llama.cpp there
means a **second server process** with its own weights and its own memory,
on a machine that is already at its memory ceiling, and it gives up the
single-process design where one request's `model` field picks the model. The
fallback is not a flag. It is a different architecture.

So Qwen4 on Linux is a project, not a port. The honest expectation is 20 to
25 tok/s on the measured 4-bit path today, against 60 on macOS, with the
gap closing only as far as the kernel work closes it.

### Prefill, first token and long context

This is the largest gap in the evidence and it is the part our clients feel
most, because pi sends long prompts.

| Reading | macOS, measured here | Linux, published |
|---|---|---|
| Qwen4 prefill at 33,418 tokens | 555 tok/s median over 33 rows at the served launch, so a first token after about 60 s | llama.cpp Vulkan 179 tok/s, so 177 s. ds4 on an M2 Max 680 tok/s, so 46.6 s. No omarchy-mlx figure at any length |
| Inkling prefill at 38,473 tokens | 481 tok/s median over 26 rows at the served launch, so about 80 s | none |
| Qwen4 first token at full depth | **503.9 s at 257,025 tokens**, 510 tok/s, all three needles found | none |
| Inkling first token at full depth | **977.2 s at 253,822 tokens**, 260 tok/s, all three needles found | none |
| Anything above 100K tokens | the gates run the full 262,144 | nothing. The deepest published omarchy-mlx context is 32,768 |

omarchy-mlx says so itself: long-context admission "still needs measured
workspace and latency curves for each chip/runtime". So 262,144 tokens on
Linux is not slow or fast. It is untested.

**One published figure sets the scale.** On this machine class, a 4-bit 9B
model's first token arrived after **223.95 seconds at 16,383 tokens**,
median of three rotated runs, against 54.26 seconds at 4,095 and 13.82 at
1,023. A 4B dense model at 16,382 tokens took 71.16 seconds, an effective
prefill of 230 tok/s.

Read the shape of that curve rather than the single number. From 4,095 to
16,383 tokens the wait grew by 4.1 times for a 4 times longer prompt, which
is roughly linear and therefore survivable.

**The honest answer is a wide bound, and both of its ends have to be
stated**, because the two published arms disagree by three times. Extrapolate
the **4B dense** arm's 230 tok/s flat and a 262,144-token prompt is about 19
minutes. Extrapolate the **9B** arm, which is the row this document elsewhere
calls the worst and the most relevant to us, and 16,383 tokens in 223.95 s is
73 tok/s, so the same prompt is about **60 minutes**. Our own macOS production
takes **16.3 minutes** to first token for Inkling at 253,822 tokens and **8.4
minutes** for Qwen4 at 257,025 tokens, and scaling Inkling's measured 260
tok/s to 262,144 tokens gives 16.8 minutes. So Linux at full depth is
somewhere between **13% slower and 3.5 times slower** than this machine
already is.

That bound is what the evidence supports, and it is why neither verdict
belongs here. An earlier draft said long context "is not fast enough to be
used at all", which took the pessimistic end as settled and then compared it
against our 30K medians rather than depth for depth. The optimistic end is
not settled either: 19 minutes would be about 13% slower than macOS, which
would be usable, but it comes from a 3 GB 4-bit dense pack against our 18 and
39 GB resident, so it is comparing minutes rather than work. A newer receipt
on this exact chip class, 2026-12-10, times a 31,134-token prompt at 107.19 s
and a 14,999-token one at 36.22 s, about 290 and 414 tok/s including 64
decoded tokens, which sits at the fast end.

So the long-context question stays open on measurement. Stage 1 gates on time
to first token at 30K rather than on decode alone, and that gate is the only
thing that collapses a three-times bound into a number.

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
merged 2026-09-19) describes Linux as serving "MLX safetensors only", the
same set as the iOS build, and records the port's own baseline, about 5.7
tok/s on a 7B 4-bit model over 128 greedy tokens and 8 interleaved rounds.
Read that as history: there is no `macos_engines` build option in
`build.zig` or `build/` in the pinned tree, where the name survives only in a
comment describing the host project's own switch, and the current Linux graph
compiles both embedded engines against CUDA, as the previous section says.
Only the ANE offload really
becomes a stub (`src/ane_stub.c`). What follows is the change that matters
for drafting.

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

Name what we would actually lose, because the two models draft differently
and neither uses ds4. Inkling drafts through the MLX engine's DFlash and
DSpark path: the recipe pins `weights.draft` to
`incoai/Inkling-2-Mini-DFlash2`, the weights ship inside the pack as a 636
MB `mtp.safetensors`, the engine selects the path on the drafter's
`projector_type == "dspark"`, and 195 ledger rows report
`server.spec.modes ["dspark"]` with an acceptance mean around 0.80 and about
4.0 accepted tokens a round. Qwen4 drafts with its built-in MTP head plus
n-gram copy. The DFlash path arrives through `patches/inkling2-m1.patch`, so
for Inkling the open Linux question is not "is MTP on" but whether that path
exists in the build at all.

The consequence for this plan is bounded now that the macOS side is
measured. Drafting is worth about 1% of Qwen4's greedy figure and 1.86 times
its edit figure, and roughly nothing on Inkling's greedy, so a naive Linux
A/B overstates the loss only on the edit workload. Stage 1 still runs the
drafting-off arm at the served launch, because that is the one arm measured
on an older build and pack.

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
- The Linux unit is a `systemd` user service with `Restart=on-failure` and
  `RestartSec=30`, matching launchd's `KeepAlive: SuccessfulExit false` and
  `ThrottleInterval 30`: a crash restarts it, a clean stop does not.
  `Restart=always` would not match, because it also restarts a clean exit.
  Plus a `.timer` unit every 60 s for the health check that
  `serve/config/mlx-serve-health.sh` does today.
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

- **The engine patches apply, and then do nothing.** `engine.patches` pins
  each patch by SHA-256 against one commit, and a checkout of that commit is
  the same tree on both platforms, Metal sources included, so the patches
  apply on Linux exactly as on macOS. What they patch is the point.
  `patches/inkling2-m1.patch` touches 26 files, of which **16 are `.metal`
  kernels** (`qkv_ink2` and its verify and merge variants, `relattn`,
  `relsplit`, `nvfp4_prefill`, `nvfp4_plan`, `gate`, `router`, the `downs`
  and `ups` family), plus the DFlash 2 drafting path in `dflash2.zig`,
  `draft.zig` and `dspark.zig`.
  `patches/inkling2-m1-speed.patch` adds one more kernel header and re-tunes
  one of the sixteen. Since
  [#820](https://github.com/ddalcu/mlx-serve/pull/820) made the custom Metal
  kernels Metal-only, the Linux arm would run Inkling **without the kernels
  every macOS Inkling figure in this document depends on**. So the Linux
  `target` needs its own patch list for that reason, not because a hunk would
  fail, and that is a second reason `target` belongs in the recipe and not in
  `serve.json`.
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
2B/4B/8B". On #49 he also named the model, which an earlier draft of this
document denied: "we'd like to target current strong recipes (e.g., Inkling 2
Mini / 35B-class MoE like Qwen3.6 / Gemma 4, sized cleanly for 32/64/96+ GB
Apple Silicon) with warm measurements".

Read against our situation, three of those asks are things this plan has to
produce anyway: a measured 35B-class recipe, a driver that is provably not
falling back to software, and detection that names the driver correctly.

**The fourth ask runs against us, and it is the one to plan around.** In the
same #115 comment he asked contributors to "drop the unslimmed
`images/omarchy-mlx/Containerfile` (as noted on #49, MLX has no Vulkan
backend on Linux anyway)". The author then closed #115 in favour of a slim
llama.cpp image, writing that the MLX one "had no Vulkan backend on Linux
anyway". omarchy-mlx disproves that premise, but nobody has shown it upstream
with a GPU-verified measurement. So an MLX runtime is the one thing upstream
has explicitly turned away, and contributing one means overturning that
objection first.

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
three places where we are already ahead and should not regress while
fixing the rest.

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
| Key at rest | mode 600 in a 700 directory, re-applied on every run so a loosened mode heals | file mode 600, re-applied by `install.sh` on every install and asserted by `verify.sh`. The directory is neither created at 700 nor checked: `install.sh` runs a bare `mkdir -p` under the ambient umask, and the `umask 077` subshell two lines later covers only the key write | gap, narrower than it looks. The file mode already heals on every install; the directory's mode is incidental, and on this machine it is 700 only because its parent chain was already private |
| Key out of the process list | delivered as a container secret, never in a unit | read from the file by the job's shell, never in the plist or argv. Clients use `curl -K -` | parity |
| Key rotation, and one key for everything | no rotation anywhere, one key for every model and every paired peer | the same | **equal gap,** and ours is reachable from the whole tailnet rather than one machine's loopback |
| Remote reach | `tailscale serve`, path-scoped to one recipe | `tailscale serve`, tailnet-only, but proxying `/` | **gap.** Ours exposes every route a future build adds |
| SSH | keys only, but rate-limited on every network the machine is on | keys only **and** tailnet-only, both confirmed against `sshd -T` | **we are ahead** |
| Argument allowlist | each runtime declares `reserved`, and the dangerous surface is named flag by flag | `OWNED` is nine flags, and **any other flag is accepted** | **gap, and concrete** |
| Environment allowlist | reserved names include environment variables | production runs `env: none`, so no recipe environment reaches the server, and `per-model` mode allowlists exactly the two MLX buffer-limit variables, range-checks them and errors on any other key. Only the unused `process` mode passes a recipe's whole environment through | narrow gap: remove or restrict `process` mode |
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
non-loopback clients. Or `--lan-discover`, `--cache-transfer`, `--metrics`,
`--skip-mem-preflight`, `--config-overrides`, `--hf-overrides` or the
`--dist` family. All nine exist in the pinned v26.12.2, none is anything we
serve, and two of them undo the loopback design using the port the service is
supposed to own.

Two limits on how wide that surface really is. An unrecognised flag already
stops the start rather than passing through: `src/main.zig` ends its argument
loop by logging `unrecognized argument` and exiting 1, with a comment saying
the silent drop was the bug being fixed. So the surface is the flags the
pinned engine does accept, not every flag a recipe might name. And `--recall`,
whose own help says in capitals that the record stores every prompt and reply,
is **not in the pinned engine at all**: it is on upstream main after v26.12.2,
which means it arrives with the next engine bump. That is an argument for
landing the deny-list before the bump rather than after it.

`--prefix-cache-disk` is a separate case and the split has to get it right.
It is a candidate under test, because
[a model switch drops the prefix cache](#what-a-switch-costs-and-what-linux-has-to-prove-about-it),
so it belongs with the flags the service sets rather than with the flags a
recipe may never set.

Split `OWNED` into flags the service sets and flags a recipe may never set,
and carry `--recall` on the deny-list before the engine bump brings it. On
the environment side the allowlist already exists: `per-model` mode permits
exactly the two per-model buffer-limit variables and range-checks them, and
production runs `env: none`. What is left is to remove or restrict the unused
`process` mode, which is the only one that passes a recipe's whole
environment through.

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

### Containment on Linux collides with the driver pin, and the cost is unmeasured

Running mlx-serve in a container on Linux sounds like the obvious win. The
cost is the driver pin rather than throughput, and an earlier draft of this
section attached a throughput number to it that does not exist.

The Vulkan driver inside the image has to match the host, because
[the driver pin](#building-from-the-recipe-pins) is a correctness requirement
and not packaging taste. There are two ways to satisfy that and the engine's
own pull requests have tried both. #49 and #230 bind-mount the host's ICD
files, `drirc` and the driver shared object with its whole library closure,
which works and gives up most of the isolation the container was for. #239
instead carries Mesa's AGX driver in the image, which keeps the isolation.
**Neither has been measured against the other.**

#239's numbers are not a containment cost. They are a dense Qwen3.8 27B on
llama.cpp on an M2 Max 96 GB with the image's older `vulkan-asahi 26.2.2`,
measured 2026-11-11 at 7.58 and 6.27 tok/s decode, with the context capped at
8,192 because a 32,768-token prompt faults that driver. Different model,
different engine, different chip, different driver epoch, and no A/B against
a mounted driver anywhere in the pull request.

The mounted-driver route, by contrast, has a published full-speed result
**inside a hardened container**: #230 measured 44.5 to 47.9 tok/s decode and
679.9 tok/s prefill at 31.7K, at 65,536 context and with vision, under
`--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges`
and one render node.

So containment is unmeasured rather than settled against, and the open cost
is the driver-pin coupling a bind-mount creates. Take the unit-level
protections now, since they cost nothing and work with or without a
container, and keep the container as a Stage 3 candidate to measure rather
than a closed question.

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
gather kernel, is wrong in a way that changes the plan, and an earlier draft
of this section then got the width wrong in the other direction. The fast
affine gather path is not 4-bit only. At the routed-MoE decode shape it
covers affine **2-bit, 3-bit, 4-bit and 5-bit**, each with its own kernel and
layout conditions: transposed packed weights, biases present, K a multiple of
32, and N divisible by 8 for the multi-output forms
(`docs/compatibility.md:276-283`). The 5-bit route is the `oQ5e`
routed-expert layout, and several of its measurements are on an M5 Max rather
than this chip. What has no fast gather path is **affine 8-bit**, and the
scalar kernel stays "for every other layout (f32, 8-bit, groups 32 and 128,
non-transposed)".

Floating-point eight bits is a different matter. MXFP8 has its own dedicated
shader, `gather_qmm_mxfp8_w4.comp`, bit-exact with the floating-point word
path, and NVFP4 and MXFP4 have theirs.

**That matters because only one of our two packs is affine 8-bit.** Inkling 2
Mini's routed experts keep the release's own bytes, NVFP4 in layers 0-19 and
MXFP8 in layers 20-23, and only its dense and attention weights are 8-bit
affine. omarchy-mlx has gather shaders for both formats and its receipts show
Inkling decode dispatching them (`GatherQmmNvfp4*`, `GatherQmmMxfp8*`). So
Inkling already serves the original numerics on a format with a fast path,
which is the best available result against our accuracy reference, and it
needs no converter. Our Qwen4 pack is affine 8-bit at group 64
(`scripts/convert.py` quantizes at `BITS, GROUP = 8, 64`), so its experts are
the ones that fall to the scalar kernel.

One open question survives for Inkling, and it is narrower than the old one.
mlx-serve on Vulkan runs generic MLX ops with no custom kernels, so whether
omarchy-mlx's `GatherQmmNvfp4*` and `GatherQmmMxfp8*` routes are reached from
mlx-serve's graph at all is unchecked. mlx-serve already loads and serves
these experts on Metal in production, so the loading question is answered.

### Eight bits costs less than it looks, and the reason matters

The intuitive arithmetic says 8-bit doubles the weight bytes a token reads,
so halve the tok/s. On this backend that is probably wrong, and the
published numbers say why.

Qwen4-35B-A3B activates about 3B parameters a token. At four bits that is
roughly 1.7 GB read per token, and at the Linux read roof of 241 GB/s the
bandwidth ceiling is near 140 tok/s. The measured figure is 22.63. So the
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

It also explains why the PMP memory vote helps at all. It works on the memory
path and the fabric's operating point rather than the clock, with the GPU's
power state unchanged, on a workload that is not bandwidth-bound. The size of
the gain depends on which measurement you take, and
[the Linux measurements table](#what-has-been-measured-on-linux) carries both
the 2026-11-03 reading of +25 to 29% and the project's later A-B-A reading of
+9.4 to 10.6%.

### Two problems, two different answers

| Problem | Fixed by | Not fixed by |
|---|---|---|
| Qwen4's experts fall to the scalar kernel | MXFP8 experts, which keep eight bits a weight and get a fast shader | staying on affine 8-bit |
| Qwen4's gates peak at the served launch is 8.3 GiB over the device-wide 41.8 GiB unreclaimable ceiling, which no knob raises, and 10.0 GiB over at its worst recorded step | PLE offload, which cut it from over 33 GB to 21.7 GB, or a four-bit expert format, which halves the expert weights | MXFP8, which is the same size, and `HK_SYSMEM`, which does not move a kernel ceiling |

So MXFP8 buys speed at the same size, and a four-bit format buys speed and
memory. Which to try first depends on one Stage 1 reading. If `IDLE_VM_RECLAIM`
is present, the device-wide ceiling does not bind, Qwen4 8-bit fits the 62 GiB
configured ceiling, and MXFP8 is the right first move: it attacks the named
limiter, keeps eight bits a weight, and is the only Qwen4 route that can pass
a numerics-only band. If it is absent, memory is binding and MXFP8 alone
cannot fix it, so the first move is PLE offload, with a four-bit expert format
behind it. Either re-quantization has to hit the fast path's exact layout
rather than merely be the right width.

Formats, in the order worth trying:

| Pack | Why | Cost |
|---|---|---|
| Inkling as we already serve it, NVFP4 and MXFP8 experts | both formats have fast gather shaders and the bytes are the release's own, so speed and the accuracy rule are satisfied at once | nothing. No new pack, no converter, no new KLD run |
| Qwen4 with MXFP8 experts | fixes the named limiter at eight bits a weight, and it is the only Qwen4 candidate that can pass the accuracy rule as written | a new pack, and it adds no memory. No Linux number is published at this width |
| Qwen4 with PLE offload on the pack we have | the largest memory lever on Linux, measured at over 33 GB down to 21.7 GB, and it needs no re-quantization | no speed figure was published beside it, and it leaves the scalar gather path in place |
| Qwen4 with NVFP4, MXFP4 or affine 4-bit or 5-bit group-64 experts, attention and dense layers at 8-bit | fixes the kernel and the memory together, and four bits is the only width with a measured Linux decode figure for this model | a new pack, a new KLD run, a new noise series, and it fails a numerics-only band |
| Qwen4 8-bit unchanged | no work | the scalar gather path, and 8.3 GiB over the device-wide ceiling |

Mixed precision is the interesting cell either way. The kernel gap and most
of the size are both in the MoE expert weights, so keeping attention and the
dense layers at 8-bit holds most of the accuracy while moving the part that
is slow, and at four bits the part that is also large.

Nothing converts an MLX quantization to GGUF, so a pack is never shared
between the MLX path and the llama.cpp fallback. Each format is its own
pack, its own `launch_sha256` and its own noise series.

### The accuracy rule and the fast path pull against each other, for Qwen4 only

Put the last two sections together and a constraint appears that neither
shows alone. It applies to Qwen4 and not to Inkling, which is the correction
that matters here.

1. Affine 8-bit has no fast gather path, so our Qwen4 pack is slow on Linux.
2. Our accuracy rule is a **numerics-only** band. It asks whether a build
   reproduces the original weights to within the spread the numerics
   themselves cause.

A 4-bit pack cannot pass a numerics-only band, because 4-bit is a precision
change and not a numerics difference. So for Qwen4 the two rules exclude each
other. You can serve affine 8-bit and be slow, or serve 4-bit and fail the
accuracy rule as written.

**Inkling escapes this entirely.** Its experts are already NVFP4 and MXFP8,
both of which have fast gather shaders, and those bytes *are* the original
numerics. Both rules are satisfied at once, with no new pack and no converter.
An earlier draft of this document treated Inkling as an affine 8-bit pack and
so put it in the same bind as Qwen4. It is not.

So for Qwen4 there are three ways out, in this order:

| Way out | What it costs |
|---|---|
| MXFP8 experts, keeping eight bits a weight | a re-quantization to a format with a fast shader. It is the only Qwen4 route that can satisfy both rules at once, the way Inkling already does |
| Give a quantization change its own band, measured against the 8-bit pack rather than the original | an honest widening of the accuracy rule, with a written reason. It is a change to the rule, so it is the user's decision, not an agent's |
| Keep affine 8-bit on Linux and accept the scalar gather path | a speed result that makes the whole move pointless, and it still does not fit the device-wide ceiling |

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
| Keep the CPU quiet during a window, and keep `CPU_BUSY` a void flag | This matters more on Linux than on macOS. On this machine class a 4-bit 3B model that averaged 27 tok/s swung between **15 and 37 tok/s** across 124 legs with a parallel compile loading the CPU, and the author attributes the slow legs to CPU lock contention rather than heat: "neither run throttled thermally" at a 96.3 C die average. So the spread is a scheduling artefact, and our existing CPU slot discipline is the right answer rather than an inherited habit | the sampler keeps all three readings it keeps today, which are not one reading. `CPU_BUSY` stays a void flag, and its Linux equivalent is per-process CPU time from `/proc/PID/stat` for pids outside the harness, over the busiest 60 s against a 1.5-core bar. Machine-wide busy stays `/proc/stat`, as the row above says. Load average stays `/proc/loadavg` and stays what it is today: context on every row, and a bound on starting a run |

One dependency is easy to over-pin, and an earlier draft of this document
did. `liburing` matters only to omarchy-mlx's own streamed-expert server
(`ExpertStore` and `ExpertReader` in `serve/mlx_omarchy_ergo/stream.py`),
which picks the ring per file via `statfs`: network filesystems take the
ring, local block devices keep `pread`. The reason is measured, on this
machine class, and it runs against the ring: **5,966 MB/s for `pread` against
4,092 for the pooled ring on local NVMe, 31% slower**, with the ring winning
only 3.6% on a network share. And nothing in our serving path streams experts
at all, because mlx-serve holds each pack resident: 18.09 GB for Inkling,
39.06 GB for Qwen4, loaded in one switch leg. So `liburing` is not a recipe
dependency for us.

Two facts about getting the system onto the machine at all, both read
2026-12-11. There is no aarch64 installer image. Installation runs from a
macOS application, the same shape as Asahi's installer, and the packages
come from a pacman repository. The current packages are
`linux-aurora-7.3.0.aurora1-58` and a `mesa-aurora` built from a late-2026
Mesa snapshot, in `aurora-silicon/alarm-aurora`, release `testing-20261211.3`
published 2026-12-11. `mesa-aurora` and `vulkan-aurora` both ship in that
release at `1_27.0.0_devel.202612101351.bc0019eb63c-1`, so pin and hold the
two together.

## The roadmap

Every stage ends in a measurement that says go or no-go. A stage does not
start before the stage above it passes.

### Stage 0 needs no machine change

No new disk, no reboot, no risk to macOS production. Most of these items need
no GPU. The ones that do want GPU windows on this machine, so they queue
behind production work like any other study.

| Step | Gate |
|---|---|
| Add an arm64 Linux job to CI | `scripts/check.sh` passes on an arm64 Linux runner |
| Commit the platform inventory as a regenerable list, with a check that fails on a macOS call outside the platform module | the check fails on a planted call and passes on the tree |
| ~~Measure Inkling's `gates` peak at production's 8 GB prefix cache~~ **done** | measured twice. One pack peaks at **39.98 GiB** GPU in use and 45.09 GiB wired plus compressed, the second at 40.29 and 45.26, both at the served launch on the evidence of their configs. So the worst case is **40.3 GiB**, which clears the 41.8 GiB device-wide ceiling by 1.5 GiB, and Inkling is the model that can serve on Linux. Both peaks land on the 241,680-token needle rather than the deepest one, where the same runs read 38.4 GiB, so the worst case is not at maximum depth |
| Measure GPU memory against context size and prefix cache for both models, with the `kvmem` step | a budget table that says, per model, the largest context that fits a given ceiling |
| Read whether `IDLE_VM_RECLAIM` is present on the kernel we would pin | the driver counts every user object as unreclaimable where user VMs have no idle reclaim, so this decides whether the 41.8 GiB device-wide ceiling binds. It is the single most important Linux memory question and it is a source read, not a measurement |
| ~~Measure a macOS arm with speculative decoding off~~ **done, and drafting is worth less than the gap** | Qwen4 with MTP off on v26.12.2, two runs on 2026-12-06 with `spec.requests` 0 confirming nothing drafted, reads greedy **58.8** against **59.4** with MTP on the same build, pack and cache, thinkdef **57.1** against **56.8**, and edit **56.9** against **105.6**: about 1% on greedy, nothing on thinkdef, and **1.86 times** on the edit workload. Inkling's four `INKLING_NO_DRAFT=1` rows read 51.8 to 53.4 greedy against 51.5 to 53.8 drafted on the same builds, and at the served launch the server's own plain decode step is 18.55 ms, or **53.9 tok/s**, against a drafted median of 54.9. So the Linux decode gap is almost entirely the engine, and the edit workload is the one place a Linux A/B without drafting would mislead. Both arms carry a caveat: the Qwen4 arm ran the auto prefix cache and the non-served pack, and the Inkling rows are 2026-11-28 builds at 16 GB, so only the `plain_step_ms` figure is at the launch served today |
| ~~Check whether mlx-serve can load Inkling's native NVFP4 and MXFP8 weights~~ **answered, and the residual moves to Stage 1** | mlx-serve already loads and serves those experts on Metal in production, so loading is not the question. What is unknown needs Linux booted: whether omarchy-mlx's `GatherQmmNvfp4*` and `GatherQmmMxfp8*` routes are reached from mlx-serve's graph, which runs generic MLX ops with no custom kernels on Vulkan |
| Ask upstream two questions: is a fast affine 8-bit MoE gather path planned, and what does the measured Qwen4 4-bit pack need resident | answers, or a dated record that there are none |
| Close the flag and environment allowlist, fix the log's mode and cap, and add the new rows to `serve/verify.sh`, on macOS | every row of [the security checks](#what-the-checks-already-cover-and-what-to-add) passes on this machine. This is production hardening that stands on its own, so it is worth doing whether or not Linux ever happens. The allowlist is an hour and a lint |
| Measure whether Metal initialises under a `sandbox-exec` profile that denies outbound network | a yes or a no. It decides whether macOS can have an egress boundary at all, and it needs one model load and one completion |

The security row is the one item here that pays for itself immediately, and
it is narrower than an earlier draft claimed. A flag and environment
allowlist, a log that is not world-readable and does not grow without a cap,
and the new rows in `serve/verify.sh` all make today's macOS production
better, and they are the same requirements the Linux server would have to
meet. The key is **already** out of the process table: the job's
`ProgramArguments` run `/bin/sh -c` with a shell that reads the key from the
file into an environment variable and `exec`s, and the server gets
`--api-key-env` rather than `--api-key`. A server with no outbound route and
a dedicated service account are not in this row at all; this stage sets up
the measurement that decides whether either is possible.

**Stage 0 go/no-go.** At least one model, on its own, fits a ceiling we can
set, at the context and prefix cache we serve. One model is resident at a
time, so this is a per-model test and never a sum of the two. On today's
figures **Inkling passes and Qwen4 does not**: Inkling's worst gates peak of
40.3 GiB clears the 41.8 GiB device-wide ceiling by 1.5 GiB, while Qwen4's
50.1 GiB is 8.3 GiB over it and needs either PLE offload or
`IDLE_VM_RECLAIM` to be present. So Stage 1 is worth doing for Inkling,
and Qwen4's memory work moves to
[the format strategy](#model-format-strategy) before Stage 2.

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
| Measure `MemTotal`, read `client_limit` from `/sys/class/drm/renderD*/device/gpu_memory`, and check whether `IDLE_VM_RECLAIM` is present | every byte figure in the budget table is measured on the box, `refused` stays zero while the pack loads, and the kernel command line carries `aurora.client_mem_limit_pct` with `HK_SYSMEM` set in bytes |
| Build mlx-serve for Linux from the recipe pin | the binary serves the pack, `/v1/models` lists it, and a request answers |
| Choose the Linux Inkling pack, and write down why | one pack named, with its accuracy consequence stated. Our affine 8-bit pack has no fast gather path on Linux, and a 4-bit pack cannot pass a numerics-only band, so this choice is made before the A/B, not after it |
| Run the switch-cycle test on two Inkling packs: load one, switch to the other, switch back, 10 cycles | every `gpu_memory` and `RssShmem` reading returns to its first-load value for the same pack within a stated tolerance, `refused` stays zero, and the switch time does not grow across cycles. A reading that climbs cycle over cycle is the single-process design failing, and Stage 2 then repeats this with Qwen4 in the loop, which is the hard case |
| Time a switch in each direction, and check whether the prefix cache survives one | two figures, and a yes or no on the prefix cache with `--prefix-cache-disk` off and on. Two Inkling packs are not comparable with macOS's 8 s and 13.5 s, which are Inkling against Qwen4, so that comparison waits for Stage 2 |
| Measure noise on Linux | 5 clean runs over 2 windows for every metric the A/B judges. Without this `compare` returns no verdict, by design. For a sanity reference, the author's cleanest published series on this machine class holds **under 0.5% within-arm** across 10 alternating decode runs, so a Linux noise floor far above that means the harness or the machine is wrong, not the backend |
| Check which gather kernel Inkling's experts land on | the per-step kernel list names `GatherQmmNvfp4*` and `GatherQmmMxfp8*` rather than the scalar kernel. If mlx-serve's graph misses them, Inkling's Linux speed is the scalar number and the whole move needs rethinking |
| Run a patched-mlx-lm arm on the same pack | a decode figure for the backend without mlx-serve in the way, so the A/B separates the engine from the platform. Every published Linux figure is mlx-lm, so without this arm a loss cannot be attributed |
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

Qwen4 needs a fast gather kernel for speed, and it needs 8.3 GiB of memory
it does not have if the device-wide ceiling binds. Both halves are on the
critical path, which is the difference from Inkling. An upstream kernel, a
re-quantization to MXFP8 or a four-bit expert format, and PLE offload each
clear part of it, and only PLE offload and a four-bit format clear the memory
half.

Start from the measured facts rather than hope. Qwen4 4-bit on this chip is
22.63 tok/s at its newest and best-controlled reading, and the llama.cpp
Vulkan fallback is about 30. So the MLX path starts this stage **behind** its own
fallback, and the stage's job is to close a measured gap, not to port
something. One lever exists before any re-quantization, and it is smaller
than an earlier draft claimed. The PMP memory vote is **merged**, not
pending, and the project's own best-controlled measurement of it is +9.4 to
+10.6% rather than 25 to 29%. So 22.63 becomes about 24.9, which does not
reach the fallback's 30, and the December readings may already include it.
Host-RAM PLE offload is the other lever, worth a third of the resident
footprint, with no published speed figure beside it.

| Path | Gate |
|---|---|
| MXFP8 experts, 8 bits a weight with a fast shader | decode well clear of the llama.cpp fallback, KLD inside the Linux band, and the resident peak under the ceiling once a lever is applied. It adds no headroom, so it runs with PLE offload or a raised `HK_SYSMEM` rather than instead of them. Try this one first |
| NVFP4, MXFP4 or affine 4-bit at group 64, with attention and dense layers at 8-bit | KLD inside the Linux band, perplexity not worse, the gates pass, and the pack fits the ceiling with headroom. The re-quantization has to hit the fast path's exact layout, not merely be four bits |
| Upstream kernel work on this model's shapes | Inkling went from 5.35 to about 54 tok/s in nine days of dispatch-cutting. Whether the same is available for a 35B MoE is unknown, and it is upstream's call, not ours |
| The llama.cpp Vulkan fallback | measured on this machine, not quoted |
| ds4 on Vulkan (`ds4-vulkan-arm64`, omarchy-local-ai#230) | measured on this machine. At 44.5 to 47.9 tok/s decode and 680 tok/s prefill at 31.7K on an M2 Max, with vision at 65K context, it is the faster of the two non-MLX paths on paper, and its prefill beats our own macOS Qwen4 median. The floor the MLX path has to beat is the faster of these two on this chip, not llama.cpp alone |
| The switch-cycle test with Qwen4 in the loop, 10 cycles | the hard case for [the memory-return question](#what-a-switch-costs-and-what-linux-has-to-prove-about-it), since it frees about 50 GiB and allocates about 50 GiB inside a 62 GiB ceiling. The same gate as Stage 1, plus a switch time to set against macOS's 8 s and 13.5 s |

**Stage 2 go/no-go.** A Qwen4 pack that fits the ceiling, passes the
accuracy rule, beats the measured llama.cpp fallback on this machine, and
survives 10 switch cycles against Inkling with its memory returned each time.
If no path clears the fallback, the honest answer is to serve Qwen4 on
llama.cpp and Inkling on MLX, and to say so, rather than to call a 0.35
times result a port. Note what that costs: llama.cpp cannot be served
through mlx-serve on Linux, so it means two server processes sharing one
memory ceiling, and the single-endpoint design goes with it.

### Stage 3: the full qualification

The same six bars as macOS, on Linux, with the same steps. Nothing is
graded on a different scale because the platform is new. Size the
qualification for every pack that will be served: `serve.json` lists two
today, and a second pack for each model is already benched with its own noise
series, so plan for four accuracy and four noise series rather than two.

| Bar | Gate |
|---|---|
| Speed | both models' best configs measured, each against its own Linux noise series |
| Accuracy | KLD, top-1 agreement and perplexity inside the Linux band, for every pack served |
| Gates | the full served context, the needles, the long sessions and vision. The bench has no vision gate yet, so Stage 3 either builds one or records a manual check |
| Stability | the soak at its full request budget with no failed request, no GPU fault, no crash and no out-of-memory kill |
| Security | `serve/verify.sh` passes on Linux, including the six new checks and the `systemd` privilege restrictions. A machine that is not hardened is not production, whatever its tok/s |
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
| A second-machine confirmation of the merged PMP decode gain on t6001 | [aurora-silicon/linux#3401](https://github.com/aurora-silicon/linux/pull/3401), merged 2026-12-01 | the project measures it at +9 to 11% on this chip and we would re-measure it at our own packs' shapes. Low value, since it is merged and its author has already measured it. An earlier draft had this as an unmerged 25 to 29% win citing `#334`, which is a closed, superseded pull request in a different repository |
| An 8-bit MoE `gather_qmm` kernel | omarchy-mlx | it is the single gap between our Qwen4 pack and the Linux backend, and the project already has fast gather paths at other widths to model it on |
| A Vulkan job in mlx-serve's existing Linux CI lane | ddalcu/mlx-serve | `linux.yml` is there, but it is CUDA-only, runs as a compile-and-link gate on GPU-less runners, and covers neither the omarchy backend nor any runtime test. The Vulkan build can break in a merge and nobody finds out until someone builds it. A compile gate would cost nothing |
| A measured 35B-class Apple Silicon recipe, with driver detection | omacom/omarchy-local-ai, on the open Apple pull requests | three of the maintainer's four stated asks are things we produce anyway: accurate `aurora` detection, no silent CPU fallback, and agent-grade measured recipes. He named Inkling 2 Mini among the targets. The fourth ask is the obstacle: he asked for the MLX image to be dropped, on the stated belief that MLX has no Vulkan backend on Linux, so an MLX runtime has to re-argue that with a slim image and a GPU-verified measurement |
| The first published long-context and vision result for mlx-serve on Vulkan | wherever the project wants it | nobody has published either, and our gates produce both as a by-product |
| A note that a system Mesa upgrade silently replaces a pinned driver | omarchy-mlx or the Aurora packaging | it is a correctness problem, not a packaging preference, and #2111 shows what a silent driver difference costs |

One of these has a clearer shape than the rest, and it is worth stating why.
Omarchy's engine ships 37 recipes and 24 runtimes, counted from a full file
listing of the repository. **Five of the recipes are already Inkling 2
Mini**, across its gufo, llama.cpp, llama.cpp-CUDA, tensorfold and basalt
runtimes, and two more are Inkling 2 Small. **None of the 24 runtimes is
MLX**, and there is no MLX recipe of any kind. So the model is already a
first-class citizen there, and the engine is missing because it was declined
rather than merely absent. So the contribution is a runtime file plus one
recipe that follows a pattern the repository already carries five times,
preceded by the harder part: a slim accelerated image and a measurement that
proves GPU execution, which is what the maintainer asked for when he asked
for the MLX image to be dropped. `stable-audio-3-vulkan.toml` shows that a
Vulkan runtime is an accepted shape in the same directory, so the precedent
for the file itself is there.

That also sets the honest expectation. A recipe without the image would be
the sixth Inkling recipe that does not run on this hardware.

Nothing here is on the critical path. Each one is a thing we would build
anyway, offered upstream rather than kept.

## Open questions and the unmeasured list

The unmeasured list is the honest centre of this plan. Everything in it is
a thing the plan currently assumes.

| Unmeasured | Why it matters | Who can answer it, and when |
|---|---|---|
| The per-client `client_limit` and whether `IDLE_VM_RECLAIM` is present | `MemTotal` is published at 62.4 GiB for this machine class, so the ceilings derive from it, but whether the device-wide 67% unreclaimable ceiling binds depends on idle reclaim. It decides whether Qwen4 can serve at 8-bit at all | Stage 1, one sysfs read and one kernel-config check |
| Whether mlx-serve's graph reaches omarchy-mlx's NVFP4 and MXFP8 gather shaders | mlx-serve already loads and serves those experts on Metal, so loading is settled. On Vulkan it runs generic MLX ops with no custom kernels, so whether Inkling's experts land on the fast shaders or the scalar one is the question that decides Inkling's Linux speed | Stage 1, once a pack serves |
| What the measured Qwen4 4-bit pack needs resident | it is 35.22 GB on disk, which is 32.8 GiB, and no resident figure is published, so what it leaves for a 262,144-token KV cache is unknown. This is also the figure an earlier draft of this document misread as the 8-bit pack's weights | Stage 2 |
| Qwen4 at anything other than 4-bit on omarchy-mlx | 4-bit is measured, 21.12 to 24.41 tok/s across three readings. Nothing else is | Stage 2, or upstream |
| Prefill and time to first token on omarchy-mlx at 30K and above | no long-context figure is published for the MLX path on Linux at any length, and the project says its long-context admission curves are still unmeasured. Our clients send long prompts, so this matters as much as decode | Stage 1 |
| ~~What our macOS numbers owe to speculative decoding~~ | answered on macOS: about 1% of Qwen4's greedy figure, nothing on thinkdef, and 1.86 times on edit; roughly nothing on Inkling's greedy. What stays open is whether Inkling's DFlash 2 drafter runs on the Linux build at all, since the custom Metal kernels were made Metal-only and the DFlash path arrives through `patches/inkling2-m1.patch` | measured on macOS; the Linux half is Stage 1 |
| Vision on Linux | mlx-serve's Linux path has no published vision result, and `serve/serve.json` lists `image` input for both models today | Stage 3 |
| The numerics band on Linux | without it no Linux accuracy verdict means anything | Stage 1 |
| The cost of running headless | a headless server cannot be the user's Omarchy desktop. That is a trade this plan names but does not resolve | the user, not a measurement |
| Thermal behaviour under Linux | there is no `pmset -g therm` equivalent, so a thermally throttled run may not be identifiable as one | Stage 1, by recording the thermal zone |
| What the `joshuawarren.com` field notes say | the archive was not read in full, and it is where numbers sometimes appear first | a read of the archive, any time |
| Whether unloading a model returns its memory to the driver and to the process's map | one model is resident at a time, so repeated switches are the design rather than an edge case. If a freed pool is retained, the second switch has to find another 50 GiB inside a 62 GiB ceiling, and the single-process design does not survive the move | Stage 1 on two Inkling packs for the mechanism, Stage 2 with Qwen4 in the loop for the hard case, 10 cycles each |
| What a model switch costs on Linux | it is about 8 s into Qwen4 and 13.5 s into Inkling on macOS, the asymmetry is unexplained, and a client that alternates models pays it on every change | Stage 2, since the macOS figures are Inkling against Qwen4 |
| Whether the prefix-cache disk tier works on Linux | a switch drops Qwen4's prefix cache, which costs about 59 s of prefill at 33K, and `--prefix-cache-disk` is untested on either platform | Stage 1 beside the switch timing. Worth a macOS reading first |
| Why only 36.4 GiB of Qwen4's 56.7 GiB pack is ever resident | on Inkling, `bytes_resident` equals its non-MTP shard bytes exactly, vision tensors included, so Qwen4's twelve non-MTP shards of 55.79 GiB should be resident where 36.37 is, leaving **19.4 GiB** unexplained, and its gate rows record `mtp_loaded: true` so the MTP head is not the missing piece. Until it is, the Linux process has to be sized from the resident figure rather than the pack, and the macOS peak cannot be read as a floor with confidence | Stage 0, from the `kvmem` step against the pack's per-tensor list |
| What host-RAM PLE offload costs in speed | it cut Qwen4's GPU memory from over 33 GB to 21.7 GB on this machine class, which is the largest memory lever on Linux, and no speed figure was published beside it | Stage 2, an A/B with the offload on and off |
| Whether Inkling's published Linux decode is 19, 36 or 54 tok/s | three figures exist across ten days from the same author on the same chip, and he flags the middle one as a different stack epoch. It is the difference between parity and half | Stage 1 measures it ourselves, which is the only resolution |
| Whether Metal initialises under a `sandbox-exec` profile that denies outbound network | it decides whether macOS can have an egress boundary at all, which is the single most valuable control we do not have | one model load and one completion inside a profile, on an idle GPU |
| Whether mlx-serve's Metal path works from a LaunchDaemon | it decides whether a dedicated macOS service account is reachable. `install.sh` says the GPU comes from the login session, so the expected answer is no, and the value is in knowing rather than assuming | a load and one request from a daemon, one hour |

Two contradictions in the published evidence are also unresolved, and
[the performance section](#what-performance-to-expect) says what they are.
Until someone reconciles them, the only evidence this project should act on
is its own A/B on this machine.
