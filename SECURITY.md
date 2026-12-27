# Security policy

Use **Security → Report a vulnerability** in this repository. Avoid public
issues for vulnerabilities. Omit keys, tokens, personal paths and machine
identifiers from reports.

Deep Mountain handles the shared installer, LaunchAgents, authentication,
sandbox, network and power configuration, client generation, benchmark
harness, release checks and the model-specific scripts, patches, recipes
and pack preparation in this checkout.

The [login service](serve/README.md#the-server) and the
[earlier system trial](serve/README.md#prepare-a-restricted-trial) use
the deprecated `sandbox-exec` tool to restrict outbound connections.
The serving user owns the login service's profile. The background HTTPS
route can outlive the server. [Pause clients before maintenance](serve/README.md#before-logout-or-maintenance).

The [signed worker](serve/app-sandbox.md) runs under Apple App Sandbox.
In the [after-login deployment](serve/controller.md), a separate
supervisor reserves the listening socket and controls publication.
The controller jobs run outside the worker's sandbox. Treat the checkout,
protected installation, controllers and serving accounts as trusted. A client
retains its own [file, shell and network permissions](serve/clients.md#before-acting-on-a-response).

Direct upstream issues to [mlx-serve](https://github.com/ddalcu/mlx-serve)
or the relevant dependency maintainer. Report model behavior to the
model or adapter publisher.

This is a personal project with no guaranteed response time.
