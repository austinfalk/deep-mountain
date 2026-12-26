#!/usr/bin/env python3
"""The mlx-serve service: one LaunchAgent for the default model and this Mac's selected extras.

serve.json holds the choices that are the machine's, not a recipe's: the build, how the recipes' environment applies,
the process-wide flags the recipes disagree on, the default model, and for each model its recipe and pack. Each
recipe and its manifests are verified against local content pins. Standard library only.

  python3 serve/service.py check                       serve.json against recipes.json; reads nothing else
  python3 serve/service.py paths --home DIR            the service's paths and names, as sh assignments
  python3 serve/service.py models --home DIR [--choose]  list the catalog or prompt for a selection
  python3 serve/service.py plan --home DIR [--models ID,...]  preview the selected plan, as JSON
  python3 serve/service.py render --home DIR --endpoint URL [--models ID,...]
                                                       install it under DIR; one `KIND PATH` line a changed file
  python3 serve/service.py file-launch --plan JSON --asset-root DIR --key-file PATH [--port N --model ID]
                                                       validate a private file and print a launch specification
  python3 serve/service.py installed --home DIR        the installed files against the plan render recorded, and
                                                       the recipes it read against recipes.json's pins
  python3 serve/service.py facts --home DIR            the recorded plan's facts verify.sh checks, as sh assignments
  python3 serve/service.py listed                      /v1/models's JSON on stdin as verify compares it with facts
  python3 serve/service.py stamp --home DIR            the installed server's state, which install.sh saves at a start
  python3 serve/service.py sandboxed --pid N           what the kernel's sandbox refuses that process, as verify reads it

render's KIND is server (the LaunchAgent, its sandbox profile, its packs and model-settings.json: a change needs a
restart), health (the health check), client (the client configs) or record (launch.json). DEEP_MOUNTAIN_GIT_BASE
replaces https://github.com as where the model repos are read, for tests.
"""
import argparse, ctypes, hashlib, importlib.util, json, os, plistlib, re, shlex, stat, subprocess, sys
from pathlib import Path

SERVE = Path(__file__).resolve().parent
ROOT = SERVE.parent
SERVE_JSON = SERVE / "serve.json"
REGISTRY = ROOT / "recipes.json"
OWNERSHIP_SRC = SERVE / "ownership.py"
HEALTH_SRC = SERVE / "health.py"
SANDBOX_SRC = SERVE / "config" / "mlx-serve.sb"

LABEL = "com.llmserver.mlx-serve"
HEALTH_LABEL = "com.llmserver.mlx-serve-health"
HOST, PORT = "127.0.0.1", 8000  # tailscale serve proxies to this; bench/window.sh restores production on it
KEY_ENV = "MLX_SERVE_API_KEY"  # the key reaches mlx-serve in this variable, read from the key file at each start
CLIENT_KEY = "~/.config/llm-server/api-key"  # where a client keeps the key
OUTPUT_TOKENS = 32768  # a client's output limit; it counts thinking
HEALTH_EVERY_S = 60
# The launcher owns the model, endpoints and credentials. Only a controller can supply socket descriptors.
OWNED = ("--model", "--model-dir", "--host", "--port", "--api-key", "--api-key-env", "--api-key-file",
         "--api-key-strict", "--reserved-fds", "--log-file")
# A recipe's environment that mlx-serve can take per model, from model-settings.json (Inkling repo's
# patches/per-model-buffer-limits.patch), and the setting each becomes.
PER_MODEL = {"MLX_MAX_OPS_PER_BUFFER": "max_ops_per_buffer", "MLX_MAX_MB_PER_BUFFER": "max_mb_per_buffer"}
PI_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")  # a served folder's name, which mlx-serve lists as the id
PACK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?$")  # under ~/.mlx-serve/models
BUILD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # a folder under ~/.mlx-serve/builds
# The shell that starts mlx-serve: the key comes from the file named after it, and an empty one stops the start,
# since mlx-serve would serve without a key.
KEY_SH = (f'{KEY_ENV}=$(head -1 "$0") && [ -n "${KEY_ENV}" ] || exit 1; export {KEY_ENV}; exec "$@"')
# What the key shell execs: the sandbox, which refuses every outbound connection but loopback (config/mlx-serve.sb)
# and execs the build in place, so nothing of it is left on the command line. Apple deprecated it; macOS 26 has it.
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SANDBOX_LIB = "/usr/lib/libsandbox.1.dylib"  # sandbox_check: what the kernel refuses a process that runs


class Problems(Exception):
    """Every reason the service cannot be rendered, one a line."""


def asset_paths(root):
    """Immutable release inputs, independent of the client and runtime homes."""
    root = Path(root)
    return {"models": root / "models", "builds": root / "builds", "drafters": root / "drafters",
            "served": root / "served", "settings": root / "model-settings.json"}


def paths(home):
    """Where the service lives under the user's home."""
    h = Path(home)
    state = h / ".deep-mountain" / "serve"
    logs = h / "Library" / "Logs" / "llm-server"
    return {"key_file": h / ".config" / "llm-server" / "api-key",
            "plist": h / "Library" / "LaunchAgents" / f"{LABEL}.plist",
            "health_plist": h / "Library" / "LaunchAgents" / f"{HEALTH_LABEL}.plist",
            "log": logs / "mlx-serve.log", "health_log": logs / "mlx-serve-health.log",
            **asset_paths(h / ".mlx-serve"),
            "lock": h / ".mlx-serve" / "window.lock",
            "state": state, "launch": state / "launch.json", "health_sh": state / "mlx-serve-health.sh",
            "ownership": state / "ownership.py", "sandbox": state / "mlx-serve.sb",
            "clients": state / "clients", "recipes": state / "recipes",
            # The server's state at its last good start (server_stamp), which install.sh writes.
            "started": state / "started"}


# --- serve.json -------------------------------------------------------------------------------------------------
def check_serve(serve, registry):
    """What is wrong with serve.json's shape, against recipes.json: a list of messages."""
    errs = []
    if not isinstance(serve, dict) or serve.get("schema") != "deep-mountain/serve/v1":
        return ["serve.json: schema must be deep-mountain/serve/v1"]
    known = {"schema", "build", "env", "args", "default", "app_default", "models"}
    errs += [f"serve.json: unknown field {k}" for k in sorted(set(serve) - known)]
    if not isinstance(serve.get("build"), str) or not BUILD.match(serve["build"]):
        errs.append("serve.json: build is the name of a folder under ~/.mlx-serve/builds")
    if serve.get("env") not in ENV_MODES:
        errs.append(f"serve.json: env is one of {', '.join(ENV_MODES)}")
    args = serve.get("args")
    if not isinstance(args, dict):
        errs.append("serve.json: args is an object of flags")
        args = {}
    for f, v in args.items():
        if not re.match(r"^--[a-z0-9][a-z0-9-]*$", f) or f in OWNED:
            errs.append(f"serve.json: args names {f}, which is no flag a recipe can hold")
        if v is not None and not isinstance(v, str):
            errs.append(f"serve.json: args {f} is a string, or null for a bare flag")
    models = serve.get("models")
    if not isinstance(models, dict) or not models:
        return errs + ["serve.json: models lists at least one model"]
    recipes = (registry or {}).get("recipes") or {}
    for i, m in models.items():
        where = f"serve.json: models {i}"
        if not ID.match(i) or i == "mlx-serve":
            errs.append(f"{where}: an id is letters, digits, '.', '_' and '-'")
        if not isinstance(m, dict):
            errs.append(f"{where}: must be an object")
            continue
        fields = {"recipe", "pack", "name", "input", "thinking", "app_sha256"}
        errs += [f"{where}: unknown field {k}" for k in sorted(set(m) - fields)]
        if "app_sha256" in m and (not isinstance(m["app_sha256"], str)
                                  or not re.fullmatch("[a-f0-9]{64}", m["app_sha256"])):
            errs.append(f"{where}: app_sha256 must be a lowercase SHA-256 digest")
        if m.get("recipe") not in recipes:
            errs.append(f"{where}: recipe {m.get('recipe')!r} is not in recipes.json ({', '.join(recipes)})")
        if not isinstance(m.get("pack"), str) or not PACK.match(m["pack"]):
            errs.append(f"{where}: pack is a folder under ~/.mlx-serve/models, as ORG/NAME or NAME")
        if not isinstance(m.get("name"), str) or not m["name"]:
            errs.append(f"{where}: name is what a client shows")
        if not isinstance(m.get("input"), list) or "text" not in m["input"] \
                or not all(x in ("text", "image") for x in m["input"]):
            errs.append(f"{where}: input lists text, and image if the model reads images")
        t = m.get("thinking")
        if not isinstance(t, dict) or "high" not in t \
                or not all(k in PI_LEVELS and isinstance(v, str) and v for k, v in t.items()):
            errs.append(f"{where}: thinking maps pi's levels ({', '.join(PI_LEVELS)}) to the model's effort words, "
                        "high among them, the clients' default")
    packs = [m.get("pack") for m in models.values() if isinstance(m, dict)]
    errs += [f"serve.json: two models serve pack {x}, which mlx-serve would list once" for x in
             sorted({x for x in packs if packs.count(x) > 1 and isinstance(x, str)})]
    # Existing login-only catalogs and historical releases have no app default.
    for field in ("default", "app_default"):
        if field == "app_default" and field not in serve:
            continue
        if not isinstance(serve.get(field), str) or serve[field] not in models:
            errs.append(f"serve.json: {field} {serve.get(field)!r} is not one of models")
    return errs


# --- recipes ----------------------------------------------------------------------------------------------------
def recipe_check():
    """scripts/check-recipe.py, as a module."""
    spec = importlib.util.spec_from_file_location("check_recipe", ROOT / "scripts" / "check-recipe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cached(git, pin):
    """Whether the bare cache already holds the recipe at pin, so it can be read without the remote.

    The shortcut has to prove as much as the fetch does, or a pin the fetch refuses would be read on the next run
    from the objects the refused fetch left behind. So: pin is a commit of its own, not merely an object that peels
    to one (an annotated tag's own sha peels to a commit, and `git rev-parse r5` prints one), and recipe.json is
    readable at it, which an interrupted fetch leaves it not. A pin that is a name rather than an object, such as
    `main` or `FETCH_HEAD`, fails the first test, since it is not what the name resolves to."""
    at = subprocess.run(git + ["rev-parse", "--verify", "-q", f"{pin}^{{commit}}"], capture_output=True, text=True)
    return at.stdout.strip() == pin and not subprocess.run(git + ["cat-file", "-e", f"{pin}:recipe.json"],
                                                           capture_output=True).returncode


def fetch_recipe(name, entry, cache):
    """recipe.json of the model repo recipes.json names, at the commit it pins, or at the default branch's HEAD
    while it pins none, read through a bare cache. Returns the recipe and the commit it was read at."""
    base = os.environ.get("DEEP_MOUNTAIN_GIT_BASE", "https://github.com").rstrip("/")
    url, pin = f"{base}/{entry['repo']}.git", entry.get("commit")
    git = ["git", "-C", str(cache)]
    try:
        if not (cache / "HEAD").is_file():
            cache.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", str(cache)], check=True, capture_output=True)
        # A pinned commit is immutable, so a cache that holds the recipe at it holds the release's recipe: the
        # install is then idempotent and needs no network. HEAD moves, so it never takes the shortcut.
        if pin and cached(git, pin):
            commit = pin
        else:
            # A pin is fetched into a ref of its own. FETCH_HEAD alone leaves the objects unreachable, so
            # `git gc --prune=now` on the cache would drop them and the next install would need the network
            # again; a ref is what makes the offline repeat hold. HEAD is not pinned, so it takes no ref.
            # Reaching here with the ref already there means the cache did not hold the whole recipe, and git
            # negotiates from refs: the ref goes first, or the remote is told we have what we are missing.
            want = [f"+{pin}:refs/pins/{pin}"] if pin else ["HEAD"]
            if pin:
                subprocess.run(git + ["update-ref", "-d", f"refs/pins/{pin}"], capture_output=True)
            subprocess.run(git + ["fetch", "-q", "--depth", "1", url] + want, check=True,
                           capture_output=True, text=True)
            commit = subprocess.run(git + ["rev-parse", "FETCH_HEAD^{commit}"], check=True, capture_output=True,
                                    text=True).stdout.strip()
            if pin and commit != pin:
                raise Problems(f"{name}: {url} answered the fetch of {pin[:12]} with {commit[:12]}: a recipe is "
                               "read at the commit recipes.json pins, never at another")
        text = subprocess.run(git + ["show", f"{commit}:recipe.json"], check=True, capture_output=True,
                              text=True).stdout
    except subprocess.CalledProcessError as e:
        raise Problems(f"{name}: could not read recipe.json from {url} at {pin or 'HEAD'}: "
                       f"{(e.stderr or '').strip().splitlines()[-1:] or e}") from None
    try:
        recipe = json.loads(text)
    except ValueError as e:
        raise Problems(f"{name}: recipe.json at {commit[:12]} is not JSON: {e}") from None
    return recipe, commit


# --- the plan ---------------------------------------------------------------------------------------------------
ABSENT = object()


def merge_args(recipes, settled):
    """The process-wide flags: each recipe's launch.args, where all agree (a flag one recipe leaves out disagrees
    with one that sets it), and serve.json's args over them. The flags serve/ owns are its own."""
    out, errs = {}, []
    flags = sorted(set(settled).union(*(r["launch"]["args"] for r in recipes.values())) - set(OWNED))
    for f in flags:
        if f in settled:
            out[f] = settled[f]
            continue
        got = {n: r["launch"]["args"].get(f, ABSENT) for n, r in recipes.items()}
        if len({json.dumps(v) if v is not ABSENT else "" for v in got.values()}) > 1:
            said = ", ".join(f"{n} {'leaves it out' if v is ABSENT else 'bare' if v is None else v}"
                             for n, v in sorted(got.items()))
            errs.append(f"the recipes disagree on {f} ({said}): settle it in serve.json args")
        else:
            out[f] = next(iter(got.values()))
    return out, errs


def env_none(recipes):
    """(a): no recipe's environment applies."""
    return {}, {n: {} for n in recipes}, []


def env_process(recipes):
    """(b): every recipe's environment, for the whole process; a variable two recipes set differently is an error."""
    env, errs = {}, []
    for n, r in sorted(recipes.items()):
        for k, v in r["launch"]["env"].items():
            if k in env and env[k] != v:
                errs.append(f"the recipes set {k} to {env[k]} and {v}: one process cannot hold both")
            env.setdefault(k, v)
    return env, {n: {} for n in recipes}, errs


def env_per_model(recipes):
    """(c): each recipe's MLX command-buffer limits as its own model's settings; the process sets none. Needs a build
    with the per-model buffer-limits patch."""
    per, errs = {}, []
    for n, r in sorted(recipes.items()):
        per[n] = {}
        for k, v in r["launch"]["env"].items():
            if k not in PER_MODEL:
                errs.append(f"{n} sets {k}, which mlx-serve cannot take per model")
            elif not re.fullmatch(r"[1-9][0-9]{0,9}", v) or int(v) > 2**31 - 1:
                errs.append(f"{n} sets {k} to {v}, not an integer from 1 to 2147483647")
            else:
                per[n][PER_MODEL[k]] = int(v)
    return {}, per, errs


ENV_MODES = {"none": env_none, "process": env_process, "per-model": env_per_model}


def sandbox_problem():
    """Why the server could not start under its sandbox profile, or None. Without this, install.sh would install a
    LaunchAgent that cannot start, wait ten minutes for a /health that never answers, and leave the endpoint down.
    Off macOS there is no sandbox-exec and no service to run, so the tests check the rest of the plan there."""
    if sys.platform != "darwin":
        return None
    if not os.access(SANDBOX_EXEC, os.X_OK):
        return f"{SANDBOX_EXEC} is missing, and the server runs under it"
    r = subprocess.run([SANDBOX_EXEC, "-f", str(SANDBOX_SRC), "/usr/bin/true"], capture_output=True, text=True)
    if r.returncode:
        # sandbox-exec says what and where on its first line, then a backtrace.
        why = (r.stderr or r.stdout).strip().splitlines()
        return f"{SANDBOX_SRC} is no profile {SANDBOX_EXEC} can run: {why[0] if why else r.returncode}"
    return None


def sandboxed(pid):
    """What the kernel's sandbox refuses the process: sandbox_check(pid, OPERATION, SANDBOX_FILTER_NONE) answers 1
    for refused and 0 for allowed, and a null operation asks only whether the process is sandboxed at all. An
    installed plist and an installed profile say nothing about the process that is running, and sandbox-exec leaves
    no trace of itself on a command line, so this is the only reading of the live server's own sandbox. A process
    outside any sandbox answers 0 and 0; one under a profile that sandboxes without denying egress answers 1 and 0."""
    lib = ctypes.CDLL(SANDBOX_LIB)
    lib.sandbox_check.restype = ctypes.c_int
    lib.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    return {"sandboxed": lib.sandbox_check(pid, None, 0),
            "network-outbound": lib.sandbox_check(pid, b"network-outbound", 0)}


def ram_gb():
    """This Mac's memory in GB, or None off macOS."""
    if sys.platform != "darwin":
        return None
    return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2**30


def pack_stamp(pack):
    """The pack as made: the name, size and modification time of each file in its folder, hashed. A pack made
    again in place, as a reconversion moves a new folder over the old one, changes it; nothing reads the weights."""
    h = hashlib.sha256()
    for e in sorted(pack.iterdir()) if pack.is_dir() else []:
        if e.name.startswith("."):
            continue  # stamps and caches beside the pack
        try:
            st = e.stat()
        except OSError:
            continue  # a link to nothing, such as a drafter not yet downloaded
        h.update(f"{e.name}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]


def saved_models(home):
    """The last render is the machine's selection, including installations predating the picker."""
    path = paths(home)["launch"]
    try:
        record = json.loads(path.read_text())
        models = record["models"]
        if not isinstance(models, dict) or not models or record["default"] not in models \
                or not all(isinstance(m, dict) for m in models.values()):
            raise ValueError
        return set(models)
    except FileNotFoundError:
        if not path.is_symlink() and not paths(home)["started"].exists():
            return set()
        raise Problems("the previous launch.json is missing. Recover it or choose explicitly with --models, "
                       "--all or --default-only") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise Problems(f"cannot read the previous selection from {path}. Inspect it before reinstalling") from None


def selected_ids(serve, home, requested=None):
    """None keeps the previous routes. An explicit list replaces extras. Always include the catalog default."""
    ids = saved_models(home) if requested is None else set(requested)
    unknown = ids.difference(serve["models"])
    if unknown:
        raise Problems(f"unknown model ID(s): {', '.join(sorted(unknown)) or '(empty)'}. "
                       "Run install.sh --list-models and choose again with --models or --default-only")
    default = serve["default"]
    return [default] + sorted(ids - {default})


def model_menu(serve, registry, home, choose):
    """Keep the menu off stdout when install.sh captures the chosen IDs."""
    errs = check_serve(serve, registry)
    if errs:
        raise Problems("\n".join(errs))
    saved = saved_models(home)
    default = serve["default"]
    options = sorted(set(serve["models"]) - {default})
    stream = sys.stderr if choose else sys.stdout
    packs = paths(home)["models"]
    for n, i in enumerate([default] + options):
        m = serve["models"][i]
        present = (packs / m["pack"] / "config.json").is_file()
        label = "default" if not n else f"{n}. {'[x]' if i in saved else '[ ]'}"
        print(f"{label:>8}  {i}  {m['name']}  ({'present' if present else 'missing'})", file=stream)
        if not choose:
            r = registry["recipes"][m["recipe"]]
            source = (f"{r['path']}@{r['sha256'][:12]}" if "path" in r else f"{r['repo']}@{r.get('commit') or 'HEAD'}")
            print(f"          {m['pack']}  {source}", file=stream)
    if saved - set(serve["models"]):
        print("No longer listed: " + ", ".join(sorted(saved - set(serve["models"]))), file=stream)
    if not choose:
        return
    numbers = {str(n): i for n, i in enumerate(options, 1)}
    print("The default is required. Choose extras by number (comma-separated), 'all' or 'none'.\n"
          "Press Enter to keep the marked choices: ", end="", file=stream, flush=True)
    answer = sys.stdin.readline()
    if not answer:
        raise Problems("model selection cancelled")
    answer = answer.strip()
    if answer in ("", "none", "all"):
        requested = {"": None, "none": [], "all": options}[answer]
    else:
        try:
            requested = [numbers[k.strip()] for k in answer.split(",")]
        except KeyError:
            raise Problems("invalid selection. Choose only numbers shown in the list") from None
    print(",".join(selected_ids(serve, home, requested)))


def plan(serve, registry, home, requested=None):
    """Validate the catalog, then resolve only the recipes and packs this machine will serve."""
    errs = check_serve(serve, registry)
    if errs:
        raise Problems("\n".join(errs))
    ids = selected_ids(serve, home, requested)
    bad = sandbox_problem()  # a profile that cannot run installs nothing
    if bad:
        raise Problems(bad)
    p = paths(home)
    check = recipe_check()
    if registry.get("schema") == check.LOCAL:
        errors = check.check_registry(registry)
        if errors:
            raise Problems("\n".join(errors))
    elif registry.get("schema") != "deep-mountain/recipes/v1":
        raise Problems("unknown recipe registry format")
    names = sorted({serve["models"][i]["recipe"] for i in ids})
    recipes, read = {}, {}
    for n in names:
        entry = registry["recipes"][n]
        if registry.get("schema") == check.LOCAL:
            try:
                recipe, _ = check.local_inputs(n, entry, ROOT)
            except (OSError, ValueError) as error:
                raise Problems(f"cannot verify local recipe {n}: {error}") from None
            commit = entry["sha256"]
        else:
            recipe, commit = fetch_recipe(n, entry, p["recipes"] / f"{n}.git")
        bad = check.check(recipe)
        if bad:
            errs += [f"{n} at {commit[:12]}: {b}" for b in bad]
            continue
        if recipe["model"] != n:
            errs.append(f"{n} at {commit[:12]}: its recipe is {recipe['model']}'s")
        if recipe.get("withdrawn"):
            errs.append(f"{n} at {commit[:12]}: withdrawn ({recipe['withdrawn'].get('reason')})")
        recipes[n] = recipe
        # pinned is the one fact the commit cannot carry: whether recipes.json named it or HEAD happened to be it.
        read[n] = ({**entry, "pinned": True} if registry.get("schema") == check.LOCAL else
                   {"repo": entry["repo"], "commit": commit, "pinned": bool(entry.get("commit"))})
        read[n]["launch_sha256"] = recipe["launch_sha256"]
    # One process runs one engine, so every recipe it serves has to pin the same one, patches included. serve.json's
    # build names a folder under ~/.mlx-serve/builds, not a pin, so nothing else here would notice; nor would
    # merge_args, once serve.json settles every flag the recipes would otherwise disagree on.
    if len({check.canonical(r["engine"]) for r in recipes.values()}) > 1:
        said = ", ".join(f"{n} {r['engine'].get('tag')} at {str(r['engine'].get('commit'))[:12]}"
                         for n, r in sorted(recipes.items()))
        errs.append(f"the recipes pin different engines, patches included ({said}): one process runs one engine")
    if errs:
        raise Problems("\n".join(errs))
    args, more = merge_args(recipes, serve["args"])
    env, per, env_errs = ENV_MODES[serve["env"]](recipes)
    errs += more + env_errs
    build = p["builds"] / serve["build"] / "mlx-serve"
    version = None
    if not os.access(build, os.X_OK):
        errs.append(f"no build {serve['build']}: {build} is missing. Build it with sh ../../bench/build.sh "
                    "from its recipe directory")
    else:
        out = subprocess.run([str(build), "--version"], capture_output=True, text=True).stdout.split("\n", 1)[0]
        version = out.split()[1] if out.startswith("mlx-serve ") and len(out.split()) > 1 else None
        if version is None:
            errs.append(f"{build} --version printed {out!r}, not mlx-serve's version line")
    ram = ram_gb()
    models = {}
    for i in ids:
        m = serve["models"][i]
        pack = p["models"] / m["pack"]
        if not (pack / "config.json").is_file():
            hint = "required default" if i == serve["default"] else "prepare it or change the selection with --choose"
            errs.append(f"{i}: no pack at {pack} (no config.json): {hint}")
        need = recipes[m["recipe"]]["machine"]["memory_gb"]
        if ram is not None and ram + 0.5 < need:
            errs.append(f"{i}: {m['recipe']}'s recipe was measured on {need} GB; this Mac has {ram:.0f} GB")
        models[i] = {"recipe": m["recipe"], "pack": str(pack), "settings": per[m["recipe"]],
                     "stamp": pack_stamp(pack)}
    if errs:
        raise Problems("\n".join(errs))
    ctx = args.get("--ctx-size")
    if not (ctx or "").isdigit():
        errs.append(f"the process-wide flags give --ctx-size {ctx!r}, not a number of tokens, which clients need")
    if errs:
        raise Problems("\n".join(errs))
    return {"schema": "deep-mountain/serve-launch/v1", "recipes": read, "build": str(build), "version": version,
            "args": args, "settled": sorted(serve["args"]), "env_mode": serve["env"], "env": env,
            "default": serve["default"], "models": models,
            "ctx": int(ctx),
            "clients": {i: {k: serve["models"][i][k] for k in ("name", "input", "thinking")} for i in models}}


# --- what render installs ---------------------------------------------------------------------------------------
def argv(pl, p, *, key_file=None, port=PORT, single=False):
    """One engine command line. Only a separate file launch bypasses the login job's key shell."""
    out = [pl["build"], "--model", str(p["served"] / pl["default"])]
    if not single:
        out += ["--model-dir", str(p["served"])]
    out += ["--host", HOST, "--port", str(port)]
    if key_file is None:
        out += ["--api-key-env", KEY_ENV]
    else:
        out += ["--no-plugins", "--api-key-file", str(key_file)]
    out += ["--api-key-strict", "--log-file", "off"]
    for f, v in sorted(pl["args"].items()):
        out += [f] if v is None else [f, v]
    return out


def private_key(path):
    """Check the opened descriptor before reading. Do not block on a FIFO or follow a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid()
                    or stat.S_IMODE(st.st_mode) != 0o600):
                raise Problems("need a single-link regular key file owned by the caller with mode 0600")
            raw = os.read(fd, 4096)
        finally:
            os.close(fd)
    except OSError:
        raise Problems("cannot open or read the private key file") from None
    value = raw.strip(b" \t\r\n")
    if len(raw) != st.st_size or len(raw) >= 4096 or not re.fullmatch(rb"[A-Za-z0-9._~+/-]+=*", value):
        raise Problems("need one nonempty bearer token in a file of at most 4095 bytes")
    return value.decode("ascii")


def check_trial_key(port, path):
    if port == PORT:
        return
    default = Path(CLIENT_KEY).expanduser()
    try:
        # Two spellings can identify the same file on a case-insensitive volume.
        if path.resolve() == default.resolve() or path.samefile(default):
            raise Problems("use a separate throwaway credential for a trial")
    except FileNotFoundError:
        pass  # The serving account need not have a default client key.
    except OSError:
        raise Problems("cannot distinguish the trial credential from the default key") from None


def file_launch(pl, asset_root, key_file, port=PORT, model=None):
    """Preflight under the serving identity. The returned launch facts contain no credential bytes."""
    spec = file_spec(pl, asset_root, key_file, os.geteuid(), port, model)
    if asset_root.exists() and key_file.exists() and any(asset_root.samefile(d) for d in key_file.resolve().parents):
        raise Problems("keep the key file outside the release")
    check_trial_key(port, key_file)
    private_key(key_file)
    return spec


def file_spec(pl, asset_root, key_file, uid, port, model):
    """Render expected launch facts without accessing a credential. Only file_launch performs preflight."""
    if not asset_root.is_absolute() or not key_file.is_absolute():
        raise Problems("use absolute asset and key paths")
    if not 1 <= port <= 65535 or (model is not None and port == PORT):
        raise Problems("choose a separate port for a single-model trial")
    ids = list(pl["models"])
    default = model if model is not None else pl["default"]
    build = Path(pl["build"]).parent.name
    if not BUILD.fullmatch(build) or default not in ids or not all(ID.fullmatch(i) for i in ids):
        raise Problems("invalid build or model selection")
    if pl["env"]:
        raise Problems("file launches require a plan without process-wide environment settings")
    # A new recipe option needs review before it can reach a system job.
    numeric = {"--ctx-size", "--kv-quant", "--max-resident-models", "--prefill-chunk"}
    for flag, value in pl["args"].items():
        if flag == "--warmup-full" and value is None:
            continue
        if flag in numeric and isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            continue
        if flag == "--prefix-cache-mem" and isinstance(value, str) and re.fullmatch(r"[0-9]+GB", value):
            continue
        raise Problems("unreviewed argument or value in the recorded plan")
    if type(pl["ctx"]) is not int or str(pl["ctx"]) != pl["args"].get("--ctx-size"):
        raise Problems("the recorded context length differs from the command")
    staged = dict(pl, default=default, build=str(asset_root / "builds" / build / "mlx-serve"))
    command = argv(staged, {"served": asset_root / "served"}, key_file=key_file, port=port, single=model is not None)
    selected = [default] if model is not None else [default] + [i for i in ids if i != default]
    return {"uid": uid, "port": port, "argv": command,
            "listed": listed([{"id": i, "context_length": pl["ctx"]} for i in selected])}


def login_generation(expected=None):
    args = ["/usr/bin/python3", "-I", str(OWNERSHIP_SRC)]
    if expected is not None:
        args.append(expected)
    try:
        result = subprocess.run(args, capture_output=True, timeout=12)
    except (OSError, subprocess.SubprocessError):
        raise Problems("cannot check login ownership") from None
    if result.returncode or result.stderr or not re.fullmatch(rb"(legacy|[a-f0-9]{32})\n", result.stdout):
        raise Problems("cannot confirm login ownership")
    return result.stdout.strip().decode("ascii")


def start_shell(p, generation):
    # A hold is a clean stop for KeepAlive. Check before opening the key.
    guard = shlex.join(["/usr/bin/python3", "-I", str(p["ownership"]), generation])
    return (f'owner=$({guard}) && [ "$owner" = {shlex.quote(generation)} ] || exit 0; ' + KEY_SH)


def server_plist(pl, p, generation):
    # The key shell reads the key from the file named after it, then execs the sandbox, which execs the build in
    # place: the command line is argv(pl, p) alone, which is what facts records and verify.sh compares with ps.
    job = {"Label": LABEL,
           "ProgramArguments": ["/bin/sh", "-c", start_shell(p, generation), str(p["key_file"]),
                                SANDBOX_EXEC, "-f", str(p["sandbox"]), *argv(pl, p)],
           "RunAtLoad": True,
           # A crash restarts it; a stop does not. A lost GPU context does not end the process: the health check
           # restarts it then.
           "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30,
           # Unset, launchd applies light resource limits that throttle CPU and I/O (man launchd.plist).
           "ProcessType": "Interactive", "Umask": 0o077,
           "StandardOutPath": str(p["log"]), "StandardErrorPath": str(p["log"])}
    if pl["env"]:
        job["EnvironmentVariables"] = dict(sorted(pl["env"].items()))
    return plistlib.dumps(job, sort_keys=True)


def health_script():
    # Keep the existing installed path. Isolated Python runs only the bundled source.
    return (b'#!/bin/sh\nexec /usr/bin/python3 -I - "$0" "$@" <<\'PY\'\n' + HEALTH_SRC.read_bytes() + b"PY\n")


def health_plist(pl, p, generation):
    return plistlib.dumps({"Label": HEALTH_LABEL,
                           "ProgramArguments": ["/bin/sh", str(p["health_sh"]), LABEL, str(PORT), str(p["lock"]),
                                                str(HEALTH_EVERY_S), generation, " ".join(argv(pl, p))],
                           "StartInterval": HEALTH_EVERY_S, "ProcessType": "Background",
                           "StandardOutPath": str(p["health_log"]), "StandardErrorPath": str(p["health_log"])},
                          sort_keys=True)


def served_settings(pl, p):
    """Each served link's entry: the plan's settings, {} for none. mlx-serve looks a model up by its own path, then
    by its real path, so without an entry of its own a served pack would take one keyed by the pack's real path,
    such as a bench step's or the mlx-serve app's."""
    return {str(p["served"] / i): m["settings"] for i, m in pl["models"].items()}


def settings_file(pl, p, current):
    """model-settings.json: what the file holds for packs outside the served folder kept, the served links' entries
    the plan's."""
    served = str(p["served"]).rstrip("/") + "/"
    out = {k: v for k, v in current.items() if not (k.rstrip("/") + "/").startswith(served)}
    out.update(served_settings(pl, p))
    return out


def efforts(thinking):
    """The model's effort words, in pi's level order, once each."""
    return list(dict.fromkeys(thinking[k] for k in PI_LEVELS if k in thinking))


def client_files(pl, endpoint):
    """The client configs, which name the key file and never hold the key."""
    base, ctx, ids = f"{endpoint.rstrip('/')}/v1", pl["ctx"], list(pl["models"])
    c = pl["clients"]
    pi_models = {"$schema": "https://pi.dev/schemas/models.schema.json", "providers": {"tailnet": {
        "name": "LLM server", "baseUrl": base, "api": "openai-completions", "apiKey": f"!cat {CLIENT_KEY}",
        "compat": {"thinkingFormat": "openai", "supportsReasoningEffort": True, "maxTokensField": "max_tokens"},
        "models": [{"id": i, "name": c[i]["name"], "reasoning": True, "input": c[i]["input"], "contextWindow": ctx,
                    "maxTokens": OUTPUT_TOKENS, "thinkingLevelMap": c[i]["thinking"]} for i in ids]}}}
    pi_settings = {"defaultProvider": "tailnet", "defaultModel": pl["default"], "defaultThinkingLevel": "high",
                   "enabledModels": ["tailnet/*"]}
    default = f"tailnet/{pl['default']}"
    opencode = {"$schema": "https://opencode.ai/config.json", "model": default, "providers": {"tailnet": {
        "name": "LLM server", "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": base, "apiKey": f"{{file:{CLIENT_KEY}}}", "chunkTimeout": 3600000},
        "models": {i: {"name": c[i]["name"], "capabilities": {"reasoning": {"supported": True,
                                                                           "effort": efforts(c[i]["thinking"])}},
                       "limit": {"context": ctx, "input": ctx - OUTPUT_TOKENS, "output": OUTPUT_TOKENS}}
                   for i in ids}}},
        "agents": {a: {"model": default} for a in ("title", "summary", "compaction")}}
    env = (f"# Any OpenAI-compatible client. The key stays in {CLIENT_KEY}: export it into a variable the client\n"
           f"# reads, such as OPENAI_API_KEY=\"$(cat {CLIENT_KEY})\", and never write it here.\n"
           f"OPENAI_BASE_URL={base}\nOPENAI_MODEL={pl['default']}\n# Models: {' '.join(ids)}\n")
    dump = lambda o: (json.dumps(o, indent=2) + "\n").encode()
    return {"pi-models.json": dump(pi_models), "pi-settings.json": dump(pi_settings),
            "opencode.json": dump(opencode), "openai.env": env.encode()}


def record(pl, endpoint):
    return (json.dumps({**pl, "endpoint": endpoint}, indent=2) + "\n").encode()  # in plan order: the default first


def put(path, data, mode, kind, changed):
    """Writes data to path atomically, unless it already holds it with mode."""
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data and path.stat().st_mode & 0o777 == mode:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    changed.append(f"{kind} {path}")


def read_settings(p):
    """model-settings.json as it stands: {} when there is none. A file that is not a JSON object stops render,
    which would otherwise drop what another tool wrote there."""
    f = p["settings"]
    if not f.exists():
        return {}
    try:
        cur = json.loads(f.read_text())
    except ValueError as e:
        raise Problems(f"{f} is not JSON ({e}): fix or move it, then run again") from None
    if not isinstance(cur, dict):
        raise Problems(f"{f} is not a JSON object: fix or move it, then run again")
    return cur


def link_served(pl, p, changed):
    """One link a served model in the served folder, to its pack; a link no model names goes. Anything else there
    stops render."""
    d = p["served"]
    d.mkdir(parents=True, exist_ok=True)
    for e in d.glob(".*.tmp.*"):  # a link an interrupted render left
        if e.is_symlink():
            e.unlink()
    entries = [e for e in sorted(d.iterdir()) if not e.name.startswith(".")]  # mlx-serve skips dotfiles
    for e in entries:  # all checked before anything changes
        if not e.is_symlink():
            raise Problems(f"{e} is not a link: the served folder holds only serve/'s links. Move it away")
    for e in entries:
        if e.name not in pl["models"]:
            e.unlink()
            changed.append(f"server {e}")
    for i, m in pl["models"].items():
        e = d / i
        if e.is_symlink() and os.readlink(e) == m["pack"]:
            continue
        tmp = d / f".{i}.tmp.{os.getpid()}"
        os.symlink(m["pack"], tmp)
        os.replace(tmp, e)
        changed.append(f"server {e}")


def render(pl, home, endpoint, expected=None):
    """Installs the plan under home; returns the `KIND PATH` of each file it changed."""
    p, changed = paths(home), []
    current = read_settings(p)
    try:
        was = json.loads(p["launch"].read_text())["models"]
    except (OSError, ValueError, KeyError):
        was = {}
    # mlx-serve reads a pack at load: one made again since the last render needs a restart.
    changed += [f"server {m['pack']}" for i, m in pl["models"].items()
                if i in was and was[i].get("pack") == m["pack"] and was[i].get("stamp") != m["stamp"]]
    generation = login_generation(expected)
    link_served(pl, p, changed)
    put(p["settings"], (json.dumps(settings_file(pl, p, current), indent=2, sort_keys=True) + "\n").encode(), 0o644,
        "server", changed)
    put(p["sandbox"], SANDBOX_SRC.read_bytes(), 0o644, "server", changed)  # before the plist, which names it
    put(p["ownership"], OWNERSHIP_SRC.read_bytes(), 0o644, "server", changed)
    put(p["plist"], server_plist(pl, p, generation), 0o600, "server", changed)
    put(p["health_sh"], health_script(), 0o755, "health", changed)
    put(p["health_plist"], health_plist(pl, p, generation), 0o644, "health", changed)
    for name, data in client_files(pl, endpoint).items():
        put(p["clients"] / name, data, 0o644, "client", changed)
    put(p["launch"], record(pl, endpoint), 0o644, "record", changed)
    return changed


def pin_lines(pl, serve, registry):
    """ok/FAIL lines for the recipes the recorded plan read, against the commits recipes.json pins now: the one
    reading of whether this machine runs the recipes this checkout names. A recipe recipes.json leaves unpinned is
    the development setting, so it is an ok line that says which HEAD the plan read.

    Require the catalog default and the recipes behind every selected ID. An unselected catalog entry may
    have no local recipe cache or pack."""
    # recipes.json and serve.json are this checkout's own files, which check-recipe.py --registry and check_serve
    # hold to their shape; the record was written by an earlier install, so it is read for whatever it holds.
    listed = registry.get("recipes") if isinstance(registry, dict) else None
    listed = listed if isinstance(listed, dict) else {}
    catalog = serve["models"]
    selected = pl["models"]
    wanted = {catalog[i]["recipe"] for i in selected if i in catalog}
    read = pl.get("recipes")
    if not isinstance(read, dict) or not read:
        return ["FAIL  the recorded plan read no recipes: run sh serve/install.sh"]
    out = []
    if pl.get("default") != serve["default"] or serve["default"] not in selected:
        out.append(f"FAIL  the required default is {serve['default']}: run sh serve/install.sh")
    for i, m in selected.items():
        if i not in catalog:
            out.append(f"FAIL  selected model {i} is no longer in serve.json: run install.sh --choose")
        elif m["recipe"] != catalog[i]["recipe"]:
            out.append(f"FAIL  {i} requires recipe {catalog[i]['recipe']}: run install.sh")
    for n in sorted(set(read) | wanted):
        r, e = read.get(n), listed.get(n)
        got = r.get("commit") if isinstance(r, dict) else None
        at = got[:12] if isinstance(got, str) else "no recipe"
        pin = e.get("commit") if isinstance(e, dict) else None
        if n not in read:
            out.append(f"FAIL  {n} is a recipe serve.json serves and the recorded plan never read: "
                       "run sh serve/install.sh")
        elif not isinstance(e, dict):
            out.append(f"FAIL  {n} is in the recorded plan and no longer a recipe in recipes.json: "
                       "run sh serve/install.sh")
        elif n not in wanted:
            out.append(f"FAIL  unused recipe {n} in the recorded plan: run install.sh")
        elif registry.get("schema") == "deep-mountain/recipes/v2":
            try:
                recipe, _ = recipe_check().local_inputs(n, e, ROOT)
                if r != {**e, "pinned": True, "launch_sha256": recipe["launch_sha256"]}:
                    raise ValueError("recorded recipe differs from local inputs")
                out.append(f"ok    {n} matches {e['path']} at {e['sha256'][:12]}")
            except (OSError, ValueError) as error:
                out.append(f"FAIL  {n}: {error}")
        elif pin is None:
            out.append(f"ok    {n} is not pinned (development): read HEAD at {at}")
        elif got == pin:
            out.append(f"ok    {n} runs the pinned {at}")
        else:
            out.append(f"FAIL  {n} runs {at}, not the pinned {str(pin)[:12]}: "
                       "run sh serve/install.sh")
    return out


def installed(home, serve, registry):
    """FAIL lines for each installed file that is not what launch.json's plan renders, and for each recipe the plan
    read at another commit than recipes.json pins, or an ok line for each."""
    p = paths(home)
    try:
        pl = json.loads(p["launch"].read_text())
    except (OSError, ValueError) as e:
        return [f"FAIL  no plan recorded at {p['launch']} ({type(e).__name__}): run sh serve/install.sh"]
    out = []
    expect = lambda ok, good, bad: out.append(f"ok    {good}" if ok else f"FAIL  {bad}")
    out += pin_lines(pl, serve, registry)
    plist = p["plist"].read_bytes() if p["plist"].is_file() else None
    generation = login_generation()
    expect(p["ownership"].is_file() and p["ownership"].read_bytes() == OWNERSHIP_SRC.read_bytes(),
           "login ownership check is installed", "login ownership check differs: run install.sh")
    expect(plist == server_plist(pl, p, generation), f"{p['plist']} runs the recorded plan",
           f"{p['plist']} is not the recorded plan's: run sh serve/install.sh")
    # The sandbox the server runs under, byte for byte: nothing else would show an edit to the installed profile.
    expect(p["sandbox"].is_file() and p["sandbox"].read_bytes() == SANDBOX_SRC.read_bytes(),
           f"{p['sandbox']} is this checkout's sandbox profile",
           f"{p['sandbox']} is not this checkout's config/mlx-serve.sb: run sh serve/install.sh")
    expect(p["health_plist"].is_file() and p["health_plist"].read_bytes() == health_plist(pl, p, generation)
           and p["health_sh"].is_file() and p["health_sh"].read_bytes() == health_script(),
           "the health check is installed", "the health check is not this checkout's: run install.sh")
    want = {i: m["pack"] for i, m in pl["models"].items()}
    links = {e.name: os.readlink(e) for e in p["served"].iterdir() if e.is_symlink() and not e.name.startswith(".")} \
        if p["served"].is_dir() else {}
    expect(links == want, f"{p['served']} links " + ", ".join(f"{i} to {t}" for i, t in want.items()),
           f"{p['served']} links {links}, not the plan's packs: run install.sh")
    try:
        served = str(p["served"]) + "/"
        mine = {k: v for k, v in read_settings(p).items() if (k.rstrip("/") + "/").startswith(served)}
        expect(mine == served_settings(pl, p),
               "model-settings.json holds the plan's per-model settings",
               f"model-settings.json's served entries are {mine}, not the plan's: run install.sh")
    except Problems as e:
        out.append(f"FAIL  {e}")
    for i, m in pl["models"].items():
        if i in serve["models"]:
            pack = p["models"] / serve["models"][i]["pack"]
            if str(pack) != m["pack"]:
                out.append(f"FAIL  {i} should serve {pack}: run install.sh")
        expect((Path(m["pack"]) / "config.json").is_file(), f"{i}'s pack is there", f"{i}'s pack {m['pack']} is gone")
    return out


def listed(models):
    """/v1/models's data as verify compares it: `ID:CONTEXT` each, the default first, as mlx-serve lists the --model
    pack first, then the rest, which it orders by last use, by name."""
    m = [f"{x['id']}:{x.get('context_length')}" for x in models]
    return " ".join(m[:1] + sorted(m[1:]))


def server_stamp(home):
    """What the server reads at start, as installed: the LaunchAgent, the sandbox profile it names, the served
    links, their settings and each pack as made (the stamp the plan recorded), hashed. install.sh saves it after a
    good start; a later run that finds another restarts the server, even after a run that stopped between render
    and the restart."""
    p = paths(home)
    pl = json.loads(p["launch"].read_text())
    links = {e.name: os.readlink(e) for e in p["served"].iterdir() if e.is_symlink() and not e.name.startswith(".")} \
        if p["served"].is_dir() else {}
    served = str(p["served"]) + "/"
    settings = {k: v for k, v in read_settings(p).items() if (k.rstrip("/") + "/").startswith(served)}
    h = hashlib.sha256(p["plist"].read_bytes() if p["plist"].is_file() else b"")
    h.update(json.dumps([links, settings, {i: m["stamp"] for i, m in pl["models"].items()}], sort_keys=True).encode())
    for name in ("sandbox", "ownership"):
        h.update(p[name].read_bytes() if p[name].is_file() else b"")
    return h.hexdigest()


def facts(home):
    """The recorded plan's facts that verify.sh checks against the running server, as sh assignments."""
    p = paths(home)
    pl = json.loads(p["launch"].read_text())
    # Every model in per-model mode, `-` for a limit it leaves at the build's default, so verify.sh reads the
    # `(default)` pair a model takes as well as the `(setting)` pair its recipe gives it. Nothing in another mode,
    # where no model holds settings at all.
    limits = "\n".join(f"{i} {m['settings'].get('max_ops_per_buffer', '-')} {m['settings'].get('max_mb_per_buffer', '-')}"
                       for i, m in pl["models"].items()) if pl["env_mode"] == "per-model" else ""
    v = {"SERVE_BUILD": pl["build"], "SERVE_VERSION": pl["version"] or "", "SERVE_DEFAULT": pl["default"],
         "SERVE_IDS": " ".join(pl["models"]), "SERVE_ENV_MODE": pl["env_mode"],
         "SERVE_COMMAND": " ".join(argv(pl, p)), "SERVE_LIMITS": limits,
         "SERVE_LISTED": listed([{"id": i, "context_length": pl["ctx"]} for i in pl["models"]])}
    return "".join(f"{k}={shlex.quote(x)}\n" for k, x in v.items())


def sh_paths(home):
    p = paths(home)
    v = {"MLX_SERVE_LABEL": LABEL, "HEALTH_LABEL": HEALTH_LABEL, "LLM_PORT": str(PORT),
         "LLM_LISTENER": f"{HOST}:{PORT}", "KEY_FILE": p["key_file"],
         "MLX_SERVE_PLIST": p["plist"], "HEALTH_PLIST": p["health_plist"], "MLX_SERVE_LOG": p["log"],
         "HEALTH_LOG": p["health_log"], "SERVED_DIR": p["served"], "MODEL_SETTINGS": p["settings"],
         "SERVE_STATE": p["state"], "LAUNCH_JSON": p["launch"], "HEALTH_SH": p["health_sh"],
         "CLIENTS_DIR": p["clients"], "SERVE_STARTED": p["started"],
         "SANDBOX_EXEC": SANDBOX_EXEC, "SANDBOX_PROFILE": p["sandbox"]}
    return "".join(f"{k}={shlex.quote(str(x))}\n" for k, x in v.items())


def main(argv_=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("listed")
    launch = sub.add_parser("file-launch")
    launch.add_argument("--plan", type=Path, required=True)
    launch.add_argument("--asset-root", type=Path, required=True)
    launch.add_argument("--key-file", type=Path, required=True)
    launch.add_argument("--port", type=int, default=PORT)
    launch.add_argument("--model")
    sb = sub.add_parser("sandboxed")
    sb.add_argument("--pid", required=True, type=int)
    for c in ("paths", "models", "plan", "render", "installed", "facts", "stamp"):
        s = sub.add_parser(c)
        s.add_argument("--home", required=True)
        if c == "models":
            s.add_argument("--choose", action="store_true")
        if c in ("plan", "render"):
            group = s.add_mutually_exclusive_group()
            group.add_argument("--models", metavar="ID,...", help="replace optional models with these IDs")
            group.add_argument("--default-only", action="store_true")
            group.add_argument("--all", action="store_true", help="select every model in this catalog")
        if c == "render":
            s.add_argument("--endpoint", required=True)
    a = ap.parse_args(argv_)
    if a.cmd == "file-launch":
        try:
            if os.geteuid() == 0:
                raise Problems("run as the serving account, without sudo")
            spec = file_launch(json.loads(a.plan.read_bytes()), a.asset_root, a.key_file, a.port, a.model)
        except Problems as e:
            print(e, file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            print("cannot read the launch plan", file=sys.stderr)
            return 1
        print(json.dumps(spec, indent=2))
        return 0
    if a.cmd == "sandboxed":
        try:
            got = sandboxed(a.pid)
        except OSError as e:
            # Never silence this: a reading that did not happen must not read as a sandbox that holds.
            print("sandboxed=? network-outbound=?")
            print(f"{SANDBOX_LIB}: {e}", file=sys.stderr)
            return 1
        print(" ".join(f"{k}={v}" for k, v in got.items()))
        return 0
    if a.cmd == "listed":
        try:
            print(listed(json.load(sys.stdin)["data"]))
        except (ValueError, KeyError, TypeError) as e:
            print(f"/v1/models did not answer with its model list: {type(e).__name__}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "paths":
        sys.stdout.write(sh_paths(a.home))
        return 0
    serve = json.loads(SERVE_JSON.read_text())
    registry = json.loads(REGISTRY.read_text())
    try:
        if a.cmd == "check":
            errs = check_serve(serve, registry)
            print("\n".join(f"FAIL {e}" for e in errs) or "ok   serve.json")
            return 1 if errs else 0
        if a.cmd == "models":
            model_menu(serve, registry, a.home, a.choose)
        elif a.cmd in ("plan", "render"):
            requested = None
            if a.models is not None:
                requested = [i.strip() for i in a.models.split(",")]
                if not all(requested):
                    raise Problems("empty model ID. To remove all extras use --default-only")
            elif a.default_only:
                requested = []
            elif a.all:
                requested = list(serve["models"])
            generation = login_generation() if a.cmd == "render" else None
            pl = plan(serve, registry, a.home, requested)
            if a.cmd == "plan":
                print(json.dumps(pl, indent=2))
            else:
                for line in render(pl, a.home, a.endpoint, generation):
                    print(line)
        elif a.cmd == "installed":
            lines = installed(a.home, serve, registry)
            print("\n".join(lines))
            return sum(line.startswith("FAIL") for line in lines)
        elif a.cmd == "facts":
            sys.stdout.write(facts(a.home))
        elif a.cmd == "stamp":
            print(server_stamp(a.home))
    except Problems as e:
        print(f"{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
