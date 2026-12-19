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
`launch_sha256`, the launch flags the process ran, the whole of
[`serve/serve.json`](../serve/serve.json) as the release ran it, and a verdict
for each of the five qualification dimensions with references to the measured
evidence. It is a **frozen snapshot**: it restates `serve.json` and
[`recipes.json`](../recipes.json) instead of pointing at them, so it keeps
saying what that release was after main moves on. The `serve` block is
`serve.json` whole, schema included, and is compared whole, so the per-model
client facts belong to the record too: the name and input modes clients are
told, and the `thinking` map from a client's effort levels to the model's own
effort words, which decides what the server is asked for.

`engine.patches_sha256` is the sha256 of the patch files' bytes joined in the
order `engine.patches` lists them, which is the order the recipe applies them.
The model repos pin its first 8 digits as `MLX_SERVE_PATCHSET`, and changing
the patch set is what forces the decision to build the engine again.

## What a release does not pin

So nobody reads the manifest for more than it says:

- **deep-mountain's own tree.** The manifest records what lives outside this
  repo: the engine, the recipes, the packs, the launch. `serve/`'s sandbox
  profile, the LaunchAgent and its restart policy, the health check and the
  flags `serve/` owns are pinned by the commit the release is tagged on, not
  by the manifest. The sandbox verdict cites
  [`serve/config/mlx-serve.sb`](../serve/config/mlx-serve.sb) by path for
  that reason: it is the file at that commit.
- **The Spellbreaker packs.** `serve.json` serves four packs from two
  recipes, but a recipe's `weights.pack` describes one pack each: the plain
  one. Inkling's is pinned by its conversion manifest, Qwen4's by a Hugging
  Face revision. `Inkling-2-Mini-Spellbreaker-8bit` and
  `Qwen4-35B-A3B-Spellbreaker-8bit` are named by the manifest and checked to
  be the packs the server links, but no recipe says how they were made, so a
  release cannot rebuild them. Giving each one a recipe entry would close
  this.
- **The installed weights' bytes.** `plan` stamps a pack by its files'
  names, sizes and modification times, not their contents, so a release
  proves which pack folder is served, not that its bytes are the recipe's.
  The model repos' pack manifests are what check that.
- **The build, beyond one file.** `binary_sha256` records the bytes of the
  `mlx-serve` binary that was qualified, so `--installed` can tell that this
  machine runs it. The libraries and the Metal library beside it in the build
  folder are not hashed, it is not a claim that building the engine pin again
  gives the same bytes, and the macOS and Metal toolchain it was built and
  measured against is not recorded.
- **The recipes staying fetchable.** The manifest stores each recipe's commit,
  not its content. `launch_sha256` catches a recipe that is not the one
  recorded, but it cannot rebuild one, so reproducing a release needs the
  model repos to keep those commits reachable.
- **The evidence.** `qualification` points at cards, boards and windows in
  the results home by path. They are not hashed and they are not in any repo,
  so the manifest records which measurement was read, not the measurement.

## Naming

`vYY.MM.DD`, the release date, two digits each and zero-padded:
`v26.12.12`. A second release the same day takes a `.N` suffix counting from
1 (`v26.12.12.1`, `v26.12.12.2`); the day's first release carries none.
`check-release.py` holds the format, checks that the day is a real date, and
orders releases by the parsed version rather than as text, so `v26.12.12.10`
follows `v26.12.12.2`.

A release version is not an engine version. mlx-serve's tags are `vYY.MM.N`
(`v26.12.2`), a counter of that month's releases where a release name holds a
zero-padded day, and a build folder's name starts with the tag less its `v`
(`26.12.2-inkling2-m1-f41f9a73`) or, where no tag names the commit, with the
branch and the commit (`main-b0e52437-r7-pmenvladpin`). The `v` does not tell
the two apart, and once upstream's counter reaches 10 neither does the shape:
`v26.12.12` is a valid release name and a plausible upstream tag. What tells
them apart is where each is written. A release name names a file in
[`releases/`](../releases) and a tag on this repo; an engine version is a
recipe's `engine.tag` and the start of a build folder's name.

## Only deep-mountain releases

The model repos stopped releasing on 2026-12-12, and their GitHub releases
were deleted. The Inkling repo's `r0`-`r5` git tags stay where they are; the
Qwen4 repo never released and has no tags. A change in a model repo reaches
production as a new pinned commit in `recipes.json` and a new deep-mountain
release. A tag's own sha is not a commit, so it is not a pin: `recipes.json`
takes the commit, which `git rev-parse r5^{commit}` prints.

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

A row the measurement misses is not a blocker on its own: the verdict may be
`trade` instead, and then the note names what was measured and the cause, and
the user accepts it. What a release cannot hold is a dimension that was not
measured, or one whose failure nobody decided on. v26.12.12 carries two such
trades.

And, on the machine the release was qualified on: `sh scripts/check.sh
origin/main` passes, `python3 scripts/check-release.py --cut <name>` passes,
the installed `launch.json` reads the recipe commits the manifest records,
and `sudo sh serve/verify.sh` passes.

## Main may be ahead of the newest release

The user decides when to release, after the change is qualified. A change to
[`serve/serve.json`](../serve/serve.json) or a new pin in
[`recipes.json`](../recipes.json) therefore lands on main before the release
that records it. `scripts/check-release.py` has three runs, and the one on
every commit fails on nothing but the manifests themselves and the pins. The
two that hold a manifest to a whole tree or to a machine run at release time
and on the machine that serves:

| When | What it holds | Command |
|---|---|---|
| Every commit, in CI and `check.sh` | Each manifest on its own: its schema, its name and date, every block complete and consistent, no personal path and no token. And that `recipes.json` pins every recipe. | `python3 scripts/check-release.py` |
| Cutting a release | That `releases/<name>.json` records `serve.json` and `recipes.json` as this checkout holds them, so run it on the commit you release. The name must be the newest manifest. | `python3 scripts/check-release.py --cut <name>` |
| On the machine that serves | That the newest manifest is what the installed `launch.json` reads, the engine binary's own sha256 and each pinned recipe's `engine` block included. | `python3 scripts/check-release.py --installed` |

The run on every commit prints one `info` line saying whether main is the
newest release or differs from it, and in how many places. It never fails on
that line, and `--cut <name>` names the differences. It says "differs"
because the differences read the same in both directions: main is usually
ahead, and a manifest drafted before the tree it records is behind.

What this costs: between releases, nothing in the repo proves that main is
installable. The offline run reads nothing outside the repo, so it cannot
tell whether a pinned commit exists either. `--installed` is the check that
answers both, on the machine that serves. A `serve.json` that will not parse
is now caught by `serve/test_service.py`, which `check.sh` runs, rather than
here.

## Checking an upstream change before building

With local copies of the engine and both recipe repositories, run

```sh
python3 scripts/check-upstream.py ENGINE_DIR --onto FULL_COMMIT
```

The recipe checkouts default to siblings of this repo. Pass
`--recipes DIR` for another parent directory. The check reads the
newest release's pinned commits directly from Git, compares each engine
and launch digest, and hashes each patch and their concatenation in
release order. It replays the patches in a temporary Git index at
the engine pin and then at the proposed commit. Omit `--onto` to check
only the pin. All objects must already be available locally.

A failure identifies the first patch that blocks the ordered replay.
Inspect upstream changes before porting that patch. A clean replay
still needs a build, output checks and benchmarks.

## Cutting one

1. Pin each recipe's commit in `recipes.json`.
2. Run `sh deep-mountain/serve/install.sh`, so the install reads the pin
   rather than resolving HEAD to it. When the pin names the commit an
   unpinned install already read, nothing mlx-serve reads changes: the
   script says `already running with these settings`, the server is not
   restarted, and only the launch record is rewritten.
3. Write `releases/<name>.json` and `releases/<name>.md`.
4. Run `sh scripts/check.sh origin/main`, which checks every manifest on its
   own, and then `python3 scripts/check-release.py --cut <name>`, which holds
   `releases/<name>.json` to what `serve.json` and `recipes.json` say. This
   is the step that makes main and the release one combination again, so it
   is the one that fails while anything the release records has moved.
5. Run `python3 scripts/check-release.py --installed` on the machine the
   release was qualified on. It compares the newest manifest with the
   installed `launch.json`: the recipe commits, the build, the launch flags,
   the packs, the engine binary's own sha256, and the engine block against
   each pinned recipe read out of the bare cache beside the record. It also
   says, without failing, where an install resolved HEAD to the pinned commit
   instead of reading the pin, which is what a record written before
   `recipes.json` pinned anything looks like.
6. Open a pull request.

**The user decides when to release and makes the final call.** Agents only
draft the notes. The user tags the release and publishes it on GitHub.

## Installing a release, and the development setting

`recipes.json` holds one `commit` for each model repo, and that commit is
the pin. `serve/install.sh` reads each recipe at it and refuses a fetch that
answers with another commit. It skips the fetch once the cache holds that
commit as a commit of its own with `recipe.json` readable at it, and not
before: a cache that holds less is fetched again, so a pin the fetch refuses
stays refused however often the install is re-run, and an interrupted fetch
heals. A pinned fetch lands in a ref of its own, so pruning the cache does
not cost it those objects. A pinned install therefore repeats without the
network and lands the same recipe every time. `sudo sh serve/verify.sh`
prints each recipe the
installed plan read against the pins, so a machine behind the release says
so, and an `install.sh` away from it.

`commit: null` reads the default branch's HEAD instead. That is the
development setting, for trying a recipe change before it is pinned, and it
is not what main holds: `scripts/check.sh` fails while `recipes.json` reads
HEAD for any recipe it lists, by design, so the development setting cannot
land. This rule is about an install that repeats, not about releases, so it
holds on every commit and for a recipe no release records yet.
