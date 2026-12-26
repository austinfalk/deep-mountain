# shellcheck shell=sh disable=SC2034
#
# Shared by the bench's shell scripts. A caller sets H, the folder that holds
# them, first:
#
#     H=$(cd "$(dirname "$0")" && pwd)
#     . "$H/lib.sh"

: "${H:?set H before sourcing lib.sh}"

# One GPU job a machine: a window, a build, or anything that starts mlx-serve
# holds this folder for its whole run, whichever model repo it runs from.
LOCK=$HOME/.mlx-serve/window.lock

# Use the nearest recipe directory. Do not choose a model implicitly at the root.
model_repo() {
    _r=${DEEP_MOUNTAIN_REPO:-}
    if [ -z "$_r" ]; then
        _r=$PWD
        while [ ! -f "$_r/recipe.json" ]; do
            [ "$_r" != / ] && [ ! -e "$_r/.git" ] || return 1
            _r=$(dirname "$_r")
        done
    fi
    (cd "$_r" 2>/dev/null && pwd)
}
NO_REPO="Run from recipes/<model> or set DEEP_MOUNTAIN_REPO to a recipe directory"

# Who holds the lock and what to do, from the marker its holder wrote in it.
held_by() {
	if [ -f "$LOCK/recovery" ]; then
		echo "recovery required; see bench/README.md before clearing $LOCK"
	elif [ -f "$LOCK/window" ]; then
		_pid=$(sed -n 1p "$LOCK/window")
		_where=$(sed -n 2p "$LOCK/window")
		if [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then
			echo "window.sh pid $_pid in $_where; wait for it to end"
		else
			echo "window.sh pid $_pid in $_where, which no longer runs. See bench/README.md for recovery"
		fi
	elif [ -f "$LOCK/refusal-judge.py" ]; then
		_pid=$(sed -n 1p "$LOCK/refusal-judge.py")
		_where=$(sed -n 2p "$LOCK/refusal-judge.py")
		if [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then
			echo "refusal-judge.py pid $_pid in $_where; wait for it to end"
		else
			echo "refusal-judge.py pid $_pid in $_where, which no longer runs. rm -r $LOCK"
		fi
	elif [ -f "$LOCK/migrate-home" ]; then
		_pid=$(sed -n 1p "$LOCK/migrate-home")
		_where=$(sed -n 2p "$LOCK/migrate-home")
		if [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then
			echo "migrate-home.sh pid $_pid in $_where; wait for it to end"
		else
			echo "migrate-home.sh pid $_pid in $_where, which no longer runs: run it again to check the move, after rm -r $LOCK"
		fi
	elif [ -f "$LOCK/bench.py" ]; then
		_pid=$(sed -n 2p "$LOCK/bench.py")
		_where=$(sed -n 3p "$LOCK/bench.py")
		_where=${_where:-the checkout whose pidfile is $(head -1 "$LOCK/bench.py")}
		if [ -n "$_pid" ] && kill -0 "$_pid" 2>/dev/null; then
			echo "bench.py pid $_pid in $_where; wait for it to end"
		else
			echo "a server bench.py serve started in $_where. Run python3 ../../bench/bench.py stop there; see bench/README.md for recovery"
		fi
	else
		echo "another window, a build, or a script that took the lock. See bench/README.md for recovery"
	fi
}
