#!/usr/bin/env python3
"""Inspect installed assets or rehearse a reviewed copy. Never install jobs or handle credentials."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

import asset_copy
import service

BUILD_FILES = ("mlx-serve", "LICENSE", "LICENSE-APACHE-2.0", "NOTICE", "lib/libjaccl.dylib",
               "lib/libllama.dylib", "lib/libmlx.dylib", "lib/libmlxc.dylib", "lib/mlx.metallib")
# The converted pack's pinned manifest covers its tensors. Record the other inputs by local hash.
CONVERTED = ("chat_template.jinja", "config.json", "generation_config.json", "model.safetensors.index.json",
             "processor_config.json", "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json")


def recipe_inputs(cache, name, pin):
    """Read the same immutable objects as install. No checkout, fetch or source build."""
    if isinstance(pin, dict):
        recipe, blobs = service.recipe_check().local_inputs(name, pin, service.ROOT)
        def manifest_text(role):
            return blobs[role].decode()
    else:
        if not re.fullmatch(r"[0-9a-f]{40}", pin or ""):
            raise ValueError(f"{name} needs a pinned recipe")

        def blob(path):
            return subprocess.check_output(
                ["git", "--no-replace-objects", "-C", str(cache / (name + ".git")), "cat-file", "blob", f"{pin}:{path}"],
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}, stderr=subprocess.PIPE, text=True)

        recipe = json.loads(blob("recipe.json"))
        def manifest_text(role):
            return blob(recipe["weights"][role]["manifest"])
    manifests = {}
    for role in ("pack", "draft"):
        if role not in recipe["weights"]:
            continue
        files = {}
        for line in manifest_text(role).splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = re.fullmatch(r"([0-9a-f]{64})\s+(?:\d+\s+)?([A-Za-z0-9][A-Za-z0-9._-]*)", line.strip())
            if not match or match[2] in files:
                raise ValueError(f"invalid {name} {role} manifest")
            files[match[2]] = match[1]
        if not files:
            raise ValueError(f"empty {name} {role} manifest")
        manifests[role] = files
    return recipe, manifests


def directory(root, rel):
    """Refuse a redirected directory, including any intermediate component."""
    p = root
    for part in rel.parts:
        if part in ("", ".", "..") or not service.ID.fullmatch(part):
            raise ValueError(f"invalid asset directory: {rel}")
        p /= part
        if not stat.S_ISDIR(p.lstat().st_mode):
            raise ValueError(f"expected a directory: {rel}")
    return p


def pin_files(pins, rel, hashes):
    for name, expected in hashes.items():
        key = str(rel / name)
        if pins.setdefault(key, expected) != expected:
            raise ValueError(f"recipes disagree about {key}")


def _metadata(home, path):
    """Read only a physical, bounded installation record from this home."""
    limit = 4 * 1024 * 1024
    parent = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.relative_to(home).parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
            raise ValueError("invalid install metadata")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as src:
            if not os.path.samestat(before, os.fstat(fd)):
                raise ValueError("replaced install metadata")
            data = src.read(limit + 1)
            if len(data) != before.st_size or before.st_ctime_ns != os.fstat(fd).st_ctime_ns:
                raise ValueError("changed install metadata")
    finally:
        os.close(parent)
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("expected an install metadata object")
    return value


def inventory(home, selected=(), *, allow_default_change=False):
    p = service.paths(home)
    root = p["models"].parent
    if root.resolve(strict=True) != root:
        raise ValueError("use a physical asset root")
    plan = _metadata(home, p["launch"])
    catalog = json.loads(service.SERVE_JSON.read_text())
    registry = json.loads(service.REGISTRY.read_text())
    # For candidate packaging only, the same installed packs can supply a
    # different default. Both IDs must still be installed and in this catalog.
    if allow_default_change:
        available = plan["models"].keys() & catalog["models"].keys()
        if plan.get("default") in available and catalog["default"] in available:
            catalog = {**catalog, "default": plan["default"]}
    if any(s.startswith("FAIL") for s in service.pin_lines(plan, catalog, registry)):
        raise ValueError("the installed selection or recipe pins have changed")
    build = catalog["build"]
    if (not service.BUILD.fullmatch(build) or plan["build"] != str(p["builds"] / build / "mlx-serve")
            or plan["schema"] != "deep-mountain/serve-launch/v1"):
        raise ValueError("build path differs from the catalog")
    ids = list(selected or plan["models"])
    if len(set(ids)) != len(ids) or not set(ids) <= plan["models"].keys():
        raise ValueError("select each installed model at most once")
    files, pins, links, settings, recipes = {}, {}, {}, {}, {}

    def collect(rel, names, *, ignore=()):
        base = directory(root, rel)
        entries = {f.name for f in base.iterdir()}
        expected = set(names) | set(ignore)
        for extra in entries - expected:
            marker = (base / extra).lstat()
            if not (re.fullmatch(r"\.verified-[0-9a-f]{40}", extra) and
                    stat.S_ISREG(marker.st_mode) and marker.st_size == 0):
                raise ValueError(f"unexpected entry in {rel}")
        if expected - entries:
            raise ValueError(f"missing asset in {rel}: {sorted(expected - entries)}")
        for name in names:
            key = str(rel / name)
            info = (base / name).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
                raise ValueError(f"expected nonempty single-link file: {key}")
            files[key] = info.st_size

    b = Path("builds") / build
    collect(b, [f for f in BUILD_FILES if "/" not in f], ignore=["lib"])
    collect(b / "lib", [Path(f).name for f in BUILD_FILES if f.startswith("lib/")])
    directory(root, Path("served"))
    current = _metadata(home, p["settings"])
    for model in ids:
        spec = catalog["models"][model]
        name = spec["recipe"]
        pack = Path("models") / spec["pack"]
        if not service.ID.fullmatch(model) or not service.ID.fullmatch(name) or not service.PACK.fullmatch(spec["pack"]):
            raise ValueError("invalid model, recipe or pack name")
        source = root / pack
        installed = plan["models"][model]
        served = p["served"] / model
        if installed["pack"] != str(source) or not served.is_symlink() or served.resolve(strict=True) != source:
            raise ValueError(f"wrong installed pack link for {model}")
        if name not in recipes:
            entry = registry["recipes"][name]
            recipes[name] = recipe_inputs(p["recipes"], name, entry.get("commit", entry))
        recipe, manifests = recipes[name]
        _, limits, errors = service.env_per_model({name: recipe})
        if (errors or plan["env_mode"] != "per-model" or installed["settings"] != limits[name]
                or current.get(str(served)) != limits[name]):
            raise ValueError(f"unexpected per-model settings for {model}")
        settings[model] = limits[name]
        links[f"served/{model}"] = os.path.relpath(pack, "served")
        names = set(manifests["pack"])
        if "convert" in recipe["weights"]["pack"]:
            names.update(CONVERTED)
        collect(pack, names, ignore=["drafter"] if "draft" in manifests else [])
        # Variants share the recipe's layout but can have different local tensor contents.
        if model == name:
            pin_files(pins, pack, manifests["pack"])
        if "draft" in manifests:
            draft = Path("drafters") / recipe["weights"]["draft"]["ref"].split("@")[0].split("/")[-1]
            target = directory(root, draft)
            link = source / "drafter"
            if not link.is_symlink() or link.resolve(strict=True) != target:
                raise ValueError(f"unexpected drafter for {model}")
            collect(draft, manifests["draft"])
            pin_files(pins, draft, manifests["draft"])
            links[str(pack / "drafter")] = os.path.relpath(draft, pack)
    return {"schema": "deep-mountain/assets/v1", "build": build, "models": ids, "sizes": files, "links": links,
            "settings": settings, "recipe_sha256": pins,
            **({"recipe_pins": {n: registry["recipes"][n] for n in recipes}}
               if registry.get("schema") == service.recipe_check().LOCAL else
               {"commits": {n: registry["recipes"][n]["commit"] for n in recipes}})}


def manifest(root, layout):
    sums = {name: asset_copy.digest(root, name) for name in layout["sizes"]}
    if any(sums[name] != expected for name, expected in layout["recipe_sha256"].items()):
        raise ValueError("asset differs from its pinned recipe")
    return {**layout, "sha256": sums}


def reviewed_hashes(layout, reviewed):
    if not isinstance(reviewed, dict) or not isinstance(reviewed.get("sha256"), dict):
        raise ValueError("expected a hashed manifest")
    sums = reviewed["sha256"]
    if (reviewed != {**layout, "sha256": sums} or sums.keys() != layout["sizes"].keys()
            or any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in sums.values())
            or any(sums[name] != h for name, h in layout["recipe_sha256"].items())):
        raise ValueError("reviewed manifest does not match the inventory or recipe")
    return sums


def scratch_destination(root, dest):
    # A case-insensitive filesystem can spell the same live directory several ways.
    if dest.parent.resolve(strict=True) != dest.parent or dest.name in ("", ".", ".."):
        raise ValueError("choose a physical scratch directory")
    for live in (root, root.parent / ".deep-mountain", root.parent / ".config"):
        if live.exists() and any(live.samefile(d) for d in dest.parents):
            raise ValueError("keep scratch copies outside installed assets and service state")


def rehearse(root, layout, reviewed, dest):
    sums = reviewed_hashes(layout, reviewed)
    scratch_destination(root, dest)
    paths = service.asset_paths(dest)
    settings = {str(paths["served"] / model): limits for model, limits in layout["settings"].items()}
    return asset_copy.stage(root, dest, sums, layout["links"], settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home(), help="existing install to inspect")
    parser.add_argument("--model", action="append", help="installed ID to include, repeatable (default all)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--hash", action="store_true", help="read and hash all selected assets")
    parser.add_argument("--allow-default-change", action="store_true",
                        help="with --hash, accept an installed default different from the candidate")
    action.add_argument("--stage", type=Path, help="new release directory under a private scratch parent")
    parser.add_argument("--manifest", type=Path, help="reviewed --hash output, required with --stage")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run without sudo")
    if bool(args.stage) != bool(args.manifest):
        parser.error("use --stage and --manifest together")
    if args.allow_default_change and not args.hash:
        parser.error("--allow-default-change requires --hash")
    home = args.home.resolve(strict=True)
    root = home / ".mlx-serve"
    layout = inventory(home, args.model, allow_default_change=args.allow_default_change)
    if args.stage:
        dest = args.stage.absolute()
        count = rehearse(root, layout, json.loads(args.manifest.read_text()), dest)
        print(f"{count} assets copied")
    else:
        print(json.dumps(manifest(root, layout) if args.hash else layout, sort_keys=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, service.Problems) as exc:
        sys.exit(f"layout: {exc}")
