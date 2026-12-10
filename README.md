# deep-mountain

The shared tooling for a private, fast LLM server on an M1 Max with 64 GB.
The setup it builds toward is one
[mlx-serve](https://github.com/ddalcu/mlx-serve) process that serves
Qwen4-35B-A3B and Inkling 2 Mini. Each request names its model, and only
one model is resident at a time. pi is the primary client. It reaches the
server's OpenAI-compatible API over Tailscale.

## The fastest setup that qualifies

A setup qualifies when it meets all four bars:

| Bar | What it takes | Checked by |
|---|---|---|
| Speed | Decode, prefill and follow-ups, with speculative decoding, as close to each model's bandwidth limit as measured | speed runs, `probe` |
| Accuracy | KLD, top-1 agreement and perplexity against the original weights, within a measured numerics band | `kld`, `kldref`, `kldcompare` |
| Gates | The full 262,144-token context, needles and vision | `gates`, `longgates`, `grow`. No vision gate yet |
| Stability | A soak under client-shaped load | Not a bench step yet |

Every decision rests on measurement. Each arm is judged against the noise
of its own setup, such as its pack, build, launch and environment, measured
over 5 clean runs in 2 windows or more. No arm borrows another setup's noise.

## The repos

| Repo | Role |
|---|---|
| deep-mountain, this repo | The shared tooling: the bench harness, the machine setup, the recipe schema and the repo checks |
| [inkling-2-mini-m1-max](https://github.com/austinfalk/inkling-2-mini-m1-max) | The Inkling 2 Mini recipe |
| [qwen4-35b-a3b-m1-max](https://github.com/austinfalk/qwen4-35b-a3b-m1-max) | The Qwen4-35B-A3B recipe |

A recipe is a model repo's `recipe.json` and the files it names: the
engine pin and its patches, the pack and its revision, the launch flags,
and the noise and evidence that qualified them.
[`recipes.json`](recipes.json) lists the model repos.

## How it works

- Each model repo holds deep-mountain as a git submodule at
  `deep-mountain/`, and runs its scripts from the model repo's top level.
- [`bench/`](bench/README.md) is the bench harness. A window takes the GPU
  lock, stops production, runs its steps on the bench's own port and
  starts production again. Each speed run adds a row to the ledger.
  `compare` applies the keep rule, `noise` measures a setup's noise,
  `kld` and the gates qualify a candidate, and `manifest` and `plan`
  check a window before it spends GPU time.
- [`serve/`](serve/README.md) sets up the machine: Tailscale as a system
  daemon, hardening (SSH, pf firewall rules and power) and the battery
  watchdog. `uninstall.sh` removes the hardening and the watchdog. The
  mlx-serve service that serves both models is planned for serve/.
- [`schema/recipe.v1.json`](schema/recipe.v1.json) defines `recipe.json`,
  and `scripts/check-recipe.py` checks it. Every ledger row records the
  recipe's `launch_sha256`, so a change to the engine, the weights or the
  launch starts the evidence over.
- Results live outside the repos, in the results home,
  `~/.deep-mountain/bench/<model>`, where `<model>` is the recipe's
  `bench.series` (`inkling` or `qwen4`).
  Every checkout of a model writes the same ledger. Never commit results.

## Quick start

Clone a model repo with its submodule, and run everything from its top
level:

```sh
git clone --recurse-submodules https://github.com/austinfalk/qwen4-35b-a3b-m1-max
cd qwen4-35b-a3b-m1-max
```

1. Set up the machine with serve/'s
   [steps on a new Mac](serve/README.md#steps-on-a-new-mac).
2. Make the bench harness's Python environments and its frozen texts, as
   [once per machine](bench/README.md#once-per-machine) says. The texts
   come from `python3 deep-mountain/bench/corpus.py`.
3. Write a candidate config in `configs/` in the results home, such as
   `configs/kv4.json`. `python3 deep-mountain/bench/bench.py where` prints
   the results home, and [a config](bench/README.md#a-config) lists the
   keys.
4. Check the plan, run a window that alternates the control and the
   candidate, and compare them:

   ```sh
   python3 deep-mountain/bench/bench.py manifest bench/configs/control.json configs/kv4.json
   python3 deep-mountain/bench/bench.py plan 3%
   sh deep-mountain/bench/window.sh --detach kv4 bench/configs/control.json configs/kv4.json bench/configs/control.json configs/kv4.json
   python3 deep-mountain/bench/bench.py compare -4 -2 vs -3 -1
   ```

`compare` gives a verdict only for a build with an
[instrument check](bench/README.md#the-instrument-check), and only on
metrics whose noise was measured on the arm's own setup.

To change deep-mountain itself, run what CI runs before each commit:

```sh
sh scripts/check.sh origin/main
```

CI also requires a `## Tradeoffs` section in each pull request's body.

## Licence

MIT. See [LICENSE](LICENSE).
