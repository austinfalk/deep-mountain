# Deep Mountain

Run a private, OpenAI-compatible model server on Apple Silicon. One
[mlx-serve](https://github.com/ddalcu/mlx-serve) process serves the models
configured for the Mac. Clients connect locally or over Tailscale with an
API key. The tested machine is a 64 GB M1 Max.

## Get started

1. Choose a model repository from [the recipe registry](recipes.json).
   Clone it with `git clone --recurse-submodules`. Each model repository
   includes this project as its `deep-mountain/` submodule. The model pins
   a specific revision. Compare `git rev-parse HEAD:deep-mountain` with
   `git -C deep-mountain rev-parse HEAD` from the model root. Use the
   guide for the checked-out tools. For a particular release, follow
   [the release instructions](docs/releases.md).
2. Follow [Set up the Mac](serve/README.md#steps-on-a-new-mac) from the
   model checkout that holds your machine settings. Prepare the default
   pack and [choose optional models](serve/README.md#choose-models) for this Mac.
3. [Connect a client](serve/clients.md). Use the default model or choose
   an ID from the authenticated `/v1/models` response.

## Where to make a change

| Task | Source |
|---|---|
| Find a model's repository and pinned recipe revision | [recipes.json](recipes.json) |
| Set the default, available model IDs, pack folders and shared launch flags | [serve/serve.json](serve/serve.json) and [service guide](serve/README.md#the-server) |
| Prepare weights or change a model's launch | The model repository's README and `recipe.json` ([schema](schema/recipe.v1.json)) |
| Compare speed, fidelity, context and reliability | [Benchmark guide](bench/README.md) |
| Reproduce a tested combination or prepare a release | [Releases](releases/) and [release procedure](docs/releases.md) |

The default in the service configuration determines what loads at startup.
The [default-model comparison](docs/default-model.md) records a separate
performance study. The [Linux evaluation plan](docs/omarchy.md) is future work.

Deep Mountain publishes the shared releases. A model repository can advance
independently. Use the release tag and recipe pins when reproducing a release.

## Contributing

Run `sh scripts/check.sh origin/main` in the repository you changed before
each commit. Follow the [pull request template](.github/pull_request_template.md)
and include tradeoffs. Keep credentials, machine identifiers and raw results
out of the repository. [Report security issues privately](SECURITY.md).

[MIT license](LICENSE)
