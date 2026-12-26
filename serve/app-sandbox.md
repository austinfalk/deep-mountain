# Prepare a local App Sandbox candidate

The login service still uses its existing launcher. This tool builds a separate
app for local testing. It never starts the engine, installs jobs, changes a route
or opens an API key. It does not add inherited socket support to an engine.
Use a separately reviewed build that implements that protocol for worker tests.

## Check the package

Run from the repository root as the signing user on an Apple silicon Mac.
Use a physical build directory with the nine inputs in `layout.BUILD_FILES`.
Keep the input, scratch directory and signing identity under your control.
Store inventories outside the repository.

```sh
umask 077
scratch=$(mktemp -d) || exit 1
scratch=$(cd "$scratch" && pwd -P) || exit 1
build="$HOME/.mlx-serve/builds/$(python3 -c 'import json; print(json.load(open("serve/serve.json"))["build"])')"
python3 serve/app_bundle.py "$build" --inventory >"$scratch/build.json"
```

Compare every digest with an independently reviewed build record. A local
inventory alone cannot establish provenance. For the installed build, compare
each name with the corresponding `builds/<build>/<name>` entry in the
[reviewed asset manifest](README.md#rehearse-a-model-copy). A patched engine
needs its own review and digest.

```sh
python3 serve/app_bundle.py "$build" --manifest "$scratch/build.json" --check
```

This checks a disposable ad hoc signature and discards the app. It verifies
the arm64 load paths, internal shader link through the bundle seal, nested
signatures, Hardened Runtime flags and the single App Sandbox entitlement.
It cannot establish that the loader will accept the libraries at runtime.

## Stage a signed candidate

For local tests use a valid Apple Development signing identity in the login
keychain. Obtain its uppercase certificate fingerprint locally with
`security find-identity -v -p codesigning`. Confirm the Team ID separately.
Keep both values private. Set `IDENTITY` and `TEAM_ID` in the local shell.

```sh
python3 serve/app_bundle.py "$build" --manifest "$scratch/build.json" \
  --identity "$IDENTITY" --team "$TEAM_ID" --output "$scratch/DeepMountain.app"
```

The tool checks the input digests as it copies. It signs the four libraries
first, then the app. Verification requires the specified Apple team and
certificate on all five pieces of code. The app has no network entitlement
or library validation exception. The destination must be new. Failed
verification leaves no published candidate. This is a local test build
without a secure timestamp, distribution signing or notarization.

See Apple's [code signing steps](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/)
and [library validation requirements](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.cs.disable-library-validation).

## Prepare model access

The tool above packages code and notices only. The next path-based trial
should stage a **private** data tree in `Contents/Resources/Assets` before
the outer signature. Adding files afterward invalidates the seal. Keep the
data local and check free space before staging. A model update would require
another signed generation. Measure signing, verification and cold launch
costs with one pack before attempting the full selection.

- Generate a fresh reviewed `layout.py --hash` manifest for the selection.
  Check all digests, including local variants, tokenizer files, templates,
  converted metadata and drafter files. Allow only the listed data files.
- Rebuild the relative `served`, `models` and `drafters` links from
  the reviewed inventory. Both Inkling routes need their shared drafter.
  Refuse links outside the tree. Never include a key or a user home.
- Install the eventual signed copy under protected ownership. Verify the
  worker cannot replace any ancestor, pack or link. A developer-owned
  scratch directory does not provide that guarantee.
- Pass the final served directory to the engine. Confirm its effective home
  and settings lookup. Regenerate settings using the final absolute served
  paths. Verify both Inkling limits and both Qwen defaults through model
  switches. Test cache and warm-up marker writes separately. Treat the
  [app container](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox)
  as writable by the app.

## Qualification and rollback

1. Record the working checkout, install records, job ownership, model IDs,
   client and key metadata, route and monitor state. Keep the current
   deployment available. Save the result of `sh serve/verify.sh` privately.
2. Test the signed candidate on a private inherited loopback socket with an
   empty catalog and disposable credential. Verify identity and signatures,
   denied file and network operations, failed and successful authentication,
   renewal, stale connections, restart and shutdown. Check the socket
   generation and worker independently. A blank process name can appear on
   an unrelated socket after a child exits. It cannot prove service ownership.
3. In an approved maintenance window, drain requests and keep the public
   mapping away from the trial. Check the restricted account, service
   ownership and single listener before any real inference. Never start a
   second full model server alongside the first. Test cancellation, cache
   loss, warm restart, output equivalence, long context, memory pressure and
   matched cold and warm timings. Rehearse rollback and reboot recovery.
4. Stop on any failed or uncertain gate. Drain and stop the trial, confirm
   the worker and controller have exited and verify release of the listener
   and lock. Retire the disposable credential. If the original service was
   stopped, restore its recorded jobs, assets, settings and original launcher
   before reconnecting clients. Never fall back to an unconfined worker.
5. Check local readiness with bounded polling after a model switch. Verify
   the expected owner, one listener, rejected and authorized requests, model
   list and monitor. Only then restore the recorded mapping if it was
   withdrawn. Run `sh serve/verify.sh --inference` and confirm the original
   default, per-model limits and monitor health. Keep the previous generation
   until the new one has passed a separate deployment review.

This checklist does not authorize or perform a production switch.
