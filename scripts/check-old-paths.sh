#!/bin/sh
# Fail on a results path from before the results home, which is
# ~/.deep-mountain/bench/SERIES (python3 deep-mountain/bench/bench.py where):
# a model repo's bench/out, ~/.mlx-serve/bench/SERIES, or the one-time
# migrate-out.sh and migrate-home.sh that moved them. Where those paths are
# still on a machine, they are links to the results home, and the links go
# away, so a doc or command that names one would point at nothing.
#
#     sh scripts/check-old-paths.sh                  # in deep-mountain
#     sh deep-mountain/scripts/check-old-paths.sh    # in a model repo
#
# check.sh runs it on every repo. Checks tracked text files. In deep-mountain
# itself, the bench files that still carry the migration are exempt, and each
# must still name an old path, so the list shrinks as bench/ drops it.
#
# POSIX sh, and it sources nothing, so it also runs on Linux.
set -u
D=$(cd "$(dirname "$0")" && pwd -P) || exit 1
cd "$(git rev-parse --show-toplevel)" || exit 1

RE='(^|[^A-Za-z0-9_.-])bench/out([^A-Za-z0-9_-]|$)|\.mlx-serve/bench([^A-Za-z0-9_-]|$)|migrate-(out|home)'
EXEMPT="bench/README.md bench/bench.py bench/lib.sh bench/migrate-home.sh bench/migrate-out.sh bench/refusal-judge.py
	bench/test_bench.py bench/test_refusal_judge.py bench/test_window.py bench/window.sh"

out=$(mktemp) || exit 1
trap 'rm -f "$out"' EXIT

set --
if [ "$D" = "$(pwd -P)/scripts" ]; then
	# deep-mountain itself: this file names the paths it bans.
	set -- ':!scripts/check-old-paths.sh'
	for f in $EXEMPT; do
		set -- "$@" ":!$f"
		git grep -q -I -E -e "$RE" -- "$f" \
			|| printf 'FAIL %s: exempt, but names no old path: drop it from EXEMPT in scripts/check-old-paths.sh\n' "$f" >>"$out"
	done
fi
git grep -n -I -E -e "$RE" -- . "$@" | cut -c1-200 | sed 's/^/FAIL /' >>"$out"

if [ -s "$out" ]; then
	cat "$out"
	echo 'A results path from before the results home: name the results home instead (python3 deep-mountain/bench/bench.py where)'
	exit 1
fi
printf 'ok   results paths: none from before the results home\n'
