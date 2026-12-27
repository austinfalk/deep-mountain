# How the signed worker runs

[Start the server](README.md) from a trusted checkout as your normal
Mac user. The **worker** runs the model. The **controller** runs outside
the sandbox and decides whether the worker can serve requests.

## From recipe to signed app

1. [Setup](app_setup.py) checks the [source manifests](../docs/releases.md),
   model selection and signing identity. The [engine builder](app_build.py)
   applies the six recipe patches and the [inherited-listener patch](patches/reserved-fds.patch)
   to the pinned mlx-serve commit in a private working directory.
2. [Pack preparation](prepare_models.py) downloads only the inputs for
   the selected models. For Spellbreaker it reads the pinned edit manifest,
   fetches the changed BF16 tensors by byte range, checks their digests and
   [quantizes them](spellbreaker.c) into a writable staging pack. The
   source files stay unchanged.
3. [Asset verification](app_assets.py) checks sizes, contents, model
   links and the shared drafter where applicable. Each `app_sha256`
   in [the catalog](serve.json) covers the file digests and relative
   links for one served ID. The whole pack must match before signing.
4. [Packaging](app_bundle.py) stages the selected assets as read-only
   APFS clones, checks library paths, signs the libraries and app with
   Hardened Runtime and verifies the signature and sealed resources.
   The app's only entitlement is
   [Apple App Sandbox](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.app-sandbox).
5. [Inspection](app_plan.py) records the app's code, assets, links and
   launch plan. Setup binds that receipt and the unsigned build inventory
   to the public source manifests. A later start rechecks the signed app
   and the bindings without needing a second copy of the weights.

The signing identity, local receipts and app belong to the serving user.
They are private. The checkout, build tools, signing user and controller
are trusted. A digest mismatch blocks startup. The local records cannot
protect against an attacker who controls the signing account.

## One foreground session

The controller takes the shared GPU lock. It checks for another engine
or independent controller, initializes the app container and writes
per-model settings there for this session only. It reserves a fresh
loopback port and passes three descriptors to the worker.

| Descriptor | Purpose |
|---|---|
| Listener | Accept local client connections without creating a new listener inside the sandbox |
| Control stream | Grant and renew permission to serve |
| Unlinked read-only file | Deliver a new random API key without putting its value in the worker's arguments or environment |

The [worker supervisor](app_worker.py) checks the child, executable,
socket and sandbox before granting permission. The app has no network
entitlements. The supervisor checks for denied outbound connections and
new binds. Data can still travel over the inherited listener. The native
inspector uses `sandbox_check`, a version-sensitive macOS interface.
If the inspector cannot confirm confinement, startup stops.

The [readiness checks](app_trial.py) verify health, authentication,
the exact selected model IDs, context size and the loaded default.
Only then can [local clients](clients.md) obtain the session settings.
Processes running as the same user can access the private session socket.
Treat those processes as trusted. The worker's confinement does not
restrict the client's own tools.

On shutdown the controller closes the control stream and waits for the
worker to exit before releasing the lock. If the controller disappears,
the engine requires a live [authorization lease](app_lease.py) to continue.
[Automatic startup](controller.md) adds an independent account and a
system-owned listener. The [measurements](../docs/app-candidate.md)
identify which runs used each account.
