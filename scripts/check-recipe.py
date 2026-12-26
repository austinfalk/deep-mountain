#!/usr/bin/env python3
"""Check a model directory's recipe.json against schema/recipe.v1.json, then what a schema cannot say: its launch_sha256,
its patches' checksums and that the files it names exist, and that it holds no personal path or token.

  python3 scripts/check-recipe.py [--repo DIR] [RECIPE]   # RECIPE defaults to DIR/recipe.json; DIR to the current directory
  python3 scripts/check-recipe.py --hash RECIPE           # print the launch_sha256 the recipe should hold
  python3 scripts/check-recipe.py --registry [FILE]       # check recipes.json (default: this repo's)

The launch hash is the sha256 of the canonical JSON (sorted keys, no spaces, UTF-8) of {engine, weights, launch}:
every bench run records it, so a result is bound to the whole launch, not only the binary. Exits 1 with a FAIL
line for each problem. Standard library only.
"""
import argparse, hashlib, json, math, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "recipe.v1.json"
REGISTRY = ROOT / "recipes.json"
HASHED = ("engine", "weights", "launch")
PERSONAL = re.compile(r"/(Users|home)/[A-Za-z0-9][A-Za-z0-9._-]*")
# The shapes check-public.sh scans for.
TOKEN = re.compile(r"(^|[^A-Za-z0-9_-])(hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{20,}|sk-(proj|ant|svcacct|admin)-[A-Za-z0-9_-]{20,}"
                   r"|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool,
         "null": type(None)}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def launch_sha256(recipe):
    return hashlib.sha256(canonical({k: recipe.get(k) for k in HASHED})).hexdigest()


def is_type(v, t):
    if isinstance(v, bool) and t in ("integer", "number"):
        return False
    return isinstance(v, TYPES[t])


def validate(v, s, root, where="recipe"):
    """Errors for v against schema s: the subset of JSON Schema recipe.v1.json uses."""
    if "$ref" in s:
        s = root["$defs"][s["$ref"].rsplit("/", 1)[1]]
    errs = []
    if "anyOf" in s:
        tries = [validate(v, o, root, where) for o in s["anyOf"]]
        if all(tries):
            errs.append(f"{where}: matches none of its forms ({'; '.join(min(tries, key=len))})")
        return errs
    if "not" in s and not validate(v, s["not"], root, where):
        return [f"{where}: {v!r} is not allowed"]
    if "const" in s and v != s["const"]:
        return [f"{where}: must be {s['const']!r}"]
    if "enum" in s and v not in s["enum"]:
        return [f"{where}: {v!r} is not one of {s['enum']}"]
    t = s.get("type")
    if t and not any(is_type(v, x) for x in ([t] if isinstance(t, str) else t)):
        return [f"{where}: must be {t}, not {type(v).__name__}"]
    if isinstance(v, str):
        # JSON Schema's $ ends the string; Python's also matches before a final newline.
        if "pattern" in s and not re.search(s["pattern"].replace("$", r"\Z"), v):
            errs.append(f"{where}: {v!r} does not match {s['pattern']}")
        if len(v) < s.get("minLength", 0):
            errs.append(f"{where}: is empty")
    if isinstance(v, float) and not math.isfinite(v):
        errs.append(f"{where}: {v} is not a number")
    elif isinstance(v, (int, float)) and not isinstance(v, bool) and "minimum" in s and v < s["minimum"]:
        errs.append(f"{where}: below {s['minimum']}")
    if isinstance(v, list) and "items" in s:
        for i, x in enumerate(v):
            errs += validate(x, s["items"], root, f"{where}[{i}]")
    if isinstance(v, dict):
        props = s.get("properties", {})
        errs += [f"{where}: lacks {k}" for k in s.get("required", []) if k not in v]
        for k, x in v.items():
            if "propertyNames" in s:
                errs += validate(k, s["propertyNames"], root, f"{where} key {k!r}")
            if k in props:
                errs += validate(x, props[k], root, f"{where}.{k}")
            elif s.get("additionalProperties") is False:
                errs.append(f"{where}: unknown field {k}")
            elif isinstance(s.get("additionalProperties"), dict):
                errs += validate(x, s["additionalProperties"], root, f"{where}.{k}")
    return errs


def strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)


def check(recipe, repo=None):
    """FAIL lines for a parsed recipe; with repo, its files are checked too."""
    root = json.loads(SCHEMA.read_text(encoding="utf-8"))
    fails = validate(recipe, root, root)
    models = json.loads(REGISTRY.read_text(encoding="utf-8")).get("recipes") or {}
    if isinstance(recipe, dict) and isinstance(recipe.get("model"), str) and recipe["model"] not in models:
        fails.append(f"model {recipe['model']!r} is not in recipes.json ({', '.join(models)})")
    for s in strings(recipe):
        if PERSONAL.search(s):
            fails.append(f"a personal path: {PERSONAL.search(s).group(0)}: use a path in the repo or ~")
        if TOKEN.search(s):
            fails.append("a token: never write one in a recipe")
    if fails:
        return fails  # the rest assumes the shape holds
    if recipe["launch_sha256"] != launch_sha256(recipe):
        fails.append(f"launch_sha256 is {recipe['launch_sha256']}, but engine+weights+launch hash to "
                     f"{launch_sha256(recipe)}: update it, which starts the evidence over")
    if repo is not None:
        for p in recipe["engine"]["patches"]:
            f = (repo.parent.parent if repo.parent.name == "recipes" else repo) / p["path"]
            if not f.is_file():
                fails.append(f"engine.patches: {p['path']} is not in the repo")
            elif hashlib.sha256(f.read_bytes()).hexdigest() != p["sha256"]:
                fails.append(f"engine.patches: {p['path']} does not hash to its sha256")
        pack = recipe["weights"]["pack"]
        if "manifest_sha256" in pack and (repo / pack["manifest"]).is_file() \
                and hashlib.sha256((repo / pack["manifest"]).read_bytes()).hexdigest() != pack["manifest_sha256"]:
            fails.append(f"weights.pack: {pack['manifest']} does not hash to its manifest_sha256")
        named = [recipe["bench"]["noise"], recipe["bench"]["settings"]] + [
            w[k] for w in recipe["weights"].values() for k in ("manifest", "make") if k in w]
        fails += [f"{n} is not in the repo" for n in named if not (repo / n).is_file()]
    return fails


LOCAL = "deep-mountain/recipes/v2"


def local_entry(name, entry):
    """Validate the path and content pins without accessing the filesystem."""
    if (not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name)
            or not isinstance(entry, dict) or set(entry) != {"path", "sha256", "manifests"}
            or entry["path"] != f"recipes/{name}"):
        raise ValueError(f"invalid local recipe entry for {name}")
    hashes = entry["manifests"]
    if (not isinstance(hashes, dict) or not {"pack", "source"} <= hashes.keys() <= {"pack", "source", "draft"}
            or any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v)
                   for v in [entry["sha256"], *hashes.values()])):
        raise ValueError(f"invalid content pins for {name}")


def local_inputs(name, entry, root=ROOT):
    """Verify each input once and return the bytes actually checked."""
    local_entry(name, entry)
    base = root / entry["path"]

    def read(path, expected):
        if not path.is_relative_to(root) or ".." in path.parts or not path.is_file():
            raise ValueError(f"unsafe or missing recipe input for {name}")
        if path.resolve(strict=True) != path:
            raise ValueError(f"unsafe recipe input for {name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"{name}: {path.name} differs from its digest")
        return data

    recipe = json.loads(read(base / "recipe.json", entry["sha256"]))
    errors = check(recipe)
    if errors or recipe["model"] != name:
        raise ValueError(f"{name}: " + ("; ".join(errors) or "recipe model mismatch"))
    inputs = {k: w["manifest"] for k, w in recipe["weights"].items() if "manifest" in w}
    if inputs.keys() != entry["manifests"].keys():
        raise ValueError(f"{name}: incomplete manifest pins")
    blobs = {role: read(base / path, entry["manifests"][role]) for role, path in inputs.items()}
    if recipe["weights"]["pack"].get("manifest_sha256", entry["manifests"]["pack"]) != entry["manifests"]["pack"]:
        raise ValueError(f"{name}: pack digest mismatch")
    for patch in recipe["engine"]["patches"]:
        read(root / patch["path"], patch["sha256"])
    return recipe, blobs


def check_local(reg, root):
    errors = check_registry(reg)
    if errors:
        return errors
    entries = reg["recipes"]
    if set(entries) != {p.parent.name for p in (root / "recipes").glob("*/recipe.json")}:
        errors.append("recipes.json: registry and local recipe folders disagree")
    engines = set()
    for name, entry in entries.items():
        try:
            recipe, _ = local_inputs(name, entry, root)
            engines.add(canonical(recipe["engine"]))
            errors += check(recipe, root / entry["path"])
        except (ValueError, OSError) as error:
            errors.append(f"{name}: {error}")
    if len(engines) > 1:
        errors.append("local recipes must agree on the shared engine and patches")
    return errors


def check_registry(reg):
    """Check local content pins or the legacy registry format used by older releases."""
    if not isinstance(reg, dict) or not isinstance(reg.get("recipes", {}), dict):
        return ["recipes.json: must be an object whose recipes is an object"]
    fails = []
    if reg.get("schema") == LOCAL:
        if set(reg) != {"schema", "recipes"} or not reg.get("recipes"):
            return ["recipes.json: expected a nonempty local registry"]
        for name, entry in reg["recipes"].items():
            try:
                local_entry(name, entry)
            except ValueError as error:
                fails.append(str(error))
        return fails
    if reg.get("schema") != "deep-mountain/recipes/v1":
        fails.append("recipes.json: schema must be deep-mountain/recipes/v1")
    for model, e in (reg.get("recipes") or {}).items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", model):
            fails.append(f"recipes.json: {model!r} is not a model name")
        if not isinstance(e, dict) or set(e) != {"repo", "commit"}:
            fails.append(f"recipes.json: {model} needs exactly repo and commit")
            continue
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", str(e["repo"])):
            fails.append(f"recipes.json: {model}: repo {e['repo']!r} is not OWNER/NAME")
        if e["commit"] is not None and not (isinstance(e["commit"], str) and re.fullmatch(r"[0-9a-f]{40}", e["commit"])):
            fails.append(f"recipes.json: {model}: commit {e['commit']!r} is not a full 40-hex commit sha, or null "
                         "for the default branch's HEAD")
    if not reg.get("recipes"):
        fails.append("recipes.json: no recipes")
    return fails


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("recipe", nargs="?")
    p.add_argument("--repo", help="the model repo the recipe's paths are in (default: the current directory)")
    p.add_argument("--hash", action="store_true", help="print the recipe's launch_sha256 and exit")
    p.add_argument("--registry", nargs="?", const=str(REGISTRY), help="check recipes.json instead")
    a = p.parse_args(argv)
    if a.registry:
        try:
            source = Path(a.registry).resolve()
            reg = json.loads(source.read_text(encoding="utf-8"))
            if isinstance(reg, dict) and reg.get("schema") == LOCAL:
                fails = check_local(reg, source.parent)
            elif source == REGISTRY:
                fails = ["the checkout requires the local v2 recipe registry"]
            else:
                fails = check_registry(reg)
        except (OSError, ValueError) as e:
            fails = [f"{a.registry}: {e}"]
        what = f"recipes.json: {a.registry}"
    else:
        repo = Path(a.repo or ".").resolve()
        path = Path(a.recipe) if a.recipe else repo / "recipe.json"
        try:
            recipe = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"FAIL {path}: {e}")
            return 1
        if not isinstance(recipe, dict):
            print(f"FAIL {path}: a recipe is a JSON object")
            return 1
        if a.hash:
            print(launch_sha256(recipe))
            return 0
        fails = check(recipe, repo)
        what = f"recipe {path.name}: {recipe.get('model')} {recipe.get('variant')}"
    for f in fails:
        print(f"FAIL {f}")
    if not fails:
        print(f"ok   {what}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
