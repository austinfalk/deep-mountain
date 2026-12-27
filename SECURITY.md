# Security policy

Report vulnerabilities privately through **Security → Report a vulnerability**
in this repository. Leave out secrets, personal paths and machine identifiers.
This is a personal project with no guaranteed response time.

## Trust boundaries

The [local server](serve/README.md) signs the model worker for
[Apple App Sandbox](serve/app-sandbox.md). It accepts connections through
a listener that the controller reserves on loopback. Every foreground
session has a fresh API key. The controller checks the worker and its network
restrictions before sharing the session with a client.

Trust the checkout, build tools, signing account and other processes
running as that user. They operate outside the worker's sandbox.
Keep the app, signing material, inventory, receipts and client settings
private. Never commit tokens, model weights or machine-specific data.

A [protected deployment](serve/controller.md) additionally trusts the
administrator, supervisor, restricted holder and login issuer. Review the
checkout before approving installation. Automatic startup uses a persistent
key owned by the login. Only share it with trusted clients. The supervisor
checks the installed jobs and controls any requested HTTPS publication.
A response from a port alone cannot establish the worker's identity.

[Clients](serve/clients.md#before-acting-on-a-response) control their own
tools. Review file, network and shell access separately. Model output can
be wrong or malicious.

Send upstream issues to [mlx-serve](https://github.com/ddalcu/mlx-serve)
or the relevant dependency maintainer. Report model behavior to the
model or adapter publisher.
