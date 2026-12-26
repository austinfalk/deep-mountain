#!/usr/bin/env python3
"""Prepare or verify one temporary system job. Neither operation starts or installs anything."""
import argparse
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import stat
import subprocess
import sys
import tempfile

import asset_copy
import cache_trial
import layout
import service

BASE = Path("/private/var/db/deep-mountain")
PORT = 19876
SETTINGS = "runtime-home/.mlx-serve/model-settings.json"
JOB = service.LABEL + "-trial"
SCHEMA = "deep-mountain/trial/v1"
SELECTION_SCHEMA = "deep-mountain/selection-trial/v1"


def account(name):
    user = pwd.getpwnam(name)
    group = grp.getgrgid(user.pw_gid)
    if (user.pw_name != name or user.pw_uid <= 0 or user.pw_gid <= 0 or group.gr_name != name
            or user.pw_shell != "/usr/bin/false" or not re.fullmatch(r"_[a-z][a-z0-9_]*", name)
            or not re.fullmatch(r"/private/var/db/[A-Za-z0-9_-]+", user.pw_dir)
            or user.pw_dir.casefold() == str(BASE).casefold()):
        raise ValueError("expected a separate non-login account with a private group and independent home")
    return user


def location(tag):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", tag):
        raise ValueError("invalid trial name")
    return BASE / "trials" / tag


def check_packs(links):
    # The engine lists each pack only once. Drafters may still be shared.
    packs = [target for path, target in links.items() if path.startswith("served/")]
    if len(set(packs)) != len(packs):
        raise ValueError("multiple trial models serve the same pack")


def plan_for(home, review, *, installed_selection=False):
    """Derive launch flags from pinned inputs, independent of the login's argv."""
    catalog = json.loads(service.SERVE_JSON.read_bytes())
    if installed_selection:
        # Use the installation as the authority. A subset in the review must fail comparison.
        inventory = layout.inventory(home)
        if len(inventory["models"]) < 2:
            raise ValueError("an installed selection needs multiple models")
        default = catalog["default"]
    else:
        default, = review["models"]
        inventory = layout.inventory(home, [default])
    layout.reviewed_hashes(inventory, review)
    asset_copy._layout(review["sha256"], review["links"])
    check_packs(review["links"])
    recipes = {}
    for name, pin in (inventory["recipe_pins"] if "recipe_pins" in inventory else inventory["commits"]).items():
        recipe, _ = layout.recipe_inputs(service.paths(home)["recipes"], name, pin)
        if recipe.get("withdrawn") or recipe["model"] != name:
            raise ValueError("invalid trial recipe")
        recipes[name] = recipe
    if installed_selection:
        # As in service.plan, identical flags and a common build name cannot establish engine compatibility.
        check = service.recipe_check()
        schema = json.loads(check.SCHEMA.read_bytes())
        if any(check.validate(r.get("engine"), schema["properties"]["engine"], schema) for r in recipes.values()):
            raise ValueError("invalid trial engine")
        if len({check.canonical(r["engine"]) for r in recipes.values()}) != 1:
            raise ValueError("trial recipes pin different engines, patches included")
    args, errors = service.merge_args(recipes, catalog["args"])
    if errors or catalog["env"] != "per-model":
        raise ValueError("invalid trial recipe or environment")
    models = {model: {"settings": inventory["settings"][model]} for model in inventory["models"]}
    return {"models": models, "default": default,
            "build": inventory["build"] + "/mlx-serve", "ctx": int(args["--ctx-size"]), "args": args, "env": {}}


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def trial_model(plan, schema):
    """Only an explicit selection review can enable model directory discovery."""
    if schema == SCHEMA and len(plan["models"]) == 1:
        return plan["default"]
    if schema in (SELECTION_SCHEMA, cache_trial.SCHEMA) and len(plan["models"]) > 1:
        return None
    raise ValueError("trial schema and model count disagree")


def render(plan, user, tag, *, schema=SCHEMA, cache_dir=None):
    if PORT == service.PORT:
        raise ValueError("a trial requires a separate port")
    root = location(tag)
    home = root / "runtime-home"
    assets = root / "release"
    key = root / "secrets/trial-key"
    spec = service.file_spec(plan, assets, key, user.pw_uid, PORT, trial_model(plan, schema))
    # Only validated names and fixed paths enter the profile. Never interpolate recipe options.
    profile = f"""(version 1)
(allow default)
(deny network*)
(allow network-bind network-inbound (local ip "localhost:{PORT}"))
(deny file-write*)
(deny file-read* (subpath "/Users") (subpath "/private/var/root") (subpath "{user.pw_dir}"))
(deny process-fork)
(deny process-exec)
(allow process-exec (literal "{spec['argv'][0]}"))
"""
    job = {"Label": JOB, "UserName": user.pw_name, "GroupName": user.pw_name, "InitGroups": False,
           "ProcessType": "Interactive", "WorkingDirectory": str(root), "Umask": 0o077,
           "ProgramArguments": [str(root / "trial-exec"), str(BASE / "gate"), str(root / "enabled"),
                                str(home), service.SANDBOX_EXEC, "-f", str(root / "trial.sb"), *spec["argv"]],
           "RunAtLoad": False, "KeepAlive": False}
    settings = service.served_settings(plan, service.asset_paths(assets))
    if schema == cache_trial.SCHEMA:
        files = cache_trial.jobs(root, cache_dir, job, profile)
    else:
        if cache_dir is not None:
            raise ValueError("unexpected cache policy")
        files = {"job.plist": plistlib.dumps(job), "trial.sb": profile.encode()}
    return {**files, SETTINGS: encode(settings)}, spec


def prepare(home, review, name, tag, launcher, out, *, installed_selection=False, cache_dir=None):
    user = account(name)
    if user.pw_uid == os.geteuid():
        raise ValueError("prepare from a separate login")
    plan = plan_for(home, review, installed_selection=installed_selection)
    schema = SELECTION_SCHEMA if installed_selection else SCHEMA
    if cache_dir is not None:
        if not installed_selection:
            raise ValueError("cache trial requires the installed selection")
        schema = cache_trial.SCHEMA
        cache_dir = cache_trial.canonical(cache_dir)
    files, spec = render(plan, user, tag, schema=schema, cache_dir=cache_dir)
    digest = asset_copy.digest(launcher.parent, launcher.name)
    record = {"schema": schema, "tag": tag, "account": name, "gid": user.pw_gid, "spec": spec, "plan": plan,
              "launcher_sha256": digest, "assets": review,
              "generated": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    if cache_dir is not None:
        record["cache_dir"] = cache_dir
    layout.scratch_destination(home / ".mlx-serve", out)
    asset_copy._check_mode(out.parent, stat.S_IFDIR | 0o700)
    asset_copy._no_acl([out.parent])
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        for path, data in {**files, "trial.json": encode(record), "client.json": encode(spec)}.items():
            target = Path(tmp) / path
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(data)
            target.chmod(0o600)
        asset_copy._publish(Path(tmp), out)


def protected(path, kind, gid=None):
    info = path.lstat()
    if (info.st_uid != 0 or stat.S_IFMT(info.st_mode) != kind or info.st_mode & 0o7022
            or (gid is not None and (info.st_gid != gid or info.st_mode & 0o007))):
        raise ValueError("unexpected type, ownership or permissions on protected path")
    if kind == stat.S_IFREG and info.st_nlink != 1:
        raise ValueError("expected a single-link file")
    asset_copy._no_acl([path])


def verify(record, *, phase=None, previous=None, passed=()):
    """Check against a separately reviewed record under the actual serving identity."""
    if record["schema"] != cache_trial.SCHEMA:
        if phase is not None or previous is not None or passed or "cache_dir" in record:
            raise ValueError("unexpected cache trial options")
        return _verify(record, None, None, ())
    if phase not in cache_trial.PHASES:
        raise ValueError("cache trials require an explicit phase")
    # The administrator must coordinate maintenance separately. Exclude the
    # launcher and other verifiers for the duration of the filesystem checks.
    for parent in (*reversed(BASE.parents), BASE):
        protected(parent, stat.S_IFDIR)
    protected(BASE / "gate", stat.S_IFREG, os.getegid())
    with (BASE / "gate").open("rb") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _verify(record, phase, previous, passed)


def _verify(record, phase, previous, passed):
    user = account(record["account"])
    if os.geteuid() != user.pw_uid or os.getegid() != user.pw_gid or record["gid"] != user.pw_gid:
        raise ValueError("wrong trial identity")
    root = location(record["tag"])
    plan, assets = record["plan"], record["assets"]
    check_packs(assets["links"])
    ids = set(plan["models"])
    if (assets["build"] + "/mlx-serve" != plan["build"]
            or len(assets["models"]) != len(ids) or set(assets["models"]) != ids
            or assets["settings"] != {i: plan["models"][i]["settings"] for i in ids}
            or {k for k in assets["links"] if k.startswith("served/")} != {"served/" + i for i in ids}
            or any(k.startswith("served/") for k in assets["sha256"])):
        raise ValueError("trial assets differ from selected models")
    files, spec = render(plan, user, record["tag"], schema=record["schema"], cache_dir=record.get("cache_dir"))
    if spec != record["spec"] or record["generated"] != {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}:
        raise ValueError("rendered job differs from review")
    for parent in reversed(root.parents):
        protected(parent, stat.S_IFDIR)
    protected(BASE / "gate", stat.S_IFREG, user.pw_gid)
    if not os.access(BASE / "gate", os.R_OK):
        raise ValueError("inaccessible trial gate")
    # Enumerate each directory before descending. Never follow a link to verify a regular asset.
    dirs = asset_copy._layout(assets["sha256"], assets["links"])
    expected = {"release/" + k: v for k, v in assets["sha256"].items()}
    expected.update(record["generated"])
    expected["trial-exec"] = record["launcher_sha256"]
    links = {"release/" + k: v for k, v in assets["links"].items()}
    paths = {Path(p) for p in (*expected, *links, "secrets/trial-key")}
    if phase:
        paths.update(Path(name) for name in cache_trial.LOGS)
    folders = {Path("release") / d for d in dirs} | {d for p in paths for d in p.parents}
    for folder in sorted(folders):
        protected(root / folder, stat.S_IFDIR, user.pw_gid)
        children = {p.name for p in paths | folders if p != folder and p.parent == folder}
        if {p.name for p in (root / folder).iterdir()} != children:
            raise ValueError("missing or unexpected trial entry")
    for path, target in links.items():
        link = root / path
        if link.lstat().st_uid != 0 or os.readlink(link) != target:
            raise ValueError("wrong served or drafter link")
    for path, digest in expected.items():
        protected(root / path, stat.S_IFREG, user.pw_gid)
        if asset_copy.digest(root, path) != digest:
            raise ValueError("trial file differs from review")
    for executable in (root / "trial-exec", Path(spec["argv"][0])):
        if not os.access(executable, os.X_OK):
            raise ValueError("trial executable is inaccessible")
    checkpoint = None
    if phase:
        checkpoint = cache_trial.check(record, root, phase, previous, passed)
    key = root / "secrets/trial-key"
    if not stat.S_ISREG(key.lstat().st_mode):
        raise ValueError("expected a regular trial key")
    asset_copy._no_acl([key])
    if service.file_launch(plan, root / "release", key, PORT, trial_model(plan, record["schema"])) != spec:
        raise ValueError("credential preflight differs from review")
    return checkpoint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    p = actions.add_parser("prepare", allow_abbrev=False)
    p.add_argument("--installed-selection", action="store_true",
                   help="require the complete installed selection of two or more models")
    p.add_argument("--cache-dir", help="opt in to two starts using the service account's Darwin cache directory")
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--account", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--launcher", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    v = actions.add_parser("verify", allow_abbrev=False)
    v.add_argument("--sha256", required=True, help="independently reviewed trial.json digest, file on stdin")
    v.add_argument("--phase", choices=cache_trial.PHASES)
    v.add_argument("--previous", help="checkpoint printed by the preceding cache verification")
    v.add_argument("--passed-model", action="append", default=[], help="attest a successful probe, once per model")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run without sudo")
    if args.action == "prepare":
        prepare(Path.home().resolve(), json.loads(args.manifest.read_bytes()), args.account, args.tag,
                args.launcher, args.out, installed_selection=args.installed_selection, cache_dir=args.cache_dir)
    else:
        data = sys.stdin.buffer.read(4 * 1024 * 1024)
        if len(data) == 4 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != args.sha256:
            raise ValueError("review digest mismatch")
        checkpoint = verify(json.loads(data), phase=args.phase, previous=args.previous, passed=args.passed_model)
        if checkpoint:
            print("Next checkpoint", checkpoint)
        print("Trial files verified. No enable marker. Launch state not checked.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, service.Problems):
        sys.exit("trial preflight failed. Check the review, account, protected paths and file contents.")
