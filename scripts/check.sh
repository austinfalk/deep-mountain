#!/bin/sh
# Run every check CI runs on a repo's tree and commits: deep-mountain itself, or a
# model repo that holds deep-mountain as a submodule. Run it from the repo's top
# level before each commit. CI also scans the PR's title and body and requires
# its ## Tradeoffs section (check-tradeoffs.sh).
#
#     sh scripts/check.sh [BASE]                 # in deep-mountain
#     sh deep-mountain/scripts/check.sh [BASE]    # in a model repo
#
# It refuses while a GPU job holds ~/.mlx-serve/window.lock (gpu-free.sh), unless a
# CPU slot runs it (BENCH_CPU_SLOT) or the window itself does (BENCH_LOCK_HELD=1).
# It runs, on the repo the working directory is in:
#   - shellcheck on the tracked shell scripts
#   - every tracked test_*.py
#   - check-public.sh, the scan for identifying details and tokens
#   - check-old-paths.sh, the scan for results paths from before the results home
#   - check-metal.py, that no test loads MLX (the GPU) without DM_METAL_TESTS=1
#   - check-recipe.py on recipe.json, when the repo has one
#   - check-recipe.py on deep-mountain's recipes.json, and check-release.py on every manifest
#     in its releases/ (main may be ahead of the newest release; check-release.py --cut is the
#     check at release time)
#   - the repo's own scripts/check-*.sh, given BASE (check-rules.sh, ...)
# With BASE (origin/main for a branch), also the commit messages since BASE.
set -u
D=$(cd "$(dirname "$0")" && pwd) || exit 1
# Not beside a GPU window's scored rows: these checks are seconds to minutes of CPU.
sh "$D/gpu-free.sh" || exit 1
cd "$(git rev-parse --show-toplevel)" || exit 1
rc=0
run() { "$@" || { printf 'FAIL: %s\n' "$*"; rc=1; }; }
# The scans read tracked files only, so an untracked new file passes here and fails in CI.
new=$(git ls-files --others --exclude-standard)
if [ -n "$new" ]; then
	printf 'FAIL: untracked, so not scanned: %s. git add them first.\n' "$(echo "$new" | tr '\n' ' ')"
	rc=1
fi
sh_files=$(git ls-files '*.sh')
# shellcheck disable=SC2086 # one path a word: tracked paths have no spaces
[ -z "$sh_files" ] || run shellcheck -x -s sh $sh_files
for t in $(git ls-files ':(glob)**/test_*.py'); do
	run python3 "$t"
done
run sh "$D/check-public.sh"
run sh "$D/check-old-paths.sh"
run python3 "$D/check-metal.py"
[ ! -f recipe.json ] || run python3 "$D/check-recipe.py" --repo .
# deep-mountain's own data, from beside this script whichever repo the working directory is in: the model
# repos and the commits they are pinned at, and every release manifest on its own. The release run says
# whether main is the newest release or ahead of it, and fails on neither: what holds a manifest to
# serve.json is check-release.py --cut NAME, at release time. Both are gated on recipes.json, so deleting
# releases/ fails the run instead of skipping the gate.
[ ! -f "$D/../recipes.json" ] || run python3 "$D/check-recipe.py" --registry
[ ! -f "$D/../recipes.json" ] || run python3 "$D/check-release.py"
# The repo's own checks; these four are the shared ones, run above or by CI on the PR body.
for c in $(git ls-files 'scripts/check-*.sh'); do
	case $c in scripts/check.sh | scripts/check-public.sh | scripts/check-old-paths.sh | scripts/check-tradeoffs.sh) continue ;; esac
	run sh "$c" "$@"
done
if [ $# -gt 0 ]; then
	git log --format=%B "$1"..HEAD | sh "$D/check-public.sh" --stdin || { echo 'FAIL: commit messages'; rc=1; }
fi
exit $rc
