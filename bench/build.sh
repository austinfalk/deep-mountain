#!/bin/sh
# Build mlx-serve from the engine the model repo pins, as upstream's release
# workflow builds it: recipe.json's engine (its git, tag, commit and patches,
# and the Zig and libllama its build downloads), in settings' src tree.
#
#   sh deep-mountain/bench/build.sh                     production: the pin and its patches,
#                                                       into the folder settings' bin is in
#   sh deep-mountain/bench/build.sh NAME [DIFF...]      a candidate: the pin, its patches, then
#                                                       each DIFF in order, into
#                                                       ~/.mlx-serve/builds/dev-SERIES-NAME
#   sh deep-mountain/bench/build.sh --mlx NAME DIFF...  a DIFF changes MLX (lib/mlx-src): rebuild MLX too
#   sh deep-mountain/bench/build.sh --stock NAME [DIFF...]           no patches: upstream as released
#   sh deep-mountain/bench/build.sh --tag TAG COMMIT NAME [DIFF...]  another upstream tag or branch,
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

die() {
	printf '\nERROR: %s\n' "$*" >&2
	exit 1
}
info() { printf '        %s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
[ "$(id -u)" != 0 ] || die "run as your normal user, without sudo"

usage="usage: sh deep-mountain/bench/build.sh [--mlx] [--stock] [--tag TAG COMMIT] [NAME [DIFF...]]"
mlx=no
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
# What the build reads from the model repo, set by the eval below: the
# recipe's engine pin, its patches ("SHA256 PATH" lines, PATH in the model
# repo) and deps, and settings' src and bin.
pin_git='' pin_tag='' pin_commit='' patches='' zig_version='' zig_sha256='' llama_sha256='' src='' bin='' series=''
vars=$(python3 - "$R" <<'EOF'
import json, os, shlex, sys
from pathlib import Path
repo = Path(sys.argv[1])
try:
    recipe = json.loads((repo / "recipe.json").read_text())
    settings = json.loads((repo / recipe["bench"]["settings"]).read_text())
    e, deps = recipe["engine"], recipe["engine"]["deps"]
    v = {"pin_git": e["git"], "pin_tag": e["tag"], "pin_commit": e["commit"],
         "patches": "\n".join(f"{p['sha256']} {p['path']}" for p in e["patches"]),
         "zig_version": deps["zig"]["version"], "zig_sha256": deps["zig"]["sha256"],
         "llama_sha256": deps["libllama"]["sha256"],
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
[ -n "$tag" ] || { tag=$pin_tag; commit=$pin_commit; }
# TAG names a build folder (dev-src-TAG) and starts the version a build reports,
# so it takes what the recipe schema allows engine.tag; --tag is not schema-checked.
case $tag in
'' | *[!A-Za-z0-9._+-]*) die "a TAG takes letters, digits, dots, pluses, dashes and underscores, not '$tag'" ;;
esac
case $commit in
'' | *[!0123456789abcdef]*) die "COMMIT is a full lowercase 40-digit SHA, not $commit" ;;
esac
[ ${#commit} -eq 40 ] || die "COMMIT is a full lowercase 40-digit SHA, not $commit"
# Only the recipe's own pin has its Zig and libllama pinned.
pinned=no
[ "$tag $commit" != "$pin_tag $pin_commit" ] || pinned=yes
prod=$(dirname "$bin")
prod_version=$(basename "$prod")
builds=$HOME/.mlx-serve/builds

version_of() { "$1" --version 2>/dev/null | awk 'NR == 1 && $1 == "mlx-serve" {print $2}'; }

need_tools() { # what upstream's Brewfile and build-mlx.sh need
	command -v cmake >/dev/null || die "cmake is missing: brew install cmake"
	xcrun -sdk macosx metal --version >/dev/null 2>&1 ||
		die "the Metal compiler is missing: xcodebuild -downloadComponent MetalToolchain"
}

gpu_lock() {
	mkdir -p "$HOME/.mlx-serve"
	mkdir "$LOCK" 2>/dev/null || die "another GPU job holds $LOCK: $(held_by)"
	trap 'rmdir "$LOCK" 2>/dev/null' EXIT
	trap 'exit 1' INT TERM HUP
	info "took $LOCK"
}

own_tree() { # TREE: git clean only runs where TREE is a checkout of its own
	[ "$(git -C "$1" rev-parse --show-toplevel 2>/dev/null)" = "$(cd "$1" && pwd -P)" ] ||
		die "$1 is not a git checkout of its own: move it away and run again"
}

check_out_pin() { # TREE, an own_tree: the pinned commit, fetched if it is not there, checked out, the tree clean
	# A tag fetch that works says TAG is a tag upstream, and --force makes the
	# local tag follow one upstream moved, so the check below reports the move
	# instead of the fetch failing. It also fails for three other reasons, which
	# TAG naming the version the build reports makes worth telling apart: TAG is
	# a branch, upstream has no such ref at all, or the remote did not answer.
	if git -C "$1" fetch -q --force --depth 1 origin tag "$tag" 2>>"$log"; then
		_at=$(git -C "$1" rev-parse "refs/tags/$tag^{commit}") || die "no tag $tag in $1"
	else
		# A tag the tree already holds is what there is to check when the remote
		# does not answer, so it is checked, as it was before the fetch.
		_at=$(git -C "$1" rev-parse -q --verify "refs/tags/$tag^{commit}") || _at=
		if [ -z "$_at" ]; then
			_rc=0
			git -C "$1" ls-remote --exit-code --heads origin "$tag" >/dev/null 2>>"$log" || _rc=$?
			# Exit 2 is "no matching ref": the remote answered, and TAG is not a
			# branch either, so it is a typo or a ref deleted since the pin. Any
			# other failure is a remote that did not answer, and then the pinned
			# commit a tree already holds is still the pinned source: build it,
			# with both failures' reasons in the build's log.
			[ "$_rc" -ne 2 ] ||
				die "upstream has no tag or branch $tag ($pin_git): the pin names neither, so the build would report a version upstream does not know"
		fi
	fi
	[ -z "$_at" ] || [ "$_at" = "$commit" ] ||
		die "$tag is commit $_at in $1, not the pinned $commit. Upstream moved the tag, or COMMIT is not the one it names: read what changed before you move the pin"
	# The pin is a commit, so the commit is what the build needs, tag or not.
	git -C "$1" cat-file -e "$commit^{commit}" 2>/dev/null ||
		git -C "$1" fetch -q --depth 1 origin "$commit" ||
		die "could not fetch $commit, the commit $tag pins, from $pin_git"
	# Back to the pin as committed. Build outputs, which git ignores, stay.
	{ git -C "$1" checkout -q -f "$commit" && git -C "$1" clean -q -f -d; } ||
		die "could not check out $commit in $1"
}

apply_patches() { # TREE: the recipe's patches, in order, each the bytes the recipe pins
	while read -r _sha _path; do
		[ -n "$_path" ] || continue
		_got=$(shasum -a 256 "$R/$_path" 2>/dev/null | awk '{print $1}')
		[ "$_got" = "$_sha" ] || die "$_path has SHA-256 ${_got:-none}, not the recipe's $_sha: the recipe pins other bytes"
		git -C "$1" apply "$R/$_path" || die "$_path does not apply to $tag"
	done <<EOF
$patches
EOF
}

same_zig() {
	grep -qxF "ZIG_VERSION=\"\${ZIG_VERSION:-$zig_version}\"" "$1/scripts/fetch-zig.sh"
}

fetch_zig() { # TREE: the pinned Zig, checked, where upstream's fetch-zig.sh stages it
	same_zig "$1" ||
		die "$tag's scripts/fetch-zig.sh pins another Zig than the recipe's $zig_version: update engine.deps.zig"
	if [ "$(cat "$1/.zig-toolchain/.version" 2>/dev/null)" = "$zig_version" ] && [ -x "$1/.zig-toolchain/zig" ]; then
		return 0
	fi
	_d=$1/.zig-download
	rm -rf "$_d"
	mkdir "$_d"
	curl -fsSL --retry 3 -o "$_d/zig.tar.xz" "https://ziglang.org/download/$zig_version/zig-aarch64-macos-$zig_version.tar.xz" ||
		die "could not download Zig $zig_version"
	_got=$(shasum -a 256 "$_d/zig.tar.xz" | awk '{print $1}')
	[ "$_got" = "$zig_sha256" ] || die "the Zig $zig_version tarball has SHA-256 $_got, not the recipe's $zig_sha256"
	tar -xf "$_d/zig.tar.xz" -C "$_d" || die "could not unpack Zig"
	rm -rf "$1/.zig-toolchain" "$1/.zig-cache"
	mv "$_d/zig-aarch64-macos-$zig_version" "$1/.zig-toolchain"
	echo "$zig_version" >"$1/.zig-toolchain/.version"
	rm -rf "$_d"
}

check_llama() { # TREE
	_got=$(shasum -a 256 "$1/lib/llama/lib/libllama.dylib" | awk '{print $1}')
	[ "$_got" = "$llama_sha256" ] || die "the staged libllama.dylib has SHA-256 $_got, not the recipe's $llama_sha256"
}

# lay_out_build SRC OUT VERSION LOG: mlx-serve built in SRC, laid out and signed
# in OUT as upstream's release workflow packages the command line build: the
# binary, with its libraries in lib/ beside it.
lay_out_build() {
	_s=$1 _o=$2 _v=$3 _log=$4
	b=$_o/mlx-serve
	# Each install_name_tool change voids a signature, with a warning on
	# stderr; everything is signed again after.
	{
		mkdir -p "$_o/lib" &&
			cp "$_s/zig-out/bin/mlx-serve" "$_s/LICENSE" "$_s/LICENSE-APACHE-2.0" "$_s/NOTICE" "$_o/" &&
			cp "$_s"/lib/mlx/lib/*.dylib "$_s/lib/mlx/lib/mlx.metallib" "$_s/lib/llama/lib/libllama.dylib" "$_o/lib/" &&
			install_name_tool -change @rpath/libmlxc.dylib @executable_path/lib/libmlxc.dylib \
				-change @rpath/libmlx.dylib @executable_path/lib/libmlx.dylib \
				-change @rpath/libllama.dylib @executable_path/lib/libllama.dylib "$b" &&
			install_name_tool -change @rpath/libmlx.dylib @loader_path/libmlx.dylib "$_o/lib/libmlxc.dylib"
	} 2>>"$_log" || die "could not lay out the build: see $_log"
	# Only older engine pins link WebP. Preserve their portable layout for rollback builds.
	links=$(otool -L "$b") || die "cannot inspect the linked libraries in $b"
	webp_link=$(printf '%s\n' "$links" | awk '/\/libwebp(\.[0-9]+)*\.dylib / {print $1; exit}')
	if [ -n "$webp_link" ]; then
		webp=$(brew --prefix webp)/lib
		{
			cp "$webp/libwebp.dylib" "$webp/libsharpyuv.dylib" "$_o/lib/" &&
				install_name_tool -change "$webp_link" @executable_path/lib/libwebp.dylib "$b" &&
				install_name_tool -change "$(otool -L "$_o/lib/libwebp.dylib" | awk '/libsharpyuv/ {print $1}')" \
					@loader_path/libsharpyuv.dylib "$_o/lib/libwebp.dylib"
		} 2>>"$_log" || die "could not bundle WebP: see $_log"
	fi
	# The build's own search paths point back into the source tree, which from
	# here resolve outside the build folder. Keep only the folder's lib/.
	otool -l "$b" | awk '$1 == "path" {print $2}' | grep -v -x '@executable_path/lib' | while read -r r; do
		install_name_tool -delete_rpath "$r" "$b" 2>/dev/null || die "could not remove the search path $r"
	done
	install_name_tool -add_rpath @loader_path "$_o/lib/libmlx.dylib" 2>/dev/null || :
	for l in "$_o"/lib/*.dylib; do codesign --force --sign - "$l" 2>/dev/null || die "could not sign $l"; done
	codesign --force --sign - --entitlements "$_s/app/mlx-serve.entitlements" "$b" 2>/dev/null || die "could not sign mlx-serve"
	stray=$(otool -L "$b" | awk 'NR > 1 {print $1}' | grep -v -E '^(/usr/lib/|/System/|@executable_path/lib/)') || :
	[ -z "$stray" ] || die "the build links a library it does not carry: $stray"
	[ "$("$b" --version 2>/dev/null | awk 'NR == 1 {print $2}')" = "$_v" ] || die "the staged mlx-serve does not report $_v"
}

# build TREE VERSION OUT [SERIES]: MLX, libllama and mlx-serve in TREE, laid
# out beside OUT, then moved into place, so a failed build leaves the last one
# whole. A candidate's folder records the SERIES it was built for.
build() {
	# An existing production binary can be newer than the toolchain in its source tree.
	if [ "$pinned" = yes ] || same_zig "$1"; then
		fetch_zig "$1"
	fi
	# MLX skips its build while its stamp matches the submodules' commits, which
	# a diff does not change: with --mlx the stamp goes before and after, so the
	# next build makes MLX from clean sources again.
	[ $mlx = no ] || rm -f "$1/lib/mlx/.version"
	# Each script does nothing when what it staged matches the tree's pins.
	(cd "$1" && bash scripts/build-mlx.sh && bash scripts/fetch-llama.sh) >>"$log" 2>&1 ||
		die "building MLX or fetching libllama failed: see $log"
	[ $pinned = no ] || check_llama "$1"
	# release.yml's command. Its -Dgit-sha keys the round-cost table, which a
	# server keeps only with MLX_SERVE_ROUND_COST_PERSIST=1.
	(cd "$1" && PATH="$1/.zig-toolchain:$PATH" zig build -Doptimize=ReleaseFast -Dstrip \
		-Dversion="$2" -Dgit-sha="$commit") >>"$log" 2>&1 || die "building mlx-serve failed: see $log"
	[ $mlx = no ] || rm -f "$1/lib/mlx/.version"
	rm -rf "$3.staging"
	lay_out_build "$1" "$3.staging" "$2" "$log"
	[ -z "${4:-}" ] || echo "$4" >"$3.staging/bench-series"
	rm -rf "${3:?}"
	mv "$3.staging" "$3"
}

mkdir -p "$builds"

if [ $# -eq 0 ]; then
	[ "$mlx $stock $pinned" = "no no yes" ] || die "--mlx, --stock and --tag build a candidate: give it a NAME. $usage"
	case $prod_version in
	"${tag#v}"-*) ;;
	*) die "settings' bin is in $prod, so a build there would report $prod_version, which is not $tag's: name its folder ${tag#v}-SOMETHING" ;;
	esac
	if [ "$(version_of "$bin")" = "$prod_version" ]; then
		ok "already built: $bin"
		exit 0
	fi
	need_tools
	gpu_lock
	mkdir -p "$(dirname "$prod")"
	log=$prod.log
	: >"$log"
	info "building $prod_version: about 10 minutes the first time (log: $log)"
	if [ ! -d "$src/.git" ]; then
		git -c advice.detachedHead=false clone -q --depth 1 --branch "$tag" "$pin_git" "$src" ||
			die "could not clone $pin_git"
	fi
	own_tree "$src"
	check_out_pin "$src"
	git -C "$src" submodule update -q --init --depth 1 --jobs 8 || die "could not fetch $tag's submodules"
	apply_patches "$src"
	build "$src" "$prod_version" "$prod"
	ok "built $bin"
	exit 0
fi

name=$1
shift
case $name in
'' | *[!A-Za-z0-9._-]*) die "a NAME takes letters, digits, dots, dashes and underscores" ;;
esac
for d in "$@"; do [ -f "$d" ] || die "no such diff: $d"; done
[ "$(version_of "$bin")" = "$prod_version" ] || die "build production first: sh deep-mountain/bench/build.sh"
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
build "$D" "$version" "$out" "$series"
ok "built $out/mlx-serve"
echo "In a config: \"bin\": \"~/.mlx-serve/builds/dev-$series-$name/mlx-serve\""
