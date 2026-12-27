#!/usr/bin/env python3
"""Check the newest release against pinned recipes and replay its patches on a local engine commit."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


spec = importlib.util.spec_from_file_location("release", Path(__file__).with_name("check-release.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def git(repo, *args, data=None, objects=None):
    # A caller's index (e.g. a commit hook's) must never be the scratch index.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    if objects is not None:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = json.dumps(objects, ensure_ascii=False)
    return subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, env=env,
                          check=True).stdout


def patches(rel, parent):
    """Read every byte at the release pins. The checkouts can be on other branches."""
    want = {k: v for k, v in rel["engine"].items() if k not in ("binary_sha256", "patches_sha256")}
    bundle = []
    for model, source in sorted(rel["recipes"].items()):
        local = "path" in source or parent is None
        if local:
            # Older releases can reuse these inputs only if both engine and launch hashes match below.
            entry = json.loads(release.SVC.REGISTRY.read_bytes())["recipes"][model]
            if "path" in source and entry != {k: v for k, v in source.items() if k != "launch_sha256"}:
                raise ValueError(f"{model}: local content pins differ")
            recipe, _ = release.CR.local_inputs(model, entry)
            at = entry["sha256"]
        else:
            path = parent / source["repo"].split("/")[1]
            at = source["commit"]
            try:
                recipe = json.loads(git(path, "cat-file", "blob", f"{at}:recipe.json"))
            except (OSError, subprocess.CalledProcessError, ValueError) as e:
                raise ValueError(f"{model}: cannot read recipe.json at {at[:12]}") from e
        if not isinstance(recipe, dict) or recipe.get("model") != model or recipe.get("engine") != want:
            raise ValueError(f"{model}: model or engine differs at {at[:12]}")
        if recipe.get("launch_sha256") != source["launch_sha256"] or release.CR.launch_sha256(recipe) != source["launch_sha256"]:
            raise ValueError(f"{model}: launch digest differs at {at[:12]}")
        bundle = []
        checksum = hashlib.sha256()
        for p in want["patches"]:
            name = p["path"]
            try:
                data = (release.ROOT / name).read_bytes() if local else git(path, "cat-file", "blob", f"{at}:{name}")
            except subprocess.CalledProcessError as e:
                raise ValueError(f"{model}: missing {name} at {at[:12]}") from e
            if hashlib.sha256(data).hexdigest() != p["sha256"]:
                raise ValueError(f"{model}: {name} digest differs at {at[:12]}")
            checksum.update(data)
            bundle.append((name, data))
        if checksum.hexdigest() != rel["engine"]["patches_sha256"]:
            raise ValueError(f"{model}: combined patch digest differs at {at[:12]}")
    return bundle


def signed_patches(app):
    """The app checker verifies that all recipes share one engine."""
    model = app["models"][app["default"]]["recipe"]
    recipe, _ = release.CR.local_inputs(model, app["recipes"][model])
    ordered = [*recipe["engine"]["patches"], app["engine"]["additional_patch"]]
    bundle = [(p["path"], (release.ROOT / p["path"]).read_bytes()) for p in ordered]
    if hashlib.sha256(b"".join(data for _, data in bundle)).hexdigest() != app["engine"]["patches_sha256"]:
        raise ValueError("signed app patch digest differs")
    return bundle


def replay(engine, commit, bundle):
    """Read the engine's object store but write the index and any new objects under a temporary directory."""
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("use a full engine commit ID")
    try:
        objects = os.fsdecode(git(engine, "rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip(b"\n"))
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q", "--template=", "--object-format=sha1")
            if git(tmp, "cat-file", "-t", commit, objects=objects).strip() != b"commit":
                raise ValueError("the target object is not a commit")
            git(tmp, "read-tree", commit, objects=objects)
            for name, data in bundle:
                try:
                    git(tmp, "apply", "--cached", "-", objects=objects, data=data)
                except subprocess.CalledProcessError as e:
                    raise ValueError(f"{name} does not apply at {commit[:12]} in release order") from e
    except subprocess.CalledProcessError as e:
        raise ValueError(f"cannot stage engine commit {commit[:12]} locally") from e


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path, help="local mlx-serve repository")
    parser.add_argument("--recipes", type=Path, help="parent of historical model checkouts for legacy releases")
    parser.add_argument("--onto", help="also try a local upstream commit (full SHA)")
    args = parser.parse_args(argv)
    rel = release.newest(release.RELEASES)
    if rel is None or release.check():
        parser.error("check the local release manifests with check-release.py first")
    try:
        if rel["schema"] == release.SIGNED:
            inputs = release.signed_app(rel)
            bundle = signed_patches(inputs)
        else:
            inputs = rel
            bundle = patches(rel, args.recipes)
        for commit in dict.fromkeys([inputs["engine"]["commit"]] + ([args.onto] if args.onto is not None else [])):
            replay(args.engine, commit, bundle)
            print(f"ok    {rel['name']}: {len(inputs['recipes'])} pinned recipes, {len(bundle)} patches apply at {commit}")
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"FAIL  {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
