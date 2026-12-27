# Signed candidate measurements

**26 December 2026 · Local evaluation on one M1 Max with 64 GiB.**
The signed app preloaded **Qwen4 Spellbreaker**. It also served regular
Qwen4 and both Inkling 2 Mini variants. This default reflects the
operator's choice. The login service kept regular Qwen4.

These measurements cover the local trials. The later
[live handoff](../serve/controller.md#live-handoff) used the existing
credential and verified HTTPS while the screen was locked.

- **Startup.** The [protected trial](#isolation-and-recovery) worked
  in the service account's existing background domain. The system
  launch failed before the engine ran.
- **Answers.** All eight [standard captures](#numerical-comparison)
  matched byte for byte. [Sustained use](#sustained-use) exposed six
  failures to return the exact text requested.
- **Responsiveness.** On both builds a [short cached question](#a-short-question-during-a-long-request)
  waited about 44 seconds behind a long prompt. A client timeout can
  leave work running on the server.

## What was tested

| Test | Account | Scope |
|---|---|---|
| Protected four-model run | Separate service account | Apple App Sandbox in an existing background user domain, temporary job and administrator-owned assets |
| Functional, quality, timing, context and traffic runs | Signed-in user | Apple App Sandbox on a private listener with disposable credentials |
| Matched controls | Signed-in user | Existing six-patch server with its original restrictions, same model and settings |

The temporary controller reserved a socket, checked the worker identity
and required periodic approval to continue. The signed worker held no
network entitlement. A client still controls its own tools.
The test client supplied synthetic tool results without carrying out
any action requested by the model.

The [worker guide](../serve/app-sandbox.md) explains the sandbox and listener.
For the live tests, a private supervisor held the maintenance lock,
checked resources at renewal and restored the previous service. It
called the worker, catalog recovery and smoke probes directly. We tested
the standalone `--catalog` and `--smoke` commands offline. Their complete
live startup and teardown remain unverified. Each command needs the
same lock as the supervisor.

The protected run also used a private administrator controller. Repeating
it requires that controller and the prepared service account. The public
checkout installs neither. All timing and quality results below come from
the signed-in account unless specified otherwise.

### Readiness after a model switch

In three follow-up runs, the installed verifier passed all 50 checks,
including inference on each model. The first two immediate checks after
the verifier exited could not confirm readiness. In the third run we
timed anonymous health checks from the end of the verifier. The same
worker returned HTTP 503 with `warming` at 0.092, 0.678 and 1.256 seconds,
then HTTP 200 with `ok` at 1.835 and 2.429 seconds. Both listener checks
identified the same sole listener in all 152 samples of that run.

In the [pinned engine](../recipes/qwen4-35b-a3b/recipe.json),
`healthReply` in `src/host/http/router.zig` distinguishes pending startup
work from a lost GPU context. This observation concerns the installed
worker after a switch. It does not measure the signed app's cold start.

The supervisor already waited for readiness. The standalone smoke test
now gives the first healthy reply a 90-second acceptance deadline.
Each socket operation times out after at most five seconds of inactivity.
A slow response can delay failure, but a late success is rejected.
A local HTTP fixture replayed the observed sequence up to the first
healthy reply. The new check also
stopped on a lost GPU context, changed authority, a loading response,
an inconsistent status or a duplicate field, and truncated or stalled
responses. It did not send credentials or retry inference.

## Isolation and recovery

macOS stopped the original system job during App Sandbox initialization,
before the engine ran. A small signed probe failed there and passed in
the service account's existing background domain. The full signed app
then passed in that domain. The first protected version check took
174.735 seconds. The three model starts reached authenticated readiness
in 45.735, 11.818 and 14.476 seconds. These are individual observations.
The version check was a separate step.

The protected run verified the catalog, exercised all four routes and
stopped an idle worker deliberately. A fresh decision admitted the
replacement. It served the requested default on the same reserved socket.
The operator removed the job, its staged copy and the temporary container.

For a separate permission check, a small executable used the same
development identity, app identifier, Hardened Runtime and entitlement.
In two runs it could neither connect to test listeners on this Mac nor
open new listeners over IPv4 or IPv6 loopback. Opening a private test file
outside the app container for reading or writing failed. Reading and
writing a test file inside succeeded. The controller verified the local
connections and file access separately. This probe ran under the login
account. The engine itself was checked through its signed entitlements
and the running process's sandbox status and network policy.

A separate local catalog run withdrew permission at renewal and waited
for a clean exit. The next worker rejected the retired credential, accepted
its own and responded after renewal. Neither catalog worker loaded a model.
The functional run also checked streaming, cancellation and recovery,
cache reuse, vision, drafting, reasoning and tool responses.

In another local run the controller declined the next renewal while
Qwen4 Spellbreaker was streaming a long count. From the request to
withdraw permission, the next renewal came after
9.550 seconds. After the refusal, the client
observed the stream end without a completion marker in
1.6 ms. The controller confirmed clean process
exit after 1.407 seconds from that same refusal.
The next worker on the reserved listener rejected the previous key and
answered an authenticated chat. This is a single observation on loopback.

The model list and chat endpoint returned HTTP 401 for missing and
wrong credentials. Anonymous metrics also returned 401. Model discovery
worked with both Bearer and X-Api-Key authentication.

Pi 1.11.0 used generated settings and an empty client home. A local relay
checked the request and exchanged a disposable client credential for the
worker's disposable credential. The implicit choice reached Qwen4
Spellbreaker at high effort. Explicit selections reached the other three
routes with thinking off. All four requests streamed the expected answer.
Client tools were disabled. OpenCode and OpenAI-compatible configuration
were checked as data only.

## Warm counting

One warm-up and six measured 128-token responses per route per start.
Four control starts bracketed three signed starts. The table reports
the median of the per-start medians. The range covers those medians.
Rates use the last 127 tokens divided by time after the first content.
Timing starts after connecting and checking ownership, just before the
authenticated request. Retained text and reported cache counts matched
for each route.

| Model | Control tokens/s (range) | Signed tokens/s (range) | First content in ms, control / signed | Total in ms, control / signed |
|---|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 118.64 (117.27–120.21) | 123.66 (121.82–123.66) | 160.2 / 145.5 | 1231.5 / 1172.5 |
| Qwen4 | 116.60 (110.82–118.31) | 121.73 (118.80–123.66) | 160.5 / 149.5 | 1251.0 / 1191.0 |
| Inkling 2 Mini | 123.23 (119.31–126.37) | 131.67 (131.40–131.81) | 133.8 / 124.0 | 1165.2 / 1091.0 |
| Inkling 2 Mini Spellbreaker | 123.12 (118.69–127.00) | 131.75 (131.34–131.81) | 133.8 / 127.5 | 1164.8 / 1090.5 |

We compared each signed start with the control before it and the next
control. No signed median fell more than 5% behind either neighbor on
decode rate, time to first content or total time.

This is a short, repeated counting prompt. Speculative decoding and
the prompt affect its rate. It cannot predict general coding speed,
remote latency or performance under the service account.

## Numerical comparison

For each model we captured token probabilities on the same short and
long prompts. One installed control was compared with two normal signed
starts. A third signed start measured variation at prefill width 128.
The normal setting was 4,096, capped at 256 by the engine for this
log-probability workload.

We verified identical prompt tokens and reconstructed the source bytes.
We scored every next-token position after the first token of each
document. The comparison uses up to 20 alternatives per position.
A token absent from one list receives that list's lowest probability
before renormalization. The check covers both directions of mean KL
divergence between the control and each signed start, signed repeatability
and the relative increase in perplexity. The calibration comes from
the signed build. This is a release study separate from the standard
benchmark verdict.

| Model | Sample | Positions | Largest mean KL | Calibration KL | Max perplexity increase | Top choice agreement |
|---|---|---:|---:|---:|---:|---:|
| Qwen4 Spellbreaker | Short | 12,512 | 0 | 0.0202 | 0.0000% | 100.000% |
| Qwen4 Spellbreaker | Long | 53,294 | 0 | 0.02233 | 0.0000% | 100.000% |
| Qwen4 | Short | 12,512 | 0 | 0.01922 | 0.0000% | 100.000% |
| Qwen4 | Long | 53,294 | 0 | 0.02202 | 0.0000% | 100.000% |
| Inkling 2 Mini | Short | 14,724 | 0 | 0.002894 | 0.0000% | 100.000% |
| Inkling 2 Mini | Long | 58,998 | 0 | 0.003752 | 0.0000% | 100.000% |
| Inkling 2 Mini Spellbreaker | Short | 14,724 | 0 | 0.00263 | 0.0000% | 100.000% |
| Inkling 2 Mini Spellbreaker | Long | 58,998 | 0 | 0.003624 | 0.0000% | 100.000% |

All eight comparisons passed the measured bands. For each combination
of model and prompt length, the stored control and both standard signed
captures matched byte for byte. Each pass covered 279,056 scored positions.
The captures exclude the single sampled completion per document.

## Conversation and tool checks

The [conversation and prefix tests](../bench/bench.py) gave each model
16 multi-turn chats and three cached follow-up scenarios. The cache
checks scored prefix reuse and time to first token. They used high
effort for Qwen4 and medium for Inkling and did not grade the answer.
We excluded the summary row from the chat count. The
[file exchange test](../bench/tool_roundtrip.py) used three direct and
three follow-up cases per effort. For file exchanges, Qwen4 used low
and none, and Inkling used low. The paired study held the generated
file values and prompt prefixes fixed. The last column is a separate
six-case rubric on code tracing,
typed output, revision, arithmetic and a contextual tool request.

| Model | Chats | Cache scenarios | File exchanges | Strict screen |
|---|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 16/16 → 16/16 | 3/3 → 3/3 | 12/12 → 12/12 | 4/6 → 4/6 |
| Qwen4 | 16/16 → 15/16 | 3/3 → 3/3 | 12/12 → 12/12 | 5/6 → 5/6 |
| Inkling 2 Mini | 16/16 → 16/16 | 3/3 → 3/3 | 6/6 → 6/6 | 4/6 → 4/6 |
| Inkling 2 Mini Spellbreaker | 15/16 → 16/16 | 3/3 → 3/3 | 6/6 → 6/6 | 4/6 → 4/6 |

The arrow runs from installed to signed. Each build passed 17 of 24
strict cases. Both missed the same list-aliasing trace on every model.
Qwen4 Spellbreaker also missed the initial north label, so the
correction turn never ran. Both Inkling variants
emitted reasoning in a tool case that required none. These misses
matter for clients with exact output requirements.

The original chats set neither temperature nor seed. We kept every result.

- Installed Inkling 2 Mini Spellbreaker missed “Italy after France” with the system prompt at `none` effort.
- Signed Qwen4 missed “recall two answers” without the system prompt at `none` effort.

### Checking the chat differences

We ran the same 16 chats twice more on each model and build, requesting
temperature zero and still omitting the seed. Each chat included that model's own earlier
replies. A changed answer can therefore change a later input. We
compared full requests and counted identical answer text only for
identical inputs. Each row covers 32 paired grades and 72 paired turns.

| Model | Installed passes | Signed passes | Matching verdicts | Same answer on matching input |
|---|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 16/16 and 16/16 | 16/16 and 16/16 | 32/32 | 60/68 |
| Qwen4 | 16/16 and 16/16 | 16/16 and 16/16 | 32/32 | 72/72 |
| Inkling 2 Mini | 16/16 and 16/16 | 16/16 and 16/16 | 32/32 | 71/72 |
| Inkling 2 Mini Spellbreaker | 16/16 and 16/16 | 16/16 and 16/16 | 32/32 | 71/72 |

With temperature set to zero, the installed worker passed 128/128 chats and the signed worker passed 128/128. The builds agreed on 128/128 verdicts.
The installed worker repeated 64/64 grades and 143/144 answers on matching inputs.
The signed worker repeated 64/64 grades and 143/144 answers on matching inputs.
This replay cannot establish what caused any original miss.

## How the two Qwen4 variants answered at high effort

Pi selected high effort in the client check. A separate direct API test
used that effort on the signed worker for 24 Python tracing questions
and eight arithmetic problems. A single client used temperature zero
with a 2,048-token limit. Only an exact integer after trimming whitespace
and a normal stop counted. No model output was executed.

We repeated the same 32 prompts on a fresh worker with the model order
reversed. The first run started with Spellbreaker. The second started
the benchmark with regular Qwen4. Both workers preloaded Spellbreaker.

| Model | Code, first → second | Arithmetic, first → second | Exact both times | Cases whose result changed | Length stops, both runs |
|---|---:|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 22/24 → 22/24 | 8/8 → 8/8 | 30/32 | 0 | 0 |
| Qwen4 | 21/24 → 21/24 | 8/8 → 8/8 | 29/32 | 0 | 2 |

| Signed route | Pass | Prompt tokens | Reused | Completion tokens | Total request time, s |
|---|---:|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 1 | 2,762 | 74 | 3,988 | 60.2 |
| Qwen4 Spellbreaker | 2 | 2,762 | 74 | 4,055 | 67.1 |
| Qwen4 | 1 | 2,762 | 74 | 5,937 | 86.7 |
| Qwen4 | 2 | 2,762 | 74 | 5,933 | 84.7 |

Request time sums the 32 non-streaming calls in each pass, including
local connection and identity checks and all misses. It excludes model
switches. Completion counts differed even with the same prompts and
token budget, so these totals depend on generated length.

Both variants answered all eight arithmetic questions and missed a
Python slice assignment. Spellbreaker also missed a shared iterator.
Regular Qwen4 also missed a question about independent iterators and
one about binary search. Each variant missed the same cases on both
passes. The one-question difference is small.

The fixed questions came from the earlier useful-throughput study.
The effort and generation budget differ here. Repeating them checks
consistency on this small sample. It cannot establish a general model
ranking or replace the strict screen above.

## Context and boundaries

We placed three codes near 10%, 50% and 90% of each document. Each model
retrieved all three in order at half and near-full context. Each depth
started on a fresh signed worker so the half-length prompt could not
leave a large in-memory prefix for the longer test. Before near-full
retrieval, over-limit requests calibrated the prompt length. The table
reports the actual cached tokens. Cached follow-ups asked for a single
digit from the beginning. Repeated independent full prompts on one
worker remain untested.

| Model | Half prompt tokens (cached) | Near-full prompt tokens (cached) | Near-full retrieval, seconds | Follow-up at 262,144, seconds |
|---|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 131,393 (0) | 261,793 (0) | 501.31 | 0.585 |
| Qwen4 | 131,393 (0) | 261,793 (0) | 503.08 | 0.539 |
| Inkling 2 Mini | 131,097 (9) | 261,765 (9) | 1,022.78 | 1.104 |
| Inkling 2 Mini Spellbreaker | 131,097 (9) | 261,765 (9) | 1,023.03 | 1.111 |

All models returned the expected check digit at 262,112, 262,143 and
262,144 input tokens. Each rejected 262,145 with HTTP 400 and remained
healthy. The last two follow-ups per model allowed only one output
token. All eight responses ended with `length`. This boundary
test accepted an exact one-token answer at that limit. It does not
prove room for a longer reply. Leave space for generation and reject
truncated responses in clients that can take actions.

## Sustained use

One paced client made 1,160 requests across eight batches,
two per model, over 30.2 minutes of timed batches.
Each pair consisted of recall and a cached follow-up or a synthetic tool
call and a reply. The client paused two seconds between pairs. Model
switches ran outside the timed batches. The private worker completed every request. The strict test failed on 6 replies. 1,154 of 1,160 requests met the exact criteria. The client used a fixed placeholder once after a recall miss.

| Model | Exact / requests | Extra text | Limit | Empty | Other miss | Replaced history | 95th percentile, ms | Slowest, ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Qwen4 Spellbreaker | 296 / 298 | 1 | 0 | 0 | 1 | 1 | 901 | 1,007 |
| Qwen4 | 296 / 300 | 4 | 0 | 0 | 0 | 0 | 896 | 993 |
| Inkling 2 Mini | 282 / 282 | 0 | 0 | 0 | 0 | 0 | 1,003 | 1,282 |
| Inkling 2 Mini Spellbreaker | 280 / 280 | 0 | 0 | 0 | 0 | 0 | 999 | 1,264 |

For the six-digit references, 462/463 initial replies
and 463/463 follow-ups were exact. All 117 synthetic
calls used the required function and argument. After receiving the test
data, 112/117 replies returned exactly the requested code.

A reply must finish normally with only the expected text after trimming
whitespace. Extra text includes any longer reply containing the target,
even a longer number.
In this test, hitting the token limit counted as a miss. We counted the
validated tool request and its synthetic follow-up separately. A miss on the first
recall replaces that answer with a fixed placeholder for the next turn.
Every recall follow-up had to reuse the earlier prompt within 64 tokens.
Unexpected calls, invalid traffic, cache loss or a resource stop would
have ended the test. The client never retried an answer or ran a tool.

## Two clients and exact references

We gave two clients separate six-digit references, then asked each to
repeat its own. Each model saw five pairs of lookups and five pairs of
follow-ups. Two pairs put a longer prompt on one side. We requested
temperature zero, no reasoning and at most 24 output tokens.

The first signed run got 13/20 on Qwen4 Spellbreaker, 16/20 on regular
Qwen4 and 20/20 on Inkling. The harness stopped during Inkling
Spellbreaker after a reply hit the token limit. The service recovered.
For the matched runs below we counted a capped response as a miss
and kept the same limit. After a miss, the next turn included a fixed
placeholder. The two builds each ran the prompts serially in one
window and concurrently in another.

| Model | Serial, installed → signed | Concurrent, installed → signed | Identical answers on matching concurrent inputs |
|---|---:|---:|---:|
| Qwen4 Spellbreaker | 14/20 → 14/20 | 14/20 → 13/20 | 10/16 |
| Qwen4 | 16/20 → 16/20 | 16/20 → 16/20 | 20/20 |
| Inkling 2 Mini | 20/20 → 20/20 | 20/20 → 20/20 | 20/20 |
| Inkling 2 Mini Spellbreaker | 19/20 → 19/20 | 19/20 → 19/20 | 20/20 |

On each build all 40 pairs overlapped and all 40 follow-ups reused the
prior prompt within 64 tokens. The concurrent runs scored **69/80
installed and 68/80 signed**. Ten installed replies and eleven signed
replies returned the right digits with extra formatting or text.
Inkling Spellbreaker hit its token limit once per build. Clients that
need [exact references](../serve/clients.md#before-acting-on-a-response)
should reject either kind of miss.

Within each build we compared serial and concurrent answer text on
identical inputs. The installed worker matched on 80/80 and the signed
worker on 78/79. The one changed verdict was a formatting miss on
Qwen4 Spellbreaker. That change also altered the follow-up input.

The 60 completed verdicts in the interrupted run repeated on the
signed worker. The initial attempt recorded verdicts without answer
digests. The matched runs excluded changed follow-up
inputs from comparisons of answer text. We observed no answers
containing the other client's reference. This is a small accuracy test.
It cannot establish confidentiality. Overlap measures outstanding
HTTP requests, from send completion through the end of each stream.
GPU scheduling and simultaneous full contexts were outside this test.

## A short question during a long request

On Qwen4 Spellbreaker, one client primed a short chat, warmed its
follow-up and timed that follow-up alone. Another client sent an
unrelated long prompt. We waited 750 ms
after that send before initiating the same short follow-up. Connection
and identity checks added to the send gap. Each conversation got a
return visit. Times below run from the end of each HTTP send to first
content. Both clients used synthetic prompts with fixed prior answers.

| Build and round | Long input (reused) | Gap, ms | Short tokens reused, alone / paired | Short alone, s | Short paired, s | Long, s |
|---|---:|---:|---:|---:|---:|---:|
| Installed 1 | 27,056 (0) | 876 | 619 / 619 | 0.17 | 43.76 | 44.43 |
| Installed 2 | 27,056 (0) | 848 | 634 / 634 | 0.13 | 43.81 | 44.50 |
| Installed 3 | 27,056 (0) | 833 | 619 / 619 | 0.18 | 43.89 | 44.52 |
| Signed 1 | 27,056 (3) | 761 | 619 / 619 | 0.14 | 44.08 | 44.64 |
| Signed 2 | 27,056 (3) | 761 | 634 / 634 | 0.10 | 44.16 | 44.76 |
| Signed 3 | 27,056 (3) | 761 | 619 / 619 | 0.14 | 44.19 | 44.73 |

The short follow-up went out before the first long response content
in every pair. Both builds reused the earlier prompts on all 15 return
requests within 64 tokens. The installed build answered 19/21
correctly and the signed build answered 18/21. Across builds,
20/21 replies matched exactly in text and finish reason.

| Median from send to first content or stream end | Installed, s | Signed, s | Change |
|---|---:|---:|---:|
| Short alone, first content | 0.166 | 0.136 | -17.9% |
| Short during long, first content | 43.813 | 44.156 | +0.8% |
| Short during long, end | 43.890 | 44.218 | +0.7% |
| Long, first content | 44.504 | 44.732 | +0.5% |
| Both ended, from long send | 44.738 | 45.009 | +0.6% |

Both builds missed the initial short question in rounds one and three. The signed worker also missed the long question in round two.

All timed short replies were correct. No reply reached the token limit.
The initial short question and the long prompt reused zero tokens on the
installed worker and three on the signed worker in all three rounds.
The return to the long prompt in round two reused 27,058 tokens installed
and 27,025 signed. The timed short prompts reused the same number on
both builds in each round. No median increased by more than 5%.

Cache reuse did not prevent a long wait for the short follow-up.
The measurements cover three pairs per build on loopback with the
same scheduling settings. They do not establish when GPU work started.

## Resource limits and recovery

The 13,856 samples covered 20 completed windows. Both builds
reached their peaks during the conversation and tool workload.

| Build | Peak wired plus compressed memory | Peak reported GPU memory |
|---|---:|---:|
| Installed | 56.96 GiB | 51.71 GiB |
| Signed | 56.39 GiB | 51.18 GiB |

These memory readings overlap and should not be added. The runner was
configured to stop requests above 57 GiB wired plus compressed or
54 GiB GPU memory. The installed peak came close to the first limit.
Keep the guards in place. The swap-out
counter stayed flat within each guarded run. No new GPU fault was
observed during those runs. The machine also recorded swap-outs
between runs.

We excluded incomplete attempts from aggregate timing and memory
results. During an early trial the controller retained a socket into
recovery. An independent process restored the login installation.
Later trials retired the listener and settings before restoring that
installation. A fixture setup failure and an unbound, closed TCP
record also interrupted earlier comparisons.

## Reproduction and limits

- A temporary login update and rollback changed only the health-check
  script on this configuration. The default, serving plan, launch jobs
  and generated clients stayed the same. No live installer ran.
- The supervised study recorded the input manifest with SHA-256
  `0127c60cd9e53ce4c08e7083f095df7cb3f1ad779ad91557fa941e8edc389e2b`.
  The standalone readiness update produced SHA-256
  `d77505b88eae1af59ae4005080b9d2d4f8271c21df70f3d027a0938181e51fa6`.
  Only `serve/app_trial.py` changed in that update.
  The [manifest for the measured build](app-candidate-2026-12-26.json) has SHA-256
  `ba322dbbef691cd150bf06d2916898091946324202c7b3845a4deab1719678bf`.
  Only `serve/app_protected.py` changed since the readiness update.
  It checks pinned metadata on a retained installation after first launch.
  The engine, seven patches, recipes, four packs, worker and settings
  remained unchanged.
- The serving Mac ran macOS 27.3. The engine came from a fresh build with
  the 27.3 SDK and a 26.2 deployment target. The signed app, unsigned
  build inventory, inspection receipt and detailed run records stay private.
  Later changes to admission checks retained the same signed code and packs.
- The [signed worker](../serve/app-sandbox.md) used a local Apple
  Development identity with Hardened Runtime and App Sandbox. Its native
  process and sandbox inspection calls need checking after OS changes.
- Each measurement window restored the original jobs and the previous
  dedicated HTTPS mapping. The trials used disposable credentials and
  local clients. They did not measure performance over the remote route.
