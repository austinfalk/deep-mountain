#!/usr/bin/env python3
"""Print or verify public App Sandbox candidate inputs offline. No release or authorization."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "serve"))
import app_assets
import app_build
import app_bundle
import app_plan
import app_protected
import layout
import service


SOURCES = (
    "deep-mountain", "schema/recipe.v1.json", "scripts/check-app-candidate.py",
    "scripts/check-recipe.py", "scripts/engine.sh", "scripts/gpu-lock.sh", "serve/build-engine.sh",
    "serve/app_assets.py", "serve/app_background.py", "serve/app_build.py", "serve/app_bundle.py", "serve/app_identity.c",
    "serve/app_lease.py", "serve/app_plan.py", "serve/app_protected.py", "serve/app_reservation.py",
    "serve/app_trial.py", "serve/app_worker.py", "serve/asset_copy.py", "serve/layout.py",
    "serve/app_setup.py", "serve/install.sh", "serve/model_source.py", "serve/prepare_models.py", "serve/spellbreaker.py",
    "serve/spellbreaker.c", "serve/ownership.py", "serve/service.py",
)


def source_digests():
    """Pin the local build and admission code alongside the upstream engine and patch inputs."""
    hashes = {}
    for name in SOURCES:
        path = service.ROOT / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("candidate source redirected")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def check_clients(plan, catalog):
    """Exercise the normal client renderer on the app selection in memory. No endpoint or key access."""
    clients = {i: {k: catalog[i][k] for k in ("name", "thinking", "input")} for i in plan["models"]}
    endpoint = "https://example.invalid"
    files = service.client_files(dict(plan, clients=clients), endpoint)
    default = plan["default"]
    pi = json.loads(files["pi-settings.json"])
    providers = json.loads(files["pi-models.json"])["providers"]
    pi_provider = providers["tailnet"]
    code = json.loads(files["opencode.json"])
    provider = code["providers"]["tailnet"]
    model = "tailnet/" + default
    agents = {name: {"model": model} for name in ("title", "summary", "compaction")}
    env = [s for s in files["openai.env"].decode().splitlines() if s and not s.startswith("#")]
    if (pi["defaultModel"] != default or pi["defaultProvider"] != "tailnet" or pi["enabledModels"] != ["tailnet/*"]
            or pi["defaultThinkingLevel"] != "high" or list(providers) != ["tailnet"]
            or [m["id"] for m in pi_provider["models"]] != list(clients)
            or code["model"] != model or code["agents"] != agents or list(code["providers"]) != ["tailnet"]
            or list(provider["models"]) != list(clients)
            or env != ["OPENAI_BASE_URL=" + endpoint + "/v1", "OPENAI_MODEL=" + default]):
        raise ValueError("client selection differs from the app")
    if (pi_provider["baseUrl"] != endpoint + "/v1" or provider["settings"]["baseURL"] != endpoint + "/v1"
            or pi_provider["apiKey"] != "!cat " + service.CLIENT_KEY
            or provider["settings"]["apiKey"] != "{file:" + service.CLIENT_KEY + "}"):
        raise ValueError("unexpected client endpoint or key reference")


def snapshot():
    """Check every available recipe and pack pin independently of a local selection."""
    plan = app_plan.plan()
    serve = service.SERVE_JSON.read_bytes()
    registry = service.REGISTRY.read_bytes()
    catalog = json.loads(serve)["models"]
    pins = json.loads(registry)["recipes"]
    if {m["recipe"] for m in catalog.values()} != pins.keys():
        raise ValueError("catalog differs from the registered recipes")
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
        "sources_sha256": source_digests(),
        "default": plan["default"],
        "models": {name: {"recipe": m["recipe"], "pack": m["pack"], "app_sha256": m["app_sha256"],
                          "settings": plan["models"][name]["settings"]}
                   for name, m in catalog.items()},
        "args": plan["args"],
        "recipes": pins,
        "engine": {"commit": engine["commit"], "recipe_engine_sha256": app_build.BASE_SHA256,
                   "additional_patch": app_build.PATCH, "patches_sha256": digest.hexdigest()},
        "entitlements": rights,
    }


def render(inputs):
    return json.dumps(inputs, sort_keys=True, indent=2, allow_nan=False) + "\n"


def read_private(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result

    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("oversized local record")
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def reviewed_digests(manifest):
    """Compute proposed content pins for review, never edit the catalog or imply trust."""
    inventory = layout.inventory(Path.home())
    sums = layout.reviewed_hashes(inventory, manifest)
    if set(inventory["models"]) != json.loads(service.SERVE_JSON.read_bytes())["models"].keys():
        raise ValueError("review the full installed selection")
    files = {k: v for k, v in sums.items() if k.startswith(("models/", "drafters/"))}
    return app_assets.pack_digests(files, inventory["links"])


def binding(candidate, build, receipt, models=()):
    """Correlate operator-reviewed records. Only a fresh inspection can establish what was signed."""
    if (not isinstance(build, dict) or set(build) != set(layout.BUILD_FILES) or
            any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in build.values())):
        raise ValueError("invalid build inventory")
    plan = app_plan.plan(models)
    if (set(receipt) != {"schema", "inputs", "plan", "code", "sha256", "links"} or
            render(receipt["plan"]) != render(plan) or list(receipt["plan"]["models"]) != list(plan["models"])):
        raise ValueError("unexpected launch plan")
    app_protected.inventory(receipt)
    pins = app_assets.pack_digests(receipt["sha256"], receipt["links"])
    expected = {name: row["app_sha256"] for name, row in candidate["models"].items()
                if not models or name in plan["models"]}
    if pins != expected:
        raise ValueError("unexpected signed assets")
    for name in ("LICENSE", "LICENSE-APACHE-2.0", "NOTICE", "lib/mlx.metallib"):
        if receipt["code"]["Contents/Resources/" + Path(name).name] != build[name]:
            raise ValueError("changed resource")
    # Mach-O load commands and signatures change in assembly. Bind both records
    # without claiming that the signed bytes equal the unsigned build.
    return hashlib.sha256(render([candidate, build, receipt]).encode()).hexdigest()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--print", action="store_true", dest="generate", help="write canonical JSON to stdout")
    mode.add_argument("--pack-digests", type=Path, metavar="ASSETS",
                      help="derive proposed per-model digests from a reviewed full inventory on the serving Mac")
    mode.add_argument("manifest", type=Path, nargs="?", help="candidate JSON to verify")
    cli.add_argument("--bind", nargs=2, type=Path, metavar=("BUILD", "RECEIPT"),
                     help="print a private digest binding the full local build and inspection records")
    cli.add_argument("--model", action="append", metavar="ID",
                     help="repeat for every signed model including the default (with --bind, default full catalog)")
    args = cli.parse_args(argv)
    if args.model and not args.bind:
        cli.error("--model requires --bind")
    if not args.manifest and args.bind:
        cli.error("--bind requires an existing candidate manifest")
    try:
        if args.pack_digests:
            if os.geteuid() == 0:
                raise ValueError("run as the serving user")
            sys.stdout.write(render(reviewed_digests(read_private(args.pack_digests))))
            return 0
        current = snapshot()
        expected = render(current)
        if args.generate:
            sys.stdout.write(expected)
            return 0
        raw = args.manifest.read_bytes()
        if raw == expected.encode():
            if args.bind:
                build, receipt = map(read_private, args.bind)
                print(binding(current, build, receipt, args.model or ()))
            return 0
        old = json.loads(raw)
        fields = [k for k in current if not isinstance(old, dict) or k not in old or render(current[k]) != render(old[k])]
        print("Candidate input drift in " + (", ".join(fields) or "extra fields or formatting"), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, service.Problems):
        print("Cannot verify candidate inputs or local records.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
