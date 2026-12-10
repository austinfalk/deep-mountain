#!/usr/bin/env python3
"""Fail when a test could load MLX, and so run on the GPU, without asking: check.sh runs every tracked test_*.py,
beside scored windows too, and the GPU must be the window's alone.

    python3 scripts/check-metal.py                   # in deep-mountain
    python3 deep-mountain/scripts/check-metal.py     # in a model repo

check.sh runs it on every repo. A tracked test_*.py may import mlx or mlx_lm, or a tracked module that imports them
at its top level (a GPU tool such as bench/mlxlm_collect.py), only behind the opt-in: inside an `if` whose test reads
DM_METAL_TESTS, or after one in the same block that leaves it (raise, return, a skip) when the opt-in is off. A name
bound from an expression that reads DM_METAL_TESTS counts as reading it. Tools that are not tests may import mlx:
check.sh does not run them. This reads imports; a test that starts a GPU process (mlx-serve, a tool) is what the
window's GPU_SHARED guard in bench.py catches.
"""
import ast, subprocess, sys
from pathlib import Path

MLX = ("mlx", "mlx_lm")
GUARD = "DM_METAL_TESTS"


def imported(node):
    """The top-level module names an import statement names."""
    if isinstance(node, ast.Import):
        return [a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom) and not node.level and node.module:
        return [node.module.split(".")[0]]
    return []


def gpu_tools(files):
    """The module names of tracked non-test .py files that import MLX at their top level."""
    out = set()
    for f in files:
        if f.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(f.read_text())
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        if any(m in MLX for n in tree.body for m in imported(n)):
            out.add(f.stem)
    return out


def guard_names(tree):
    """Names bound at the top level from an expression that reads DM_METAL_TESTS."""
    return {t.id for n in tree.body if isinstance(n, ast.Assign) and GUARD in ast.unparse(n.value)
            for t in n.targets if isinstance(t, ast.Name)}


def reads_guard(expr, names):
    text = ast.unparse(expr)
    return GUARD in text or any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(expr))


def leaves(stmts):
    """Whether a block ends by leaving: raise, return, or a skip."""
    last = stmts[-1] if stmts else None
    if isinstance(last, (ast.Raise, ast.Return, ast.Continue, ast.Break)):
        return True
    return isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and "skip" in ast.unparse(last.value.func)


def unguarded(tree, wanted):
    """Line numbers of the imports of wanted modules that no DM_METAL_TESTS guard covers."""
    names, bad = guard_names(tree), []

    def walk(stmts, guarded):
        for i, n in enumerate(stmts):
            before = guarded or any(isinstance(p, ast.If) and reads_guard(p.test, names) and leaves(p.body)
                                    for p in stmts[:i])
            if any(m in wanted for m in imported(n)) and not before:
                bad.append(n.lineno)
            inside = before or (isinstance(n, ast.If) and reads_guard(n.test, names))
            for field in ("body", "orelse", "finalbody", "handlers"):
                block = getattr(n, field, None)
                if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                    walk(block, inside)
                elif field == "handlers" and block:
                    for h in block:
                        walk(h.body, before)

    walk(tree.body, False)
    return bad


def problems(root):
    """Each unguarded import of MLX, or of a GPU tool, in a tracked test, as path:line: what."""
    ls = subprocess.run(["git", "-C", str(root), "ls-files", "*.py"], capture_output=True, text=True, check=True)
    files = [root / f for f in ls.stdout.split()]
    wanted = set(MLX) | gpu_tools(files)
    errs = []
    for f in files:
        if not f.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(f.read_text())
        except (SyntaxError, UnicodeDecodeError, OSError) as e:
            errs.append(f"{f.relative_to(root)}: cannot read it ({e})")
            continue
        errs += [f"{f.relative_to(root)}:{line}: imports MLX, or a module that does, without the {GUARD}=1 opt-in"
                 for line in unguarded(tree, wanted)]
    return errs


def main():
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    errs = problems(Path(top.stdout.strip()))
    for e in errs:
        print(f"FAIL {e}")
    if not errs:
        print("ok   no test loads MLX without DM_METAL_TESTS=1")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
