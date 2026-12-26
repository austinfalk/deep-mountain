#!/usr/bin/env python3
"""Check the release manifests in releases/: each one's own shape on every commit, and the one being cut against the
tree it records. A manifest is a frozen snapshot, which is why it restates serve.json and recipes.json instead of
pointing at them.

  python3 scripts/check-release.py                       every releases/*.json, offline
  python3 scripts/check-release.py --cut NAME            releases/NAME.json against this checkout's serve.json and
                                                         recipes.json, which is the check at release time
  python3 scripts/check-release.py --installed [FILE]    the newest release against the installed launch record
                                                         (default: ~/.deep-mountain/serve/launch.json)

The offline run is what check.sh and CI run; it reads nothing outside the repo. It checks each manifest on its own
and refuses a recipes.json that reads HEAD, and it holds no manifest to serve.json: main may be ahead of the newest
release, because the user decides when to release, after the change is qualified. Whether main is the newest release
or past it comes back as an info line, which never fails the run. The strictness is at the two moments it means
something. --cut NAME holds releases/NAME.json to this checkout's serve.json and recipes.json while a release is
cut. --installed answers whether a release reproduces what this machine serves, as ok/FAIL lines, and exits with the
number of failures. The patterns a release shares with the service (the build, the packs, the env modes, the flags
serve/ owns) are imported from serve/service.py, so the two cannot drift. Exits 1 with a FAIL line for each problem.
Standard library only.
"""
import argparse, datetime, hashlib, importlib.util, json, re, subprocess, sys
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
# tags are vYY.MM.N (v26.12.2), a counter of that month's releases where this holds a zero-padded day. The v does
# not separate them and nor does the shape once that counter reaches 10, so what tells them apart is where each is
# written: a release name is a file in releases/ and a tag on this repo, an engine version is a recipe's engine.tag.
NAME = re.compile(r"v([0-9]{2})\.([0-9]{2})\.([0-9]{2})(?:\.([1-9][0-9]*))?")
PATCH = re.compile(r"patches/[A-Za-z0-9][A-Za-z0-9._-]*")
FLAG = re.compile(r"--[a-z0-9][a-z0-9-]*")
REPO = re.compile(r"[\w.-]+/[\w.-]+")


def version(name):
    """A release name as the key it sorts by, (YY, MM, DD, N), or None when it is no release name. N is 0 for the
    day's first release. The key is the order: v26.12.12.10 follows v26.12.12.2, and a string sort reverses them."""
    m = NAME.fullmatch(name) if isinstance(name, str) else None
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
    """The manifest with the greatest release version, or None: the one a cut holds to the tree, and the one
    --installed holds to this machine."""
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
    """Messages for the serve block, which is serve.json frozen whole, schema included.

    The service's own checker reads it, with the release's recipes standing in for recipes.json, so the block and
    the file it freezes are held to one shape and a field added to serve.json cannot quietly stay out of a release.
    That is what keeps the per-model client facts in the record: `name`, `input` and the `thinking` map from a
    client's effort levels to the model's own effort words, which decide what the server is asked for."""
    return [m.replace("serve.json:", "serve", 1)
            for m in SVC.check_serve(s, {"recipes": recipes if isinstance(recipes, dict) else {}})]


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
        if isinstance(r, dict) and "path" in r:
            try:
                CR.local_entry(n, {k: v for k, v in r.items() if k != "launch_sha256"})
            except ValueError as e:
                errs.append(str(e))
            errs += hexes(where + " launch_sha256", r.get("launch_sha256"), 64, "sha256")
            continue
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


# --- recipes.json's pins, on every commit ------------------------------------------------------------------------
def check_pins(registry):
    """Messages for recipes.json: no recipe may read HEAD. `commit: null` is the development setting, for trying a
    recipe change before it is pinned, and an install that reads it lands whatever the default branch holds that
    day. This is a rule on recipes.json and not on any release, so it holds for every recipe the file lists,
    whether or not a release records that recipe."""
    if isinstance(registry, dict) and registry.get("schema") == CR.LOCAL:
        return CR.check_registry(registry)
    pins = (registry if isinstance(registry, dict) else {}).get("recipes")
    pins = pins if isinstance(pins, dict) else {}
    head = [n for n in sorted(pins) if isinstance(pins[n], dict) and pins[n].get("commit") is None]
    if not head:
        return []
    return [f"reads HEAD for {', '.join(head)} (commit: null): HEAD is the development setting, so pin each "
            "recipe's commit before this is committed"]


# --- a release against the tree it records -----------------------------------------------------------------------
def check_tree(rel, serve, registry):
    """Messages for one release manifest against serve.json and recipes.json. A release records the tree it was cut
    from, so this is the rule at cut time (--cut) and not on every commit: between releases main may be ahead of
    the newest manifest, and the offline run reports these as one info line instead."""
    errs, s = [], rel.get("serve")
    serve = serve if isinstance(serve, dict) else {}
    pins = (registry if isinstance(registry, dict) else {}).get("recipes")
    pins = pins if isinstance(pins, dict) else {}
    mine = rel.get("recipes") if isinstance(rel.get("recipes"), dict) else {}
    if isinstance(s, dict):
        # The block is serve.json frozen whole, so it is compared whole: any field of it that moves is drift,
        # including the per-model client facts, and a field nobody here has thought of yet.
        for k in sorted(set(s) | set(serve)):
            if k != "models" and s.get(k) != serve.get(k):
                errs.append(f"serve {k} is {s.get(k)!r}, and serve.json's is {serve.get(k)!r}")
        models = s.get("models") if isinstance(s.get("models"), dict) else {}
        tracked = serve.get("models") if isinstance(serve.get("models"), dict) else {}
        for i in sorted(set(models) | set(tracked)):
            froze, now = models.get(i), tracked.get(i)
            if i not in tracked:
                errs.append(f"serve models record {i}, which serve.json no longer serves")
            elif i not in models:
                errs.append(f"serve.json serves {i}, which this release does not record")
            elif froze == now:
                continue
            elif isinstance(froze, dict) and isinstance(now, dict):
                errs += [f"serve models {i}: {k} is {froze.get(k)!r}, and serve.json's is {now.get(k)!r}"
                         for k in sorted(set(froze) | set(now)) if froze.get(k) != now.get(k)]
            else:
                errs.append(f"serve models {i} is {froze!r}, and serve.json's is {now!r}")
    for n in sorted(set(mine) | set(pins)):
        if n not in pins:
            errs.append(f"recipes record {n}, which recipes.json no longer lists")
            continue
        if n not in mine:
            errs.append(f"recipes.json lists {n}, which this release does not record")
            continue
        e, r = pins[n], mine[n] if isinstance(mine[n], dict) else {}
        if not isinstance(e, dict):
            errs.append(f"recipes.json's {n} is {e!r}, not an entry with a repo and a commit")
            continue
        if "path" in e:
            if e != {k: v for k, v in r.items() if k != "launch_sha256"}:
                errs.append(f"recipes {n}: local content pins differ from recipes.json")
                continue
            try:
                recipe, _ = CR.local_inputs(n, e)
                if r.get("launch_sha256") != CR.launch_sha256(recipe):
                    errs.append(f"recipes {n}: launch digest differs")
                engine = rel.get("engine")
                if not isinstance(engine, dict) or engine_diff(engine, recipe["engine"]):
                    errs.append(f"recipes {n}: engine differs")
                else:
                    digest = hashlib.sha256()
                    for patch in recipe["engine"]["patches"]:
                        digest.update((ROOT / patch["path"]).read_bytes())
                    if engine.get("patches_sha256") != digest.hexdigest():
                        errs.append(f"recipes {n}: combined patch digest differs")
            except (ValueError, OSError) as error:
                errs.append(str(error))
            continue
        if e.get("repo") != r.get("repo"):
            errs.append(f"recipes {n}: repo is {r.get('repo')!r}, and recipes.json's is {e.get('repo')!r}")
        if e.get("commit") is None:
            errs.append(f"recipes {n}: commit is {short(r.get('commit'))}, and recipes.json reads HEAD "
                        "(commit: null)")
        elif e.get("commit") != r.get("commit"):
            errs.append(f"recipes {n}: commit is {short(r.get('commit'))}, and recipes.json pins "
                        f"{short(e.get('commit'))}")
    return errs


def tree_now(serve=None, registry=None):
    """serve.json and recipes.json as this checkout holds them, unless they are given."""
    return (json.loads(SVC.SERVE_JSON.read_text(encoding="utf-8")) if serve is None else serve,
            json.loads(SVC.REGISTRY.read_text(encoding="utf-8")) if registry is None else registry)


def check(dirpath=RELEASES, registry=None):
    """FAIL lines for every releases/*.json in dirpath, each read on its own, and for a recipes.json that reads
    HEAD (this checkout's unless given). This is what check.sh and CI run on every commit, which is why it holds no
    manifest to serve.json: a config change lands before the release that records it, and the user decides when to
    release. The pin lines do not depend on releases/ parsing, so an empty releases/ does not hide them."""
    try:
        registry = json.loads(SVC.REGISTRY.read_text(encoding="utf-8")) if registry is None else registry
        pins = [f"FAIL recipes.json: {m}" for m in check_pins(registry)]
    except (OSError, ValueError) as e:
        pins = [f"FAIL recipes.json: {e}"]
    files = sorted(Path(dirpath).glob("*.json"))
    fails = []
    for f in files:
        try:
            rel = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            fails.append(f"FAIL {f.name}: {e}")
            continue
        fails += [f"FAIL {f.name}: {m}" for m in check_one(rel, f.stem, dirpath)]
    if not files:
        fails.append(f"FAIL {dirpath}: holds no release manifest")
    elif newest(dirpath) is None:
        fails.append(f"FAIL {dirpath}: no manifest names a release")
    return fails + pins


def ahead_line(rel, serve=None, registry=None):
    """One info line for the offline run: whether this checkout is the release rel records, or differs from it. It
    never fails the run, because main is allowed ahead of the newest release, and it never raises: a serve.json or
    recipes.json that cannot be read is check-recipe.py's and the service's to fail on. It says `differs` and not
    `is ahead`, because the differences are the same either way: main is usually ahead, and a manifest written
    before the tree it records is behind."""
    try:
        serve, registry = tree_now(serve, registry)
    except (OSError, ValueError) as e:
        return f"info serve.json or recipes.json cannot be read ({type(e).__name__}), so main was not compared"
    drift = check_tree(rel, serve, registry)
    if not drift:
        return f"info main is releases/{rel['name']}.json: serve.json and recipes.json are what it records"
    return (f"info main differs from releases/{rel['name']}.json in {len(drift)} place(s), which python3 "
            f"scripts/check-release.py --cut {rel['name']} names")


def check_cut(name, dirpath=RELEASES, serve=None, registry=None):
    """FAIL lines for cutting releases/NAME.json: everything the offline run checks, and that manifest against
    serve.json and recipes.json (this checkout's unless given). The release being cut is the newest manifest: a
    release records the tree it is cut from, so this is where that strictness is, rather than on every commit."""
    fails = check(dirpath, registry)
    try:
        serve, registry = tree_now(serve, registry)
    except (OSError, ValueError) as e:
        return fails + [f"FAIL {name}: serve.json or recipes.json cannot be read ({type(e).__name__}), so this "
                        "release was not held to them"]
    if version(name) is None:
        return fails + [f"FAIL {name}: no release is named that: a release name is vYY.MM.DD of its date, with .N "
                        "from 1 for a second release that day"]
    if not (Path(dirpath) / f"{name}.json").is_file():
        return fails + [f"FAIL {name}: releases/{name}.json is not here, so there is no manifest to cut"]
    last = newest(dirpath)
    if last is None:
        return fails
    if last["name"] != name:
        return fails + [f"FAIL {name}: the newest manifest is releases/{last['name']}.json, and the release being "
                        "cut is the newest one, because it is what records the tree as it is"]
    drift = [f"FAIL {name}.json: {m}" for m in check_tree(last, serve, registry)]
    if drift:
        drift.append(f"FAIL {name}.json: serve.json or recipes.json moved past releases/{name}.json: amend that "
                     "manifest while its release is unpublished, or add the next one (docs/releases.md)")
    return fails + drift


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


def check_installed(rel, record, cache=None):
    """ok/FAIL lines for a release against a rendered launch.json: whether this machine runs that release, recipe
    commits, build, launch flags, packs and the engine binary's own hash included. With cache, the folder of bare
    recipe caches beside the record, also the release's engine block against the recipe at the pinned commit."""
    out = []
    expect = lambda ok, good, bad: out.append(f"ok    {good}" if ok else f"FAIL  {bad}")
    install = "run sh serve/install.sh"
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
        bad += [f"{k} differs" for k in ("path", "sha256", "manifests") if got.get(k) != want.get(k)]
        expect(not bad, f"{n} is the release's recipe at {short(want.get('commit') or want.get('sha256'))}",
               f"{n}: " + "; ".join(bad) + f": {install}")
        # Whether the install resolved that commit from the pin or from HEAD is how it was told, not what it
        # serves: a recipe's bytes are a function of its commit, and recipes.json pinning it is check_pins's rule.
        # So it is said, not failed on, and a record from before the field carried it says nothing either way.
        if not bad and got.get("pinned") is not True:
            was = "resolved HEAD to it" if "pinned" in got else "was written before the record carried the pin"
            out.append(f"info  {n}'s install {was}, so re-installing is what reads the pin itself")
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
                   f"the engine binary hashes to {short(got)}, not the release's {short(want)}: restore the build "
                   "this release qualified, or qualify this one and record the next release")
    out += engine_lines(rel, read, cache)
    return out


def engine_diff(want, theirs):
    return sorted(k for k in (set(want) - {"patches_sha256", "binary_sha256"}) | set(theirs or {})
                  if (theirs or {}).get(k) != want.get(k))


def engine_lines(rel, read, cache):
    """ok/FAIL lines for the release's engine block against each pinned recipe's own, read out of the bare cache
    the install fetched it into. The offline check cannot do this: it reads nothing outside the repo, so a
    mistyped commit, patch hash or dep ships green. The cache holds the recipe at the pinned commit already, so
    this costs no network."""
    want = rel.get("engine") if isinstance(rel.get("engine"), dict) else {}
    if cache is None or not want:
        return []
    out = []
    for n in sorted(read):
        pin = read.get(n) or {}
        if "path" in pin:
            try:
                recipe, _ = CR.local_inputs(n, {k: v for k, v in pin.items() if k not in ("pinned", "launch_sha256")})
                theirs, at = recipe["engine"], pin["sha256"]
            except (ValueError, OSError) as error:
                out.append(f"FAIL  {n}: {error}")
                continue
        else:
            at = (read.get(n) or {}).get("commit")
            if not isinstance(at, str):
                continue
            git = ["git", "-C", str(Path(cache) / f"{n}.git")]
            r = subprocess.run(git + ["show", f"{at}:recipe.json"], capture_output=True, text=True)
            if r.returncode:
                out.append(f"info  {n}'s recipe at {short(at)} is not in {cache}, so the engine block was not compared")
                continue
            try:
                theirs = (json.loads(r.stdout) or {}).get("engine")
            except ValueError:
                out.append(f"info  {n}'s recipe at {short(at)} is not JSON, so the engine block was not compared")
                continue
        bad = (engine_diff(want, theirs) if "path" in pin else
               sorted(k for k in set(want) - {"patches_sha256", "binary_sha256"} if (theirs or {}).get(k) != want[k]))
        out.append(f"ok    the engine block is {n}'s recipe's at {short(at)}" if not bad else
                   f"FAIL  the engine block is not {n}'s recipe's at {short(at)}: {', '.join(bad)} differ")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--cut", metavar="NAME", help="also hold releases/NAME.json to this checkout's serve.json and "
                                                   "recipes.json, which is the check at release time")
    mode.add_argument("--installed", nargs="?", metavar="FILE", const=str(SVC.paths(Path.home())["launch"]),
                      help="compare the newest release with a rendered launch.json (default: the installed one)")
    a = p.parse_args(argv)
    if a.cut is not None:
        fails = check_cut(a.cut)
        for f in fails:
            print(f)
        if not fails:
            print(f"ok   {a.cut}: every manifest checks out, and releases/{a.cut}.json records serve.json and "
                  "recipes.json as this checkout holds them")
        return 1 if fails else 0
    if a.installed is None:
        last = newest(RELEASES)
        if last is not None:
            print(ahead_line(last))
        fails = check()
        for f in fails:
            print(f)
        if not fails:
            print(f"ok   releases: {len(list(RELEASES.glob('*.json')))} manifest(s), each checked on its own, and "
                  "recipes.json pins every recipe")
        return 1 if fails else 0
    rel = newest(RELEASES)
    if rel is None:
        print(f"FAIL  {RELEASES}: no release manifest to compare")
        return 1
    try:
        record = json.loads(Path(a.installed).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"FAIL  no plan recorded at {a.installed} ({type(e).__name__}): run sh serve/install.sh")
        return 1
    if not isinstance(record, dict):
        print(f"FAIL  the plan at {a.installed} is {type(record).__name__}, not an object that render wrote: "
              "run sh serve/install.sh")
        return 1
    # The bare caches live beside the record, so the pinned recipes are there to compare the engine block with.
    lines = [f"info  {rel['name']} against {a.installed}"] \
        + check_installed(rel, record, Path(a.installed).parent / "recipes")
    print("\n".join(lines))
    return sum(line.startswith("FAIL") for line in lines)


if __name__ == "__main__":
    sys.exit(main())
