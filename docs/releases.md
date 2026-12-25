# Releases

Deep Mountain publishes the tested combination. Each [release](../releases/)
has a tag, a JSON manifest and Markdown notes. Main can advance between
releases. For reproduction use the tag and the recipe commits it records.

## Installing a release, and the development setting

For a custom selection use the [machine guide](../serve/README.md#choose-models)
and `verify.sh`. The following procedure reproduces every route in the
release. The strict `--installed` check reports omitted routes as differences.

1. In a dedicated model checkout, initialize the `deep-mountain/` submodule.
   Fetch its tags and check out the chosen Deep Mountain tag in that
   submodule. Keep the machine's local `config.env` in the model checkout.
   A later `git submodule update` can restore the model's recorded revision.
2. [Prepare every configured pack and the build](../serve/README.md#prepare-the-packs).
   Use the pinned model revisions for preparation. Keep the previous build,
   weights and settings available for rollback.
3. Follow the installation and host checks at the tagged revision from
   the machine's model checkout. If the tag supports selection, run
   `sh deep-mountain/serve/install.sh --all` on both fresh installs and
   upgrades. Earlier installers serve the entire catalog automatically.
   With the current verifier, run
   `sh deep-mountain/serve/verify.sh --inference` as the serving user,
   then complete the [administrator checklist](../serve/README.md#administrator-checklist).
   Older tags may lack this flag and require elevated verification.
   Review the tagged instructions and code before using those versions.
4. From the tagged Deep Mountain directory run
   `python3 scripts/check-release.py --installed`. Inspect every skipped
   comparison. Refresh [client settings](../serve/clients.md) and test
   the default and other configured routes.

For rollback, restore the previous tag, pinned recipes, build, packs and
machine settings. Repeat installation, verification and client checks.

The installer caches recipe commits and fetches missing ones. A null
`commit` in [recipes.json](../recipes.json) resolves the default branch's
HEAD for development. Repository checks require every entry to be pinned.

## What a release does not pin

The manifest freezes the service configuration, recipe revisions and launch
digests, engine commit, ordered patch digest, executable hash, flags and
qualification evidence references. The release tag fixes the installer,
sandbox, health check and LaunchAgent templates.

- **Variant construction.** Each recipe describes one pack. Additional
  packs using that recipe may require separate preparation. A recorded
  route alone cannot reproduce those weights.
- **Installed weight contents.** Pack stamps use paths, sizes and times.
  Use the model repository's manifests for content verification.
- **The whole build environment.** The executable hash excludes adjacent
  libraries, Metal assets and the toolchain. Preserve the qualified build.
- **Availability.** Pinned recipe objects must remain reachable. Evidence
  references point to local measurements. Keep the original records.
- **Machine caches.** For an [isolated cache trial](../serve/cache-trial.md),
  qualify the shader cache and completion files together at the exact
  executable and model paths under test. After an upgrade, rollback or
  cache loss, start a fresh pair. Keep these disposable files out of
  release manifests. Restoring completion files alone can skip warm-up.

## Checking an upstream change before building

From Deep Mountain, with local engine and recipe histories, run

```sh
python3 scripts/check-upstream.py ENGINE_DIR --onto FULL_COMMIT
```

Recipe checkouts default to siblings. Use `--recipes DIR` for another parent.
The script reads the newest release's pinned recipes, checks engine and
launch digests, hashes patches individually and in concatenated order,
then replays them in a temporary index at the pin and proposed commit.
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

1. Pin recipe **commits** in `recipes.json` and check [serve.json](../serve/serve.json).
   For an annotated tag, resolve its commit with `git rev-parse 'TAG^{commit}'`.
   The patch digest covers the concatenated patch bytes in recipe order.
2. After approval, install and verify the intended Deep Mountain revision
   from the machine's model checkout. Confirm `launch.json` reflects the
   pins. Qualify the combination above.
3. In Deep Mountain, write `releases/NAME.json` and `releases/NAME.md`.
   Use `vYY.MM.DD` and append `.1`, `.2` and so on for additional releases
   on the same day. Engine tags have their own numbering.
4. Run the checks below on the proposed release tree. The cut must be the
   newest manifest. Resolve differences and investigate skipped evidence.
5. Open a pull request. The owner decides when to release, tags the
   approved commit and publishes the notes. Update consuming submodule
   pointers through their own reviews.

| Command from Deep Mountain | Scope |
|---|---|
| `sh scripts/check.sh origin/main` | Repository checks including manifest consistency and recipe pins. Drift from the latest release is informational. |
| `python3 scripts/check-release.py --cut NAME` | Compares the newest manifest with this checkout's service configuration and pins. |
| `python3 scripts/check-release.py --installed` | Compares the newest manifest with the installed plan, executable and cached recipe engine blocks on the serving Mac. |

An offline check cannot establish that remote commits are fetchable.
The installed check can report informational skips for unavailable files
or a recipe resolved through HEAD. Read its output alongside the privileged
verification result.
