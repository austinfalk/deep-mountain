#!/usr/bin/env python3
"""Fail when a test could load MLX, and so run on the GPU, without asking: check.sh runs every tracked test_*.py,
beside scored windows too, and the GPU must be the window's alone.

    python3 scripts/check-metal.py                   # in deep-mountain
    python3 deep-mountain/scripts/check-metal.py     # in a model repo

check.sh runs it on every repo. A tracked test_*.py may load mlx or mlx_lm, or a GPU tool, only behind the opt-in.
A GPU tool is a tracked module that is not a test and loads MLX as it loads (an import at its top level, or in a
block there, not in a function or an `if __name__` block), or loads such a module. To load is to import it (`import
tool`, or `from pkg import tool` for pkg/tool.py), or to name its file in a call that loads or runs one (importlib's spec_from_file_location, runpy, subprocess);
a path held in a variable is not seen. Behind the opt-in is:
- inside an `if` that is true only with DM_METAL_TESTS=1, or the `else` of one that is true only without it;
- after an `if` in the same or an enclosing block that leaves (raise, return, a skip) when the opt-in is off;
- in a function or class a skip decorator holds back when the opt-in is off (skipUnless, skipIf).
A name bound from an expression that reads DM_METAL_TESTS reads it the same way; `not`, `!=`, `not in`, and a
comparison with "0", "" or None turn the reading over, and in an `and` or `or` the first part that reads it counts. Tools that are not tests may import mlx:
check.sh does not run them. A test that starts a GPU process another way (mlx-serve) is what the window's GPU_SHARED
guard in bench.py catches.
"""
import ast, os, subprocess, sys
from pathlib import Path

MLX = ("mlx", "mlx_lm")
GUARD = "DM_METAL_TESTS"
LOADERS = ("spec_from_file_location", "SourceFileLoader", "run_path", "run_module", "import_module", "__import__",
           "run", "Popen", "call", "check_call", "check_output", "exec_module")


def imported(node):
    """The module names an import statement names: the top package and the whole dotted name, and for `from pkg
    import x`, pkg.x too (a module x in pkg, or only a name there: wanted holds tools by their paths)."""
    if isinstance(node, ast.Import):
        return [n for a in node.names for n in (a.name.split(".")[0], a.name)]
    if isinstance(node, ast.ImportFrom):
        top = [node.module.split(".")[0]] if node.module and not node.level else []
        return top + [f"{node.module}.{a.name}" if node.module else a.name for a in node.names]
    return []


def dotted(f):
    """The names a module at path f is imported by: a.b.c for a/b/c.py, b.c and c."""
    parts = [*f.parent.parts, f.stem]
    return {".".join(parts[i:]) for i in range(len(parts))}


BLOCKS = tuple(getattr(ast, n) for n in ("stmt", "excepthandler", "match_case") if hasattr(ast, n))  # 3.10 on


def own(node):
    """The expressions of a statement itself, not those of the blocks it holds."""
    for _, value in ast.iter_fields(node):
        for v in value if isinstance(value, list) else [value]:
            if isinstance(v, ast.AST) and not isinstance(v, BLOCKS):
                yield from ast.walk(v)


def loads(node, wanted, files):
    """Whether a statement loads a wanted module: imports it, or names a GPU tool's file (or, to import_module, its
    module) in a loading call's arguments."""
    if any(m in wanted for m in imported(node)):
        return True
    for call in own(node):
        if not isinstance(call, ast.Call):
            continue
        name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
        if name not in LOADERS:
            continue
        for arg in [*call.args, *(k.value for k in call.keywords)]:
            for c in ast.walk(arg):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and (
                        os.path.basename(c.value) in files
                        or name in ("import_module", "__import__") and c.value.split(".")[0] in wanted):
                    return True
    return False


def at_load(stmts):
    """The statements Python runs as it loads a module: its top level and the blocks there, not function bodies."""
    for n in stmts:
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) or (
                isinstance(n, ast.If) and "__name__" in ast.unparse(n.test)):  # a function, or a script's main block
            continue
        for field in ("body", "orelse", "finalbody"):
            block = getattr(n, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield from at_load(block)
        for h in getattr(n, "handlers", None) or []:
            yield from at_load(h.body)


def gpu_tools(files, root):
    """(module names, file names) of the tracked modules under root that are not tests and load MLX as they load."""
    trees = {}
    for f in files:
        if f.name.startswith("test_"):
            continue
        try:
            trees[f] = ast.parse(f.read_text())
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
    names, found = set(MLX), {}
    while True:  # a module that loads a GPU tool is one
        more = {f for f, tree in trees.items() if f not in found
                and any(loads(n, names, {g.name for g in found}) for n in at_load(tree.body))}
        if not more:
            return {n for f in found for n in dotted(f.relative_to(root))}, {f.name for f in found}
        for f in more:
            found[f] = True
            names |= dotted(f.relative_to(root))


def sign(expr, names):
    """1 when expr is true only with the opt-in on, -1 when only with it off, 0 when it does not read it."""
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return -sign(expr.operand, names)
    if isinstance(expr, ast.BoolOp):
        return next((s for s in (sign(v, names) for v in expr.values) if s), 0)
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        a, b = expr.left, expr.comparators[0]
        s, other = (sign(a, names), b) if sign(a, names) else (sign(b, names), a)
        if isinstance(other, ast.Constant) and other.value in (None, "", "0", 0, False):  # == "0", is None: off
            s = -s
        return -s if isinstance(expr.ops[0], (ast.NotEq, ast.NotIn, ast.IsNot)) else s
    if isinstance(expr, ast.Name) and expr.id in names:
        return names[expr.id]
    return 1 if GUARD in ast.unparse(expr) else 0


def guard_names(tree):
    """{name: sign} for the names bound at the top level from an expression that reads DM_METAL_TESTS."""
    out = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and sign(n.value, out):
            out.update({t.id: sign(n.value, out) for t in n.targets if isinstance(t, ast.Name)})
    return out


def leaves(stmts):
    """Whether a block ends by leaving: raise, return, or a skip."""
    last = stmts[-1] if stmts else None
    if isinstance(last, (ast.Raise, ast.Return, ast.Continue, ast.Break)):
        return True
    return isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and "skip" in ast.unparse(last.value.func)


def held_back(node, names):
    """Whether a skip decorator holds a function or class back when the opt-in is off."""
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call) and d.args:
            fn, s = ast.unparse(d.func).lower(), sign(d.args[0], names)
            if fn.endswith("skipunless") and s > 0 or fn.endswith("skipif") and s < 0:
                return True
    return False


def unguarded(tree, wanted, files):
    """Line numbers of the statements that load a wanted module with no DM_METAL_TESTS guard over them."""
    names, bad = guard_names(tree), []

    def off_leaves(p):  # an if that leaves when the opt-in is off
        if not isinstance(p, ast.If):
            return False
        s = sign(p.test, names)
        return s < 0 and leaves(p.body) or s > 0 and leaves(p.orelse)

    def walk(stmts, guarded):
        for i, n in enumerate(stmts):
            here = guarded or any(off_leaves(p) for p in stmts[:i])
            if not here and loads(n, wanted, files):
                bad.append(n.lineno)
            if isinstance(n, ast.If):
                s = sign(n.test, names)
                walk(n.body, here or s > 0)
                walk(n.orelse, here or s < 0)
                continue
            inner = here or held_back(n, names)
            for field in ("body", "orelse", "finalbody"):
                block = getattr(n, field, None)
                if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                    walk(block, inner)
            for h in getattr(n, "handlers", None) or []:
                walk(h.body, inner)

    walk(tree.body, False)
    return bad


def problems(root):
    """Each unguarded import of MLX, or of a GPU tool, in a tracked test, as path:line: what."""
    ls = subprocess.run(["git", "-C", str(root), "ls-files", "*.py"], capture_output=True, text=True, check=True)
    files = [root / f for f in ls.stdout.split()]
    tools, tool_files = gpu_tools(files, root)
    wanted = set(MLX) | tools
    errs = []
    for f in files:
        if not f.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(f.read_text())
        except (SyntaxError, UnicodeDecodeError, OSError) as e:
            errs.append(f"{f.relative_to(root)}: cannot read it ({e})")
            continue
        errs += [f"{f.relative_to(root)}:{line}: loads MLX, or a tool that does, without the {GUARD}=1 opt-in"
                 for line in unguarded(tree, wanted, tool_files)]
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
