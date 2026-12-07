# Security policy

This is personal tooling, maintained by one person. There is no
response-time promise, and nothing here is a supported product.

## Reporting a vulnerability

Report it privately on this repository's **Security** tab, with
**Report a vulnerability**. Do not open a public issue for a vulnerability.

## In scope

- The scripts in `scripts/` and the harness in `bench/`, which passes the
  API key to the server it measures.
- A recipe field or check that would let a key, a token or a personal path
  reach a public repo.

## Out of scope

Report these to their own projects:

- mlx-serve: [ddalcu/mlx-serve](https://github.com/ddalcu/mlx-serve).
- A model's behavior or output: report it to whoever published the model
  or the adapter.
