#!/usr/bin/env python3
"""Build the optional macOS inherited-listener engine from either recipe directory."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import asset_copy
import service

ROOT = service.ROOT
CONVERTER = "tests/convert_inkling2.py"
# SHA-256 of the canonical engine object, including commit, ordered patches and dependencies.
BASE_SHA256 = "5f1852c6337e56d55f68d8ca8d2730780fcf35eb801c31a74ea2a5bb8d27104a"
PATCH = {
    "path": "serve/patches/reserved-fds.patch",
    "sha256": "dd12874c2d76f78ddeaea30b689dfff3f0f7f0b2f5ab5c9b45895cdba3994a19",
}
# BASE_SHA256 pins the upstream branch name as part of the engine object.
VERSION = "main-dev-reserved-fds-" + PATCH["sha256"][:12]


def candidate(directory):
    entry = json.loads(service.REGISTRY.read_bytes())["recipes"].get(directory.name)
    if not entry or directory != ROOT / entry["path"]:
        raise ValueError("run from a registered recipe directory")
    checker = service.recipe_check()
    recipe, _ = checker.local_inputs(directory.name, entry, ROOT)
    engine = recipe["engine"]
    if hashlib.sha256(checker.canonical(engine)).hexdigest() != BASE_SHA256:
        raise ValueError("recipe engine differs from the qualified base")
    path = ROOT / PATCH["path"]
    if path.resolve(strict=True) != path or hashlib.sha256(path.read_bytes()).hexdigest() != PATCH["sha256"]:
        raise ValueError("inherited-listener patch differs from its pin")
    engine["patches"].append(PATCH)
    return engine


def build(engine, output, log=None, *, converter=None):
    """Optionally export the pinned Inkling converter and return its path and digest."""
    managed = Path.home() / ".mlx-serve"
    if (os.path.lexists(output) or output.is_relative_to(managed) or
            output.parent.resolve(strict=True) != output.parent or
            (managed.exists() and any(p.samefile(managed) for p in output.parents))):
        raise ValueError("use a new output under a physical directory outside the service tree")

    if converter is not None and (converter.parent != output.parent or converter in (output, log)
                                  or os.path.lexists(converter)):
        raise ValueError("use a new converter file beside the build")

    # The named dev build resets a shared checkout. Give the pinned builder its own
    # settings instead, keeping HOME intact so it still takes the machine's GPU lock.
    with contextlib.ExitStack() as stack:
        if log:
            if log == output or log.parent.resolve(strict=True) != output.parent:
                raise ValueError("choose a separate build log in the output parent")
            record = stack.enter_context(os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"))
        tmp = stack.enter_context(tempfile.TemporaryDirectory(dir=output.parent))
        work = Path(tmp)
        version = VERSION
        staged = work / version
        settings = {"src": str(work / "src"), "bin": str(staged / "mlx-serve")}
        recipe = {"engine": engine, "bench": {"series": "sandbox", "settings": "settings.json"}}
        (work / "settings.json").write_text(json.dumps(settings))
        (work / "recipe.json").write_text(json.dumps(recipe))
        env = {"HOME": str(Path.home()), "PATH": os.environ["PATH"], "LC_ALL": "C",
               "DEEP_MOUNTAIN_REPO": str(work)}
        try:
            subprocess.run(["sh", ROOT / "bench/build.sh"], cwd=work, env=env, check=True)
        finally:
            if log and (work / (version + ".log")).exists():
                asset_copy._stream(work, version + ".log", record)
        if converter is not None:
            # Read the exact committed blob, independent of checkout filters and build outputs.
            data = subprocess.check_output(
                ["git", "--no-replace-objects", "-C", work / "src", "cat-file", "blob",
                 f"{engine['commit']}:{CONVERTER}"], env=env)
            with os.fdopen(os.open(converter, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as script:
                script.write(data)
        asset_copy._publish(staged, output)
        if converter is not None:
            return converter, hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="verify the source pins offline")
    mode.add_argument("--output", type=Path, help="build into a new directory outside the service tree")
    parser.add_argument("--log", type=Path, help="retain a private compiler log next to the output")
    args = parser.parse_args()
    try:
        engine = candidate(Path.cwd())
        if args.check:
            if args.log:
                parser.error("--log requires --output")
            print(f"mlx-serve {engine['commit']} plus {PATCH['path']} {PATCH['sha256']}")
        else:
            build(engine, args.output.absolute(), args.log and args.log.absolute())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
