"""Keep a benchmark harness change separate from changes to what it measures."""
import json
from pathlib import PurePosixPath
import subprocess
import sys


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def covers(old, new):
    """Settings may gain opt-in keys. Existing settings must retain their values."""
    if isinstance(old, dict) and isinstance(new, dict):
        return all(k in new and covers(v, new[k]) for k, v in old.items())
    if isinstance(old, list) and isinstance(new, list):
        return len(old) == len(new) and all(map(covers, old, new))
    return json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)


def measured(base, head):
    changes = git("diff", "--no-renames", "--name-only", base, head).splitlines()
    if not any(p.startswith("bench/") and p.endswith((".py", ".sh"))
               and not PurePosixPath(p).name.startswith("test_") for p in changes):
        return []
    existing = set(git("ls-tree", "-r", "--name-only", base, "recipes/").splitlines())
    recipes = sorted(p for p in existing if p.endswith("/recipe.json") and len(p.split("/")) == 3)
    if not recipes:  # initial import
        return []
    bad = [p for p in changes if p.startswith(("patches/", "serve/patches/"))]
    for path in recipes:
        folder = path.rsplit("/", 1)[0]
        bad += [p for p in changes if p.startswith((folder + "/bench/configs/", folder + "/bench/frozen/"))]
        inputs = []
        for rev in (base, head):
            def read(name):
                return json.loads(git("cat-file", "blob", f"{rev}:{folder}/{name}"))
            recipe = read("recipe.json")
            settings = read(recipe["bench"]["settings"])
            places = {"bin", "pack", "src", "reference", "python", "watch"}
            inputs.append(([recipe[k] for k in ("engine", "weights", "launch")],
                           read(recipe["bench"]["noise"]), {k: v for k, v in settings.items() if k not in places}))
        old, new = inputs
        if json.dumps(old[:2], sort_keys=True) != json.dumps(new[:2], sort_keys=True) or not covers(old[2], new[2]):
            bad.append(folder)
    return bad


if __name__ == "__main__":
    base = git("merge-base", sys.argv[1], "HEAD")
    changed = measured(base, "HEAD")
    if changed:
        sys.exit("Separate harness and measurement changes into two PRs: " + ", ".join(changed))
