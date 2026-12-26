# Improving Inkling 2 Mini

Use a feature branch. Run the commands below from
`recipes/inkling-2-mini` in the Deep Mountain checkout. The
[shared benchmark guide](../../../bench/README.md)
covers machine preparation, windows, instrumentation and scoring.

## The candidate loop

1. Pick one change and a target metric. Check the
   [previous experiments](findings.md#tried-and-rejected) for conditions
   that justify repeating a test.
2. Check that both the baseline binary and the [pinned source tree](../README.md#build-the-inkling-pack)
   are present. The builder can reuse the binary without fetching source.
   Run `sh ../../bench/build.sh NAME change.diff` to apply the
   candidate change after the recipe patches. Use a fresh name. Keep
   candidate packs separate from served directories.
3. Put the candidate config under `configs/` in the results home. Run
   `bench.py manifest` on the control and candidate. Check the pack,
   binary, launch, environment and applicable noise series for each.
   [Inkling's calibration status](../bench/README.md) determines which
   comparisons can yield a verdict.
4. **A benchmark window stops production.** Arrange downtime first. Run
   the instrument check for each build, capture log probabilities for a
   new pack, and alternate controls and candidates. Use `bench.py plan`
   only with matching noise data. Check accuracy, long context, tools,
   vision and stability against the shared release criteria.
5. Record the setup, windows, run counts, uncertainty, failures and
   decision in the PR. Include a `## Tradeoffs` section. Run
   `sh scripts/check.sh origin/main` from the Deep Mountain root before
   each commit. Keep harness changes separate from the recipe changes
   they measure.

## Where a result goes

`python3 ../../bench/bench.py where` prints the results home.
Keep raw ledger rows, logs, configs and machine-specific notes there.
They may contain private paths. Publish only reviewed summaries with
the build and measurement method. Preserve negative results and the
conditions for revisiting them.

## Checking the sources

`sh ../../bench/watch.sh` checks the upstream engine, weights and
drafter against [the recipe](../recipe.json). Additional sources and
commit filters come from [the bench settings](../bench/settings.json).
Check whether a changed upstream revision affects the files listed in the
source manifests before changing the weight pins.

## A pin bump

1. Review the upstream diff. To test another revision before changing
   the recipe, use `sh ../../bench/build.sh --tag TAG COMMIT NAME`.
   The candidate still needs compatible patches. The alternate-revision
   build skips the pinned libllama check.
2. Keep `recipe.json` and `scripts/pins.sh` in sync for the engine commit,
   ref and dependency checksums. The shared build script reads the recipe
   and checks Zig and libllama on a pinned build. Coordinate engine changes
   across the recipes sharing that binary.
3. Rebase the [shared patches](../../../patches/) in recipe order. Update each patch digest and the
   ordered joint hash in `MLX_SERVE_PATCHSET`. Give `bench/settings.json`
   a distinct build path that includes the ref, commit prefix and patch
   hash. An existing binary with the same version can be reused.
4. Recompute `launch_sha256` with
   `python3 ../../scripts/check-recipe.py --hash recipe.json`.
   Reset evidence for the changed launch. Once the recipe is final,
   use `shasum -a 256 recipe.json` to update its file digest in
   [recipes.json](../../../recipes.json). Verify the recipe with
   `python3 ../../scripts/check-recipe.py --repo . recipe.json`.
   Update the `manifests` digests for any changed weight manifests.
   From the Deep Mountain root, run `python3 scripts/check-recipe.py --registry`
   and `sh scripts/check-patch.sh recipes/inkling-2-mini`. Qualify the final
   pinned build before proposing a rollout.

## Releases

The shared [release procedure](../../../docs/releases.md)
covers recording recipe digests, qualifying the combined service,
installing and verifying it. For an authorized pack replacement, follow the
[downtime and rollback precautions](../README.md#build-the-inkling-pack)
before running the converter.

Inkling's [changelog](../CHANGELOG.md) ends with tags `r0` through `r5`
and an unreleased `r6` draft. Since December 12, 2026, release manifests and
notes belong in deep-mountain.
