# shellcheck shell=sh
# Shared engine build. Callers set H to their script directory, src and bin
# to the checkout and output paths, and provide gpu_lock.
die() {
	printf '\nERROR: %s\n' "$*" >&2
	exit 1
}
info() { printf '        %s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
[ "$(id -u)" != 0 ] || die "run as your normal user, without sudo"

mlx=no
read_engine() { # engine JSON on stdin, optional tag and commit overrides for a development build
	: "${src:?missing checkout}" "${bin:?missing binary}"
	pin_git='' pin_tag='' pin_commit='' patches='' zig_version='' zig_sha256='' llama_sha256=''
	vars=$(python3 -c '
import json, shlex, sys
try:
    e = json.load(sys.stdin)
    deps = e["deps"]
    v = {"pin_git": e["git"], "pin_tag": e["tag"], "pin_commit": e["commit"],
         "patches": "\n".join(p["sha256"] + " " + p["path"] for p in e["patches"]),
         "zig_version": deps["zig"]["version"], "zig_sha256": deps["zig"]["sha256"],
         "llama_sha256": deps["libllama"]["sha256"]}
    for k, val in v.items():
        print(f"{k}={shlex.quote(val)}")
except (KeyError, ValueError, TypeError) as x:
    sys.exit(f"invalid engine pin: {x}")
') || die "build not started"
	eval "$vars"
	tag=${1:-} commit=${2:-}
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
}

version_of() { "$1" --version 2>/dev/null | awk 'NR == 1 && $1 == "mlx-serve" {print $2}'; }

need_tools() { # what upstream's Brewfile and build-mlx.sh need
	command -v cmake >/dev/null || die "cmake is missing: brew install cmake"
	xcrun -sdk macosx metal --version >/dev/null 2>&1 ||
		die "the Metal compiler is missing: xcodebuild -downloadComponent MetalToolchain"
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
		_got=$(shasum -a 256 "$H/../$_path" 2>/dev/null | awk '{print $1}')
		[ "$_got" = "$_sha" ] || die "$_path has SHA-256 ${_got:-none}, not the recipe's $_sha: the recipe pins other bytes"
		git -C "$1" apply "$H/../$_path" || die "$_path does not apply to $tag"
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

# Stage beside the destination so a failed build leaves the last one whole.
stage_build() { # TREE VERSION OUT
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
	[ "$pinned" = no ] || check_llama "$1"
	# release.yml's command. Its -Dgit-sha keys the round-cost table, which a
	# server keeps only with MLX_SERVE_ROUND_COST_PERSIST=1.
	(cd "$1" && PATH="$1/.zig-toolchain:$PATH" zig build -Doptimize=ReleaseFast -Dstrip \
		-Dversion="$2" -Dgit-sha="$commit") >>"$log" 2>&1 || die "building mlx-serve failed: see $log"
	[ $mlx = no ] || rm -f "$1/lib/mlx/.version"
	rm -rf "$3.staging"
	lay_out_build "$1" "$3.staging" "$2" "$log"
}

publish_build() {
	rm -rf "${1:?}"
	mv "$1.staging" "$1"
}

build_pinned() {
	case $prod_version in
	"${tag#v}"-*) ;;
	*) die "settings' bin is in $prod, so a build there would report $prod_version, which is not $tag's: name its folder ${tag#v}-SOMETHING" ;;
	esac
	if [ "$(version_of "$bin")" = "$prod_version" ]; then
		ok "already built: $bin"
		return 0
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
	stage_build "$src" "$prod_version" "$prod"
	publish_build "$prod"
	ok "built $bin"
}
