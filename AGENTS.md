# Working in this repo

The shared tooling for the model repos: the recipe format, the bench
harness, the machine's setup in serve/ and the repo checks. One
[mlx-serve](https://github.com/ddalcu/mlx-serve) service serves the default and
selected models from `serve/serve.json`, each from its own repo's recipe.
Each model repo holds this repo as a git submodule at `deep-mountain/`.

- Get explicit approval before merging a pull request or creating a release.
- Never print or paste an API key or a Hugging Face token. Recipes never
  hold one: serve/ supplies the key at launch.
- The repository is public. Keep usernames, home paths, email addresses,
  hostnames, tailnet names and IP addresses out of everything you publish,
  issues, comments and release notes included.

Run `sh scripts/check.sh origin/main` before each commit.
