#!/bin/sh
# Check that every patch recipe.json's engine names applies to the mlx-serve
# commit it pins, in the recipe's order, as bench/build.sh
# applies them. Downloads that one commit's tree, without submodules, into a
# temporary folder.
#
#     sh scripts/check-patch.sh [recipes/NAME]
#
# The pin need not be a tag: this fetches the commit itself, so it holds for a
# commit on a branch that no tag names. scripts/check-recipe.py
# checks each patch against its SHA-256, so this checks only that they apply,
# and that they apply in that order.
#
# POSIX sh, and it sources nothing, so it also runs on Linux. It reads
# recipe.json with python3, which is the one source of the list and its order.
set -eu
cd "$(dirname "$0")/.."
command -v python3 >/dev/null 2>&1 ||
	{ echo 'FAIL: python3 is missing, and this check reads recipe.json with it'; exit 1; }

recipe=${1:-}
engine=$(python3 -I -c 'import json, sys
from pathlib import Path
directory = sys.argv[1] or next(iter(json.load(open("recipes.json"))["recipes"].values()))["path"]
e = json.loads((Path(directory) / "recipe.json").read_bytes())["engine"]
print(e["git"])
print(e["commit"])
print(" ".join(p["path"] for p in e["patches"]))' "$recipe")
git_url=$(printf '%s\n' "$engine" | sed -n 1p)
commit=$(printf '%s\n' "$engine" | sed -n 2p)
# shellcheck disable=SC2046 # one path a word: the recipe's paths have no spaces
set -- $(printf '%s\n' "$engine" | sed -n 3p)
[ $# -gt 0 ] || { echo 'FAIL: recipe.json engine.patches names no patch'; exit 1; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git -C "$tmp" init -q
git -C "$tmp" fetch -q --depth 1 "$git_url" "$commit"
git -C "$tmp" checkout -q FETCH_HEAD
n=0
for p in "$@"; do
	n=$((n + 1))
	git -C "$tmp" apply "$PWD/$p" ||
		{ printf 'FAIL: %s does not apply as patch %d of %d\n' "$p" "$n" "$#"; exit 1; }
	printf 'ok   %s applies (%d of %d)\n' "$p" "$n" "$#"
done
printf 'ok   recipe.json: all %d patches apply to %s in order\n' "$#" "$commit"

# The registry check also covers the optional app build, after all recipe patches.
# Keep explicit recipe replays independent of the current sandbox candidate.
if [ -z "$recipe" ]; then
	git -C "$tmp" apply --check "$PWD/serve/patches/reserved-fds.patch"
	printf 'ok   reserved-fds.patch applies after all recipe patches\n'
fi
