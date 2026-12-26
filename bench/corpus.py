#!/usr/bin/env python3
"""Rebuild the frozen texts the harness reads, byte for byte, from pinned git revisions, into corpus/ in the results
folder (`python3 ../../bench/bench.py where`). What it reads is the model's: settings.panel.corpus in
bench/settings.json, where a null commit is recipe.json's engine.commit.

- gate.txt: gate.files at gate.commit, from the model repo (gate.from "repo") or from mlx-serve's source tree
  (settings.src, "src"), each under a `=== path ===` header, joined and repeated 16 times: about 1.5 MB. The prompts
  for prefill, follow-ups, depth and the needles are cut from it.
- grow.txt: mlx-serve's own source at grow.commit, every tracked file with a GROW_EXT suffix outside a dot folder,
  sorted by path, each under a `=== path ===` header, which `grow` feeds to a conversation 50K tokens a turn. A build
  tree is no substitute: its sorted dot folders put .zig-cache first.
- kld/: bench.KLD_FILES, the eight files upstream's tests/inkling2_kld.py reads by default, from mlx-serve at
  kld.commit, with kld.patches (the model repo's patch files at their commit) applied when it names any. Upstream's
  compare refuses two runs whose texts tokenize differently, so the texts stay pinned while the trees move on.

It reads the source tree ../../bench/build.sh clones, so run that first.

   python3 ../../bench/corpus.py
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench  # noqa: E402

GROW_EXT = (".zig", ".md", ".py", ".metal", ".c", ".h", ".cpp")


def git(repo, *args, **kw):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, **kw).stdout


def source_text(root):
    """Every GROW_EXT file under root outside a dot folder, sorted by path, each under a header."""
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in GROW_EXT
                   and not any(part.startswith(".") for part in p.relative_to(root).parts))
    return "".join(f"\n=== {p.relative_to(root)} ===\n" + p.read_text(errors="replace") for p in files)


def main():
    if bench.REPO is None:
        sys.exit(bench.NO_REPO)
    if bench.PROBLEMS:
        sys.exit("\n".join(bench.PROBLEMS))
    why = bench.unmigrated("corpus", [])
    if why:
        sys.exit(why)
    spec, src = bench.PANEL["corpus"], bench.SRC
    pin = lambda c: c or bench.RECIPE["engine"]["commit"]
    gate, grow, kld = pin(spec["gate"]["commit"]), pin(spec["grow"]["commit"]), pin(spec["kld"]["commit"])
    need = {grow, kld} | ({gate} if spec["gate"]["from"] == "src" else set())
    gone = [c for c in sorted(need) if subprocess.run(["git", "-C", str(src), "cat-file", "-e", f"{c}^{{commit}}"],
                                                      capture_output=True).returncode]
    if gone:
        sys.exit(f"no mlx-serve commit {', '.join(c[:8] for c in gone)} in {src}: run sh ../../bench/build.sh "
                 "first")
    out = bench.OUT / "corpus"
    out.mkdir(parents=True, exist_ok=True)
    def gate_text(f):
        if spec["gate"]["from"] == "repo":
            return bench.frozen_input(gate, f).decode()
        return git(src, "show", f"{gate}:{f}", text=True)

    block = "\n\n".join(f"=== {f} ===\n" + gate_text(f) for f in spec["gate"]["files"])
    (out / "gate.txt").write_text("\n\n".join([block] * 16))
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["tar", "-x", "-C", tmp], input=git(src, "archive", grow), check=True)
        (out / "grow.txt").write_text(source_text(Path(tmp)))
    shutil.rmtree(out / "kld", ignore_errors=True)
    patches = spec["kld"]["patches"]
    if patches:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["tar", "-x", "-C", tmp], input=git(src, "archive", kld), check=True)
            for p in patches["files"]:
                diff = bench.frozen_input(patches["commit"], p)
                subprocess.run(["patch", "-s", "-p1", "-d", tmp], input=diff, check=True, stdout=subprocess.DEVNULL)
            for f in bench.KLD_FILES:
                (out / "kld" / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(tmp) / f, out / "kld" / f)
    else:
        for f in bench.KLD_FILES:
            (out / "kld" / f).parent.mkdir(parents=True, exist_ok=True)
            (out / "kld" / f).write_bytes(git(src, "show", f"{kld}:{f}"))
    print(f"corpus in {out}, from mlx-serve {grow[:8]} (grow) and {kld[:8]} (kld)")


if __name__ == "__main__":
    main()
