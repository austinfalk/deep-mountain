# Working in this repo

This checkout contains the machine setup in `serve/`, benchmark harness
in `bench/`, shared engine patches in `patches/` and model recipes under
`recipes/`. One [mlx-serve](https://github.com/ddalcu/mlx-serve) service
serves the default and selected models from `serve/serve.json`.

Run service and repository checks from the root. Run model-specific
preparation and benchmark commands from the recipe directory. Keep
`recipes.json` in sync with recipe and manifest digests. Preserve historical
release manifests and their evidence. Keep `config.env` private.

- Get explicit approval before merging a pull request or creating a release.
- Never print or paste an API key or a Hugging Face token. Recipes never
  hold one: serve/ supplies the key at launch.
- The repository is public. Keep usernames, home paths, email addresses,
  hostnames, tailnet names and IP addresses out of everything you publish,
  issues, comments and release notes included.

Run `sh scripts/check.sh origin/main` before each commit.
