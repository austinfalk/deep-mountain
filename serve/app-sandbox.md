# Run a signed App Sandbox trial

Use this procedure to build, sign and test a worker on a private listener.
For automatic startup after a desktop login, see the
[three-job controller](controller.md). It needs a separate protected installation.
The build and trial tools leave system jobs, Tailscale and the login
service's API key alone. An operator must drain any live installation
before testing and verify it again during recovery. Keep that checkout
and its working build available. The [login installer](README.md) still
uses its original launcher.

The trial places the engine under [Apple App Sandbox](https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox).
The controller runs outside that sandbox as the user who started the trial.
The local CLI binds one loopback socket on a new port. It passes that
listener, a private control stream and an unlinked, read-only credential
file to the engine in addition to standard input and output. The protected
trial also passes a read-only gate descriptor. The engine has no incoming
or outgoing network entitlement. It can answer on the inherited listener.
An authorized client can still exchange data over an
[established TCP connection](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.network.server).
Tools run by a client retain that client's own permissions.
See the [local measurements](../docs/app-candidate.md) for the tested
launchd domain, recovery checks and limits.

The signed worker enters App Sandbox through its
[entitlement](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.app-sandbox).
It does not use `sandbox-exec` or load a custom profile. The separate
[controller](app_worker.py) calls `sandbox_check` to confirm network
denials before granting permission. The macOS 27.3 SDK tested here
does not list that runtime symbol in `sandbox.h` or the
`libsandbox.1.tbd` link stub. Treat this inspection as version-specific.
If it stops working, keep the worker offline and recheck confinement
before approving another build.

## Build from the unified checkout

Use a local Apple silicon Mac with the [build prerequisites](README.md),
Command Line Tools, Metal compiler, a valid Apple Development identity and
enough space for a clean build. Use APFS for the model store and scratch
area, on the same volume. Use a physical directory with private permissions.
Run as the ordinary signing user. The trial tools run without sudo.

Packaging needs an existing unified installation, including the launch
record, build, per-model settings, model links and selected weights. This
guide assumes all four packs are installed. Keep reviewed copies of both
Spellbreaker variants. The recipes alone cannot recreate them.
The signed app uses
`app_default` in [serve.json](serve.json), currently Qwen4 Spellbreaker.
The login service and generated client files keep their own `default`,
regular Qwen4. To test just the app's default
pack, append `--model qwen4-35b-a3b-spellbreaker` to the **inventory of
installed assets**, signing, inspection and trial commands. Repeat
`--model` in the same order for each extra route. Include the default.
Subset builds are for local trials. The [after-login controller](controller.md)
requires all four packs.

Stop at the first error. Use the same shell for the following steps.

From the repository root, set up a scratch directory and build the
inherited-listener engine.

```sh
umask 077
python3 scripts/check-app-candidate.py docs/app-candidate.json || exit 1
scratch=$(mktemp -d) || exit 1
scratch=$(cd "$scratch" && pwd -P) || exit 1
(
  cd recipes/qwen4-35b-a3b &&
  python3 ../../serve/app_build.py --check &&
  python3 ../../serve/app_build.py --output "$scratch/engine" --log "$scratch/compiler.log"
)
```

Either recipe builds the same engine. The build takes the benchmark lock,
checks the engine pin, applies the six shared patches in recipe order,
then applies [the socket patch](patches/reserved-fds.patch). It uses a
fresh source tree. The script refuses an existing output. Preserve the
compiler log, the exact build and its digests for review.

```sh
python3 serve/app_bundle.py "$scratch/engine" --inventory >"$scratch/build.json"
```

Inventory the installed assets. The login plan must match the checkout,
including its default, settings, recipe pins and model links.

```sh
python3 serve/layout.py --hash >"$scratch/assets.json"
```

Check the origin of each variant and any metadata outside the recipe
manifests. A digest computed from a local copy alone cannot establish its
origin. Neither an app nor a model pack belongs in Git.

Each `app_sha256` in [serve.json](serve.json) identifies the reviewed
pack, including its metadata, served link and any shared drafter files
and link. Assembly and inspection check each selected route separately.
An edited file and a fresh inventory of that file still fail the earlier
pin. To compare proposed pins for **all four** routes, use a full
inventory and run the following on the serving Mac.

```sh
python3 scripts/check-app-candidate.py --pack-digests "$scratch/assets.json"
```

This prints one digest per model. Compare each result independently and
review differences before changing a pin. A changed pin needs a new
candidate and fresh measurements.

## Sign and verify

Review the nine build inputs and the asset manifest before signing.
Keep a trusted copy of both. A small rehearsal can omit the assets.
It uses ad hoc signing, checks the layout and discards the result.

```sh
python3 serve/app_bundle.py "$scratch/engine" --manifest "$scratch/build.json" --check
```

Use `security find-identity -v -p codesigning` locally to identify the
signing certificate. Confirm the corresponding Team ID separately.
Set `IDENTITY` to the uppercase certificate fingerprint and `TEAM_ID` to
the confirmed team. Keep both private. Do not export a private key.

Before replacing a signing identity, review the app's designated
requirement and repeat a supervised start under the intended account.
macOS associates the [sandbox container](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox)
with the app's signing identity. A changed requirement can prompt for
access. If a prompt or refusal prevents startup, stop the trial. Keep
the existing container intact and investigate before retrying.

```sh
app="$scratch/DeepMountain.app"
python3 serve/app_bundle.py "$scratch/engine" --manifest "$scratch/build.json" \
  --assets "$scratch/assets.json" --identity "$IDENTITY" --team "$TEAM_ID" --output "$app" &&
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --inspect >"$scratch/receipt.json"
```

The first command creates APFS clones and checks each clone against the
reviewed inventory. It regenerates only the relative links needed to
serve the packs and share the Inkling drafter. The four libraries are
signed before the outer app. The verifier checks [Hardened Runtime](https://developer.apple.com/documentation/security/hardened-runtime),
[normal library validation](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.cs.disable-library-validation),
the certificate, Team ID, load paths, entitlements, signed resource hashes
and link targets. Code signing and validation read large files. Allow
time for both to complete.

The second command records the signed result, model selection and launch
settings without starting the app. Compare it with the reviewed build
and asset records. Signing changes executable and library bytes. Preserve
the local receipt outside the bundle. Any change of model, code or signing
identity requires a fresh review. This development build has no secure
timestamp or notarization. Do not distribute it.

Both `--bind` examples below require the **full four-model build**.
For a subset, skip both binding examples. Keep the independently reviewed
receipt for that subset and pass the same ordered `--model` list to
inspection and both trial commands. Compare a fresh inspection with the
retained receipt before testing. The full candidate's measurements apply
only to the full selection.

For the full build, record a private digest tying the reviewed source
snapshot, build inventory and inspection receipt together.

```sh
python3 scripts/check-app-candidate.py docs/app-candidate.json \
  --bind "$scratch/build.json" "$scratch/receipt.json" >"$scratch/binding.sha256" || exit 1
```

Keep that digest with the operator's trusted records, separate from the
working files. Before staging, set `TRUSTED_BINDING` to the path of that
retained digest. From the signing account, inspect the app again using
the reviewed inventories. Write the results to a fresh directory.

```sh
recheck=$(mktemp -d "$scratch/recheck.XXXXXX") || exit 1
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --inspect >"$recheck/receipt.json" || exit 1
python3 scripts/check-app-candidate.py docs/app-candidate.json \
  --bind "$scratch/build.json" "$recheck/receipt.json" >"$recheck/binding.sha256" || exit 1
cmp -s "${TRUSTED_BINDING:?Set the path to the reviewed digest}" "$recheck/binding.sha256" || exit 1
```

On a mismatch, stop and keep the existing service in place. Never create
the trusted digest from the recheck. Inspection verifies the signature.
The binding covers the launch plan, build and signed inventories. A
protected copy still needs verification at its destination.

## Rehearse without publishing

Before interrupting service, arrange local recovery and independent
management. Confirm you can check the service account's background job
and gate independently. The [login ownership check](README.md#login-ownership)
alone cannot rule out a background holder. If a holder is registered,
the gate is busy or either check is inconclusive, keep the service online
and resolve ownership first. Do not run the checkout tools as root.

The [live tests](../docs/app-candidate.md#what-was-tested) used a separate
supervisor with automatic rollback. We tested the standalone commands
below offline. Their end-to-end live lifecycle remains unverified, and
they leave service recovery to the operator.

Record the serving jobs and dedicated HTTPS mapping. Pause clients.
If a proxy is shared or its ownership is unclear, stop. With
authorization, withdraw the dedicated
mapping before freeing the backend port and confirm requests have drained.
Stop the health monitor first and then the server. Prevent automatic
relaunch. Confirm both jobs, the listener and the GPU workload are gone.
Keep the route down throughout the test.

The commands below refuse a busy benchmark lock, an existing engine,
an independent ownership marker or a competing system job. An idle
background user job can exist without any of those signals. Each command
acquires the benchmark lock after inspecting the receipt and releases it
on return. Keep other starts paused across both commands. They leave the
route and any controller alone.

Before each command, verify separately that no background holder is
registered and the protected gate is free. Stop if you cannot verify
either condition. Run the catalog test first.

```sh
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --receipt "$scratch/receipt.json" --catalog
```

After it succeeds, repeat the holder and gate checks before loading a model.

```sh
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --receipt "$scratch/receipt.json" --smoke
```

Each run revalidates the receipt, checks the engine version and verifies
the [app container](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox).
The engine has write access to that container. The trial generates
settings for the final absolute paths and refuses to overwrite existing
settings. It retires the unchanged file after the worker exits. The app's
own caches may persist between trials.

The catalog test checks authentication and every selected ID with no
model preloaded. The weights remain readable in this mode. At renewal,
the controller declines further service and waits for a clean exit. It
checks the socket generation again before starting a second catalog
worker. The new worker must reject the first credential, accept its own
and remain available past its initial grant.

The smoke test loads the configured default. After the worker acknowledges
its first grant, the test checks its identity and asks for `/health` without
a key. A loaded model can still have work pending. Only HTTP 503 with
the single status `warming` permits another readiness poll. The test
requires HTTP 200 with the single status `ok` within 90 seconds. It
rejects late replies. Each socket operation has an inactivity timeout
of at most five seconds. A reply arriving in small pieces can take
longer than 90 seconds to fail. A lost GPU context, a changed worker,
a connection error or a different response stops the trial. Cleanup
still waits for the worker to exit.

The smoke test then checks that anonymous
metrics are denied, both supported authentication headers work for the
catalog and a chat request with a missing or wrong key is rejected. The
same chat with a valid key must return an exact short answer. The test
never retries a chat or accepts a warming response on the later check.

Both tests use a fresh credential with no persistent path.
The controller inspects the child, the socket
generation and the kernel's network denials before admission and renewal.
A successful send does not confirm renewal. The worker must acknowledge
each response. The controller checks the catalog again after the initial
permission has expired.

## Protected copy checks

Three helper modules support a separate rehearsal under a service account.
The local CLI above never calls them. This repository supplies neither
the privileged installer nor the site-specific controller (`holder.py`).
The helpers cannot grant access, install a daemon or accept a production port.

- [app_protected.py](app_protected.py) takes a trusted inspection receipt
  and checks an administrator-owned copy under the service group. It
  rehashes the complete bundle and checks the sealed resources, library
  load paths and signatures. Provision the receipt and controller outside
  the app. Keep the entire parent path under administrator control.
  For a retained installation, first launch can leave `com.apple.macl`
  on the app directory. After independent review, the administrator can
  pin its exact 72-byte value by SHA-256 in the private release record.
  Pass that digest as `root_macl_sha256` on subsequent checks. This
  requires exactly that attribute and `com.apple.provenance` on the root.
  All descendants and new copies keep their original checks. Never strip
  attributes or derive a trusted pin during startup.
- [app_background.py](app_background.py) renders and checks the exact
  launchd job in the service account's background user domain. The caller
  supplies a reviewed `holder.py` in the protected trial directory. It must
  verify the account, home, interpreter, files and loaded job independently.
  Socket demand can launch the holder. It cannot authorize an engine start.
- [app_reservation.py](app_reservation.py) takes a lock on the existing
  gate and activates a single launchd test listener. The controller checks
  that the locked file is unchanged and passes its descriptor through to
  the worker. Close the descriptor after worker exit. Explicitly unlocking
  it could release the worker's lock.

The operator must hold the login service's benchmark lock for the entire
protected trial, including staging and cleanup. Verify that the background
domain exists for the service account. A running system job or a GUI
login provides different conditions. The host's `launchctl(1)` describes
the domains. A working background trial leaves its availability after
restart unproven. The separate controller calls
`app_protected.verify`, holds
`open_gate(GATE)` and `activate(inspector)` through worker exit, and calls
`app_worker.trial` with `gate=verify_gate()`. Its authorization callback
must recheck the gate and the decision to continue at every renewal.

The operator still has to verify the registered job, old worker exit and
an explicit decision for each start. A free gate is insufficient evidence
to start another worker. The controller also has to manage stale caches
and verify settings inside the writable app container. Recheck the
kernel and process inspection interfaces after a macOS upgrade. If the
controller cannot confirm confinement, the worker stays unavailable.

## Recovery and limits

Keep the reservation until the worker has actually exited. With a model
loading or a GPU batch in flight, revocation can precede exit. Give it
time to drain. If identity, settings or ownership change, inspect the
evidence before removing a lock or restarting. Do not substitute an
unconfined engine.

After a protected trial, verify that the temporary job has been removed
from its exact launchd domain and that the holder, worker and socket are
gone. Check that the protected gate is free. Keep the protected trial's
maintenance lock if any of those checks fail. After a local trial, verify
that the worker has exited and the temporary listener and settings are gone.

Restore only the previous jobs and settings from the deployment checkout.
Confirm local readiness, listener ownership, missing-credential rejection
and authenticated model listing. Restore the monitor and verify it before
restoring the recorded HTTPS mapping. Run `sh serve/verify.sh --inference`
there. This check uses the original login key and the restored route. A
fresh client should also check its default and any explicit model choice.

These tests establish local behavior during a controlled trial. The owner of
a scratch app can change its permissions. A protected service also
needs an immutable deployment, separate service account, independently
reserved listener, controlled recovery and tested rollback. Review
[release criteria](../docs/releases.md#what-must-pass-before-a-release)
before changing production.
