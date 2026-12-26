#!/usr/bin/env python3
"""Print or verify public App Sandbox candidate inputs offline. No release or authorization."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "serve"))
import app_build
import app_bundle
import app_plan
import service


def check_clients(plan, catalog):
    """Exercise the normal client renderer on the app selection in memory. No endpoint or key access."""
    clients = {i: {k: catalog[i][k] for k in ("name", "thinking", "input")} for i in plan["models"]}
    files = service.client_files(dict(plan, clients=clients), "https://example.invalid")
    default = plan["default"]
    pi = json.loads(files["pi-settings.json"])
    models = json.loads(files["pi-models.json"])["providers"]["tailnet"]["models"]
    code = json.loads(files["opencode.json"])
    if (pi["defaultModel"] != default or pi["defaultProvider"] != "tailnet" or
            [m["id"] for m in models] != list(plan["models"]) or
            code["model"] != "tailnet/" + default or
            list(code["providers"]["tailnet"]["models"]) != list(plan["models"]) or
            [s for s in files["openai.env"].decode().splitlines() if s.startswith("OPENAI_MODEL=")]
            != ["OPENAI_MODEL=" + default]):
        raise ValueError("client selection differs from the app")


def snapshot():
    """Use the trial's full catalog. plan checks every recipe, manifest and base engine pin."""
    plan = app_plan.plan()
    serve = service.SERVE_JSON.read_bytes()
    registry = service.REGISTRY.read_bytes()
    catalog = json.loads(serve)["models"]
    pins = json.loads(registry)["recipes"]
    if len(catalog) != 4 or {m["recipe"] for m in catalog.values()} != pins.keys():
        raise ValueError("expected the four-route candidate")
    # Use the worker's numeric and bare-flag allowlist. No file or key is opened.
    service.file_spec(plan, Path("/Assets"), Path("/dev/fd/3"), os.getuid(), 19876, None)
    check_clients(plan, catalog)
    rights = app_bundle.RIGHTS
    if len(rights) != 1 or rights.get("com.apple.security.app-sandbox") is not True:
        raise ValueError("unexpected entitlement policy")

    engine = app_build.candidate(service.ROOT / pins[catalog[plan["default"]]["recipe"]]["path"])
    patches = engine["patches"]
    if len(patches) != 7 or patches[-1] != app_build.PATCH:
        raise ValueError("expected six shared patches and one service patch")
    digest = hashlib.sha256()
    for patch in patches:
        data = (service.ROOT / patch["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != patch["sha256"]:
            raise ValueError("patch bytes differ from pin")
        digest.update(data)

    return {
        "schema": "deep-mountain/app-candidate/v1",
        "serve_sha256": hashlib.sha256(serve).hexdigest(),
        "recipes_sha256": hashlib.sha256(registry).hexdigest(),
        "default": plan["default"],
        "models": {name: {"recipe": m["recipe"], "pack": m["pack"], "settings": plan["models"][name]["settings"]}
                   for name, m in catalog.items()},
        "args": plan["args"],
        "recipes": pins,
        "engine": {"commit": engine["commit"], "recipe_engine_sha256": app_build.BASE_SHA256,
                   "additional_patch": app_build.PATCH, "patches_sha256": digest.hexdigest()},
        "entitlements": rights,
    }


def render(inputs):
    return json.dumps(inputs, sort_keys=True, indent=2, allow_nan=False) + "\n"


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--print", action="store_true", dest="generate", help="write canonical JSON to stdout")
    mode.add_argument("manifest", type=Path, nargs="?", help="candidate JSON to verify")
    args = cli.parse_args(argv)
    try:
        current = snapshot()
        expected = render(current)
        if args.generate:
            sys.stdout.write(expected)
            return 0
        raw = args.manifest.read_bytes()
        if raw == expected.encode():
            return 0
        old = json.loads(raw)
        fields = [k for k in current if not isinstance(old, dict) or k not in old or render(current[k]) != render(old[k])]
        print("Candidate input drift in " + (", ".join(fields) or "extra fields or formatting"), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, service.Problems):
        print("Cannot verify candidate JSON, catalog, recipe pins, patch bytes or policy.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
