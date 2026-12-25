"""Require the current login generation and pin it for later GPU starts, including child processes."""
import os, re, subprocess, sys
from pathlib import Path

# Called via runpy so isolated (-I) MLX helpers need no changes to their import path.
guard = Path(__file__).resolve().parents[1] / "serve" / "ownership.py"
try:
    result = subprocess.run(["/usr/bin/python3", "-I", str(guard)], stdout=subprocess.PIPE, text=True, timeout=10)
except (OSError, subprocess.SubprocessError):
    sys.exit("cannot inspect login ownership; refusing to start")
if result.returncode or not re.fullmatch(r"(legacy|[0-9a-f]{32})\n", result.stdout):
    sys.exit("cannot confirm login ownership; refusing to start")
generation = result.stdout.strip()
if os.environ.get("DM_LOGIN_GENERATION", generation) != generation:
    sys.exit("cannot confirm login ownership; refusing to start")
os.environ["DM_LOGIN_GENERATION"] = generation
