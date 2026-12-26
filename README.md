# Deep Mountain

Run a private, OpenAI-compatible model server on Apple Silicon. One
[mlx-serve](https://github.com/ddalcu/mlx-serve) process serves the models
configured for the Mac. Clients connect locally or over Tailscale with an
API key. The tested machine is a 64 GB M1 Max.

## Get started

1. Clone Deep Mountain once. The [Qwen4](recipes/qwen4-35b-a3b/README.md)
   and [Inkling](recipes/inkling-2-mini/README.md) recipes are ordinary
   folders in this checkout. As the serving user, review any local
   `config.env` first. Run `sh serve/install.sh --list-models` at the
   repository root to see available models without installing anything.
2. Follow [Set up the Mac](serve/README.md#steps-on-a-new-mac). Prepare the
   regular Qwen4 pack and [choose optional models](serve/README.md#choose-models).
   Weights and the engine build live outside Git.
3. [Connect a client](serve/clients.md). Use the default model or choose
   an ID from the authenticated `/v1/models` response.

The login service defaults to regular Qwen4. The separate
[App Sandbox trial](serve/app-sandbox.md) loads Qwen4 Spellbreaker first
on a private listener. It needs the separately prepared Spellbreaker pack.
See [the measured results](docs/app-candidate.md) for recovery, quality,
speed and remaining deployment checks. The [after-login controller](serve/controller.md)
covers listener ownership, credential delivery and rollback. It requires
separate protected jobs on the Mac. Each client controls the permissions
of its own tools.

## Moving from separate model repositories

Keep the previous checkouts for rollback. Finish any active benchmark
windows and review queued jobs before switching tools. Compare the local
`config.env` files and carry the settings for the serving Mac into one
ignored `config.env` at the Deep Mountain root. It contains shell code,
so inspect it before running any setup command. Never commit it.

Run service commands at the root. For pack preparation and benchmarks,
enter the relevant `recipes/` folder and follow its README. Keep existing
packs, builds, client files, keys and results in place. A checkout alone
does not update installed jobs. Review [the service guide](serve/README.md)
before rerunning the installer.

Use the original checkout for preflight verification. Its installed
`launch.json` records Git commits. The new verifier and asset inventory
require local content digests, so expect a mismatch until a reviewed
`sh serve/install.sh` at the new root records the selection. Then run
`sh serve/verify.sh --inference`. To roll back, rerun the previous installer
with its original configuration and model selection, then verify there.
To reproduce a tagged release, use
[the instructions for its layout](docs/releases.md).

### Import history

The starting snapshots came from `inkling-2-mini-m1-max` at
`db1a209e088468ae0b757bc11a35dc1ef05739bb` and `qwen4-35b-a3b-m1-max`
at `cf39c5005863395e2dc57698bee7494a36218ad8`. Their identical engine
patches live in [patches](patches/). The [Inkling](recipes/inkling-2-mini/bench/frozen/index.json)
and [Qwen4](recipes/qwen4-35b-a3b/bench/frozen/index.json) benchmark indexes
preserve inputs from earlier commits in their respective repositories.
Each entry names the source revision and path with a `.txt` suffix and
records the SHA-256 of the original bytes. Treat these as data. Release
manifests retain the revisions they qualified.

## Where to make a change

| Task | Source |
|---|---|
| Find a recipe and its content digests | [recipes.json](recipes.json) |
| Set the default, available model IDs, pack folders and shared launch flags | [serve/serve.json](serve/serve.json) and [service guide](serve/README.md#the-server) |
| Prepare weights or change a model's launch | The model's folder under [recipes/](recipes/) and its `recipe.json` ([schema](schema/recipe.v1.json)) |
| Change the shared engine patches | [patches/](patches/) and the ordered patch lists in both recipes |
| Compare speed, fidelity, context and reliability | [Benchmark guide](bench/README.md) |
| Reproduce a tested combination or prepare a release | [Releases](releases/) and [release procedure](docs/releases.md) |

In the [service configuration](serve/serve.json), `default` controls login
startup and `app_default` controls the signed trial. The
[default-model comparison](docs/default-model.md) tracks a separate
performance study. The [Linux evaluation plan](docs/omarchy.md) is future work.

## Contributing

Run `sh scripts/check.sh origin/main` at the root before each commit.
Follow the [pull request template](.github/pull_request_template.md)
and include tradeoffs. Keep credentials, machine identifiers and raw results
out of the repository. [Report security issues privately](SECURITY.md).

[MIT license](LICENSE)
