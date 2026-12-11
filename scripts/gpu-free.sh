#!/bin/sh
# Exit 0 when this job may use the CPU now: no GPU job holds ~/.mlx-serve/window.lock,
# or this job is that window's own child (BENCH_LOCK_HELD=1, which window.sh exports),
# or a CPU slot runs it (BENCH_CPU_SLOT names the job; the slot starts a job only in a
# window's unscored step). Else say why and exit 1. While a window scores speed, a
# second process's CPU work beside a scored row moves it; on 2026-12-10 a check run
# and a plan run each hit one. bench.py refuses on the same rule (gpu_busy).
#
#     sh scripts/gpu-free.sh || exit 1
#
# Any lock counts, even one whose holder is gone: such a lock stops every window too,
# and `python3 deep-mountain/bench/bench.py check held` names its holder.
set -u
lock=$HOME/.mlx-serve/window.lock
[ -d "$lock" ] || exit 0
[ "${BENCH_LOCK_HELD:-}" = 1 ] && exit 0
[ -n "${BENCH_CPU_SLOT:-}" ] && exit 0
echo "REFUSED: a GPU job holds $lock, so this does not start beside its scored rows. Run it through a CPU slot that waits for an unscored step and sets BENCH_CPU_SLOT, or after the window ends. If no window runs, bench.py check held names the holder." >&2
exit 1
