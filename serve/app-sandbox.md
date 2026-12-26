# Run a signed App Sandbox trial

Use this procedure to run a private macOS app on the serving Mac.
The build and trial tools leave system jobs, Tailscale and the login
service's API key alone. An operator must drain any live installation
before testing and verify it again during recovery. Keep that checkout
and its working build available. The [login installer](README.md) still
uses its original launcher.

The trial places the engine under [Apple App Sandbox](https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox).
The controller runs outside that sandbox as the user who started the trial.
It binds one loopback socket on a new port. Only that listener, a private
control stream and an unlinked, read-only credential file pass to the
engine in addition to standard input and output. The engine has no incoming
or outgoing network entitlement. It can answer on the inherited listener.
An authorized client can still exchange data over an
[established TCP connection](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.network.server).
Tools run by a client retain that client's own permissions.

## Build from the unified checkout

Use a local Apple silicon Mac with the [build prerequisites](README.md),
Command Line Tools, Metal compiler, a valid Apple Development identity and
enough space for a clean build. Use APFS for the model store and scratch
area, on the same volume. Use a physical directory with private permissions.
Run as the ordinary signing user. The trial tools run without sudo.

Packaging needs an existing unified installation, including the launch
record, build, per-model settings, model links and selected weights. This
guide assumes all four packs are installed. The signed app uses
`app_default` in [serve.json](serve.json), currently Qwen4 Spellbreaker.
The login service and generated client files keep their own `default`,
regular Qwen4. To test just the app's default
pack, append `--model qwen4-35b-a3b-spellbreaker` to the **inventory of
installed assets**, signing, inspection and trial commands. Repeat
`--model` in the same order for each extra route. Include the default.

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

Independent review also needs the expected digest of each variant and
of the unpinned metadata. A list generated
from a local copy alone cannot establish its origin. Neither an app nor a
model pack belongs in Git.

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

## Rehearse without publishing

Arrange local recovery and independent management. Record the serving
jobs and dedicated HTTPS mapping. Pause clients. If a proxy is shared or
its ownership is unclear, stop. With authorization, withdraw the dedicated
mapping before freeing the backend port and confirm requests have drained.
Stop the health monitor first and then the server. Prevent automatic
relaunch. Confirm both jobs, the listener and the GPU workload are gone.
Keep the route down throughout the test.

The commands below refuse a busy benchmark lock, an existing engine or
independent service ownership. They leave any existing controller and
the route alone.

```sh
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --receipt "$scratch/receipt.json" --catalog &&
python3 serve/app_trial.py "$app" --assets "$scratch/assets.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --receipt "$scratch/receipt.json" --smoke
```

Each run revalidates the receipt, checks the engine version and verifies
the [app container](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox).
The engine has write access to that container. The trial generates
settings for the final absolute paths and refuses to overwrite existing
settings. It retires the unchanged file after the worker exits. The app's
own caches may persist between trials.

The catalog test checks authentication, all selected IDs and a renewed
lease with no model preloaded. The weights remain readable in this mode.
The smoke test loads the configured
default and requires an exact short answer. Both use a fresh credential
with no persistent path. The controller inspects the child, the socket
generation and the kernel's network denials before admission and renewal.
A successful send does not confirm renewal. The worker must acknowledge
each response. The controller checks the catalog again after the initial
permission has expired.

## Protected copy checks

Two helper modules support a separate rehearsal under a service account.
The local CLI above never calls them. They do not grant access, install
a daemon, or accept a production port.

- [app_protected.py](app_protected.py) takes a trusted inspection receipt
  and checks an administrator-owned copy under the service group. It
  rehashes the complete bundle and checks the sealed resources, library
  load paths and signatures. Provision the receipt and controller outside
  the app. Keep the entire parent path under administrator control.
- [app_reservation.py](app_reservation.py) takes a lock on the existing
  gate and activates a single launchd test listener. The controller checks
  that the locked file is unchanged and passes its descriptor through to
  the worker. Close the descriptor after worker exit. Explicitly unlocking
  it could release the worker's lock.

The separate controller calls `app_protected.verify`, holds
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

Restore only the previous jobs and settings from the deployment checkout.
Confirm local readiness, listener ownership, missing-credential rejection
and authenticated model listing. Restore the monitor and verify it before
restoring the recorded HTTPS mapping. Run `sh serve/verify.sh --inference`
there. This check uses the original login key and the restored route. A
fresh client should also check its default and any explicit model choice.

These tests establish local behavior for one generation. The owner of
a scratch app can change its permissions. A protected service also
needs an immutable deployment, separate service account, independently
reserved listener, controlled recovery and tested rollback. Review
[release criteria](../docs/releases.md#what-must-pass-before-a-release)
before changing production.
