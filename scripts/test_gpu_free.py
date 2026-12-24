#!/usr/bin/env python3
"""Tests for scripts/gpu-free.sh and the guard it gives scripts/check.sh: no CPU work beside a GPU window's lock,
unless the window itself or a CPU slot runs it. Each case puts the lock in a temporary HOME, so none touches the
machine's. Standard library only:

  python3 scripts/test_gpu_free.py
"""
import os, subprocess, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class GpuFree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def run_sh(self, script, held, **env):
        if held:
            (self.home / ".mlx-serve" / "window.lock").mkdir(parents=True, exist_ok=True)
        e = {k: v for k, v in os.environ.items() if k not in ("BENCH_LOCK_HELD", "BENCH_CPU_SLOT")}
        return subprocess.run(["sh", str(HERE / script)], capture_output=True, text=True,
                              env={**e, "HOME": str(self.home), **env}, cwd=self.home)

    def test_free_without_a_lock(self):
        r = self.run_sh("gpu-free.sh", held=False)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_lock_refuses(self):
        r = self.run_sh("gpu-free.sh", held=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED", r.stderr)
        self.assertIn(str(self.home / ".mlx-serve" / "window.lock"), r.stderr)

    def test_the_window_and_a_slot_may_run(self):
        for env in ({"BENCH_LOCK_HELD": "1"}, {"BENCH_CPU_SLOT": "a-check"}):
            r = self.run_sh("gpu-free.sh", held=True, **env)
            self.assertEqual((r.returncode, r.stderr), (0, ""), env)
        r = self.run_sh("gpu-free.sh", held=True, BENCH_LOCK_HELD="0", BENCH_CPU_SLOT="")
        self.assertEqual(r.returncode, 1)

    def test_the_refusal_names_the_holder_and_how_to_clear_a_stale_lock(self):
        """bench.py lets a lock whose holder is gone pass; this guard does not, since such a lock stops every window
        too, so its message says how to clear it."""
        lock = self.home / ".mlx-serve" / "window.lock"
        lock.mkdir(parents=True)
        (lock / "window").write_text(f"{os.getpid()}\n/some/checkout\n")
        r = self.run_sh("gpu-free.sh", held=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"window.sh pid {os.getpid()} in /some/checkout; wait for it to end", r.stderr)
        gone = subprocess.run(["sh", "-c", "echo $$"], capture_output=True, text=True).stdout.strip()
        (lock / "window").write_text(f"{gone}\n/some/checkout\n")
        r = self.run_sh("gpu-free.sh", held=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"window.sh pid {gone} in /some/checkout, which no longer runs", r.stderr)
        self.assertIn("bench/README.md", r.stderr)

    def test_recovery_blocks_even_a_slot_or_window_environment(self):
        lock = self.home / ".mlx-serve" / "window.lock"
        lock.mkdir(parents=True)
        (lock / "recovery").touch()
        for env in ({"BENCH_LOCK_HELD": "1"}, {"BENCH_CPU_SLOT": "a-check"}):
            r = self.run_sh("gpu-free.sh", held=True, **env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("recovery required", r.stderr)

    def test_check_sh_refuses_before_it_runs_anything(self):
        """check.sh stops at the guard: no test, scan or git command runs (its working folder is no repo, so any
        of them would print a failure)."""
        r = self.run_sh("check.sh", held=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED", r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("FAIL", r.stderr + r.stdout)


if __name__ == "__main__":
    unittest.main()
