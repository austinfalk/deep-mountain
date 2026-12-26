#!/bin/sh
# Make Inkling's pack: download the release and the drafter, convert the
# release into the plain 8-bit pack, and link the drafter into the pack. Run
# as your normal user, after ../../bench/build.sh, whose source tree
# holds the converter:
#
#     sh ../../bench/build.sh
#     sh scripts/1-install.sh
#
# ../../serve/install.sh installs the machine's software and the
# server. Safe to re-run: each part is skipped when it is already in place,
# and an interrupted download resumes.
set +x
set -eu
install_uid=$(/usr/bin/id -u) || exit 1
if [ "$install_uid" = 0 ]; then
	echo "Run 1-install.sh as the serving user, without sudo." >&2
	exit 1
fi
readonly install_uid
LLM_REPO=$(cd "$(dirname "$0")/.." && pwd)
# Require the shared ownership check before it can source config.env.
[ -f "$LLM_REPO/../../serve/ownership.py" ] || { echo "Missing shared ownership check" >&2; exit 1; }
DM_LOGIN_MUTATION=yes
# shellcheck source=recipes/inkling-2-mini/scripts/lib.sh
. "$LLM_REPO/scripts/lib.sh"
check_user
[ "$install_uid" = "$LLM_UID" ] || die "run this as $LLM_USER (LLM_USER), who owns the server and its model"
command -v brew >/dev/null 2>&1 || die "Homebrew is not installed: https://brew.sh"

# Serialize with setup and benchmark windows, including while downloads run.
gpu_lock
service_paths
require_offline() {
	require_login
	if job_loaded "gui/$LLM_UID/$MLX_SERVE_LABEL"; then
		die "stop the login server before changing the pack"
	fi
}
require_offline

step "Packages"
# Python to convert the model.
if ! brew list --formula python@3.12 >/dev/null 2>&1; then
	require_login
	brew install python@3.12
fi
ok "$(brew list --versions python@3.12)"
require_login
mkdir -p "$MLX_SERVE_HOME"

step "Model download"
# The release format, at the pinned revision. A Hugging Face token, if there is
# one, lifts the anonymous rate limit; it reaches curl on stdin.
token=$LLM_HOME/.cache/huggingface/token
base=https://huggingface.co/$LLM_SOURCE_REPO/resolve/$LLM_SOURCE_REVISION
fetch() {  # PATH [RANGE]
	if [ -s "$token" ]; then
		curl_hdr "Authorization: Bearer $(head -1 "$token")" -fsSL --retry 5 ${2:+-r "$2"} "$base/$1"
	else
		curl -fsSL --retry 5 ${2:+-r "$2"} "$base/$1"
	fi
}
fetch_part() {  # DEST PATH [RANGE], including background range requests
	require_login
	fetch "$2" "${3:-}" > "$1"
}
size_of() { stat -f %z "$1" 2>/dev/null || echo 0; }
mkdir -p "$LLM_SOURCE_DIR"
converted=$LLM_MODEL_DIR/.converted-$LLM_MODEL_PIN
stamp=$LLM_SOURCE_DIR/.verified-$LLM_SOURCE_REVISION
all_there() {
	grep -v '^#' "$LLM_REPO/config/model-source.sha256" | while read -r sum size f; do
		[ "$(size_of "$LLM_SOURCE_DIR/$f")" = "$size" ] || return 1
	done
}
if [ -f "$converted" ]; then
	ok "not needed: the model is converted. The release can be deleted; an mlx-serve update downloads it again to convert"
elif [ -f "$stamp" ] && all_there; then
	ok "$LLM_SOURCE_REPO at ${LLM_SOURCE_REVISION%"${LLM_SOURCE_REVISION#????????}"}, checked before"
else
	info "$LLM_SOURCE_REPO: about 20 GB"
	grep -v '^#' "$LLM_REPO/config/model-source.sha256" | while read -r sum size f; do
		dest=$LLM_SOURCE_DIR/$f
		[ "$(size_of "$dest")" = "$size" ] && continue
		if [ "$size" -lt 104857600 ]; then
			{ fetch_part "$dest.part" "$f" && require_login && mv "$dest.part" "$dest"; } || die "could not download $f. Run this script again to resume"
			continue
		fi
		# A big file comes down as 8 ranges at once, each kept once it is whole,
		# so a rerun fetches only the ranges it is missing.
		part=$(( (size + 7) / 8 )); pids=
		trap 'kill $pids 2>/dev/null' INT TERM
		i=0
		while [ $i -lt 8 ]; do
			a=$((i * part)); z=$((a + part - 1)); [ $z -lt "$size" ] || z=$((size - 1))
			if [ "$(size_of "$dest.part$i")" != $((z - a + 1)) ]; then
				fetch_part "$dest.part$i" "$f" "$a-$z" &
				pids="$pids $!"
			fi
			i=$((i + 1))
		done
		wait
		trap - INT TERM
		require_login
		# Every range whole before they are joined; a short one is fetched
		# again on the next run, and the others are kept.
		set --
		i=0
		while [ $i -lt 8 ]; do
			a=$((i * part)); z=$((a + part - 1)); [ $z -lt "$size" ] || z=$((size - 1))
			if [ "$(size_of "$dest.part$i")" != $((z - a + 1)) ]; then
				rm -f "$dest.part$i"
				die "part $i of $f did not download whole. Run this script again to resume"
			fi
			set -- "$@" "$dest.part$i"
			i=$((i + 1))
		done
		require_login
		cat "$@" > "$dest" && rm -f "$@"
		[ "$(size_of "$dest")" = "$size" ] || { rm -f "$dest"; die "$f did not join whole. Run this script again"; }
	done
	info "checking SHA-256 of every file"
	grep -v '^#' "$LLM_REPO/config/model-source.sha256" | while read -r sum size f; do
		got=$(shasum -a 256 "$LLM_SOURCE_DIR/$f" | awk '{print $1}')
		require_login
		[ "$got" = "$sum" ] || { rm -f "$LLM_SOURCE_DIR/$f"; die "$f has SHA-256 $got, not the pinned $sum. Deleted it: run this script again"; }
	done
	require_login
	touch "$stamp"
	ok "$LLM_SOURCE_REPO downloaded and checked"
fi

step "Draft model"
# Inco's DFlash 2 drafter, as released, at the pinned revision: two files.
base=https://huggingface.co/$LLM_DRAFT_REPO/resolve/$LLM_DRAFT_REVISION
require_offline
mkdir -p "$LLM_DRAFT_DIR"
dstamp=$LLM_DRAFT_DIR/.verified-$LLM_DRAFT_REVISION
if [ -f "$dstamp" ]; then
	ok "$LLM_DRAFT_REPO at ${LLM_DRAFT_REVISION%"${LLM_DRAFT_REVISION#????????}"}, checked before"
else
	info "$LLM_DRAFT_REPO: about 1 GB"
	grep -v '^#' "$LLM_REPO/config/draft-source.sha256" | while read -r sum size f; do
		dest=$LLM_DRAFT_DIR/$f
		if [ "$(size_of "$dest")" != "$size" ]; then
			{ fetch_part "$dest.part" "$f" && require_login && mv "$dest.part" "$dest"; } || die "could not download $f of $LLM_DRAFT_REPO. Run this script again"
		fi
		got=$(shasum -a 256 "$dest" | awk '{print $1}')
		require_login
		[ "$got" = "$sum" ] || { rm -f "$dest"; die "$f of $LLM_DRAFT_REPO has SHA-256 $got, not the pinned $sum. Deleted it: run this script again"; }
	done
	require_login
	touch "$dstamp"
	ok "$LLM_DRAFT_REPO downloaded and checked"
fi

step "Model conversion"
# mlx-serve reads MLX packs. Upstream's own converter writes one from the
# release: the routed experts keep the release's bytes, the rest goes 8-bit.
if [ -f "$converted" ]; then
	ok "$LLM_MODEL_ID ($LLM_MODEL_DIR)"
else
	# The converter is upstream's, at the pinned commit, which
	# ../../bench/build.sh checks out to build the engine.
	[ "$(git -C "$MLX_SERVE_SRC" rev-parse HEAD 2>/dev/null)" = "$MLX_SERVE_COMMIT" ] \
		&& [ -f "$MLX_SERVE_SRC/tests/convert_inkling2.py" ] \
		|| die "$MLX_SERVE_SRC is not mlx-serve at $MLX_SERVE_COMMIT: run sh ../../bench/build.sh first, then this again"
	require_offline
	venv=$MLX_SERVE_HOME/venv
	if [ ! -x "$venv/bin/python" ]; then
		"$(brew --prefix python@3.12)/bin/python3.12" -m venv "$venv" || die "could not make a Python environment at $venv"
	fi
	require_login
	"$venv/bin/pip" install -q --disable-pip-version-check --require-hashes -r "$LLM_REPO/config/convert-requirements.txt" \
		|| die "could not install the converter's dependencies"
	tmpdir=$LLM_MODEL_DIR.converting
	require_offline
	rm -rf "$tmpdir"
	require_login
	"$venv/bin/python" -I "$MLX_SERVE_SRC/tests/convert_inkling2.py" --src "$LLM_SOURCE_DIR" --dst "$tmpdir" \
		>"$MLX_SERVE_HOME/convert.log" 2>&1 \
		|| die "the conversion failed: see $MLX_SERVE_HOME/convert.log"
	grep -v '^#' "$LLM_REPO/config/model-pack.sha256" | while read -r sum f; do
		got=$(shasum -a 256 "$tmpdir/$f" | awk '{print $1}')
		[ "$got" = "$sum" ] || die "the converted $f has SHA-256 $got, not the pinned $sum: see $MLX_SERVE_HOME/convert.log"
	done
	require_offline
	rm -rf "$LLM_MODEL_DIR"
	mv "$tmpdir" "$LLM_MODEL_DIR"
	touch "$converted"
	ok "$LLM_MODEL_ID converted ($LLM_MODEL_DIR)"
fi

step "Draft model in the pack"
# mlx-serve loads DFlash 2 only from the pack's drafter/ folder, so the pack
# links to the checked download (docs/findings.md, "mlx-serve 26.11.4").
link=$LLM_MODEL_DIR/drafter
if [ "$(readlink "$link" 2>/dev/null)" != "$LLM_DRAFT_DIR" ]; then
	require_offline
	rm -rf "$link"
	ln -s "$LLM_DRAFT_DIR" "$link" || die "could not link $link to $LLM_DRAFT_DIR"
fi
[ -f "$link/model.safetensors" ] && [ -f "$link/config.json" ] || die "$link does not hold the drafter's model.safetensors and config.json"
ok "$link -> $LLM_DRAFT_DIR"

printf '\nNext, to serve it:\n    sh ../../serve/install.sh\n'
