# Releases

A release is one tested, installable combination, recorded so that it can be
installed again and checked. deep-mountain is the only repo that releases.

## What a release is

Two files in [`releases/`](../releases), and a release is incomplete without
both:

| File | What |
|---|---|
| `releases/<name>.json` | The manifest: the data, checked by `scripts/check-release.py` |
| `releases/<name>.md` | The notes the user publishes |

The manifest records the engine's commit and the joint hash of its patch
set, each served model's recipe at a pinned commit with that recipe's
`launch_sha256`, the build and the launch flags the process ran, the pack
each model id serves, and a verdict for each of the five qualification
dimensions with references to the measured evidence. It is a **frozen
snapshot**: it restates [`serve/serve.json`](../serve/serve.json) and
[`recipes.json`](../recipes.json) instead of pointing at them, so it keeps
saying what that release was after main moves on.

## What a release does not pin

Three limits, so nobody reads the manifest for more than it says:

- **The Spellbreaker packs.** `serve.json` serves four packs from two
  recipes, but a recipe's `weights.pack` describes one pack each: the plain
  one. Inkling's is pinned by its conversion manifest, Qwen4's by a Hugging
  Face revision. `Inkling-2-Mini-Spellbreaker-8bit` and
  `Qwen4-35B-A3B-Spellbreaker-8bit` are named by the manifest and checked to
  be the packs the server links, but no recipe says how they were made, so a
  release cannot rebuild them. Giving each one a recipe entry would close
  this.
- **The installed weights' bytes.** `render` stamps a pack by its files'
  names, sizes and modification times, not their contents, so a release
  proves which pack folder is served, not that its bytes are the recipe's.
  The model repos' pack manifests are what check that.
- **`binary_sha256`.** It records the bytes of the binary that was
  qualified, so `--installed` can tell that this machine runs it. It is not
  a claim that building the engine pin again gives the same bytes.

## Naming

`vYY.MM.DD`, the release date, two digits each and zero-padded:
`v26.12.12`. A second release the same day takes a `.N` suffix counting from
1 (`v26.12.12.1`, `v26.12.12.2`); the day's first release carries none.
`check-release.py` holds the format, checks that the day is a real date, and
orders releases by the parsed version rather than as text, so `v26.12.12.10`
follows `v26.12.12.2`.

A release version is not an engine version. mlx-serve's own versions are
`YY.MM.N` (`26.12.2`), and a build folder's name starts with one, as
`main-b0e52437-r7-pmenvladpin` does. The `v` prefix, and a day where an
engine version has a release counter, are what tell them apart.

## Only deep-mountain releases

The model repos stopped releasing on 2026-12-12. Their `r0`-`r5` git tags
stay where they are, and their GitHub releases were deleted. A change in a
model repo reaches production as a new pinned commit in `recipes.json` and a
new deep-mountain release.

## What must pass before a release

Each of the five dimensions the manifest's `qualification` block requires,
each with a verdict that is not a failure (`pass`, `gain`, `neutral` or
`trade`) and at least one reference to the evidence that holds the
measurement:

| Dimension | What it takes |
|---|---|
| `speed` | A pooled-noise verdict, against noise measured on the arm's own setup |
| `numerics` | KLD within the per-model numerics-only band, and perplexity no worse |
| `gates` | The full 262,144-token context, the needles with their follow-ups, graded, tools, mem and gpu |
| `soak` | Client-shaped load with no failed request, GPU fault or crash |
| `sandbox` | The server serves under the no-network profile, egress refused, the key still enforced |

And, on the machine the release was qualified on: `sh scripts/check.sh
origin/main` passes, `serve/install.sh` installed the pinned commits, and
`sudo sh serve/verify.sh` passes.

## Cutting one

1. Pin each recipe's commit in `recipes.json`.
2. Write `releases/<name>.json` and `releases/<name>.md`.
3. Run `sh scripts/check.sh origin/main`, which lints every manifest and
   holds the newest to what `serve.json` and `recipes.json` say.
4. Run `python3 scripts/check-release.py --installed` on the machine the
   release was qualified on. It compares the newest manifest with the
   installed `launch.json`: the recipe commits and their pins, the build,
   the launch flags, the packs, and the engine binary's own sha256.
5. Open a pull request.

**The user decides when to release and makes the final call.** Agents only
draft the notes. The user tags the release and publishes it on GitHub.

## Installing a release, and the development setting

`recipes.json` holds one `commit` for each model repo, and that commit is
the pin. `serve/install.sh` reads each recipe at it, refuses a fetch that
answers with another commit, and skips the fetch once the cache holds the
commit, so a pinned install repeats without the network and lands the same
recipe every time. `sudo sh serve/verify.sh` prints each recipe the
installed plan read against the pins, so a machine behind the release says
so, and an `install.sh` away from it.

`commit: null` reads the default branch's HEAD instead. That is the
development setting, for trying a recipe change before it is pinned, and it
is not what main holds: `scripts/check.sh` fails while `recipes.json` reads
HEAD for a recipe the newest release pins, by design, so the development
setting cannot land.
