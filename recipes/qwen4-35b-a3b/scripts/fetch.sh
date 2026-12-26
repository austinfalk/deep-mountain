#!/bin/sh
# Download pinned Hugging Face repos and check every file against its manifest.
#
#     sh scripts/fetch.sh                        the release
#     sh scripts/fetch.sh REPO REVISION MANIFEST any one repo
#
# A repo lands in ~/.mlx-serve/models/REPO. A manifest (config/*.sha256, from
# scripts/hf-manifest.py) lists each file's SHA-256, size and path at the
# revision. Safe to re-run: a checked repo is skipped, a whole file is kept, and
# a big file comes down as 8 ranges at once, each kept once it is whole, so an
# interrupted download resumes. Needs no GPU, so it runs beside a bench window.
set +x
set -eu
uid=$(/usr/bin/id -u) || exit 1
[ "$uid" != 0 ] || { echo "Run as your normal user, without sudo" >&2; exit 1; }
LLM_REPO=$(cd "$(dirname "$0")/.." && pwd)
DM_LOGIN_MUTATION=yes
# shellcheck source=recipes/qwen4-35b-a3b/scripts/lib.sh
. "$LLM_REPO/scripts/lib.sh"
need_user
check_user

size_of() { stat -f %z "$1" 2>/dev/null || echo 0; }

# fetch_repo REPO REVISION MANIFEST
fetch_repo() {
	repo=$1 rev=$2 manifest=$3
	[ -f "$manifest" ] || die "no manifest $manifest"
	grep -q "^# $repo at $rev:" "$manifest" || die "$manifest is not the manifest of $repo at $rev"
	# Read once: every loop below works from this copy, so a manifest that
	# changes or vanishes mid-run (a branch switch) cannot skip a check.
	list=$(grep -v '^#' "$manifest")
	[ -n "$list" ] || die "$manifest lists no files"
	files=$(printf '%s\n' "$list" | wc -l | tr -d ' ')
	dir=$MODELS/$repo
	stamp=$dir/.verified-$rev
	step "$repo at $(printf '%.8s' "$rev")"
	total=$(printf '%s\n' "$list" | awk '{s += $2} END {printf "%.1f GB", s / 1e9}')
	all_there() {
		printf '%s\n' "$list" | while read -r sum size f; do
			[ "$(size_of "$dir/$f")" = "$size" ] || return 1
		done
	}
	if [ -f "$stamp" ] && all_there; then
		ok "$files files, $total, checked before ($dir)"
		return 0
	fi
	info "$files files, $total, into $dir"
	base=https://huggingface.co/$repo/resolve/$rev
	get() {  # PATH [RANGE]
		if [ -s "$HF_TOKEN_FILE" ]; then
			curl_hdr "Authorization: Bearer $(head -1 "$HF_TOKEN_FILE")" -fsSL --retry 5 ${2:+-r "$2"} "$base/$1"
		else
			curl -fsSL --retry 5 ${2:+-r "$2"} "$base/$1"
		fi
	}
	get_part() {  # Check before redirecting, including in each background child.
		require_login
		get "$2" "${3:-}" > "$1"
	}
	printf '%s\n' "$list" | while read -r sum size f; do
		dest=$dir/$f
		require_login
		mkdir -p "$(dirname "$dest")"
		[ "$(size_of "$dest")" = "$size" ] && continue
		if [ "$size" -lt 104857600 ]; then
			{ get_part "$dest.part" "$f" && require_login && mv "$dest.part" "$dest"; } || die "could not download $f. Run this script again to resume"
			continue
		fi
		part=$(( (size + 7) / 8 )); pids=
		trap 'kill $pids 2>/dev/null' INT TERM
		i=0
		while [ $i -lt 8 ]; do
			a=$((i * part)); z=$((a + part - 1)); [ $z -lt "$size" ] || z=$((size - 1))
			if [ "$(size_of "$dest.part$i")" != $((z - a + 1)) ]; then
				get_part "$dest.part$i" "$f" "$a-$z" &
				pids="$pids $!"
			fi
			i=$((i + 1))
		done
		wait
		require_login
		trap - INT TERM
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
		cat "$@" > "$dest.part" || die "could not join $f"
		require_login
		mv "$dest.part" "$dest"
		rm -f "$@"
		[ "$(size_of "$dest")" = "$size" ] || { rm -f "$dest"; die "$f did not join whole. Run this script again"; }
		info "$f"
	done
	info "checking SHA-256 of every file"
	checked=$(printf '%s\n' "$list" | while read -r sum size f; do
		got=$(shasum -a 256 "$dir/$f" | awk '{print $1}')
		[ "$got" = "$sum" ] || { require_login; rm -f "$dir/$f"; die "$f has SHA-256 $got, not the pinned $sum. Deleted it: run this script again"; }
		echo "$f"
	done | wc -l | tr -d ' ')
	[ "$checked" = "$files" ] || die "checked $checked of $files files: run this script again"
	require_login
	touch "$stamp"
	ok "$repo downloaded and checked"
}

require_login
mkdir -p "$MODELS"
# Models are large and can be downloaded again: keep them out of Time Machine.
require_login
tmutil addexclusion "$LLM_HOME/.mlx-serve" 2>/dev/null || true
if [ $# -eq 3 ]; then
	fetch_repo "$1" "$2" "$(cd "$(dirname "$3")" && pwd)/$(basename "$3")"
elif [ $# -eq 0 ]; then
	fetch_repo "$LLM_SOURCE_REPO" "$LLM_SOURCE_REVISION" "$LLM_REPO/config/model-source.sha256"
else
	die "usage: sh scripts/fetch.sh [REPO REVISION MANIFEST]"
fi
