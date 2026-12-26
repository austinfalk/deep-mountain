# Security policy

Use **Security → Report a vulnerability** in this repository. Avoid public
issues for vulnerabilities. Omit keys, tokens, personal paths and machine
identifiers from reports.

Deep Mountain handles the shared installer, LaunchAgents, authentication,
sandbox, network and power configuration, client generation, benchmark
harness, release checks and the model-specific scripts, patches, recipes
and pack preparation in this checkout.

The login service and restricted trial use the deprecated `sandbox-exec`
tool for [outbound network restrictions](serve/README.md#the-server).
The [signed local trial](serve/app-sandbox.md) uses Apple App Sandbox
for the model worker. Its controller runs outside the sandbox. Treat the
serving account and checkout as trusted. Installing a login job does
not enable the signed trial.

Direct upstream issues to [mlx-serve](https://github.com/ddalcu/mlx-serve)
or the relevant dependency maintainer. Report model behavior to the
model or adapter publisher.

This is a personal project with no guaranteed response time.
