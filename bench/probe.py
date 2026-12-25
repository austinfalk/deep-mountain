#!/usr/bin/env python3
"""This GPU's FP16 matrix-multiply peak and read bandwidth, the two inputs a model's theoretical ceilings take from a
spec sheet or another study: square FP16 products at 4096 and 8192, and MLX's mx.sum over 2 and 4 GB of FP16, the
probe a measured 365 GB/s on an M1 Max came from. Prints one JSON row.

  python deep-mountain/bench/probe.py [--cpu]

bench.py probe runs it with an MLX python (settings python.mlx, or BENCH_MLX_PY) under the GPU lock and appends the
row to probe.jsonl in the results folder. --cpu
runs every path on the CPU with tiny arrays, to check the code without the GPU; its numbers mean nothing.

The four arms take turns: each round times every arm once, in an order rotated each round, so a change in the GPU's
power state reaches every arm alike. An arm's numbers are its fastest and its median round after WARM untimed ones,
and the row keeps every timed round. A matrix arm multiplies (largest n / n)^3 pairs a round, so each of its rounds
does the same work as the largest one's.
"""
import argparse, json, runpy, statistics, time
from pathlib import Path

ROUNDS, WARM = 20, 3
GB = 1e9


def timed(arms, rounds, warm):
    """Each arm's rounds in seconds, `rounds` of them after `warm` untimed ones. A round runs every arm once, the
    order rotated by one each round. An arm is a callable that returns when its work is done."""
    names = list(arms)
    times = {name: [] for name in names}
    for r in range(warm + rounds):
        k = r % len(names)
        for name in names[k:] + names[:k]:
            t0 = time.perf_counter()
            arms[name]()
            dt = time.perf_counter() - t0
            if r >= warm:
                times[name].append(dt)
    return times


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cpu", action="store_true", help="the CPU and tiny arrays: checks the code only")
    cpu = ap.parse_args().cpu
    if not cpu:
        runpy.run_path(str(Path(__file__).resolve().with_name("login_owner.py")))
    import mlx.core as mx
    if cpu:
        mx.set_default_device(mx.cpu)
    sizes, gbs = ([64, 128], [0.001, 0.002]) if cpu else ([4096, 8192], [2, 4])

    def done(x):
        mx.eval(x)
        mx.synchronize()

    arms, work = {}, {}
    for n in sizes:
        x, y = mx.random.normal((n, n), dtype=mx.float16), mx.random.normal((n, n), dtype=mx.float16)
        done([x, y])
        k = (max(sizes) // n) ** 3
        arms[f"mm{n}"] = lambda x=x, y=y, k=k: done([x @ y for _ in range(k)])
        work[f"mm{n}"] = 2 * n ** 3 * k
    for g in gbs:
        nbytes = int(g * GB) // 64 * 64
        h = mx.random.randint(0, 1 << 30, (nbytes // 4,), dtype=mx.uint32)
        done(h)
        arms[f"sum{g:g}"] = lambda h=h.view(mx.float16): done(mx.sum(h))
        work[f"sum{g:g}"] = nbytes
    times = timed(arms, ROUNDS, WARM)
    speed = lambda arm, pick, unit, digits: round(work[arm] / pick(times[arm]) / unit, digits)
    row = {"device": "cpu" if cpu else "gpu", "mlx": mx.__version__, "rounds": ROUNDS, "warm": WARM,
           "matmul_tflops": {str(n): speed(f"mm{n}", min, 1e12, 2) for n in sizes},
           "matmul_tflops_median": {str(n): speed(f"mm{n}", statistics.median, 1e12, 2) for n in sizes},
           "read_gbps": {f"{g:g}": speed(f"sum{g:g}", min, GB, 1) for g in gbs},
           "read_gbps_median": {f"{g:g}": speed(f"sum{g:g}", statistics.median, GB, 1) for g in gbs},
           "seconds": {a: [round(t, 6) for t in ts] for a, ts in times.items()}}
    if not cpu:
        info = (getattr(mx, "device_info", None) or mx.metal.device_info)()
        row["device_info"] = {k: v if isinstance(v, (int, float, str)) else str(v) for k, v in info.items()}
    print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
