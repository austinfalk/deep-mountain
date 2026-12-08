#!/bin/sh
# Once for each model: move a series' results from ~/.mlx-serve/bench/SERIES
# to the results home ~/.deep-mountain/bench/SERIES (bench.py where), and
# leave a link at the old path, so every old path, a checkout's bench/out link
# included, still reads the same files.
#
#   sh deep-mountain/bench/migrate-home.sh
#
# Run it from the model repo's top level, with BENCH_OUT unset. It takes the
# GPU lock for the move, so it refuses while a window or another GPU job holds
# it, and refuses when the new home already holds files. It counts the ledger's
# rows and the files before the move and after it, through both paths, and
# fails if any count differs. Run again, it changes nothing.
set -eu
H=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=bench/lib.sh
. "$H/lib.sh"
[ -z "${BENCH_OUT:-}" ] || {
	echo "BENCH_OUT is set: unset it, so the results home is the default one"
	exit 1
}
R=$(model_repo) || {
	echo "$NO_REPO"
	exit 1
}
export DEEP_MOUNTAIN_REPO="$R"
new=$(python3 "$H/bench.py" where)
series=$(basename "$new")
old=$HOME/.mlx-serve/bench/$series
[ "$new" = "$HOME/.deep-mountain/bench/$series" ] || {
	echo "bench.py where gives $new, not ~/.deep-mountain/bench/$series: nothing to do here"
	exit 1
}

# counts DIR: the ledger's rows and the files under DIR, links followed at the top.
counts() {
	rows=0
	[ ! -f "$1/ledger.jsonl" ] || rows=$(wc -l <"$1/ledger.jsonl" | tr -d ' ')
	printf '%s rows, %s files' "$rows" "$(find "$1/" -type f | wc -l | tr -d ' ')"
}

if [ -L "$old" ]; then
	[ "$(cd "$old" && pwd -P)" = "$(cd "$new" && pwd -P)" ] || {
		echo "$old is a link, but not to $new: fix it by hand"
		exit 1
	}
	echo "already migrated: $old -> $new ($(counts "$new"))"
	exit 0
fi
[ -d "$old" ] || {
	echo "no $old: nothing to migrate"
	exit 0
}
if [ -n "$(ls -A "$new" 2>/dev/null)" ]; then
	echo "$new already holds files: merge $old into it by hand, then run this again"
	exit 1
fi
mkdir -p "$(dirname "$LOCK")"
mkdir "$LOCK" 2>/dev/null || {
	echo "the GPU lock is held: $(held_by). Migrate once it ends"
	exit 1
}
trap 'rm -r "$LOCK"' EXIT INT TERM HUP
printf '%s\n%s\n%s\n' "$$" "$R (migrate-home.sh)" "rm -r $LOCK once pid $$ is gone" >"$LOCK/migrate-home"

before=$(counts "$old")
rmdir "$new" 2>/dev/null || true
mkdir -p "$(dirname "$new")"
mv "$old" "$new"
ln -s "$new" "$old"
after_new=$(counts "$new")
after_old=$(counts "$old")
echo "before: $before"
echo "after:  $after_new in $new, $after_old through the link at $old"
[ "$before" = "$after_new" ] && [ "$before" = "$after_old" ] || {
	echo "FAIL: the counts differ"
	exit 1
}
echo "moved $old to $new and linked it back"
