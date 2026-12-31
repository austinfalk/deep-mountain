#!/usr/bin/env python3
"""Verify the offline controller source set. An input digest conveys no launch authority."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
APP = "b910545361222cbcc34e22a18b05a2954ae0de0d12c62c027e475e9ef1b3f883"
MODULES = ("attempt", "credential", "entry", "foreground", "guard", "health", "install", "launch", "link", "listener",
           "login", "manage", "observe", "peer", "protocol", "recovery", "roles", "route", "session", "settings", "site", "stage",
           "startup", "stream", "supervisor", "transition", "transport", "upgrade", "volume", "worker")


def source(name):
    path = ROOT / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("redirected source")
    return path.read_bytes()


def verify_app():
    """Check the reviewed app inputs before running the existing candidate verifier."""
    raw = source("docs/app-candidate.json")
    if hashlib.sha256(raw).hexdigest() != APP:
        raise ValueError("unexpected candidate")
    for name, pin in json.loads(raw)["sources_sha256"].items():
        if hashlib.sha256(source(name)).hexdigest() != pin:
            raise ValueError("candidate source changed")
    subprocess.run([sys.executable, "-IB", ROOT / "scripts/check-app-candidate.py", ROOT / "docs/app-candidate.json"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def snapshot():
    verify_app()
    names = {f"serve/controller_{name}.py" for name in MODULES}
    names.add("serve/controller_observe.c")
    if {p.relative_to(ROOT).as_posix() for p in (ROOT / "serve").glob("controller_*")} != names:
        raise ValueError("unexpected controller source set")
    names.add("scripts/check-controller.py")
    inputs = {"schema": "deep-mountain/controller/v1", "app_candidate_sha256": APP,
              "sources_sha256": {name: hashlib.sha256(source(name)).hexdigest() for name in names}}
    return (json.dumps(inputs, sort_keys=True, indent=2) + "\n").encode()


def record(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("unexpected record")
    return path.read_bytes()


def binding(manifest, path):
    """The caller verifies the private app binding against the actual build and inspection first."""
    digest = record(path, 65)
    if not re.fullmatch(rb"[0-9a-f]{64}\n?", digest):
        raise ValueError("invalid app binding")
    return hashlib.sha256(b"deep-mountain/controller-binding/v1\0" + manifest + digest[:64]).hexdigest()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--print", action="store_true", dest="generate", help="write canonical JSON to stdout")
    mode.add_argument("manifest", type=Path, nargs="?", help="controller JSON to verify")
    cli.add_argument("--bind", type=Path, metavar="FILE", help="combine with the private app binding in FILE")
    args = cli.parse_args(argv)
    if args.bind and not args.manifest:
        cli.error("--bind requires a controller manifest")
    try:
        expected = snapshot()
        if args.generate:
            sys.stdout.write(expected.decode())
        elif record(args.manifest, len(expected)) != expected:
            raise ValueError("controller manifest changed")
        elif args.bind:
            print(binding(expected, args.bind))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError):
        print("Cannot verify controller, app inputs or local binding.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
