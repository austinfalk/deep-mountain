# Changelog

This archive preserves the standalone Inkling repository's release notes.
References to this repo, its pull requests and tags below refer to that
repository. Its GitHub releases were deleted on December 12, 2026.
The tags `r0` through `r5` remained there. The `r6` draft never shipped.
See [Deep Mountain releases](../../docs/releases.md) for later deployments.

## r6, drafted, never released

Code from PRs #82 and this entry's PR. No tag was ever cut for it, and
production moved past it. mlx-serve
26.12.2 with namp's patch carried onto it by this repo, since namp's last
rebase is onto 26.11.4, and this repo's patch on top in seven parts. At a
matched effort no speed change against r5 resolved at three runs a side
(pre-fix tools): r6 brings 26.12.2's upstream fixes
(among them #1350, #1400, #1450, #1434 and MLX 0.33), not speed. With
#1400, a request at effort `none` that declares no tools answers with no
reasoning.

- **Build:** `26.12.2-inkling2-m1-f41f9a73`, from mlx-serve `v26.12.2`
  (`c05df81c58d671a718e067b63ebba7e2d2f86f6d`), libllama b12774. It masks
  48 of the 60 special tokens from sampling, r5 47 (the start log's
  `[suppress]` line).
- **Patches:** `inkling2-m1.patch`, the part of namp's `de6fddb2` r6 keeps,
  carried onto 26.12.2, SHA-256
  `e891ecdfeb390ffd4fa8028990c577f2a7eab75b404dafeb029ef027e5edb24b`.
  `inkling2-m1-speed.patch`, seven parts (1, 2, 3, 4, 5, 7 and 8), SHA-256
  `ef22582bcd3bceb39d9b7cfebcd0d63433419a49c8568831f6e49cc11ab41a3b`. Parts
  6 and 9 are upstream's now. Every verify reads with namp's fused kernel,
  as on r5.
- **Model:** r5's pack and drafter. The pin bump converts the pack again.
  Upstream's converter changed only `config.json` since 26.11.4 (`9dbf1f1`:
  `vision_config` keeps two keys the plugin ignores), so the weights should
  match `config/model-pack.sha256`, which `1-install.sh` checks. The A/B ran
  on r5's converted pack; the new `config.json` is first served at install.
- **Install:** `1-install.sh` now resets the source tree's submodules before
  it updates them, since 26.11.4's build left mlx-c patched and 26.12.2
  moves it.
- **Flags:** r5's.
- **Speed:** window rg26122 (2026-12-06), 3 runs each of r6's code, PR
  #83's build (the lanes read for verifies of 6-8 rows) and r5, alternated,
  the low-effort workloads at `minimal`. r6 against r5 and against #83's
  build: no tok/s metric resolved a change (pre-fix tools; with #84's
  noise, edits +1.9% read KEEP at 3 v 3). Greedy decode 54.5-56.4 tok/s
  (r5 54.0-54.2), edits 371-374 chars/s (366-370), reasoning at the default
  effort 56.9-58.5 tok/s (55.2-57.2), prompt reading and the plain step
  equal, peak memory 46.4-46.7 GiB (46.2-46.4). The A/B is in
  [findings](docs/findings.md#mlx-serve-26122-with-namps-patch-carried).
- **#82's build, at a matched effort:** it read every verify with
  upstream's lanes read and was never installed. It decoded 2.6% faster
  than r5 and 13.1% faster after 36K, edited about 5.6% slower (paired
  0.944, as #82 inferred), and started a 3K follow-up 7.4% later. Its
  follow-ups 2.1-2.3 times sooner and 1.3 GiB less memory at effort `none`
  were #1400's, and its +19.4% after 71K there did not recur at `minimal`
  (+1.9%).
- **Quality:** gates passed (window gates26122g, 2026-12-06), needles to
  255K with every follow-up right; 0 out-of-script tokens in 30,312 there.
  In the race, one reasoning answer of g's three runs (row 219) held 3
  out-of-script characters, as one of r5's held 6. KLD 0.0092 short and
  0.0109 long from the release (2026-12-05), as r5. A one-hour soak of
  OpenCode- and pi-shaped load: 239 requests, none failed, no GPU fault
  report, 0 MiB swapped. Inkling uncensored pack: refusal rate not
  measured (dropped by the user, 2026-12-07).
  `verify.sh`: not yet run on the installed build.
- **Accepted trades:** against r5, none resolved (pre-fix tools); peak
  memory read 0.37 GiB higher between medians, with no noise row. #82's
  build was never installed; against it, see
  [findings](docs/findings.md#accepted-trades).
- **Known issues:** as r1. A request at effort `none` that declares no tools
  no longer reasons, by upstream's design.

## r5, 2026-12-01

Code from PR #70 (`205f8d2`), tagged on this entry's docs merge. r4 with a
ninth part in the speed patch, upstream's `8dfc612`
(`p.chat.thinking_default = .on`): a request that names no effort, as
OpenCode sends by default, thinks at the template's `high` (0.9). r4
rendered 0, the same prompt as `none`. Upstream's #1400 (`none` skips
reasoning) is not carried; it comes with the next mlx-serve release.

- **Build:** `26.11.4-inkling2-m1-0d116a86`, from mlx-serve `v26.11.4`
  (`45df50e9adf7975bf31ee198c7440ec511c6162e`).
- **Patches:** `inkling2-m1.patch` unchanged, SHA-256
  `21f06b14df4fa85a276bd4ff7ab7f138f83d6591ffdd80298fb0275371657ee9`.
  `inkling2-m1-speed.patch`, nine parts, SHA-256
  `bff8e7d4406837df44a5f368a96a63a57e32b065cf3fd32db2bf23421bb7c280`.
- **Model:** r4's pack and drafter.
- **Flags:** r4's.
- **Speed:** unchanged within noise. Window effdef1 (2026-12-01), 3 runs of
  the r5 code alternating with 3 of r4, with r4's baseline median in
  brackets: greedy 53.6-54.9 tok/s (54.8), sampled 52.8-53.7 (52.2),
  default effort 55.5-57.5 (58.0), edits 362.6-365.7 chars/s (360), four at
  once 81.3-87.7 (85.4), plain step 18.6-18.8 ms at three starts (18.8-18.9).
  Prompt reading at 12K and 38K read 6% lower, drift through the window in
  both arms. The A/B is in
  [findings](docs/findings.md#this-repos-patch).
- **Against stock** mlx-serve `v26.11.4`, no patches, serving the release
  (window stock1, 2026-12-01, 3 runs a side): greedy 54.5-55.3 tok/s against
  38.1-38.2 (+43%), edits 352-364 chars/s against 82-85 (4.4 times), four at
  once 70.7-87.7 against 42.6-43.4, follow-ups about 30% sooner. Stock does
  not draft on this model, and re-reads the prompt when a client switches
  between two long conversations (338-412 s against 0.9-1.0)
  ([production](docs/production.md#speed)).
- **Quality:** gates passed, needles to 255K with every follow-up right; 0
  out-of-script tokens in 30,236. KLD as r4, not rerun: the part changes only
  the prompt. `verify.sh` passed on the installed build, 0 failures.
- **Accepted trades:** a turn that names no effort reasons about twice as
  long, median 6,191 characters against 2,967 over 18 asks, with 15 against
  8 stopped at the token limit, so its answer starts later. The model runs
  as its template defines.
- **Known issues:** as r1. Effort `none` still reasons, until #1400.

## r4, 2026-12-01

Code from PR #64 (`23db489`), tagged on this entry's docs merge. r3 with an
eighth part in the speed patch: the fused verify reads at most 8 query rows
a launch, with the rest in further chunks of the same launch. Byte-identical
output.

- **Build:** `26.11.4-inkling2-m1-14c6f100`, from mlx-serve `v26.11.4`
  (`45df50e9adf7975bf31ee198c7440ec511c6162e`).
- **Patches:** `inkling2-m1.patch` unchanged, SHA-256
  `21f06b14df4fa85a276bd4ff7ab7f138f83d6591ffdd80298fb0275371657ee9`.
  `inkling2-m1-speed.patch`, eight parts, SHA-256
  `100603a9f395774a5a76f948891df9c1d2482f88aee2066a154471824639200c`.
- **Model:** r3's pack and drafter.
- **Flags:** r3's.
- **Speed:** whole-file edits 351-362 chars/s against r3's 323-337 in the
  same windows, +8.8%; +11.1% with one binary and the setting off and on.
  Rounds of 11-16 copied rows take 4.9-11.3 ms less. Greedy 53.8-55.8 tok/s,
  sampled 52.0-52.3, default effort 56.8-58.5 over 3 panels, unchanged within
  their noise. A sampled-decode loss flagged in the full panel did not repeat
  over 19 runs against 18. The A/B is in
  [findings](docs/findings.md#this-repos-patch).
- **Quality:** gates passed, needles to 255K; KLD 0.0092 short and 0.0109
  long from the release, as r3. `verify.sh` passed on the installed build.
- **Accepted trades:** none beyond r1's.
- **Known issues:** as r1. The out-of-script count found 0 in 24,864 tokens.

## r3, 2026-11-30

Code from PR #51 (`abd7420`), tagged on this entry's docs merge. r2 with a
seventh part in the speed patch: the experts' FP4 (E2M1) decode takes one
shift a field. Byte-identical output.

- **Build:** `26.11.4-inkling2-m1-5764fa8a`, from mlx-serve `v26.11.4`
  (`45df50e9adf7975bf31ee198c7440ec511c6162e`).
- **Patches:** `inkling2-m1.patch` unchanged, SHA-256
  `21f06b14df4fa85a276bd4ff7ab7f138f83d6591ffdd80298fb0275371657ee9`.
  `inkling2-m1-speed.patch`, seven parts, SHA-256
  `e1b175ea546f0a9cee92ea5605fa095002a83899224296a3912379a7cd6ae44e`.
- **Model:** r2's pack and drafter.
- **Flags:** r2's.
- **Speed:** greedy 54.3-55.3 tok/s, sampled 52.0-53.4, default effort
  57.0-59.2 over 5 panels: two on the installed build (window base-r3) and
  three of the same code (build `dev-hoist`, window hoist1). A plain step
  takes 18.8 ms against r1's 19.3 ms. The FP4 decode took about 0.5% off a
  plain step against r2 (the window read 1.3%; a direct check read 0.4-0.9%);
  decode rows point the same way inside their noise.
  The A/B is in
  [findings](docs/findings.md#this-repos-patch).
- **Quality:** gates passed, needles to 255K; KLD 0.0092 short and 0.0109
  long from the release, as r2. `verify.sh` passed on the installed build.
- **Accepted trades:** none beyond r1's.
- **Known issues:** as r1. The out-of-script count found one Cyrillic word
  in 23,661 sampled tokens, under the gate's bar.

## r2, 2026-11-30

Merge commit `6e08154` (PR #50). r1 with one more part in the speed patch:
the output projection serves four rows a SIMD group on M1 and M2, from
upstream's open [#1363](https://github.com/ddalcu/mlx-serve/pull/1363).
Byte-identical output.

- **Build:** `26.11.4-inkling2-m1-f8ed14dc`, from mlx-serve `v26.11.4`
  (`45df50e9adf7975bf31ee198c7440ec511c6162e`).
- **Patches:** `inkling2-m1.patch` unchanged, SHA-256
  `21f06b14df4fa85a276bd4ff7ab7f138f83d6591ffdd80298fb0275371657ee9`.
  `inkling2-m1-speed.patch`, six parts, SHA-256
  `ad3ddd2961f0503c8b92d040d49a445e0d95db21dcfa1f1607035768ff33e125`.
- **Model:** r1's pack and drafter.
- **Flags:** r1's.
- **Speed:** greedy 53.5-55.6 tok/s, sampled 51.6-53.5, default effort
  56.2-58.5 over 8 panels of the same code (build `dev-p1363`, windows cand1,
  cand2 and hoist1). Sampled decode about 1-2% faster than r1 and a plain step
  about 0.4 ms shorter; the A/B is in
  [findings](docs/findings.md#this-repos-patch).
- **Quality:** gates passed, needles to 255K; KLD 0.0092 short and 0.0109
  long from the release, as r1. `verify.sh` passed on the installed build.
- **Accepted trades:** none beyond r1's.
- **Known issues:** as r1.

## r1, 2026-11-29

Merge commit `013fc0d` (PR #45). mlx-serve 26.11.4 with namp's rebase, the
DFlash 2 drafter inside the pack, and `--warmup-full`.

- **Build:** `26.11.4-inkling2-m1-7c86e03d`, from mlx-serve `v26.11.4`
  (`45df50e9adf7975bf31ee198c7440ec511c6162e`).
- **Patches:** `inkling2-m1.patch`, namp's `git diff 45df50e9 de6fddb2 -- src`,
  SHA-256 `21f06b14df4fa85a276bd4ff7ab7f138f83d6591ffdd80298fb0275371657ee9`.
  `inkling2-m1-speed.patch`, SHA-256
  `dde843c87d25762bb1a37035a823b9c389518f569492b56d886904bdc84d2f34`.
- **Model:** r0's pack, with the drafter linked into it as `drafter/`.
- **Flags:** r0's, plus `--warmup-full`.
- **Speed:** greedy 52.2-54.0 tok/s, sampled 50.5-51.6, default effort
  54.5-59.8 over 13 panels. The A/B against r0 is in
  [findings](docs/findings.md#mlx-serve-26114-with-namps-rebase).
- **Quality:** gates passed, KLD 0.0109 from the release. Refusals not rerun.
- **Accepted trades:** sampled decode 1.0-3.4% slower than r0, a plain step
  about 3% longer, and 12.3-14.3 s to start against 2.2-4.3 s.
- **Known issues:** upstream's sampler bug
  ([#1350](https://github.com/ddalcu/mlx-serve/pull/1350)) was checked on
  2026-11-29 and does not show here: 0 out-of-script tokens in 42,711 sampled
  tokens, where its stated rate gives about 181.

## r0, 2026-11-27

Merge commit `d5b8d03` (PR #40), backfilled as the first release. The release
converted at 8 bits with AtomicChat's uncensoring and 8-bit KV ([the
pack](docs/findings.md#the-pack)).

- **Build:** `26.11.4-pre-release.1-inkling2-m1-94f12cd0`, from mlx-serve
  `v26.11.4-pre-release.1` (`2fe9be834a601c70ef1a597563026340f0e722fe`).
- **Patches:** `inkling2-m1.patch`, namp's `git diff 83865a4a ab16dcb3 -- src`,
  SHA-256 `0f6b8f0d985facacf4b2acdcb147477e0f5dd2d995463be6553944216b144536`.
  `inkling2-m1-speed.patch`, SHA-256
  `581aa7804ccb5880f087765f2973273983d43a5201b5dbe18975b159b69d3bee`.
- **Model:** the release at `c9d02830` at `--bits 8`, AtomicChat's adapter at
  `c311009c` merged, and DFlash 2 at `4f9088ea`.
- **Flags:** `--ctx-size 262144`, `--prefix-cache-mem 16GB`,
  `--prefill-chunk 4096`, `--kv-quant 8`.
- **Speed:** over 16 panels (2026-11-28 to 11-29), greedy 51.5-53.8 tok/s,
  sampled 49.7-52.7, edits 255-291 chars/s.
- **Quality:** gates passed, KLD 0.0110 from the release, none of 12 borderline
  asks declined.
- **Accepted trades:** decode 7-9% slower short and 14-15% slower at 71K than
  the previous pack, for a pack five times closer to the release.
