# shellcheck shell=sh
# One GPU job a machine: a window, a build, or anything that starts mlx-serve
# holds this folder for its whole run, whichever model repo it runs from.
LOCK=$HOME/.mlx-serve/window.lock

# Drop only the empty directory acquired by this process. A recovery marker keeps it held.
take_gpu_lock() {
	mkdir -p "${LOCK%/*}" || return 1
	mkdir "$LOCK" 2>/dev/null || {
		[ ! -f "$LOCK/recovery" ] || die "GPU recovery required. Leave $LOCK in place for inspection."
		return 1
	}
	trap 'rmdir "$LOCK" 2>/dev/null' EXIT
	trap 'exit 1' INT TERM HUP
}
