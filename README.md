# deep-mountain

The shared tooling for a private, fast local LLM server on an M1 Max with
64 GB. [`serve/`](serve/README.md) installs one
[mlx-serve](https://github.com/ddalcu/mlx-serve) service that serves
Qwen4-35B-A3B and Inkling 2 Mini, each as a plain and a Spellbreaker
pack. Each request's `model` field picks the pack, and one pack is
resident at a time. pi is the primary client. It
reaches the server's OpenAI-compatible API over Tailscale with an API key.

## The goal

The goal is the fastest setup that qualifies. A setup qualifies when it
meets all four bars:

| Bar | What it takes | Checked by |
|---|---|---|
| Speed | Decode, prefill and follow-ups, with speculative decoding, as close to each model's bandwidth limit as measured | speed runs, `probe` |
| Accuracy | KLD, top-1 agreement and perplexity against the original weights, within a measured numerics band | `kldref` and `kld` capture, `kldcompare` scores, `instrument` measures the band |
| Gates | The full 262,144-token context, needles and vision | `gates`, `longgates`, `grow` and the [standalone vision smoke test](bench/README.md#vision-and-model-switches) |
| Stability | A soak under client-shaped load ends with no failed request, GPU fault or crash | [Standalone soak](bench/README.md#a-soak) and the server and GPU logs |

Every decision rests on measurement. The rule is that each arm is judged
against noise measured on its own setup (its pack, build, launch and
environment) from 5 clean runs over 2 windows, never against another
setup's noise. The bench judges nothing on noise from fewer than 2 windows.
`compare` judges a row by the noise series whose key holds it. A key
holds every value of a dimension it leaves out, so a series key must name
each dimension the arms differ in.

## The repos

| Repo | Role |
|---|---|
| deep-mountain, this repo | The shared tooling: the recipe schema, the bench harness, the repo checks, and `serve/`, the machine setup |
| [inkling-2-mini-m1-max](https://github.com/austinfalk/inkling-2-mini-m1-max) | Inkling 2 Mini's recipe |
| [qwen4-35b-a3b-m1-max](https://github.com/austinfalk/qwen4-35b-a3b-m1-max) | Qwen4-35B-A3B's recipe |

A recipe is a model repo's `recipe.json` and the files it names: the
engine pin and its patches, the pack and its revision, the launch flags,
and the noise and evidence that qualified them.
[`recipes.json`](recipes.json) lists the model repos and pins each
recipe at a commit. Only this repo releases: a model repo's change
reaches production as a new pin and a new
[release](docs/releases.md).

## How it works

- Each model repo holds deep-mountain as a git submodule at
  `deep-mountain/`, and runs its scripts from the model repo's top level.
- [`bench/`](bench/README.md) is the bench harness. A window takes the GPU
  lock, stops production, runs its steps on the bench's own port and
  starts production again. Each speed run adds a row to the ledger, and
  `compare` applies the keep rule to the rows. `noise` measures a setup's
  noise. `kld` captures logprobs and `kldcompare` scores them. The gate
  steps check the gates. `manifest` and `plan` check a window before it
  spends GPU time.
- [`serve/`](serve/README.md) sets up the machine: Tailscale as a system
  daemon, hardening (SSH, pf firewall rules and power), the battery
  watchdog, and one mlx-serve LaunchAgent that serves every model
  [`serve/serve.json`](serve/serve.json) lists, each launched as its recipe
  says. A health check restarts the server after a lost GPU context.
  `uninstall.sh` removes the server and what `harden.sh` installed.
- [`releases/`](releases) holds one manifest and its notes for each
  release, the record of a combination that was qualified and installed.
  `scripts/check-release.py` checks every manifest on every commit, and
  `--cut` holds the manifest being cut to what `serve.json` and
  `recipes.json` say. Main may be ahead of the newest release, because the
  user decides when to release. [`docs/releases.md`](docs/releases.md) says
  what a release records, what has to pass before one, and how one is cut.
- [`schema/recipe.v1.json`](schema/recipe.v1.json) defines `recipe.json`,
  and `scripts/check-recipe.py` checks it. The recipe's `launch_sha256`
  hashes its engine, weights and launch. Every ledger row records it, and
  a step refuses to run while the recipe's hash is stale.
- Results live outside the repos, in the results home. It is
  `~/.deep-mountain/bench/<model>`, where `<model>` is the recipe's
  `bench.series` (`inkling` or `qwen4`), unless `$BENCH_OUT` names another
  folder. Every checkout of a model writes the same ledger. Never commit
  results.

## Quick start

Clone a model repo with its submodule, and run everything from its top
level:

```sh
git clone --recurse-submodules https://github.com/austinfalk/inkling-2-mini-m1-max
cd inkling-2-mini-m1-max
```

1. Set up the machine with serve/'s
   [steps on a new Mac](serve/README.md#steps-on-a-new-mac).
2. Build the engine the recipe pins with `sh deep-mountain/bench/build.sh`,
   and get the pack as the model repo's README says.
3. Make the bench harness's Python environments and its frozen texts, as
   [once per machine](bench/README.md#once-per-machine) says. The texts
   come from `python3 deep-mountain/bench/corpus.py`, which reads the source
   tree `build.sh` cloned.
4. Write a candidate config in `configs/` in the results home, such as
   `configs/kv4.json`. `python3 deep-mountain/bench/bench.py where` prints
   the results home, and [a config](bench/README.md#a-config) lists the
   keys.
5. Check the plan, and run a window that alternates the control and the
   candidate. Run as many pairs as `plan` prints. The window below runs
   two. Follow its log until it prints `WINDOW_DONE`, then compare the
   rows:

   ```sh
   python3 deep-mountain/bench/bench.py manifest bench/configs/control.json configs/kv4.json
   python3 deep-mountain/bench/bench.py plan 3%
   sh deep-mountain/bench/window.sh --detach kv4 bench/configs/control.json configs/kv4.json bench/configs/control.json configs/kv4.json
   tail -f "$(python3 deep-mountain/bench/bench.py where)/logs/window-kv4.log"
   python3 deep-mountain/bench/bench.py compare -4 -2 vs -3 -1
   ```

`compare` gives a verdict only for a build with an
[instrument check](bench/README.md#the-instrument-check), and only on
metrics that a noise series from 2 windows or more holds for each arm's
rows.

To change deep-mountain itself, run what CI runs from its own checkout
before each commit:

```sh
sh scripts/check.sh origin/main
```

CI also requires a `## Tradeoffs` section in each pull request's body.

## Licence

MIT. See [LICENSE](LICENSE).
