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

The script uses the newest [release manifest](../releases/) and a local
engine checkout. It checks the recipe pins and replays the shared patches
in a temporary index. Check the additional [service patch](../serve/patches/reserved-fds.patch)
and build the signed worker separately.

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

1. Run `sh scripts/check.sh origin/main` on the proposed revision. The
   [release checker](../scripts/check-release.py) also verifies the
   historical manifests in `releases/`. Their evidence describes their
   own launcher, settings and model selection.
2. Review the exact commit, source manifests, intended selection and test
   evidence. For a source prerelease, state what remains unverified.
   Keep the local app, weights, signing identifiers, credentials and
   machine-specific configuration out of the release.
3. Prepare release notes with the tested revision, account type,
   measurements and known limitations. Use `vYY.MM.DD` with a numeric
   suffix for another release on the same day.
4. Submit the changes through a pull request. Verify the merged contents
   and checks. Obtain explicit approval before tagging or publishing.
