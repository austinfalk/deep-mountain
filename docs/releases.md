# Release checks

The signed server is built locally from source. The [app manifest](app-candidate.json)
pins the catalog, recipes, engine, seven patches, entitlements, build
and preparation code. The [controller manifest](controller.json) pins
the startup code and the app manifest. Both describe the full set of
available models. Each local build binds only its selected packs.

## Check the checkout

From the root of a trusted revision, run

```sh
python3 scripts/check-recipe.py --registry
python3 scripts/check-app-candidate.py docs/app-candidate.json
python3 scripts/check-controller.py docs/controller.json
```

The source checks run offline. They cannot verify a local signature,
download availability, model quality or an installed service. To verify a
local build, use [the setup command](../serve/README.md) and check a
response from the intended model. For unattended service, verify the
[protected installation](../serve/controller.md#installation-contract)
and test the restart behavior separately.

When changing pinned source, use the corresponding checker's `--print`
to produce a proposal in a separate file. Review the app inputs first.
After accepting the new app manifest, set `APP` in
[the controller checker](../scripts/check-controller.py) to its SHA-256
and review the regenerated controller manifest. Preserve the exact
inputs behind [published measurements](app-candidate.md).

## Pack verification

On 26 December 2026, the [Spellbreaker builder](../serve/spellbreaker.py)
applied the [pinned edits](../serve/spellbreaker.c) to independent APFS
clones of both regular packs. It read the public tensors by byte range
and verified their SHA-256 digests. The [pack verifier](../serve/app_assets.py)
then hashed the finished files and links. Both results matched the
corresponding `app_sha256` in [the catalog](../serve/serve.json).

| Pack | Edited tensors | BF16 input bytes | Verified files |
|---|---:|---:|---:|
| Qwen4 Spellbreaker | 100 | 2,055,208,960 | 25 |
| Inkling 2 Mini Spellbreaker | 96 | 905,969,664 | 15 including the drafter |

Byte counts come from the tensor shapes in the pinned shards. These
checks used existing base files. A clean download, Inkling conversion,
app signing and first launch together still need a fresh Mac run.

## Checking an upstream change before building

```sh
python3 scripts/check-upstream.py ENGINE_DIR --onto FULL_COMMIT
```

Run this from the release checkout with a local copy of the engine.
The script verifies the newest [release manifest](../releases/) against
the signed server inputs. It replays all seven patches in order, including
the [service patch](../serve/patches/reserved-fds.patch), on the pinned
commit and the proposed commit in a temporary index. Build and test the
worker separately.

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
| `sandbox` | Verify the signed entitlement, live network restrictions, inherited listener and API key enforcement |

Describe the actual panel, sample counts and limits in the notes. A
release study and the [standard benchmark verdict](../bench/README.md#the-method)
can use different evidence. Preserve that distinction.

## Cutting one

1. Review the exact revision, source manifests, intended model selection
   and evidence. Use `vYY.MM.DD` with a numeric suffix for another
   release on the same day.
2. Record the SHA-256 of `docs/controller.json` and the five verdicts in
   `releases/NAME.json`. The controller already pins the app and its
   inputs. Write `releases/NAME.md` with the tested revision, account type,
   measurements and limits. Keep the local app, weights, signing identifiers,
   credentials and machine-specific configuration private.
3. Run `sh scripts/check.sh origin/main` and
   `python3 scripts/check-release.py --cut NAME`. The first checks every
   manifest on its own. The second requires the newest release to match the
   checkout, down to the signed server sources, recipes and patches.
4. Submit a pull request. Verify the merged contents and checks, then
   rerun `--cut` on the commit to tag. Obtain explicit approval before
   tagging or publishing.
