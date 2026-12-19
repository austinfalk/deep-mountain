#!/usr/bin/env python3
"""Check the default-model comparison in docs/default-model.md against both models' ledgers, read where the bench keeps
them (~/.deep-mountain/bench/MODEL/ledger.jsonl). docs/default-model.md says what it checks.

  python3 scripts/check-default-model.py --repo inkling=PATH --repo qwen4=PATH [--ledger MODEL=FILE] [--doc FILE]

Exits 1 and prints a FAIL line for each problem, 0 with one ok line when every row holds. Standard library only.
"""
import argparse, ast, json, statistics, subprocess, sys
from pathlib import Path

DM = Path(__file__).resolve().parent.parent  # the deep-mountain checkout this script runs from
DOC = DM / "docs" / "default-model.md"
LEDGER = "~/.deep-mountain/bench/{model}/ledger.jsonl"  # the bench's results folder for each model, outside every checkout
MODELS = ("inkling", "qwen4")
COLUMNS = ["model", "role", "metric", "unit", "value", "build", "pack", "effort", "harness", "n", "window", "config"]
PREFILL = ("p3k", "p10k", "p30k")
# metric: (unit, the workload it comes from, its value in a ledger row, given the harness's PREFILL_CHARS)
METRICS = {"thinkdef_chars_med": ("chars/s", "thinkdef", lambda r, chars: r["thinkdef_chars_med"])}
METRICS.update({f"{k}_chars_s": ("chars/s", "prefill", lambda r, chars, k=k: r[f"{k}_med"] * chars[k] / r[f"{k}_tokens"])
                for k in PREFILL})
VOID = {"ON_BATTERY", "VIDEO_ENCODING", "BACKUP_RUNNING", "IO_BUSY", "CPU_BUSY", "GPU_SHARED", "GPU_FAULT"}  # bench.py VOID_FLAGS
# The workloads the Inkling harness sends its one recorded panel effort to (its AT_PANEL_EFFORT); the rest send none.
STRING_EFFORT_WORKLOADS = ("greedy", "t1", "edit", "conc", "follow", "depth")
MAX_LOAD1 = 4.0  # bench.py's void(): a row started above this load average is void too
BUILD = json.loads((DM / "serve" / "serve.json").read_text())["build"]
# The drift of one setup between windows: Inkling 2 Mini's c2 and c4 aggregates, about 3.7% (the Inkling repo's
# ledger). Best rows of two models that differ by less on a metric need a confirmation window for it.
DRIFT_BAR = 0.037
MIN_N = {"best": 3, "confirm": 2}


def table(text):
    """The comparison rows: dicts by COLUMNS, from the table after the header the doc gives, up to the end marker."""
    head = "| " + " | ".join(COLUMNS) + " |"
    if head not in text:
        raise ValueError("docs/default-model.md has no comparison header: " + head)
    body = text.split(head, 1)[1].split("<!-- end of comparison -->", 1)[0].strip().splitlines()[1:]
    rows = []
    for line in body:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != len(COLUMNS):
            raise ValueError(f"a comparison row has {len(cells)} cells, not {len(COLUMNS)}: {line}")
        rows.append(dict(zip(COLUMNS, cells)))
    return rows


def constants(source):
    """THINKDEF and PREFILL_CHARS from a bench.py's source: lists and sums of named lists, and a dict."""
    names = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                names[node.targets[0].id] = value(node.value, names)
            except ValueError:
                pass
    return {k: names.get(k) for k in ("THINKDEF", "PREFILL_CHARS")}


def value(node, names):
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return value(node.left, names) + value(node.right, names)
    return ast.literal_eval(node)


def effort_of(row, workload):
    """The effort a ledger row's panel sent for a workload, `default` for none, or None when the row records none
    per workload."""
    e = row.get("panel_effort")
    if isinstance(e, str):  # the Inkling harness records one effort, sent only to the workloads it names
        return e if workload in STRING_EFFORT_WORKLOADS else "default"
    return (e.get(workload) or "default") if isinstance(e, dict) else None


def void(row):
    """Why bench.py would void a row, or None: a void flag, a start above MAX_LOAD1, or an exclusion (read_ledger)."""
    bad = sorted(VOID & set(row.get("flags", [])))
    load = (row.get("env0") or {}).get("load1") or 0
    return ", ".join(bad + ([f"started at load {load}"] if load > MAX_LOAD1 else [])
                     + ([f"excluded: {row['excluded']}"] if row.get("excluded") else [])) or None


def read_ledger(f):
    """A ledger's rows, each that `bench.py exclude` left out carrying its why in `excluded`, from the
    LEDGER.excluded.jsonl beside it, as bench.py reads them. A line that is not an exclusion fails the check."""
    rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    side = f.with_name(f.stem + ".excluded.jsonl")
    lines = side.read_text(encoding="utf-8").splitlines() if side.exists() else []
    out = {}
    for n, line in enumerate(lines, 1):
        if line.strip():
            try:
                e = json.loads(line)
                out[(e["name"], e["t"])] = e["why"]
            except (ValueError, KeyError, TypeError) as why:
                raise ValueError(f"{side} line {n} is not an exclusion ({why})")
    for r in rows:
        if (r.get("name"), r.get("t")) in out:
            r["excluded"] = out[(r.get("name"), r.get("t"))]
    return rows


def series(row):
    argv = (row.get("cfg") or {}).get("argv") or []
    pack = Path(argv[argv.index("--model") + 1]).name if "--model" in argv[:-1] else None
    return Path(argv[0]).parent.name if argv else None, pack, (row.get("prov") or {}).get("harness")


def check(rows, ledgers, sources):
    """FAIL lines for the comparison rows, against ledgers {model: [row]} and sources {(model, commit): text}."""
    if not rows:
        return ["no comparison rows, so no measured default-model verdict"]
    fails, chosen = [], {}
    for c in rows:
        where = f"{c['model']} {c['role']} {c['metric']}"
        if c["model"] not in MODELS or c["role"] not in MIN_N or c["metric"] not in METRICS:
            fails.append(f"{where}: model is one of {', '.join(MODELS)}, role one of {', '.join(MIN_N)}, metric one "
                         f"of {', '.join(METRICS)}")
            continue
        unit, workload, read = METRICS[c["metric"]]
        if c["unit"] != unit:
            fails.append(f"{where}: unit {c['unit']}, not {unit}")
        if c["effort"] != "default":
            fails.append(f"{where}: effort {c['effort']}; the comparison's workloads send none (default)")
        if c["build"] != BUILD:
            fails.append(f"{where}: build {c['build']}; both models run mlx-serve {BUILD}")
        if not c["n"].isdigit() or int(c["n"]) < MIN_N[c["role"]]:
            fails.append(f"{where}: n {c['n']}; {MIN_N[c['role']]} or more")
            continue
        try:
            claimed = float(c["value"])
            if claimed != claimed or claimed in (float("inf"), float("-inf")):
                raise ValueError
        except ValueError:
            fails.append(f"{where}: value {c['value']} is not a number")
            continue
        got = [r for r in ledgers.get(c["model"], []) if r.get("name") == c["config"]
               and series(r) == (c["build"], c["pack"], c["harness"]) and r.get("window") == c["window"]]
        bad = [w for r in got for w in [void(r)] if w]
        if bad:
            fails.append(f"{where}: {len(bad)} void row(s) among them: {bad[0]}")
        dirty = [r for r in got if any((r.get("prov") or {}).get(k) for k in ("harness_dirty", "repo_dirty"))]
        if dirty:
            fails.append(f"{where}: {len(dirty)} row(s) ran from a tree with uncommitted changes")
        if len(got) != int(c["n"]):
            fails.append(f"{where}: {len(got)} ledger rows of {c['config']} on {c['build']}, {c['pack']}, harness "
                         f"{c['harness']}, window {c['window']}; the row says {c['n']}")
            continue
        src = sources.get((c["model"], c["harness"]))
        consts = constants(src) if src else {}
        if not consts.get("THINKDEF") or not consts.get("PREFILL_CHARS"):
            fails.append(f"{where}: no THINKDEF and PREFILL_CHARS in bench/bench.py at {c['harness']}")
            continue
        try:
            v = round(statistics.median(read(r, consts["PREFILL_CHARS"]) for r in got), 1)
        except (KeyError, TypeError, ZeroDivisionError) as e:
            fails.append(f"{where}: a row lacks {e}")
            continue
        if abs(v - claimed) > 0.05:
            fails.append(f"{where}: value {c['value']}; the rows' median is {v}")
        sent = {effort_of(r, workload) for r in got} - {None}
        if sent - {"default"}:
            fails.append(f"{where}: the rows sent effort {', '.join(sorted(sent))}")
        chosen.setdefault((c["role"], c["metric"]), {}).setdefault(c["model"], []).append(
            (c["window"], v, got, consts, c["config"]))
    for (role, metric), by in chosen.items():
        if set(by) != set(MODELS):
            fails.append(f"{role} {metric}: only {', '.join(sorted(by))}; the comparison needs both models")
            continue
        if any(len(v) > 1 for v in by.values()):
            fails.append(f"{role} {metric}: one row a model")
            continue
        (wa, va, a, ca, _), (wb, vb, b, cb, _) = by[MODELS[0]][0], by[MODELS[1]][0]
        for k in ("THINKDEF", "PREFILL_CHARS"):
            if ca[k] != cb[k]:
                fails.append(f"{role} {metric}: the harnesses' {k} differ")
        if role == "best":
            gap = abs(va - vb) / min(va, vb) if min(va, vb) > 0 else 0.0
            if gap < DRIFT_BAR and ("confirm", metric) not in chosen:
                fails.append(f"best {metric}: the models differ by {gap:.1%}, under the {DRIFT_BAR:.1%} drift bar; "
                             "confirm it in an alternating window (role confirm)")
            continue
        best = chosen.get(("best", metric), {})
        for m in MODELS:
            if m in best and best[m][0][4] != by[m][0][4]:
                fails.append(f"confirm {metric}: {m} confirms config {by[m][0][4]}, not its best, {best[m][0][4]}")
            if m in best and best[m][0][0] == by[m][0][0]:
                fails.append(f"confirm {metric}: {m}'s confirmation is in its best rows' window, {by[m][0][0]}")
        if wa != wb or len(a) != len(b):
            fails.append(f"confirm {metric}: {len(a)} runs of {MODELS[0]} in {wa}, {len(b)} of {MODELS[1]} in {wb}; "
                         "one window, the same count each")
        order = [m for _, m in sorted([(r["t"], MODELS[0]) for r in a] + [(r["t"], MODELS[1]) for r in b])]
        if any(x == y for x, y in zip(order, order[1:])):
            fails.append(f"confirm {metric}: the runs do not alternate A B A B")
    return fails


def git_show(repo, commit):
    r = subprocess.run(["git", "-C", str(repo), "show", f"{commit}:bench/bench.py"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def harness_checkout(rows, commit, repo):
    """Where a harness commit's bench/bench.py is: this deep-mountain checkout when the rows that ran it say they ran
    deep-mountain's harness (prov.harness_repo), else the model repo, whose own bench/ older rows ran."""
    provs = [r.get("prov") or {} for r in rows]
    return DM if any(p.get("harness") == commit and p.get("harness_repo") == "deep-mountain" for p in provs) else repo


def pairs(items, what):
    out = {}
    for s in items:
        k, sep, v = s.partition("=")
        if not sep or k not in MODELS:
            raise SystemExit(f"{what} takes MODEL=PATH, MODEL one of {', '.join(MODELS)}: {s}")
        out[k] = Path(v).expanduser()
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", action="append", default=[], help="MODEL=PATH: the repo's checkout")
    p.add_argument("--ledger", action="append", default=[], help="MODEL=FILE: its ledger, if not " + LEDGER)
    p.add_argument("--doc", default=str(DOC))
    a = p.parse_args(argv)
    repos, ledger_files = pairs(a.repo, "--repo"), pairs(a.ledger, "--ledger")
    try:
        rows = table(Path(a.doc).read_text(encoding="utf-8"))
    except ValueError as e:
        print(f"FAIL {e}")
        return 1
    ledgers, sources = {}, {}
    for m in {c["model"] for c in rows} & set(MODELS):
        if m not in repos:
            print(f"FAIL the comparison has {m} rows: give --repo {m}=PATH")
            return 1
        f = ledger_files.get(m, Path(LEDGER.format(model=m)).expanduser())
        try:
            ledgers[m] = read_ledger(f)
        except ValueError as e:
            print(f"FAIL {e}")
            return 1
        for c in rows:
            if c["model"] == m:
                where = harness_checkout(ledgers[m], c["harness"], repos[m])
                sources[(m, c["harness"])] = git_show(where, c["harness"])
    fails = check(rows, ledgers, sources)
    for f in fails:
        print("FAIL " + f)
    if not fails:
        print(f"ok   default-model comparison: {len(rows)} row(s) hold against the ledgers")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
