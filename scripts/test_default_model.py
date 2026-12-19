#!/usr/bin/env python3
"""Tests for scripts/check-default-model.py on made-up ledgers: no GPU, no server.

  python3 scripts/test_default_model.py
"""
import ast, contextlib, importlib.util, io, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("check_default_model", HERE / "check-default-model.py")
cdm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cdm)

SOURCE = 'THINK = ["a", "b"]\nTHINKDEF = THINK + ["c"]\nPREFILL_CHARS = {"p3k": 10600, "p10k": 36500, "p30k": 108000}\n'
HEAD = "| " + " | ".join(cdm.COLUMNS) + " |\n|" + "---|" * len(cdm.COLUMNS) + "\n"
SETUP = {"inkling": (cdm.BUILD, "Inkling-2-Mini"), "qwen4": (cdm.BUILD, "Qwen4-35B-A3B-8bit")}


def ledger_row(model, t, rate, window, **kw):
    build, pack = SETUP[model]
    return {"name": "prod", "t": t, "window": window, "flags": [], "thinkdef_chars_med": rate, "p3k_med": 700.0,
            "p3k_tokens": 3500, "cfg": {"argv": [f"/b/{build}/mlx-serve", "--model", f"/m/{pack}"]},
            "prov": {"harness": "abc123def456"}, **kw}


def comparison(model, value, role="best", n=3, **kw):
    build, pack = SETUP[model]
    c = {"model": model, "role": role, "metric": "thinkdef_chars_med", "unit": "chars/s", "value": str(value),
         "build": build, "pack": pack, "effort": "default", "harness": "abc123def456", "n": str(n),
         "window": f"w-{model}" if role == "best" else "conf", "config": "prod"}
    return {**c, **kw}


# Best runs in each model's own window, 10% apart; a confirmation window alternating A B A B, 2% apart.
LEDGERS = {"inkling": [ledger_row("inkling", t, v, "w-inkling") for t, v in (("1", 200.0), ("2", 210.0), ("3", 205.0))]
           + [ledger_row("inkling", t, v, "conf") for t, v in (("7", 200.0), ("9", 202.0))],
           "qwen4": [ledger_row("qwen4", t, v, "w-qwen4") for t, v in (("4", 180.0), ("5", 182.0), ("6", 186.0))]
           + [ledger_row("qwen4", t, v, "conf") for t, v in (("8", 197.0), ("10", 198.0))]}
SOURCES = {(m, "abc123def456"): SOURCE for m in cdm.MODELS}
BEST = [comparison("inkling", 205.0), comparison("qwen4", 182.0)]
CONFIRM = [comparison("inkling", 201.0, "confirm", 2), comparison("qwen4", 197.5, "confirm", 2)]


class Check(unittest.TestCase):
    def fails(self, rows, ledgers=LEDGERS, sources=SOURCES):
        return cdm.check(rows, ledgers, sources)

    def test_the_doc_parses(self):
        """The doc in this checkout has the header the check reads, and its rows parse."""
        cdm.table(cdm.DOC.read_text(encoding="utf-8"))

    def test_no_verdict_without_rows_or_with_a_different_build(self):
        self.assertIn("no comparison rows", self.fails([])[0])
        rows = [dict(BEST[0], build=cdm.BUILD + "-other"), BEST[1]]
        self.assertTrue(any("both models run mlx-serve" in why for why in self.fails(rows)))

    def test_rows_that_hold(self):
        self.assertEqual(self.fails(BEST), [])
        self.assertEqual(self.fails(BEST + CONFIRM), [])
        prefill = round(700.0 * 10600 / 3500, 1)
        rows = [comparison(m, prefill, metric="p3k_chars_s") for m in cdm.MODELS]
        rows += [comparison(m, prefill, "confirm", 2, metric="p3k_chars_s") for m in cdm.MODELS]
        self.assertEqual(self.fails(rows), [])

    def test_each_rule(self):
        for change, why in (({"unit": "tok/s"}, "unit tok/s, not chars/s"), ({"value": "206.0"}, "the rows' median is 205.0"),
                            ({"n": "2"}, "n 2; 3 or more"), ({"n": "4"}, "3 ledger rows of prod"),
                            ({"harness": "fff"}, "0 ledger rows"), ({"effort": "low"}, "effort low"),
                            ({"build": "26.12.1-stock"}, f"both models run mlx-serve {cdm.BUILD}"),
                            ({"metric": "thinkdef_med"}, "metric one of"), ({"role": "h2h"}, "role one of")):
            got = self.fails([{**BEST[0], **change}, BEST[1]])
            self.assertTrue(any(why in f for f in got), (change, got))
        self.assertIn("best thinkdef_chars_med: only qwen4; the comparison needs both models", self.fails([BEST[1]]))

    def test_a_gap_under_the_drift_bar_needs_a_confirmation(self):
        close = dict(LEDGERS, qwen4=[{**r, "thinkdef_chars_med": r["thinkdef_chars_med"] + 20} if r["window"] == "w-qwen4"
                                     else r for r in LEDGERS["qwen4"]])
        rows = [BEST[0], comparison("qwen4", 202.0)]
        self.assertTrue(any("1.5%, under the 3.7% drift bar" in f for f in self.fails(rows, close)))
        self.assertEqual(self.fails(rows + CONFIRM, close), [])

    def test_the_confirmation_alternates(self):
        led = dict(LEDGERS, qwen4=[{**r, "t": {"8": "11", "10": "12"}.get(r["t"], r["t"])} for r in LEDGERS["qwen4"]])
        self.assertIn("confirm thinkdef_chars_med: the runs do not alternate A B A B", self.fails(BEST + CONFIRM, led))
        self.assertTrue(any("one window, the same count each" in f
                            for f in self.fails(BEST + [CONFIRM[0], {**CONFIRM[1], "window": "w-qwen4", "n": "3",
                                                                     "value": "182.0", "role": "confirm"}])))

    def test_void_flags_are_bench_pys(self):
        """The check leaves out the rows bench.py voids, so its set is bench.py's VOID_FLAGS, read from the source."""
        tree = ast.parse((HERE.parent / "bench" / "bench.py").read_text())
        flags = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                     and any(getattr(t, "id", "") == "VOID_FLAGS" for t in n.targets))
        self.assertEqual(cdm.VOID, flags)

    def test_void_effort_and_prompts(self):
        for flag in sorted(cdm.VOID):
            led = dict(LEDGERS, inkling=[{**LEDGERS["inkling"][0], "flags": [flag]}] + LEDGERS["inkling"][1:])
            self.assertTrue(any("void row" in f for f in self.fails(BEST, led)), flag)
        led = dict(LEDGERS, inkling=[{**LEDGERS["inkling"][0], "excluded": "a reviewer's reads"}] + LEDGERS["inkling"][1:])
        self.assertTrue(any("void row(s) among them: excluded: a reviewer's reads" in f for f in self.fails(BEST, led)))
        led = dict(LEDGERS, qwen4=[{**r, "panel_effort": {"thinkdef": "low"}} for r in LEDGERS["qwen4"]])
        self.assertTrue(any("sent effort low" in f for f in self.fails(BEST, led)))
        led = dict(LEDGERS, qwen4=[{**r, "panel_effort": {"thinkdef": None}} for r in LEDGERS["qwen4"]])
        self.assertEqual(self.fails(BEST, led), [])
        src = {**SOURCES, ("qwen4", "abc123def456"): SOURCE.replace('["c"]', '["d"]')}
        self.assertIn("best thinkdef_chars_med: the harnesses' THINKDEF differ", self.fails(BEST, sources=src))

    def test_review_cases(self):
        """A row with no window, or another window, matches no claimed window; a start above load 4 is void; a cell
        that is no number fails; the gap is the same whichever model is faster; a confirmation must rerun the best
        config in another window; a dirty tree's rows fail; Inkling's one panel effort, a string, counts only on the
        workloads it is sent to; nan is no number; a load of null is none."""
        led = dict(LEDGERS, inkling=[{k: v for k, v in r.items() if k != "window"} for r in LEDGERS["inkling"]])
        self.assertTrue(any("0 ledger rows" in f for f in self.fails(BEST, led)))
        self.assertTrue(any("0 ledger rows" in f for f in self.fails([{**BEST[0], "window": "made-up"}, BEST[1]])))
        led = dict(LEDGERS, inkling=[{**LEDGERS["inkling"][0], "env0": {"load1": 11.8}}] + LEDGERS["inkling"][1:])
        self.assertTrue(any("started at load 11.8" in f for f in self.fails(BEST, led)))
        self.assertTrue(any("value 205,0 is not a number" in f for f in self.fails([{**BEST[0], "value": "205,0"}, BEST[1]])))
        up = dict(LEDGERS, qwen4=[{**r, "thinkdef_chars_med": r["thinkdef_chars_med"] * 205.0 / 182.0 * 1.036}
                                  if r["window"] == "w-qwen4" else r for r in LEDGERS["qwen4"]])
        v = round(205.0 * 1.036, 1)
        self.assertTrue(any("under the 3.7% drift bar" in f for f in self.fails([BEST[0], comparison("qwen4", v)], up)))
        led = dict(LEDGERS, qwen4=LEDGERS["qwen4"] + [{**r, "name": "other"} for r in LEDGERS["qwen4"] if r["window"] == "conf"])
        self.assertTrue(any("confirms config other, not its best, prod" in f
                            for f in self.fails(BEST + [CONFIRM[0], {**CONFIRM[1], "config": "other"}], led)))
        led = dict(LEDGERS, qwen4=[{**r, "prov": {"harness": "abc123def456", "harness_dirty": True}} for r in LEDGERS["qwen4"]])
        self.assertTrue(any("uncommitted changes" in f for f in self.fails(BEST, led)))
        led = dict(LEDGERS, inkling=[{**r, "panel_effort": "minimal"} for r in LEDGERS["inkling"]])
        self.assertEqual(self.fails(BEST, led), [])  # Inkling sends its one effort to neither thinkdef nor prefill
        self.assertEqual(cdm.effort_of({"panel_effort": "minimal"}, "greedy"), "minimal")
        self.assertTrue(any("value nan is not a number" in f for f in self.fails([{**BEST[0], "value": "nan"}, BEST[1]])))
        led = dict(LEDGERS, inkling=[{**r, "env0": {"load1": None}} for r in LEDGERS["inkling"]])
        self.assertEqual(self.fails(BEST, led), [])
        led = dict(LEDGERS, qwen4=[{**r, "prov": {"harness": "abc123def456", "harness_repo": "deep-mountain",
                                                  "repo_dirty": True}} for r in LEDGERS["qwen4"]])
        self.assertTrue(any("uncommitted changes" in f for f in self.fails(BEST, led)))  # the model repo's tree

    def test_command(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            doc = d / "doc.md"
            doc.write_text("## The comparison\n\n" + HEAD + "| " + " | ".join(BEST[0].values())
                           + " |\n\n<!-- end of comparison -->\n")
            (d / "led.jsonl").write_text("".join(json.dumps(r) + "\n" for r in LEDGERS["inkling"]))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = cdm.main(["--doc", str(doc), "--repo", f"inkling={d}", "--ledger", f"inkling={d / 'led.jsonl'}"])
            self.assertEqual(code, 1)
            self.assertIn("no THINKDEF and PREFILL_CHARS in bench/bench.py at abc123def456", out.getvalue())
            doc.write_text("## The comparison\n\n" + HEAD + "\n<!-- end of comparison -->\n")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cdm.main(["--doc", str(doc)]), 1)
            self.assertIn("FAIL no comparison rows", out.getvalue())

    def test_a_row_bench_py_excluded_is_void_here_too(self):
        """bench.py exclude records a row beside the ledger, in LEDGER.excluded.jsonl, by its name and time; the
        check reads it, so a row left out of compare is not counted here either."""
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "ledger.jsonl"
            f.write_text("".join(json.dumps(r) + "\n" for r in LEDGERS["inkling"]))
            r = LEDGERS["inkling"][1]
            side = Path(t) / "ledger.excluded.jsonl"
            side.write_text(json.dumps({"row": 2, "name": r["name"], "t": r["t"], "why": "disk reads"}) + "\n\n")
            rows = cdm.read_ledger(f)
            self.assertEqual([x.get("excluded") for x in rows], [None, "disk reads", None, None, None])
            self.assertEqual(cdm.void(rows[1]), "excluded: disk reads")
            side.write_text("{not json\n")
            with self.assertRaises(ValueError):
                cdm.read_ledger(f)

    def test_ledger_defaults_to_the_results_folder(self):
        """With no --ledger, a model's ledger is its bench results folder's, never one in the checkout."""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "inkling").mkdir()
            (d / "inkling" / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in LEDGERS["inkling"]))
            doc = d / "doc.md"
            doc.write_text("## The comparison\n\n" + HEAD + "| " + " | ".join(BEST[0].values())
                           + " |\n\n<!-- end of comparison -->\n")
            old = cdm.LEDGER
            cdm.LEDGER = str(d / "{model}" / "ledger.jsonl")
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    cdm.main(["--doc", str(doc), "--repo", f"inkling={d}"])
            finally:
                cdm.LEDGER = old
            self.assertIn("no THINKDEF and PREFILL_CHARS in bench/bench.py at abc123def456", out.getvalue())
            self.assertEqual(old, "~/.deep-mountain/bench/{model}/ledger.jsonl")


def git_repo(path, files):
    """A git repository at path holding files in one commit, made with no user or system git config; returns the
    commit's first 12 characters."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(path), *cmd], env=env, check=True, capture_output=True)
    return subprocess.run(["git", "-C", str(path), "rev-parse", "--short=12", "HEAD"], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


class HarnessCheckout(unittest.TestCase):
    """Rows of deep-mountain's harness name a deep-mountain commit; older rows one of their model repo. The check reads
    bench/bench.py at each in its own repository: deep-mountain's in the checkout the script runs from."""

    def run_check(self, prov_of):
        """Runs a copy of the script from a made-up deep-mountain checkout, against made-up model repos and ledgers
        whose rows record prov_of(model, commits); returns (exit code, output, commits)."""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            script = (HERE / "check-default-model.py").read_text()
            commits = {"deep-mountain": git_repo(d / "dm", {"bench/bench.py": SOURCE,
                                                            "serve/serve.json": json.dumps({"build": cdm.BUILD}),
                                                            "scripts/check-default-model.py": script})}
            for m in cdm.MODELS:
                commits[m] = git_repo(d / m, {"bench/bench.py": SOURCE, "README.md": m})
            argv = []
            for m in cdm.MODELS:
                rows = [{**r, "prov": prov_of(m, commits)} for r in LEDGERS[m]]
                (d / f"{m}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
                argv += ["--repo", f"{m}={d / m}", "--ledger", f"{m}={d / f'{m}.jsonl'}"]
            best = [{**c, "harness": prov_of(c["model"], commits)["harness"]} for c in BEST]
            (d / "doc.md").write_text("## The comparison\n\n" + HEAD + "".join(
                "| " + " | ".join(c.values()) + " |\n" for c in best) + "\n<!-- end of comparison -->\n")
            r = subprocess.run([sys.executable, str(d / "dm" / "scripts" / "check-default-model.py"),
                                "--doc", str(d / "doc.md"), *argv], capture_output=True, text=True)
            return r.returncode, r.stdout + r.stderr, commits

    def test_each_row_is_read_in_its_harness_repo(self):
        """Inkling's rows from its own old harness, Qwen4's from deep-mountain's: both found, so the rows hold."""
        code, out, _ = self.run_check(lambda m, c: {"harness": c["inkling"]} if m == "inkling"
                                      else {"harness": c["deep-mountain"], "harness_repo": "deep-mountain"})
        self.assertEqual((code, out), (0, "ok   default-model comparison: 2 row(s) hold against the ledgers\n"))

    def test_a_commit_is_not_looked_for_in_the_other_repo(self):
        """A deep-mountain commit in a row that does not say so is looked for in the model repo, and not found there;
        a model repo's commit marked deep-mountain is looked for in deep-mountain, and not found either."""
        for prov_of, model in ((lambda m, c: {"harness": c["deep-mountain"]}, "inkling"),
                               (lambda m, c: {"harness": c[m], "harness_repo": "deep-mountain"}, "qwen4")):
            code, out, commits = self.run_check(prov_of)
            self.assertEqual(code, 1, out)
            self.assertIn(f"{model} best thinkdef_chars_med: no THINKDEF and PREFILL_CHARS in bench/bench.py at "
                          f"{prov_of(model, commits)['harness']}", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
