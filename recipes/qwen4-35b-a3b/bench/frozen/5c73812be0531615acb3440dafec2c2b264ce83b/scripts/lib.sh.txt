# shellcheck shell=sh disable=SC2034
#
# Shared by everything in scripts/ and bench/. Callers set LLM_REPO first:
#
#     LLM_REPO=$(cd "$(dirname "$0")/.." && pwd)
#     . "$LLM_REPO/scripts/lib.sh"
#
# A script is idempotent: a second run changes nothing and says so. It checks
# its own result before it reports success.

: "${LLM_REPO:?set LLM_REPO before sourcing lib.sh}"

# --- PATH -------------------------------------------------------------------
# sudo does not reliably carry Homebrew's bin directory, so set it explicitly.
BREW_PREFIX=
for _p in /opt/homebrew /usr/local; do
	if [ -x "$_p/bin/brew" ]; then BREW_PREFIX=$_p; break; fi
done
: "${BREW_PREFIX:=/opt/homebrew}"
PATH="$BREW_PREFIX/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

# --- configuration ------------------------------------------------------------
if [ -f "$LLM_REPO/config.env" ]; then
	# shellcheck source=/dev/null
	. "$LLM_REPO/config.env"
fi
: "${LLM_USER:=${SUDO_USER:-$(id -un)}}"

LLM_HOME=$(dscl . -read "/Users/$LLM_USER" NFSHomeDirectory 2>/dev/null | sed -n 's/^NFSHomeDirectory: //p')
LLM_UID=$(id -u "$LLM_USER" 2>/dev/null)
# The server's API key, made by the sibling inkling-2-mini-m1-max repo's
# 3-services.sh. One Mac serves one model at a time, under one key.
KEY_FILE=$LLM_HOME/.config/llm-server/api-key
# A Hugging Face read token, optional: it lifts the anonymous rate limit.
HF_TOKEN_FILE=$LLM_HOME/.cache/huggingface/token
# shellcheck source=scripts/pins.sh
. "$LLM_REPO/scripts/pins.sh"

# mlx-serve, stock: the pinned tag with no patches, in a folder of its own
# beside the sibling repo's builds.
MLX_SERVE_HOME=$LLM_HOME/.mlx-serve/builds
MLX_SERVE_BUILD=${MLX_SERVE_TAG#v}-stock
MLX_SERVE_BIN=$MLX_SERVE_HOME/$MLX_SERVE_BUILD/mlx-serve
# The release as downloaded. Every pinned Hugging Face repo lands in
# MODELS/OWNER/NAME, where mlx-serve finds it by name.
MODELS=$LLM_HOME/.mlx-serve/models
LLM_SOURCE_DIR=$MODELS/$LLM_SOURCE_REPO

# --- output -----------------------------------------------------------------
# A terminal that went away, such as an SSH session dropped mid-download,
# must not stop a script halfway under set -e.
step() { printf '\n== %s\n' "$*" || :; }
ok()   { printf '  ok    %s\n' "$*" || :; }
info() { printf '        %s\n' "$*" || :; }
warn() { printf '  WARN  %s\n' "$*" >&2 || :; }
bad()  { printf '  FAIL  %s\n' "$*" >&2 || :; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

need_user() { [ "$(id -u)" != 0 ] || die "run as your normal user, without sudo"; }

check_user() {
	[ "$LLM_USER" != root ] || die "LLM_USER resolved to root. Run via sudo from your own account, or set LLM_USER in config.env."
	[ -n "$LLM_HOME" ] && [ -d "$LLM_HOME" ] || die "no home directory found for user '$LLM_USER'"
}

key() { head -1 "$KEY_FILE" 2>/dev/null; }

# curl_hdr HEADER CURL-ARGS...
# The header, which usually carries the key or the token, reaches curl on
# stdin rather than its command line: any local account can read command lines
# with ps.
curl_hdr() {
	_h=$1; shift
	printf 'header = "%s"\n' "$_h" | curl -K - "$@"
}

# --- launchd ------------------------------------------------------------------
# `launchctl bootout` returns before the job is gone. An immediate `bootstrap`
# of the same label then fails with the unhelpful
# "Bootstrap failed: 5: Input/output error". So wait, then retry.
job_loaded() { launchctl print "$1" >/dev/null 2>&1; }

stop_job() {  # domain/label
	launchctl bootout "$1" 2>/dev/null
	_n=0
	while job_loaded "$1" && [ $_n -lt 40 ]; do sleep 0.5; _n=$((_n + 1)); done
}

start_job() {  # domain label plist
	stop_job "$1/$2"
	_n=0
	while [ $_n -lt 5 ]; do
		launchctl bootstrap "$1" "$3" 2>/dev/null && return 0
		_n=$((_n + 1)); sleep 2
	done
	launchctl bootstrap "$1" "$3"   # once more, unmuted, to show the error
	return 1
}

# gpu_lock: take ~/.mlx-serve/window.lock, held by one GPU job a machine (a
# bench window, or anything that starts mlx-serve), until the script exits.
# check-rules.sh fails a script that starts mlx-serve without it.
GPU_LOCK=$LLM_HOME/.mlx-serve/window.lock
gpu_lock() {
	mkdir -p "$LLM_HOME/.mlx-serve"
	mkdir "$GPU_LOCK" 2>/dev/null || {
		holder="such as a bench window of this repo or of the sibling inkling-2-mini-m1-max repo"
		if [ -f "$GPU_LOCK/bench.py" ]; then
			_pid=$(sed -n 2p "$GPU_LOCK/bench.py")
			if [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then
				holder="bench.py pid $_pid (a serve or kldref) in the checkout with $(head -1 "$GPU_LOCK/bench.py"): wait for it to end"
			else
				holder="a server bench.py serve started in the checkout with $(head -1 "$GPU_LOCK/bench.py"): run python3 bench/bench.py stop there"
			fi
		fi
		die "another GPU job holds $GPU_LOCK, $holder. If none runs, free it with: rm -r $GPU_LOCK"
	}
	trap 'rmdir "$GPU_LOCK" 2>/dev/null' EXIT
	trap 'exit 1' INT TERM HUP
	info "took $GPU_LOCK"
}

json_value() { printf '%s' "$1" | plutil -extract "$2" raw -o - - 2>/dev/null || :; }

# The version line the installed mlx-serve prints, asked as LLM_USER, who runs
# the server: `mlx-serve VERSION (BUILD MODE)`.
mlx_serve_version() {
	if [ "$(id -u)" = 0 ]; then
		sudo -u "$LLM_USER" "$MLX_SERVE_BIN" --version
	else
		"$MLX_SERVE_BIN" --version
	fi 2>/dev/null | awk 'NR == 1 && $1 == "mlx-serve" {print $2}'
}

# lay_out_build SRC OUT VERSION LOG: mlx-serve built in SRC, laid out and signed
# in OUT as upstream's release workflow packages the command line build: the
# binary, with its libraries in lib/ beside it. For bench/build.sh.
lay_out_build() {
	_s=$1 _o=$2 _v=$3 _log=$4
	b=$_o/mlx-serve
	webp=$(brew --prefix webp)/lib
	# Each install_name_tool change voids a signature, with a warning on
	# stderr; everything is signed again after.
	{
		mkdir -p "$_o/lib" &&
		cp "$_s/zig-out/bin/mlx-serve" "$_s/LICENSE" "$_s/LICENSE-APACHE-2.0" "$_s/NOTICE" "$_o/" &&
		cp "$_s"/lib/mlx/lib/*.dylib "$_s/lib/mlx/lib/mlx.metallib" "$_s/lib/llama/lib/libllama.dylib" \
			"$webp/libwebp.dylib" "$webp/libsharpyuv.dylib" "$_o/lib/" &&
		install_name_tool -change @rpath/libmlxc.dylib @executable_path/lib/libmlxc.dylib \
			-change @rpath/libmlx.dylib @executable_path/lib/libmlx.dylib \
			-change @rpath/libllama.dylib @executable_path/lib/libllama.dylib \
			-change "$(otool -L "$b" | awk '/libwebp/ {print $1}')" @executable_path/lib/libwebp.dylib "$b" &&
		install_name_tool -change @rpath/libmlx.dylib @loader_path/libmlx.dylib "$_o/lib/libmlxc.dylib" &&
		install_name_tool -change "$(otool -L "$_o/lib/libwebp.dylib" | awk '/libsharpyuv/ {print $1}')" \
			@loader_path/libsharpyuv.dylib "$_o/lib/libwebp.dylib"
	} 2>>"$_log" || die "could not lay out the build: see $_log"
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

