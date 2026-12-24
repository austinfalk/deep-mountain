#!/bin/sh
# Exit 0 when this job may use the CPU now: no GPU job holds ~/.mlx-serve/window.lock,
# or this job is that window's own child (BENCH_LOCK_HELD=1, which window.sh exports),
# or a CPU slot runs it (BENCH_CPU_SLOT names the job). Else say who holds the lock and
# exit 1. While a window scores speed, a second process's CPU work beside a scored row
# moves it; on 2026-12-10 a check run and a plan run each hit one. bench.py refuses on
# the same rule (gpu_busy), but only for a holder that still runs.
#
#     sh scripts/gpu-free.sh || exit 1
#
# A CPU slot is machine-local, not part of this repo: a script that runs one job at a
# time, starts it only in a window's unscored step (warm-up, gates, KLD) or with no
# lock, pauses it across scored steps, and exports BENCH_CPU_SLOT to it.
#
# Any lock counts here, even one whose holder is gone: such a lock stops every window
# too, and the message says how to clear it.
set -u
H=$(cd "$(dirname "$0")/../bench" && pwd) || exit 1
# shellcheck source=bench/lib.sh
. "$H/lib.sh"
[ -d "$LOCK" ] || exit 0
if [ -f "$LOCK/recovery" ]; then
	echo "REFUSED: $(held_by)" >&2
	exit 1
fi
[ "${BENCH_LOCK_HELD:-}" = 1 ] && exit 0
[ -n "${BENCH_CPU_SLOT:-}" ] && exit 0
echo "REFUSED: another GPU job holds $LOCK: $(held_by). This does not start beside it, since its CPU work would move a window's scored rows: run it through a CPU slot (it starts a job only in an unscored step and sets BENCH_CPU_SLOT), or once the lock is gone." >&2
exit 1
