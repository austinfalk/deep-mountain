"""Prepare only the selected app packs in a disposable home, without a login install."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

import app_assets
import app_build
import asset_copy
import model_source
import service
import spellbreaker


def _clone(source, dest):
    dest.mkdir(mode=0o700, parents=True)
    for path in source.iterdir():
        target = dest / path.name
        app_assets._clonefile(path, target)
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected an independent model file")


def _convert(source, dest, converter, recipe_dir, spec):
    python = shutil.which("python3.12")
    if not python or not converter or spec["converter"] != app_build.CONVERTER:
        raise ValueError("Inkling needs python3.12 and the pinned engine converter")
    path, expected = converter
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp)
        script, requirements = work / "convert.py", work / "requirements.txt"
        for root, name, out, pin in ((path.parent, path.name, script, expected),
                                    (recipe_dir, spec["requirements"], requirements, spec["requirements_sha256"])):
            with out.open("xb") as output:
                if asset_copy._stream(root, name, output) != pin:
                    raise ValueError(f"wrong conversion input digest: {name}")

        env = {"HOME": tmp, "TMPDIR": tmp, "PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": os.devnull}
        venv = work / "venv"
        interpreter = venv / "bin/python"
        for command in ([python, "-I", "-m", "venv", venv],
                        [interpreter, "-I", "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
                         "--no-input", "--only-binary=:all:", "--require-hashes", "-r", requirements],
                        [interpreter, "-I", script, "--src", source, "--dst", dest]):
            subprocess.run(command, env=env, cwd=work, check=True, umask=0o077)


def prepare(home, cache, models, converter=None):
    """Use the caller's exclusive window. The caller verifies pack_manifest before signing."""
    for directory in (home, cache):
        if directory.resolve(strict=True) != directory:
            raise ValueError("use physical staging directories")
        asset_copy._check_mode(directory, stat.S_IFDIR | 0o700)
    asset_copy._no_acl([home, cache])
    if home.samefile(cache) or any(home.iterdir()) or not models:
        raise ValueError("select packs explicitly and use an empty home separate from the cache")

    catalog = json.loads(service.SERVE_JSON.read_bytes())
    checker = service.recipe_check()
    registry = app_assets.local_registry(catalog, checker)
    paths = service.paths(home)
    groups = {}
    for model in app_assets.selected_ids(catalog, models):
        spec = catalog["models"][model]
        name = spec["recipe"]
        if model not in (name, name + "-spellbreaker") or not service.PACK.fullmatch(spec["pack"]):
            raise ValueError(f"unsupported pack: {model}")
        groups.setdefault(name, {})[model] = paths["models"] / spec["pack"]

    paths["models"].parent.mkdir(mode=0o700)
    paths["models"].mkdir(mode=0o700)
    downloaded = set()
    for name, packs in groups.items():
        entry = registry["recipes"][name]
        recipe, manifests = checker.local_inputs(name, entry, service.ROOT)
        weights = recipe["weights"]

        def download(role):
            dest = cache / entry["manifests"][role]
            model_source.download(weights[role], manifests[role], dest)
            downloaded.add(dest)
            return dest

        if "convert" in weights["pack"]:
            # Convert once directly into a selected pack, even for a variant-only selection.
            base = packs.get(name) or packs[name + "-spellbreaker"]
            _convert(download("source"), base, converter, service.ROOT / entry["path"], weights["pack"]["convert"])
        else:
            base = download("pack")
        for model, pack in packs.items():
            if pack != base:
                _clone(base, pack)
            if model != name:
                print(f"Applying pinned edits for {model}…", flush=True)
                spellbreaker.apply(pack, name, model_source.fetch)

        if "draft" in weights:
            source = download("draft")
            draft = paths["drafters"] / weights["draft"]["ref"].split("@")[0].split("/")[-1]
            _clone(source, draft)
            for pack in packs.values():
                (pack / "drafter").symlink_to(os.path.relpath(draft, pack))
    return downloaded
