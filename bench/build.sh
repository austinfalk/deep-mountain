#!/bin/sh
# Build mlx-serve from the engine the model repo pins, as upstream's release
# workflow builds it: recipe.json's engine (its git, tag, commit and patches,
# and the Zig and libllama its build downloads), in settings' src tree.
#
#   sh ../../bench/build.sh                     production: the pin and its patches,
#                                                       into the folder settings' bin is in
#   sh ../../bench/build.sh NAME [DIFF...]      a candidate: the pin, its patches, then
#                                                       each DIFF in order, into
#                                                       ~/.mlx-serve/builds/dev-SERIES-NAME
#   sh ../../bench/build.sh --mlx NAME DIFF...  a DIFF changes MLX (lib/mlx-src): rebuild MLX too
#   sh ../../bench/build.sh --stock NAME [DIFF...]           no patches: upstream as released
#   sh ../../bench/build.sh --tag TAG COMMIT NAME [DIFF...]  another upstream tag or branch,
#                                                                    at COMMIT
#
# Run it from the model repo's top level. Production's build folder names its
# version, which must start with engine.tag (26.12.2-..., and main-... for a
# pin on a branch); once built, a second run changes nothing. A candidate
# builds in ~/.mlx-serve/dev-src-TAG, a copy-on-write clone of settings' src
# tree made once and shared by every model at TAG, whatever commit each pins,
# so it leaves production's build and source alone; point a config's "bin" at
# it. SERIES is the recipe's bench.series, so two models' candidates never
# share a folder; a build folder holds its series in the file bench-series,
# and build.sh replaces only a candidate of its own series. Older dev-NAME
# folders still serve, and are never replaced. A DIFF is a git diff against
# the patched tree, or the stock one with --stock (paths a/src/...). Both
# paths build engine.commit itself, fetched by its SHA where the tree has it
# not, so engine.tag may name a branch and the commit need carry no tag; when
# the tag is one upstream, its commit is checked against the pin, so a tag
# that moved fails the build. The Zig tarball and the staged libllama are
# checked against the recipe; under --tag, whose deps the recipe does not pin,
# a matching Zig pin still applies, but libllama goes unchecked. A
# build loads every core, so it takes the GPU lock and refuses while a window
# or another GPU job holds it.
set -eu
H=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=bench/lib.sh
. "$H/lib.sh"

# shellcheck source=scripts/engine.sh
. "$H/../scripts/engine.sh"

gpu_lock() {
	take_gpu_lock || die "another GPU job holds $LOCK: $(held_by)"
	info "took $LOCK"
}

usage="usage: sh ../../bench/build.sh [--mlx] [--stock] [--tag TAG COMMIT] [NAME [DIFF...]]"
stock=no
tag=
commit=
while :; do
	case ${1:-} in
	--mlx) mlx=yes; shift ;;
	--stock) stock=yes; shift ;;
	--tag) [ $# -ge 3 ] || die "$usage"; tag=$2 commit=$3; shift 3 ;;
	-*) die "$usage" ;;
	*) break ;;
	esac
done
R=$(model_repo) || die "$NO_REPO"
engine='' src='' bin='' series=''
vars=$(python3 - "$R" <<'EOF'
import json, os, shlex, sys
from pathlib import Path
repo = Path(sys.argv[1])
try:
    recipe = json.loads((repo / "recipe.json").read_text())
    settings = json.loads((repo / recipe["bench"]["settings"]).read_text())
    v = {"engine": json.dumps(recipe["engine"]),
         "src": os.path.expanduser(settings["src"]), "bin": os.path.expanduser(settings["bin"]),
         "series": recipe["bench"]["series"]}
except KeyError as x:
    sys.exit(f"{repo}: recipe.json or its bench settings have no {x}")
except (OSError, ValueError, TypeError) as x:
    sys.exit(f"{repo}: recipe.json or its bench settings: {x}")
for k, val in v.items():
    print(f"{k}={shlex.quote(val)}")
EOF
) || die "build not started"
eval "$vars"
read_engine "$tag" "$commit" <<EOF
$engine
EOF
builds=$HOME/.mlx-serve/builds
mkdir -p "$builds"

if [ $# -eq 0 ]; then
	[ "$mlx $stock $pinned" = "no no yes" ] || die "--mlx, --stock and --tag build a candidate: give it a NAME. $usage"
	build_pinned
	exit 0
fi

name=$1
shift
case $name in
'' | *[!A-Za-z0-9._-]*) die "a NAME takes letters, digits, dots, dashes and underscores" ;;
esac
for d in "$@"; do [ -f "$d" ] || die "no such diff: $d"; done
[ "$(version_of "$bin")" = "$prod_version" ] || die "build production first: sh ../../bench/build.sh"
need_tools
gpu_lock
case $series in
'' | *[!A-Za-z0-9._-]*) die "recipe.json's bench.series takes letters, digits, dots, dashes and underscores, not '$series'" ;;
esac
D=$HOME/.mlx-serve/dev-src-$tag
out=$builds/dev-$series-$name
log=$out.log
version=${tag#v}-dev-$series-$name
# Another series' build, or one from before folders named their series, may
# have instrument checks and ledger rows tied to it: never replace it.
if [ -e "$out" ] && [ "$(cat "$out/bench-series" 2>/dev/null)" != "$series" ]; then
	die "$out holds a build that is not $series's (its bench-series file says '$(cat "$out/bench-series" 2>/dev/null)'): choose another NAME"
fi
: >"$log"
if [ ! -d "$D/.git" ]; then
	info "cloning $src to $D (copy-on-write: only its build outputs take space, about 5 GB)"
	cp -Rc "$src" "$D" || die "could not clone $src"
	rm -rf "$D/lib/.mlx-build" # CMake's build folders name their own path: a copy cannot build MLX
fi
own_tree "$D"
check_out_pin "$D"
git -C "$D" submodule foreach -q 'git checkout -q -f . && git clean -q -f -d' || die "could not reset the submodules in $D"
git -C "$D" submodule update -q --init --depth 1 --jobs 8 || die "could not fetch $tag's submodules"
[ $stock = yes ] || apply_patches "$D"
for d in "$@"; do
	git -C "$D" apply "$(cd "$(dirname "$d")" && pwd)/$(basename "$d")" || die "$d does not apply to $D"
done
info "building $version: a few minutes, more with --mlx or a new tag (log: $log)"
stage_build "$D" "$version" "$out"
echo "$series" >"$out.staging/bench-series"
publish_build "$out"
ok "built $out/mlx-serve"
echo "In a config: \"bin\": \"~/.mlx-serve/builds/dev-$series-$name/mlx-serve\""
