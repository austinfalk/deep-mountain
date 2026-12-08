#!/bin/sh
# Once, in each model repo checkout that holds results of its own: move its
# bench/out to the results home (python3 deep-mountain/bench/bench.py where)
# and leave a link in its place, so every bench/out/... path still reads the
# same files.
#
#   sh deep-mountain/bench/migrate-out.sh
#
# Run it from the model repo's top level. It refuses while a window or another
# GPU job holds the lock (a window writes to bench/out), and when the results
# home already holds files: then merge by hand. Run migrate-home.sh first:
# it refuses once this has put files in the results home. Run again, this
# changes nothing.
set -eu
H=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=bench/lib.sh
. "$H/lib.sh"
R=$(model_repo) || {
	echo "$NO_REPO"
	exit 1
}
export DEEP_MOUNTAIN_REPO="$R"
cd "$R/bench" || {
	echo "no bench/ in $R"
	exit 1
}
# Quiet: where's warning names this script. On a failure, run it again to show why.
out=$(python3 "$H/bench.py" where 2>/dev/null) || {
	python3 "$H/bench.py" where >/dev/null
	exit 1
}
old=$HOME/.mlx-serve/bench/$(basename "$out")
if [ -z "${BENCH_OUT:-}" ] && [ -d "$old" ] && [ ! -L "$old" ]; then
	echo "$old still holds this series' results: run sh deep-mountain/bench/migrate-home.sh first"
	exit 1
fi
[ ! -L "$out" ] || {
	echo "$out is itself a link: point BENCH_OUT at the folder it names"
	exit 1
}
if [ -L out ]; then
	[ -d "$out" ] || {
		echo "bench/out is a link, but $out does not exist"
		exit 1
	}
	[ "$(cd out && pwd -P)" = "$(cd "$out" && pwd -P)" ] || {
		echo "bench/out links elsewhere than $out"
		exit 1
	}
	echo "already migrated: bench/out -> $out"
	exit 0
fi
[ -d out ] || {
	mkdir -p "$out"
	ln -s "$out" out
	echo "linked bench/out -> $out"
	exit 0
}
if [ -e "$LOCK" ]; then
	echo "a window or GPU job holds $LOCK: migrate once it ends"
	exit 1
fi
if [ -n "$(ls -A "$out" 2>/dev/null)" ]; then
	echo "$out already holds files: merge bench/out into it by hand, then rm -r bench/out and run this again"
	exit 1
fi
rmdir "$out" 2>/dev/null || true
mkdir -p "$(dirname "$out")"
mv out "$out"
ln -s "$out" out
echo "moved bench/out to $out and linked it back"
