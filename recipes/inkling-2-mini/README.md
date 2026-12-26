# Inkling 2 Mini on M1 Max

Build the plain Inkling 2 Mini pack for the shared
[Deep Mountain service](../../serve/README.md).
The [recipe](recipe.json) pins the engine, patches, weights, DFlash 2
drafter and launch settings for a 64 GB M1 Max.

See [Production](docs/production.md) for the settings and qualification
of this recipe in the shared release.

## Set up the Mac

Follow the [shared setup guide](../../serve/README.md) to configure
the Mac. From the Deep Mountain root, list the available models without
starting the service, then enter the recipe directory.

```sh
sh serve/install.sh --list-models
cd recipes/inkling-2-mini
```

Run the pack commands below from this directory as the serving user.
Prepare the default pack and any selected extras before starting the service.

This recipe builds the `Inkling-2-Mini-8bit` pack. To serve it alongside
the default, choose the number beside `inkling-2-mini` or pass
`--models inkling-2-mini`. Inkling Spellbreaker needs its own pack
when selected. See the [release limitations](../../docs/releases.md).

## Build the Inkling pack

**On an existing server, schedule downtime before replacing the pack.**
Drain requests, stop the service and confirm no benchmark window is active.
Preserve the existing pack and drafter for rollback. If conversion runs,
`1-install.sh` checks the new weights, deletes the old pack directory and
moves the new one into place. It can also replace the `drafter/` link.
Skip this step when the required pack and drafter are already installed.

The installer checks login ownership before loading local configuration.
It then takes the shared GPU lock and rechecks ownership before replacing
the pack or its drafter link. If the login job is still registered or ownership changes,
resolve the handoff before retrying the install.

Check the recipe and build the shared engine.

**Preserve local work first.** A rebuild forces checkout and removes
untracked files in the engine source directory named by `src` in
`bench/settings.json`. Use a dedicated directory.

```sh
python3 ../../scripts/check-recipe.py --repo . recipe.json
sh ../../bench/build.sh
```

The build script can reuse a binary without updating the source tree.
Before downloading weights, follow [Prepare the packs](../../serve/README.md#prepare-the-packs)
to confirm that the pinned source and `tests/convert_inkling2.py` are
available. Then run the converter from the Inkling recipe directory.

```sh
sh scripts/1-install.sh
```

The installer fetches the pinned release and drafter as needed, converts the
weights and links the drafter into the pack. Routed experts retain their
NVFP4 and MXFP8 formats. The remaining weights use 8 bits. Return to the
shared guide to start and verify the service once your packs are ready.

## Change the recipe

Read the [candidate workflow](docs/improving.md) and
[benchmark guide](bench/README.md). Before committing, run
`sh scripts/check.sh origin/main` from the Deep Mountain root. The
[findings](docs/findings.md) and [changelog](CHANGELOG.md) preserve earlier experiments and releases.
