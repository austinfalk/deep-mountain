#!/bin/sh
# Once for each model: move a series' results from ~/.mlx-serve/bench/SERIES
# to the results home ~/.deep-mountain/bench/SERIES (bench.py where), and
# leave a link at the old path, so every old path, a checkout's bench/out link
# included, still reads the same files.
#
#   sh deep-mountain/bench/migrate-home.sh
#
# Run it from the model repo's top level, with BENCH_OUT unset. It takes the
# GPU lock for every step, so it refuses while a window or another GPU job holds
# it, and refuses when the new home already holds files. It counts the ledger's
# rows and the files before the move and after it, through both paths, and
# fails if any count differs. Run again, it changes nothing, or adds the link
# when a run stopped between the move and the link.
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
# Quiet: where's warning names this script. On a failure, run it again to show why.
new=$(python3 "$H/bench.py" where 2>/dev/null) || {
	python3 "$H/bench.py" where >/dev/null
	exit 1
}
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

[ ! -L "$new" ] || {
	echo "$new is a link: results would land in the folder it names. Replace it with a folder, then run this again"
	exit 1
}
# Every step below runs under the lock, so no window, job or second run writes or links between a check and a move.
# Free the lock on any exit, and only while it holds this run's marker. The signal trap frees it itself and reads the
# marker with a builtin: whether a shell runs the EXIT trap, or a command substitution in it, after a signal differs.
free_lock() {
	_holder=
	[ ! -f "$LOCK/migrate-home" ] || read -r _holder <"$LOCK/migrate-home" || true
	[ "$_holder" != "$$" ] || rm -r "$LOCK"
}
trap free_lock EXIT
trap 'echo "stopped: run this again to finish"; free_lock; exit 1' INT TERM HUP
mkdir -p "$(dirname "$LOCK")"
mkdir "$LOCK" 2>/dev/null || {
	echo "the GPU lock is held: $(held_by). Migrate once it ends"
	exit 1
}
printf '%s\n%s\n%s\n' "$$" "$R" "rm -r $LOCK once pid $$ is gone" >"$LOCK/migrate-home"

if [ -L "$old" ]; then
	[ -d "$new" ] || [ "$(readlink "$old")" != "$new" ] || {
		echo "$old is a link, but $new is missing: fix it by hand"
		exit 1
	}
	[ -d "$new" ] || {
		echo "$old is a link, but not to $new: fix it by hand"
		exit 1
	}
	[ "$(cd "$old" && pwd -P)" = "$(cd "$new" && pwd -P)" ] || {
		echo "$old is a link, but not to $new: fix it by hand"
		exit 1
	}
	echo "already migrated: $old -> $new ($(counts "$new"))"
	exit 0
fi
if [ ! -e "$old" ]; then
	# A run stopped between the move and the link, or a merge by hand: link the old path, where an old home was.
	if [ -d "$new" ] && [ -n "$(ls -A "$new")" ] && [ -d "$(dirname "$old")" ]; then
		ln -sn "$new" "$old"
		echo "linked $old -> $new ($(counts "$new"))"
	else
		echo "no $old: nothing to migrate"
	fi
	exit 0
fi
[ -d "$old" ] || {
	echo "$old is not a folder: fix it by hand"
	exit 1
}
if [ -n "$(ls -A "$new" 2>/dev/null)" ]; then
	echo "$new already holds files: merge $old into it by hand, rm -r $old, then run this again to link it"
	exit 1
fi
before=$(counts "$old")
rmdir "$new" 2>/dev/null || true
[ ! -e "$new" ] && [ ! -L "$new" ] || {
	echo "$new is not an empty folder: fix it by hand"
	exit 1
}
mkdir -p "$(dirname "$new")"
mv "$old" "$new"
ln -sn "$new" "$old"
after_new=$(counts "$new")
after_old=$(counts "$old")
echo "before: $before"
echo "after:  $after_new in $new, $after_old through the link at $old"
[ "$before" = "$after_new" ] && [ "$before" = "$after_old" ] || {
	echo "FAIL: the counts differ"
	exit 1
}
echo "moved $old to $new and linked it back"
