# Releases

Each [login-service release](../releases/) has a tag, a JSON manifest
and Markdown notes. Main can advance between releases. Use the tag and
matching layout when reproducing one. For a signed worker, check the
[app inputs](#checking-the-signed-candidate) and [controller](../serve/controller.md#check-a-release-without-starting-it)
separately. The [handoff and restart results](../serve/controller.md#live-handoff)
describe one protected installation. The release manifests below cover
the login service.

## Checking the signed candidate

The [trial results](app-candidate.md) record which account ran each
test, the measured limits and the digest of the reviewed inputs.
This is a source candidate for local evaluation. It has no production
deployment manifest or distributed app.

The [App Sandbox trial](../serve/app-sandbox.md) adds one service patch
after the six shared recipe patches. The [candidate inputs](app-candidate.json)
record the ordered digest of all seven, the unified recipe pins, catalog,
default, per-model settings, flags and expected entitlement. They also
pin the build scripts, packaging and worker control code, including
the native listener inspector. The checker renders client settings in
memory with a placeholder address. It verifies Pi and OpenCode route
order, auxiliary agent choices, endpoint and key references, plus the
OpenAI-compatible model and base URL. It installs no client files.
Check these inputs at the reviewed revision before building.

```sh
python3 scripts/check-app-candidate.py docs/app-candidate.json
```

For a new candidate, use `--print` to write a separate proposed JSON file.
Review the differences before updating the recorded inputs. Preserve
earlier measurements with their original digest. Repeat affected checks
before associating measurements with new inputs. Retain the
build inventory, signed receipt and [local binding](../serve/app-sandbox.md#sign-and-verify)
privately. The source check confirms the expected pack digests. Assembly
and inspection compare the reviewed inventory to those digests. Neither
the source check nor a digest of the local records can inspect a live
worker or establish the origin of a repacked variant.

The existing release manifests cover the login service. The signed worker
has a different executable, permissions and startup procedure. Keep its
evidence separate and qualify it under its intended account and launcher
before promoting it.

## Installing a release

Use this procedure only for a login-service tag with a matching JSON
manifest in `releases/`. The App Sandbox source candidate contains
`recipes/` too. Its `install.sh` still installs the login service and
uses the original launcher. For a signed trial follow the
[App Sandbox guide](../serve/app-sandbox.md) instead.

For a custom selection use the [machine guide](../serve/README.md#choose-models)
and `verify.sh`. The following procedure reproduces every route in a
release that includes its recipes. The strict `--installed` check reports
omitted routes as differences.

1. Check out the chosen Deep Mountain tag in a dedicated checkout. Confirm
   it contains the `recipes/` directory. Keep the serving Mac's reviewed
   `config.env` at the checkout root, outside version control.
2. [Prepare every configured pack and the build](../serve/README.md#prepare-the-packs).
   Use the recipe directories in that same checkout. Keep the previous
   build, weights, settings and checkout available for rollback.
3. Follow the installation and host checks at the tagged revision.
   From the root, use `sh serve/install.sh --all` for a full deployment.
   Run `sh serve/verify.sh --inference` as the serving user, then complete
   the [administrator checklist](../serve/README.md#administrator-checklist).
4. From the tagged Deep Mountain directory run
   `python3 scripts/check-release.py --installed`. Inspect every skipped
   comparison. Refresh [client settings](../serve/clients.md) and test
   the default and other configured routes.

For rollback, restore the previous tag, matching recipes, build, packs and
machine settings. Repeat installation, verification and client checks.

### Earlier releases with separate model repositories

The [v26.12.12](../releases/v26.12.12.json) and
[v26.12.20](../releases/v26.12.20.json) manifests record external Git
commits. Preserve these pins and the tagged instructions. Use a dedicated
model checkout with its `deep-mountain/` submodule initialized. Fetch the
Deep Mountain tags and check out the selected tag inside the submodule.
Keep `config.env` in the old model checkout. A later `git submodule update`
can restore that checkout's original pin.

Review the tools at the tag before running them. Older installers can
ignore options and install the entire catalog. The tagged installer
can fetch recipe commits into a local cache, and the tagged verifier
may require administrator access. Retain the old repositories and caches
if you need to reproduce those versions.

## Moving from separate model repositories

Keep the previous checkouts for rollback. Finish any active benchmark
windows and review queued jobs before switching tools. Compare the local
`config.env` files and carry the settings for the serving Mac into one
ignored `config.env` at the Deep Mountain root. It contains shell code,
so inspect it before running any setup command. Never commit it.

Run service commands at the root. For pack preparation and benchmarks,
enter the relevant `recipes/` folder and follow its README. Keep existing
packs, builds, client files, keys and results in place. A checkout alone
does not update installed jobs. Review [the service guide](../serve/README.md)
before rerunning the installer.

Use the original checkout for preflight verification. Its installed
`launch.json` records Git commits. The new verifier and asset inventory
require local content digests, so expect a mismatch until a reviewed
`sh serve/install.sh` at the new root records the selection. Then run
`sh serve/verify.sh --inference`. To roll back, rerun the previous installer
with its original configuration and model selection, then verify there.
To reproduce a tagged release, use
[the instructions for its layout](#earlier-releases-with-separate-model-repositories).

### Import history

The starting snapshots came from `inkling-2-mini-m1-max` at
`db1a209e088468ae0b757bc11a35dc1ef05739bb` and `qwen4-35b-a3b-m1-max`
at `cf39c5005863395e2dc57698bee7494a36218ad8`. Their identical engine
patches live in [patches](../patches/). The [Inkling](../recipes/inkling-2-mini/bench/frozen/index.json)
and [Qwen4](../recipes/qwen4-35b-a3b/bench/frozen/index.json) benchmark indexes
preserve inputs from earlier commits in their respective repositories.
Each entry names the source revision and path with a `.txt` suffix and
records the SHA-256 of the original bytes. Treat these as data. Release
manifests retain the revisions they qualified.

## What a release does not pin

The manifest freezes the service configuration, recipe identities and launch
digests, engine commit, ordered patch digest, executable hash, flags and
qualification evidence references. The release tag fixes the installer,
sandbox, health check and LaunchAgent templates.

- **Variant construction.** Each recipe describes one pack. Additional
  packs using that recipe may require separate preparation. A recorded
  route alone cannot reproduce those weights.
- **Installed weight contents.** Pack stamps use paths, sizes and times.
  Use the recipe's manifests for content verification.
- **The whole build environment.** The executable hash excludes adjacent
  libraries, Metal assets and the toolchain. Preserve the qualified build.
- **Availability.** Preserve the upstream engine and model sources. Earlier
  releases also need their external recipe commits. Evidence references
  point to local measurements. Keep the original records.
- **Machine caches.** For an [isolated cache trial](../serve/cache-trial.md),
  qualify the shader cache and completion files together at the exact
  executable and model paths under test. After an upgrade, rollback or
  cache loss, start a fresh pair. Keep these disposable files out of
  release manifests. Restoring completion files alone can skip warm-up.

## Checking an upstream change before building

From the Deep Mountain root, with a local engine checkout, run

```sh
python3 scripts/check-upstream.py ENGINE_DIR --onto FULL_COMMIT
```

The script checks the newest release against the matching local recipes
and [shared patches](../patches/). If that manifest uses historical Git pins,
`--recipes DIR` selects the parent of the old model checkouts. It always
checks the newest manifest. To check another release, use a checkout
where that manifest is newest. The script checks engine and launch digests, hashes patches
individually and in concatenated order, then replays them in a temporary
index at the pin and proposed commit.
Omit `--onto` for the pin alone. Inspect the first failing patch before
porting. A successful replay still needs a build and qualification.

## What must pass before a release

Record evidence and a verdict (`pass`, `gain`, `neutral` or `trade`) for
every dimension. For a trade, document the measured cost, cause and
explicit acceptance. Identify which packs ran each test. A routing smoke
test alone cannot establish speed or fidelity.

| Dimension | Evidence |
|---|---|
| `speed` | Repeated runs against measured variation on each setup |
| `numerics` | KL movement within the calibrated band and perplexity no worse than the band's shift |
| `gates` | Full configured context, needles and follow-ups, graded answers, tools, memory and GPU checks |
| `soak` | Representative client traffic with no failed request, GPU fault or crash |
| `sandbox` | Service works under the installed profile, outbound connections are denied as configured and the API key is enforced |

Describe the actual panel, sample counts and limits in the notes. A
release study and the [standard benchmark verdict](../bench/README.md#the-method)
can use different evidence. Preserve that distinction.

## Cutting one

1. Verify each local recipe path and the SHA-256 digests for the recipe
   and its manifests in [recipes.json](../recipes.json) with
   `python3 scripts/check-recipe.py --registry`. Check
   [serve.json](../serve/serve.json). The patch digest covers the
   concatenated patch bytes in recipe order.
2. After approval, install and verify the intended Deep Mountain revision
   from the checkout root. Confirm `launch.json` reflects the recorded
   recipe inputs. Qualify the combination above.
3. In Deep Mountain, write `releases/NAME.json` and `releases/NAME.md`.
   Use `vYY.MM.DD` and append `.1`, `.2` and so on for additional releases
   on the same day. Engine tags have their own numbering. Use
   `deep-mountain/release/v1`. Copy each recipe's `path`, `sha256` and
   `manifests` from the registry and its `launch_sha256` from the verified
   recipe. Omit the installation record's `pinned` field.
4. Run the checks below on the proposed release tree. The cut must be the
   newest manifest. Resolve differences and investigate skipped evidence.
5. Open a pull request. The owner decides when to release, tags the
   approved commit and publishes the notes. The same tag identifies the
   server tools, shared patches and both recipe directories.

| Command from Deep Mountain | Scope |
|---|---|
| `sh scripts/check.sh origin/main` | Repository checks including manifest consistency and recipe pins. Drift from the latest release is informational. |
| `python3 scripts/check-release.py --cut NAME` | Compares the newest manifest with this checkout's service configuration and pins. |
| `python3 scripts/check-release.py --installed` | Compares the newest manifest with the installed plan and executable on the serving Mac. |

An offline check cannot establish that external sources remain available.
Investigate skipped comparisons and review the administrator checks
before relying on the result.
