"""Render the local App Sandbox trial without reading a key or invoking a login launcher."""
import json
import os
from pathlib import Path
import plistlib
import re

import app_assets
import app_build
import app_bundle
import asset_copy
import service


def plan(models=()):
    """Use only checked local recipes and the same command-line and setting rules as the service."""
    catalog = json.loads(service.SERVE_JSON.read_bytes())
    registry = json.loads(service.REGISTRY.read_bytes())
    checker = service.recipe_check()
    errors = service.check_serve(catalog, registry) + checker.check_registry(registry)
    if errors or registry.get("schema") != checker.LOCAL or catalog["env"] != "per-model":
        raise ValueError("expected the local catalog with per-model settings")
    selected = list(models or catalog["models"])
    default = catalog.get("app_default")
    if default is None:
        raise ValueError("the signed app needs an explicit app_default")
    if (len(selected) != len(set(selected)) or default not in selected or
            not set(selected) <= catalog["models"].keys()):
        raise ValueError("select the default and each optional model at most once")

    ids = [default, *sorted(set(selected) - {default})]
    specs = {i: catalog["models"][i] for i in ids}
    recipes = {}
    for name in sorted({m["recipe"] for m in specs.values()}):
        pin = registry["recipes"][name]
        recipe, _ = checker.local_inputs(name, pin, service.ROOT)
        if recipe.get("withdrawn") or recipe["model"] != name or checker.check(recipe):
            raise ValueError(f"unavailable recipe {name}")
        app_build.candidate(service.ROOT / pin["path"])
        recipes[name] = recipe
    args, errors = service.merge_args(recipes, catalog["args"])
    env, limits, problems = service.env_per_model(recipes)
    if env or problems or errors or not (args.get("--ctx-size") or "").isdigit():
        raise ValueError("incompatible launch options")
    return {"default": default, "models": {i: {"settings": limits[m["recipe"]]} for i, m in specs.items()},
            "args": args, "env": env, "ctx": int(args["--ctx-size"]),
            "build": str(Path("builds") / app_build.VERSION / app_bundle.ENGINE)}


def assets(app):
    return app / "Contents/Resources/Assets"


def settings(app, config):
    return service.served_settings(config, {"served": assets(app) / "served"})


def receipt(app, identity, team, reviewed, models=()):
    """Bind code, resource seal and selected packs to a private record before a trial."""
    if (os.geteuid() == 0 or app.suffix != ".app" or app.resolve(strict=True) != app or
            not re.fullmatch("[A-F0-9]{40}", identity or "") or not re.fullmatch("[A-Z0-9]{10}", team or "")):
        raise ValueError("expected physical local app, signing identity and non-root caller")
    config = plan(models)
    inventory, files, links = app_assets.selection(Path.home(), reviewed, models)
    if inventory["settings"] != {i: m["settings"] for i, m in config["models"].items()}:
        raise ValueError("settings differ from the reviewed selection")
    contents = app / "Contents"
    expected = {app: {"Contents"}, contents: {"Frameworks", "Info.plist", "MacOS", "Resources", "_CodeSignature"},
                contents / "Frameworks": {*app_bundle.LIBS, "mlx.metallib"},
                contents / "MacOS": {app_bundle.ENGINE}, contents / "_CodeSignature": {"CodeResources"},
                contents / "Resources": {"Assets", "LICENSE", "LICENSE-APACHE-2.0", "NOTICE", "mlx.metallib"}}
    code = {}
    shader = contents / "Frameworks/mlx.metallib"
    for directory, entries in expected.items():
        if (directory.is_symlink() or not directory.is_dir() or
                {p.name for p in directory.iterdir()} != entries):
            raise ValueError("unexpected bundle structure")
        for name in sorted(entries):
            path = directory / name
            if path not in expected and path != assets(app) and path != shader:
                rel = str(path.relative_to(app))
                code[rel] = asset_copy.digest(app, rel)
    if os.readlink(shader) != "../Resources/mlx.metallib":
        raise ValueError("unexpected Metal shader link")
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (info.get("CFBundleExecutable") != app_bundle.ENGINE or info.get("CFBundleIdentifier") != app_bundle.APP_ID):
        raise ValueError("unexpected app metadata")
    for name in app_bundle.LIBS:
        library = contents / "Frameworks" / name
        app_bundle.check_paths(library, False)
        app_bundle.verify_signature(library, identity, team, app=False)
    app_bundle.check_paths(contents / "MacOS" / app_bundle.ENGINE, True)
    app_bundle.verify_signature(app, identity, team, app=True)
    app_assets.verify(app, files, links)
    return {"schema": "deep-mountain/local-app/v1", "plan": config, "code": code,
            "inputs": {"recipe_engine": app_build.BASE_SHA256, "additional_patch": app_build.PATCH},
            "sha256": files, "links": links}


def render(app, config, port, listener, control, key, *, catalog_only=False):
    """File descriptor numbers, never a key or its source path, reach argv."""
    if (type(port) is not int or not 1024 < port <= 65535 or port == service.PORT
            or not app.is_absolute() or ".." in app.parts or app.suffix != ".app"):
        raise ValueError("invalid trial port or bundle")
    fds = (listener, control, key)
    if any(type(n) is not int or n < 3 for n in fds) or len(set(fds)) != 3:
        raise ValueError("expected three distinct inherited descriptors")
    spec = service.file_spec(config, assets(app), Path("/dev/fd") / str(key), os.getuid(), port, None)
    args = spec["argv"]
    args[0] = str(app / "Contents/MacOS" / app_bundle.ENGINE)
    if catalog_only:
        # No default preload. The catalog check performs no generation.
        del args[1:3]
    return args + ["--serve", "--reserved-fds", f"{listener},{control}"]
