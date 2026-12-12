#!/usr/bin/env python3
"""Check the release manifests in releases/: each one's own shape, and the newest against the tree it describes, so
main always holds one tested, installable combination with the record of it. A manifest is a frozen snapshot, which
is why it restates serve.json and recipes.json instead of pointing at them.

  python3 scripts/check-release.py                       every releases/*.json, offline
  python3 scripts/check-release.py --installed [FILE]    the newest release against the installed launch record
                                                         (default: ~/.deep-mountain/serve/launch.json)

The offline run is what check.sh and CI run; it reads nothing outside the repo. --installed answers whether a
release reproduces what this machine serves, as ok/FAIL lines, and exits with the number of failures. The patterns a
release shares with the service (the build, the packs, the env modes, the flags serve/ owns) are imported from
serve/service.py, so the two cannot drift. Exits 1 with a FAIL line for each problem. Standard library only.
"""
import argparse, datetime, hashlib, importlib.util, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASES = ROOT / "releases"


def module(path, name):
    """A sibling script as a module, so what it defines is read from where it is used."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SVC = module(ROOT / "serve" / "service.py", "service")
CR = module(ROOT / "scripts" / "check-recipe.py", "check_recipe")

SCHEMA = "deep-mountain/release/v1"
BLOCKS = ("schema", "name", "date", "serve", "launch", "engine", "recipes", "qualification")
DIMENSIONS = ("speed", "numerics", "gates", "soak", "sandbox")
# What a qualified dimension can say. `fail` is not among them: a release records no failing dimension.
VERDICTS = ("pass", "gain", "neutral", "trade")
# vYY.MM.DD, the release date, and .N from 1 for a second release the same day. Not an engine version: mlx-serve's
# own are YY.MM.N (26.12.2), with no v and a release counter where a release name holds the day.
NAME = re.compile(r"^v(\d{2})\.(\d{2})\.(\d{2})(?:\.([1-9]\d*))?$")
PATCH = re.compile(r"patches/[A-Za-z0-9][A-Za-z0-9._-]*")
FLAG = re.compile(r"--[a-z0-9][a-z0-9-]*")
REPO = re.compile(r"[\w.-]+/[\w.-]+")


def version(name):
    """A release name as the key it sorts by, (YY, MM, DD, N), or None when it is no release name. N is 0 for the
    day's first release. The key is the order: v26.12.12.10 follows v26.12.12.2, and a string sort reverses them."""
    m = NAME.match(name) if isinstance(name, str) else None
    if not m:
        return None
    yy, mm, dd = (int(x) for x in m.group(1, 2, 3))
    try:
        datetime.date(2000 + yy, mm, dd)
    except ValueError:
        return None
    return yy, mm, dd, int(m.group(4) or 0)


def iso(key):
    """The release date a version key stands for."""
    return "20%02d-%02d-%02d" % key[:3]


def newest(dirpath):
    """The manifest with the greatest release version, or None: the one that has to describe the tree as it is."""
    found = {}
    for f in sorted(Path(dirpath).glob("*.json")):
        try:
            rel = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = version(rel.get("name")) if isinstance(rel, dict) else None
        if key is not None and rel["name"] == f.stem:
            found[key] = rel
    return found[max(found)] if found else None


# --- one manifest, offline ---------------------------------------------------------------------------------------
def fields(where, obj, keys):
    """Messages for an object that is not exactly keys."""
    if not isinstance(obj, dict):
        return [f"{where}: must be an object"]
    return ([f"{where}: unknown field {k}" for k in sorted(set(obj) - set(keys))]
            + [f"{where}: lacks {k}" for k in keys if k not in obj])


def hexes(where, v, n, what):
    """A message unless v is a {n}-digit lower-case hex string, as git and sha256sum print one."""
    if isinstance(v, str) and re.fullmatch(f"[0-9a-f]{{{n}}}", v):
        return []
    return [f"{where}: {v!r} is not a {what}, {n} lower-case hex digits"]


def text(where, v, what):
    """A message unless v is a non-empty string."""
    return [] if isinstance(v, str) and v.strip() else [f"{where}: {what}"]


def short(c):
    """The first 12 digits of a sha, as git and the cards print one; anything else as it reads, so no message
    raises on what a file turned out to hold."""
    return c[:12] if isinstance(c, str) else repr(c)


def check_args(where, args):
    """Messages for a flags object: each --flag a string, or null for a bare flag, and none that serve/ sets."""
    if not isinstance(args, dict):
        return [f"{where}: must be an object of flags"]
    errs = []
    for f, v in sorted(args.items()):
        if not FLAG.fullmatch(str(f)):
            errs.append(f"{where}: {f!r} is no flag, which is --lower-case-with-hyphens")
        elif f in SVC.OWNED:
            errs.append(f"{where}: {f} is a flag serve/ sets itself, so no release records it")
        if v is not None and not isinstance(v, str):
            errs.append(f"{where}: {f} is a string, or null for a bare flag")
    return errs


def check_serve(s, recipes):
    """Messages for the serve block: serve.json's choices, as the release froze them."""
    errs = fields("serve", s, ("build", "env", "default", "args", "models"))
    if not isinstance(s, dict):
        return errs
    if not (isinstance(s.get("build"), str) and SVC.BUILD.fullmatch(s["build"])):
        errs.append(f"serve build {s.get('build')!r} is no folder name under ~/.mlx-serve/builds")
    if s.get("env") not in SVC.ENV_MODES:
        errs.append(f"serve env {s.get('env')!r} is one of {', '.join(SVC.ENV_MODES)}")
    errs += check_args("serve args", s.get("args"))
    models = s.get("models")
    if not isinstance(models, dict) or not models:
        return errs + ["serve models: a release serves at least one model"]
    known = recipes if isinstance(recipes, dict) else {}
    for i, m in sorted(models.items()):
        where = f"serve models {i}"
        errs += fields(where, m, ("recipe", "pack"))
        if not isinstance(m, dict):
            continue
        if m.get("recipe") not in known:
            errs.append(f"{where}: recipe {m.get('recipe')!r} is not one this release records "
                        f"({', '.join(sorted(known)) or 'none'})")
        if not (isinstance(m.get("pack"), str) and SVC.PACK.fullmatch(m["pack"])):
            errs.append(f"{where}: pack {m.get('pack')!r} is no folder under ~/.mlx-serve/models")
    packs = [m.get("pack") for m in models.values() if isinstance(m, dict)]
    errs += [f"serve models: two models record pack {x}, which mlx-serve would list once"
             for x in sorted({x for x in packs if isinstance(x, str) and packs.count(x) > 1})]
    if s.get("default") not in models:
        errs.append(f"serve default {s.get('default')!r} is not one of models")
    return errs


def check_launch(launch, s):
    """Messages for the launch block: the flags the process ran with, and the context clients were told."""
    errs = fields("launch", launch, ("ctx", "args"))
    if not isinstance(launch, dict):
        return errs
    ctx = launch.get("ctx")
    if not isinstance(ctx, int) or isinstance(ctx, bool) or ctx <= 0:
        errs.append(f"launch ctx {ctx!r} is not a number of tokens")
        ctx = None
    errs += check_args("launch args", launch.get("args"))
    args = launch["args"] if isinstance(launch.get("args"), dict) else {}
    if ctx is not None and args.get("--ctx-size") != str(ctx):
        errs.append(f"launch args --ctx-size is {args.get('--ctx-size')!r}, and ctx is {ctx}: clients are told ctx")
    settled = s.get("args") if isinstance(s, dict) and isinstance(s.get("args"), dict) else {}
    for f, v in sorted(settled.items()):
        if f not in args:
            errs.append(f"launch args lacks {f}, which serve args settles: the machine's flags are the process's")
        elif args[f] != v:
            errs.append(f"launch args {f} is {args[f]!r}, and serve args settles it at {v!r}")
    return errs


def check_engine(e):
    """Messages for the engine block: the one engine the process ran, patches included."""
    errs = fields("engine", e, ("name", "git", "tag", "commit", "patches", "patches_sha256", "deps",
                                "binary_sha256"))
    if not isinstance(e, dict):
        return errs
    for k in ("name", "git", "tag"):
        errs += text(f"engine {k}", e.get(k), f"the engine's {k}, as the recipe pins it")
    errs += hexes("engine commit", e.get("commit"), 40, "commit sha")
    errs += hexes("engine patches_sha256", e.get("patches_sha256"), 64, "sha256")
    errs += hexes("engine binary_sha256", e.get("binary_sha256"), 64, "sha256")
    patches = e.get("patches")
    if not isinstance(patches, list) or not patches:
        errs.append("engine patches: the patch set the build carries, in the order the recipe applies it")
    else:
        for i, x in enumerate(patches):
            errs += fields(f"engine patches[{i}]", x, ("path", "sha256"))
            if not isinstance(x, dict):
                continue
            if not (isinstance(x.get("path"), str) and PATCH.fullmatch(x["path"])):
                errs.append(f"engine patches[{i}]: path {x.get('path')!r} is no patch in the recipe's patches/")
            errs += hexes(f"engine patches[{i}] sha256", x.get("sha256"), 64, "sha256")
    deps = e.get("deps")
    if not isinstance(deps, dict):
        errs.append("engine deps: what the engine was built against, zig and libllama among them")
    else:
        errs += [f"engine deps: lacks {k}" for k in ("zig", "libllama") if k not in deps]
        for k, d in sorted(deps.items()):
            errs += fields(f"engine deps {k}", d, ("version", "sha256"))
            if isinstance(d, dict):
                errs += text(f"engine deps {k} version", d.get("version"), "the version it was built against")
                errs += hexes(f"engine deps {k} sha256", d.get("sha256"), 64, "sha256")
    return errs


def check_recipes(recipes):
    """Messages for the recipes block: each served model's recipe, at the commit the release installed."""
    if not isinstance(recipes, dict) or not recipes:
        return ["recipes: a release records at least one recipe, at a commit"]
    errs = []
    for n, r in sorted(recipes.items()):
        where = f"recipes {n}"
        errs += fields(where, r, ("repo", "commit", "launch_sha256"))
        if not isinstance(r, dict):
            continue
        if not (isinstance(r.get("repo"), str) and REPO.fullmatch(r["repo"])):
            errs.append(f"{where}: repo {r.get('repo')!r} is not OWNER/NAME")
        errs += hexes(where + " commit", r.get("commit"), 40, "commit sha")
        errs += hexes(where + " launch_sha256", r.get("launch_sha256"), 64, "sha256")
    return errs


def check_qualification(q):
    """Messages for the qualification block: a verdict and its evidence for each of the five dimensions."""
    errs = fields("qualification", q, DIMENSIONS)
    if not isinstance(q, dict):
        return errs
    for d in DIMENSIONS:
        if d not in q:
            continue
        where, v = f"qualification {d}", q[d]
        errs += fields(where, v, ("verdict", "note", "evidence"))
        if not isinstance(v, dict):
            continue
        if v.get("verdict") not in VERDICTS:
            errs.append(f"{where}: verdict {v.get('verdict')!r} is one of {', '.join(VERDICTS)}: a release records "
                        "no failing dimension")
        errs += text(f"{where} note", v.get("note"), "what was measured, and every trade it carries")
        ev = v.get("evidence")
        if not isinstance(ev, list) or not ev or not all(isinstance(x, str) and x.strip() for x in ev):
            errs.append(f"{where}: evidence names at least one card, board or window that holds the measurement")
    return errs


def check_one(rel, stem, dirpath):
    """Messages for one manifest, read offline: its own shape, and the notes beside it. check() prefixes each with
    the file, so nothing here repeats it."""
    if not isinstance(rel, dict):
        return ["a release manifest is a JSON object"]
    errs = ([f"unknown field {k}" for k in sorted(set(rel) - set(BLOCKS))]
            + [f"lacks {k}" for k in BLOCKS if k not in rel])
    if rel.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA}")
    key = version(rel.get("name"))
    if key is None:
        errs.append(f"name {rel.get('name')!r} is no release name: vYY.MM.DD of the release date, with .N from 1 "
                    "for a second release that day (v26.12.12, v26.12.12.1)")
    elif rel["name"] != stem:
        errs.append(f"name is {rel['name']!r}, so this file is releases/{rel['name']}.json")
    elif rel.get("date") != iso(key):
        errs.append(f"date is {rel.get('date')!r}, and {rel['name']} is {iso(key)}")
    notes = Path(dirpath) / f"{stem}.md"
    if not notes.is_file() or not notes.read_bytes().strip():
        errs.append(f"releases/{stem}.md holds the notes this release publishes, and is missing or empty")
    errs += check_serve(rel.get("serve"), rel.get("recipes"))
    errs += check_launch(rel.get("launch"), rel.get("serve"))
    errs += check_engine(rel.get("engine"))
    errs += check_recipes(rel.get("recipes"))
    errs += check_qualification(rel.get("qualification"))
    for s in CR.strings(rel):
        if CR.PERSONAL.search(s):
            errs.append(f"a personal path: {CR.PERSONAL.search(s).group(0)}: write ~/ instead")
        if CR.TOKEN.search(s):
            errs.append("a token: never write one in a release")
    return errs


# --- the newest release against the tree -------------------------------------------------------------------------
def check_tree(rel, serve, registry):
    """Messages for the newest release against serve.json and recipes.json. This is the rule that keeps main
    describing a combination that is recorded, and so what makes recipes.json pin commits there."""
    errs, s = [], rel.get("serve")
    pins = registry.get("recipes") if isinstance(registry.get("recipes"), dict) else {}
    mine = rel.get("recipes") if isinstance(rel.get("recipes"), dict) else {}
    if isinstance(s, dict):
        for k in ("build", "env", "default"):
            if s.get(k) != serve.get(k):
                errs.append(f"serve {k} is {s.get(k)!r}, and serve.json's is {serve.get(k)!r}")
        if s.get("args") != serve.get("args"):
            errs.append(f"serve args are {s.get('args')}, and serve.json's are {serve.get('args')}")
        models = s.get("models") if isinstance(s.get("models"), dict) else {}
        tracked = serve.get("models") if isinstance(serve.get("models"), dict) else {}
        for i in sorted(set(models) | set(tracked)):
            if i not in tracked:
                errs.append(f"serve models record {i}, which serve.json no longer serves")
            elif i not in models:
                errs.append(f"serve.json serves {i}, which this release does not record")
            elif isinstance(models[i], dict):
                errs += [f"serve models {i}: {k} is {models[i].get(k)!r}, and serve.json's is {tracked[i].get(k)!r}"
                         for k in ("recipe", "pack") if models[i].get(k) != tracked[i].get(k)]
    head = []
    for n in sorted(set(mine) | set(pins)):
        if n not in pins:
            errs.append(f"recipes record {n}, which recipes.json no longer lists")
            continue
        if n not in mine:
            errs.append(f"recipes.json lists {n}, which this release does not record")
            continue
        e = pins[n] if isinstance(pins[n], dict) else {}
        r = mine[n] if isinstance(mine[n], dict) else {}
        if e.get("repo") != r.get("repo"):
            errs.append(f"recipes {n}: repo is {r.get('repo')!r}, and recipes.json's is {e.get('repo')!r}")
        if e.get("commit") is None:
            head.append(n)
        elif e.get("commit") != r.get("commit"):
            errs.append(f"recipes {n}: commit is {short(r.get('commit'))}, and recipes.json pins "
                        f"{short(e.get('commit'))}")
    if head:
        errs.append(f"recipes.json reads HEAD for {', '.join(head)} (commit: null): HEAD is the development "
                    f"setting, so pin the commit {rel.get('name')} records before this is committed")
    elif errs:
        errs.append(f"serve.json or recipes.json moved past releases/{rel.get('name')}.json: amend that manifest "
                    "while its release is unpublished, or add the next one (docs/releases.md)")
    return errs


def check(dirpath=RELEASES, serve=None, registry=None):
    """FAIL lines for every releases/*.json in dirpath, and for the newest against serve.json and recipes.json
    (this checkout's unless given)."""
    files = sorted(Path(dirpath).glob("*.json"))
    if not files:
        return [f"FAIL {dirpath}: holds no release manifest"]
    fails = []
    for f in files:
        try:
            rel = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            fails.append(f"FAIL {f.name}: {e}")
            continue
        fails += [f"FAIL {f.name}: {m}" for m in check_one(rel, f.stem, dirpath)]
    last = newest(dirpath)
    if last is None:
        return fails + [f"FAIL {dirpath}: no manifest names a release, so none describes this tree"]
    serve = json.loads(SVC.SERVE_JSON.read_text(encoding="utf-8")) if serve is None else serve
    registry = json.loads(SVC.REGISTRY.read_text(encoding="utf-8")) if registry is None else registry
    return fails + [f"FAIL {last['name']}.json: {m}" for m in check_tree(last, serve, registry)]


# --- the newest release against what is installed ----------------------------------------------------------------
def sha256_of(path):
    """The file's sha256, or None when it cannot be read."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def check_installed(rel, record):
    """ok/FAIL lines for a release against a rendered launch.json: whether this machine runs that release, recipe
    commits, build, launch flags, packs and the engine binary's own hash included."""
    out = []
    expect = lambda ok, good, bad: out.append(f"ok    {good}" if ok else f"FAIL  {bad}")
    install = "run sh deep-mountain/serve/install.sh"
    mine = rel.get("recipes") if isinstance(rel.get("recipes"), dict) else {}
    read = record.get("recipes") if isinstance(record.get("recipes"), dict) else {}
    for n in sorted(set(mine) | set(read)):
        want, got = mine.get(n), read.get(n)
        if not isinstance(want, dict):
            out.append(f"FAIL  {n} is installed and not in the release")
            continue
        if not isinstance(got, dict):
            out.append(f"FAIL  {n} is in the release and not installed: {install}")
            continue
        bad = [f"repo {got.get('repo')}, not {want.get('repo')}"] if got.get("repo") != want.get("repo") else []
        bad += [f"{k} {short(got.get(k))}, not {short(want.get(k))}" for k in ("commit", "launch_sha256")
                if got.get(k) != want.get(k)]
        if got.get("pinned") is not True:
            bad.append("read at HEAD, not at the pin")
        expect(not bad, f"{n} is the release's recipe, pinned at {short(want.get('commit'))}",
               f"{n}: " + "; ".join(bad) + f": {install}")
    s = rel.get("serve") if isinstance(rel.get("serve"), dict) else {}
    launch = rel.get("launch") if isinstance(rel.get("launch"), dict) else {}
    build = Path(record["build"]).parent.name if isinstance(record.get("build"), str) else None
    expect(build == s.get("build"), f"the build is the release's {s.get('build')}",
           f"the build is {build!r}, not the release's {s.get('build')!r}: {install}")
    for k, v, name in (("env_mode", s.get("env"), "env"), ("default", s.get("default"), "default model"),
                       ("ctx", launch.get("ctx"), "context")):
        expect(record.get(k) == v, f"the {name} is the release's {v}",
               f"the {name} is {record.get(k)!r}, not the release's {v!r}: {install}")
    expect(record.get("args") == launch.get("args"), "the launch flags are the release's",
           f"the launch flags are {record.get('args')}, not the release's {launch.get('args')}: {install}")
    want_m = s.get("models") if isinstance(s.get("models"), dict) else {}
    got_m = record.get("models") if isinstance(record.get("models"), dict) else {}
    for i in sorted(set(want_m) | set(got_m)):
        want, got = want_m.get(i), got_m.get(i)
        if not isinstance(want, dict):
            out.append(f"FAIL  {i} is served and not in the release: {install}")
            continue
        if not isinstance(got, dict):
            out.append(f"FAIL  {i} is in the release and not served: {install}")
            continue
        pack = got.get("pack") if isinstance(got.get("pack"), str) else ""
        bad = [f"recipe {got.get('recipe')!r}, not {want.get('recipe')!r}"] \
            if got.get("recipe") != want.get("recipe") else []
        if not pack.endswith("/" + str(want.get("pack"))):
            bad.append(f"pack {pack}, not the release's {want.get('pack')}")
        expect(not bad, f"{i} serves {want.get('pack')} from {want.get('recipe')}",
               f"{i}: " + "; ".join(bad) + f": {install}")
    if isinstance(record.get("build"), str):
        got = sha256_of(Path(record["build"]))
        want = (rel.get("engine") or {}).get("binary_sha256")
        if got is None:
            out.append(f"info  {record['build']} is not readable here, so its sha256 was not compared")
        else:
            expect(got == want, "the engine binary hashes to the release's binary_sha256",
                   f"the engine binary hashes to {short(got)}, not the release's {short(want)}: the build was made "
                   "again, so rebuild it from the release's engine pin or record the new release")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--installed", nargs="?", metavar="FILE", const=str(SVC.paths(Path.home())["launch"]),
                   help="compare the newest release with a rendered launch.json (default: the installed one)")
    a = p.parse_args(argv)
    if not a.installed:
        fails = check()
        for f in fails:
            print(f)
        if not fails:
            print(f"ok   releases: {len(sorted(RELEASES.glob('*.json')))} manifest(s), and the newest, "
                  f"{newest(RELEASES)['name']}, is what serve.json and recipes.json hold")
        return 1 if fails else 0
    rel = newest(RELEASES)
    if rel is None:
        print(f"FAIL  {RELEASES}: no release manifest to compare")
        return 1
    try:
        record = json.loads(Path(a.installed).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"FAIL  no plan recorded at {a.installed} ({type(e).__name__}): run sh deep-mountain/serve/install.sh")
        return 1
    lines = [f"info  {rel['name']} against {a.installed}"] + check_installed(rel, record)
    print("\n".join(lines))
    return sum(line.startswith("FAIL") for line in lines)


if __name__ == "__main__":
    sys.exit(main())
