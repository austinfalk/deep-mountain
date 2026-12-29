#!/usr/bin/env python3
"""Tests for the merged harness, bench.py, and its helpers (corpus.py, probe.py): settings and noise checks, configs
against production, step checks, drafter log parsing, effort words, gate verdicts, the keep rule and compare, the
instrument and KLD numerics, kvmem, the GPU lock, and serve() against a stand-in server (macOS only). Each test
reads an Inkling-like or a Qwen4-like model repo, a fixture built below in a temporary folder. No real server, no
GPU, no network, standard library only; the GPU lock, the key file and every results folder are temporary.

  python3 bench/test_bench.py

The root suite checks the noise rows in each registered recipe. From a recipe directory it checks that recipe.
Set BENCH_EVIDENCE to the second saved Inkling window with logs/, gates-*.jsonl and ledger.jsonl beside the earlier
ledger to replay the parser and noise tests. Those tests use the historical calibration fixture in this file.
"""
import ast, contextlib, copy, functools, inspect, io, itertools, json, math, os, re, shutil, signal, socket
import statistics, subprocess, sys, tempfile, textwrap, time, unittest, unittest.mock, urllib.error, urllib.request
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Minutes of CPU: not beside a GPU window's scored rows, run directly or by check.sh (scripts/gpu-free.sh). Before
# BENCH_LOCK_HELD is popped below, so a window's own run of the suite still starts.
if __name__ == "__main__" and subprocess.run(["sh", str(HERE.parent / "scripts" / "gpu-free.sh")]).returncode:
    sys.exit(1)
sys.path.insert(0, str(HERE))
os.environ.pop("DEEP_MOUNTAIN_REPO", None)  # Keep the caller's override out of fixtures.
os.environ.pop("BENCH_MLX_PY", None)  # else every fixture's MLX python would be the caller's
os.environ.pop("BENCH_LOCK_HELD", None)  # else every lock test would run as inside a window
TMP = tempfile.TemporaryDirectory()
os.environ["BENCH_OUT"] = str(Path(TMP.name) / "results")
import bench as b  # noqa: E402
import corpus  # noqa: E402

# Remember the selected recipe before any test points the harness at a fixture.
REAL_REPO, REAL_KLD_PY = b.REPO, b.KLD_PY
# A test's servers are its own stand-ins, so a process running MLX beside it, a window's server included, is not the
# test's to wait for: quiet() sees none. test_gpu_sharers_are_mlx_processes_outside_the_harness reads the real one.
REAL_GPU_SHARERS, b.gpu_sharers = b.gpu_sharers, lambda: []
REAL_OFFLINE, b.require_service_offline = b.require_service_offline, lambda: None  # the stand-ins never consult the machine's launchd jobs
# The machine's GPU lock and key file, as bench.py names them, and the stand-ins every test uses: a test never takes
# the real lock or reads the real key. A bench.py these tests start runs with HOME here (bench_cli), so its own
# ~/.mlx-serve and key file are under this folder too.
MACHINE_LOCK, MACHINE_KEYFILE = b.LOCK, b.KEYFILE
REAL_TOK = b.Tok
EVIDENCE = os.environ.get("BENCH_EVIDENCE")
FAKE_KEY = "sk-" + "test-only"
b.LOCK = Path(TMP.name) / "lock" / "window.lock"
b.KEYFILE = Path(TMP.name) / "api-key"
b.KEYFILE.write_text(FAKE_KEY + "\n")
HOME = Path(TMP.name) / "home"
HOME.mkdir()


# ---------------------------------------------------------------- fixture builders

WL = {"greedy": "minimal", "t1": "minimal", "edit": "minimal", "think": "medium", "thinkdef": None, "conc": "minimal",
      "prefill": None, "follow": "minimal", "depth": "minimal"}


def inkling_settings():
    """An Inkling-like model's settings: DFlash, no effort list, legacy rows at `none`, its own text bars."""
    return {"model": "inkling", "port": 8001, "bin": "~/builds/26.12.2-a/mlx-serve", "pack": "~/models/Pack-8bit",
            "src": "~/src", "reference": None, "python": {"mlxlm": None, "tokenizer": "~/venv/bin/python", "mlx": None},
            "panel": {"name": "ink-1", "efforts": dict(WL),
                      "legacy": {"name": "ink-1", "panel_effort": "none", "efforts": dict(WL)},
                      "edits": {"commit": None, "files": [["scripts/lib.sh", "stop_job", "halt_job"]]},
                      "corpus": {"gate": {"from": "repo", "commit": "754d87d", "files": ["README.md"]},
                                 "grow": {"commit": "2fe9be8"},
                                 "kld": {"commit": "2fe9be8", "patches": {"commit": "7f56c5d", "files": ["p.patch"]}}}},
            "efforts": None,
            "gates": {"bounds_provisional": False, "graded": ["none", "medium"], "followtools": "medium",
                      "needle": {"effort": None, "reply": 4096, "tokens_per_target": 1.13}},
            "drafter": "dflash", "kv_theory": None,
            "text_bar": {"greedy": [0.35, 0.01], "t1": [0.68, 0.01], "edit": [2.19, 0.56], "think": [0.66, 0.01],
                         "thinkdef": [1.07, 0.26]},
            "text_bar_one": None, "judge_qualified": None}


def inkling_noise():
    """Two series: the low-effort metrics keyed to a release, the `minimal` effort and a harness; the rest wider."""
    low = {m: 0.02 for m in sorted(b.AT_PANEL_EFFORT)} | {"plain_step_ms": 0.01}
    rest = {m: 0.03 for m, _ in b.METRICS if m not in low}
    return {"source": "fixture", "series": [
        {"key": {"model": ["Pack-8bit"], "release": ["26.12.2"], "effort": ["minimal"], "harness": ["h1"],
                 "harness_also": ["h2"]},
         "noise": low, "windows": ["w1", "w2"], "source": "fixture", "confound": None},
        {"key": {"model": ["Pack-8bit"]}, "noise": rest, "windows": ["w1", "w2"], "source": "fixture", "confound": None}]}


def qwen4_settings():
    """A Qwen4-like model's settings: MTP, a closed effort list, legacy rows as a dict, one-run text bars."""
    q = {"greedy": "none", "t1": "none", "edit": "none", "think": "low", "thinkdef": None, "conc": "none",
         "prefill": None, "follow": "none", "depth": "none"}
    s = inkling_settings()
    s.update(model="qwen4", port=8002, drafter="mtp", efforts=["none", "low", "high", "xhigh"],
             kv_theory={"bf16": 21120, "kv8": 11520},
             text_bar={"greedy": [0.7, 0.3], "t1": [1.25, 0.3], "edit": [2.85, 1.2], "think": [1.1, 0.3],
                       "thinkdef": [1.6, 0.6]},
             text_bar_one={"greedy": [0.75, 0.35], "t1": [1.6, 0.5], "edit": [5.25, 1.5], "think": [1.5, 0.3],
                           "thinkdef": [2.3, 0.75]},
             judge_qualified=["medium", "0" * 64])
    s["panel"] = {**s["panel"], "name": "qwen4-1", "efforts": q,
                  "legacy": {"name": "qwen4-1", "panel_effort": dict(q), "efforts": dict(q)},
                  "corpus": {"gate": {"from": "src", "commit": None, "files": ["README.md"]}, "grow": {"commit": None},
                             "kld": {"commit": None, "patches": None}}}
    s["gates"] = {"bounds_provisional": True, "graded": ["none", "low"], "followtools": "high",
                  "needle": {"effort": "none", "reply": 1024, "tokens_per_target": 0.957}}
    return s


def qwen4_noise():
    """One series from one window, with a confound: it judges nothing."""
    label = "conc=none depth=none edit=none follow=none greedy=none prefill=default t1=none think=low thinkdef=default"
    return {"source": "fixture", "series": [
        {"key": {"model": ["Pack-8bit"], "build": ["26.12.1-stock"], "effort": [label], "harness": ["h1"]},
         "noise": {m: 0.02 for m, _ in b.METRICS}, "windows": ["w1b"], "source": "fixture",
         "confound": "a download ran beside its runs"}]}


def model_repo(settings, noise, launch=None, engine="c05df81c58d671a718e067b63ebba7e2d2f86f6d"):
    """A model repo in a new temporary folder: recipe.json, bench/settings.json, bench/noise.json, a control config
    and the edit workload's file."""
    root = Path(tempfile.mkdtemp(dir=TMP.name))
    (root / "bench" / "configs").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts" / "lib.sh").write_text("stop_job() { :; }\n")
    recipe = {"engine": {"commit": engine},
              "launch": launch or {"args": {"--ctx-size": "262144", "--log-file": "off", "--warmup-full": None},
                                   "env": {"MLX_MAX_OPS_PER_BUFFER": "100"}},
              "bench": {"series": "fixture", "noise": "bench/noise.json", "settings": "bench/settings.json"}}
    recipe["launch_sha256"] = b.launch_sha256(recipe)
    (root / "recipe.json").write_text(json.dumps(recipe))
    (root / "bench" / "settings.json").write_text(json.dumps(settings))
    (root / "bench" / "noise.json").write_text(json.dumps(noise))
    (root / "bench" / "configs" / "control.json").write_text("{}")
    return root


def requests(base, reasoning=0, n=300):
    return [{"decode": round(base * (1 + 0.01 * k), 2), "chars_s": round(base * 3, 1), "n": n, "gen_s": n / base,
             "reasoning_chars": reasoning} for k in range(6)]


def make_row(name, t, scale=1.0, effort="absent", build="26.12.2-a", pack="Pack-8bit", harness="h1", release="26.12.2",
             sha="a" * 64, panel=None, think_reasoning=0):
    """A ledger row as run() writes it, with every metric `scale` times a base; `absent` leaves panel_effort out."""
    r = {"name": name, "t": t, "flags": [], "env0": {"load1": 0.5},
         "cfg": {"argv": [f"~/builds/{build}/mlx-serve", "--model", f"~/models/{pack}", "--port", "8001"], "env": {}},
         "prov": {"bin_sha256": sha, "engine": release, "harness": harness, "harness_dirty": False}}
    if effort != "absent":
        r["panel_effort"] = effort
    if panel:
        r["panel"] = panel
    for w in ("greedy", "t1", "edit", "think", "thinkdef"):
        r[w] = requests(60 * scale, think_reasoning if w == "think" else 0)
    r.update({m: round(60 * scale, 2) for m, _ in b.METRICS if m not in ("startup_s",) and not m.startswith("follow")})
    r.update({f"follow_{k}_s": round(0.3 / scale, 3) for k in ("p3k", "p10k", "p30k")}, startup_s=20.0)
    r["server"] = {"plain_step_ms": 19.4, "spec": {"drafted_per_round": 2.5, "copy_per_round": 3.0,
                                                    "plain_share": 0.2}}
    return r


def instrument_check(out, build, sha="a" * 64, legacy=False):
    """A complete instrument file for build in out, with a capture file it points at; legacy: marked by hand to cover
    rows that record no sha256."""
    (out / "instrument").mkdir(parents=True, exist_ok=True)
    (out / "cap.json").write_text("{}")
    (out / "instrument" / f"{build}.json").write_text(json.dumps({
        "engine": build, "bin_sha256": sha, "t": "2026-12-08 00:00:00",
        "kld": {"aa": {"short": 0.0, "long": 0.0}, "band": {"short": 1e-4, "long": 2e-4}, "chunk": 128,
                "captures": {"a": {"short": "cap.json", "long": "cap.json"}}},
        "ppl": {"a": {"short": 1.5, "long": 1.6}, "chunk": {"short": 1.5, "long": 1.6}},
        "greedy_repeat": {"identical": 6, "runs": 2, "prompts": 6}} | ({"legacy": True} if legacy else {})))


def use(settings, noise, rows=(), **kw):
    """Point bench at a fresh fixture repo and a fresh results folder holding rows as its ledger."""
    repo = model_repo(settings, noise, **kw)
    os.environ["BENCH_OUT"] = str(repo / "results")
    b.use(repo)
    b.OUT.mkdir(parents=True)
    b.LEDGER.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return repo


def figure(m):
    """The noise figure of metric m in the one fixture series that holds it."""
    return next(e["noise"][m] for e in b.NOISE_SERIES if m in e["noise"])


def key_of(m):
    """The key of the one fixture series that holds metric m."""
    return next(e["key"] for e in b.NOISE_SERIES if m in e["noise"])


def run_compare(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        b.compare(list(args))
    return out.getvalue()


def line_of(text, metric):
    return next(l for l in text.splitlines() if l.split()[:1] == [metric])


def child_env(**env):
    """The environment of a bench.py these tests start: no model repo or results home of the caller's, and HOME in
    the test's folder, so the lock and the key file it names are this run's."""
    e = {k: v for k, v in os.environ.items()
         if k not in ("DEEP_MOUNTAIN_REPO", "BENCH_OUT", "BENCH_LOCK_HELD", "BENCH_CPU_SLOT")}
    return {**e, "HOME": str(HOME), **env}


def bench_cli(*args, env=None, cwd=None):
    return subprocess.run([sys.executable, str(HERE / "bench.py"), *args], capture_output=True, text=True,
                          env=child_env(**(env or {})), cwd=cwd or TMP.name)


def repo_env(repo=None):
    """bench_cli's environment for the fixture model repo bench last used, and its results home."""
    return {"DEEP_MOUNTAIN_REPO": str(repo or b.REPO), "BENCH_OUT": str(b.OUT)}


def rows(text):
    return [json.loads(l) for l in text.strip().splitlines()]


def printed(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(list(args))
    return out.getvalue()


def bench_check(*args):
    """`bench.py check ARGS` in this process: its exit code, what it printed, and what it said on stderr or exit."""
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            b.check(list(args))
        except SystemExit as e:
            code = 1
            err.write(str(e.code) + "\n")
    return code, out.getvalue(), err.getvalue()


def patch(test, obj=None, **attrs):
    """Set attributes of obj (bench by default) for one test, and restore them after it."""
    obj = obj or b
    saved = {k: getattr(obj, k) for k in attrs}
    test.addCleanup(lambda: [setattr(obj, k, v) for k, v in saved.items()])
    for k, v in attrs.items():
        setattr(obj, k, v)


def quiet(test):
    """Send what one test prints (emit's rows, log lines) to a buffer it returns."""
    buf = io.StringIO()
    cm = contextlib.redirect_stdout(buf)
    cm.__enter__()
    test.addCleanup(cm.__exit__, None, None, None)
    return buf


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit_all(repo, message):
    """Commit every file in repo (git init first if need be); the new commit's sha."""
    if not (Path(repo) / ".git").exists():
        git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class FakeTok:
    """The pack's tokenizer, stood in for: a word is a token."""
    def count(self, s):
        return len(s.split())

    def close(self):
        pass


class Clock:
    """time, with every wait cut to 50 ms."""
    monotonic, strftime, time = time.monotonic, time.strftime, time.time
    sleep = staticmethod(lambda s: time.sleep(min(s, 0.05)))


# ---------------------------------------------------------------- drafter boots, as the servers log them

# An Inkling 2 Mini boot (settings drafter "dflash"), cut from a server log: the drafter loads and --warmup-full
# times its rounds.
DFLASH_BOOT_OK = """\
mlx-serve 26.11.4-dev-final5 (MLX 0.32.5)
[args] drafter: <none>
[preflight] drafter ~0.49 GB at ~/.mlx-serve/models/local/pack-df2/drafter
[inkling2-dflash2] loaded ~/.mlx-serve/models/local/pack-df2/drafter: layers=5 block=8 tree_w1=8 window=2048 bits=8
[plugin] inkling2: the drafter at ~/.mlx-serve/models/local/pack-df2/drafter needs the plugin's trunk_weight and layer capture: served without it
Warmup complete (2335 ms).
  spec=dspark (stochastic; inkling2_loop native draft stages, block=8)
[rounds] plain step 19.4 ms; a round by its drafts: copied 21.0/35.1; drafted 27.4/41.6
Model ready (loaded on inference thread).
Hot prefix cache: ENABLED (capacity=32, mem-cap=9200.1 MB) [hybrid: SSM checkpoints]
  [spec-stats] mode=dspark attempts=1 accepts=0 avg_per_round=0.00 stage_rounds=1 copy_rounds=0 copy_drafted=0 copy_accepted=0 group_rounds=0
  [spec-stats] dspark rounds: plain_ticks=0 plain_ms=19.37 acc=0.90 acc_pos= rows_hist=1:1
  [spec-stats] mode=dspark attempts=87 accepts=219 avg_per_round=2.52 stage_rounds=87 copy_rounds=0 copy_drafted=0 copy_accepted=0 group_rounds=0
  [spec-stats] dspark rounds: plain_ticks=72 plain_ms=19.37 acc=0.88 acc_pos=0.82/0.80 rows_hist=1:9,8:34
"""
# A void window's boot: the drafter's folder is found, but it never loads and no round is timed.
DFLASH_BOOT_NODRAFT = """\
mlx-serve 26.11.4-dev-namp4s3 (MLX 0.32.5)
[args] drafter: <none>
[preflight] drafter ~0.49 GB at ~/.mlx-serve/models/local/pack-df2/drafter
[plugin] inkling2: the drafter at ~/.mlx-serve/models/local/pack-df2/drafter needs the plugin's trunk_weight and layer capture: served without it
Warmup complete (1105 ms).
Model ready (loaded on inference thread).
Hot prefix cache: ENABLED (capacity=32, mem-cap=16384.0 MB) [hybrid: SSM checkpoints]
"""
# A Qwen4 boot (settings drafter "mtp"), in mlx-serve 26.12.1's log formats: the pack's MTP head loads, then three
# requests draft with it. The last one turns MTP off for poor acceptance.
SPEC = ("  [spec-stats] mode=mtp attempts={} accepts={} avg_per_round=0.00 per_draft_pct=0.0% depth=3 drafted={} "
        "ext_rounds=0 partial_rounds=0 runtime_disabled={} reason={} adaptive=mtp serial_cell=24.10 sync_ms=0.41 "
        "round_ms=31.20 two_ms_tok=15.60 one_ms_tok=24.10 verdict_round=0 trials=0 width_trials=0 "
        "table=<2k:w1:24.10/12,w3:31.20/40 table_drops=t0/c0/b0/i0 serial_drops=t0/c0/b0 depth_policy=accept "
        "lookup={}\n  [spec-stats] lazy=0/0\n")
MTP_BOOT_OK = ("mlx-serve 26.12.1-stock (MLX 0.33.1)\n"
               "[qwen4] MTP head loaded (1 hyper-connected QSA+MoE layer; drafts armed by --mtp)\n"
               "[qwen4] MTP draft rerank: coarse lm_head 4-bit (243 MB, 512 ms) + exact top-32 rescoring\n"
               "Warmup complete (2210 ms).\n"
               "Model ready (loaded on inference thread).\n"
               "Hot prefix cache: ENABLED (capacity=32, mem-cap=9200.1 MB) [hybrid: SSM checkpoints]\n"
               "  mtp=enabled (streaming, depth=3)\n" + SPEC.format(1, 0, 3, "false", "none", "0/0/0") +
               "  mtp=enabled (streaming, depth=3)\n" + SPEC.format(80, 150, 242, "false", "none", "6/48/40") +
               "  [spec-stats] lookup_table=<2k:k8:20.10/6\n"
               "  mtp=enabled (streaming, depth=3)\n" + SPEC.format(20, 10, 60, "true", "acceptance", "0/0/0"))
# A pack with no MTP head: nothing drafts.
MTP_BOOT_NOHEAD = ("mlx-serve 26.12.1-stock (MLX 0.33.1)\n"
                   "Warmup complete (2210 ms).\n"
                   "Model ready (loaded on inference thread).\n"
                   "Hot prefix cache: ENABLED (capacity=32, mem-cap=9200.1 MB)\n")
# The head loads, but the requests do not draft with it, as under --no-mtp.
MTP_BOOT_NOMTP = MTP_BOOT_NOHEAD.replace("\nWarmup", "\n[qwen4] MTP head loaded (1 hyper-connected QSA+MoE layer; "
                                         "drafts armed by --mtp)\nWarmup")


# ---------------------------------------------------------------- a stand-in for upstream's tests/inkling2_kld.py

# collect builds its request as upstream's does and writes what it was given; compare logs its files beside them,
# refuses two captures of different tokens as upstream's does, and fails on a pack named `bad`. kl is upstream's
# KL(ref || cand) over two top-K dicts, except for a position cap() wrote, whose KLD against any reference it holds.
FAKE_KLD = r"""
import json, math, statistics, sys, urllib.request
from pathlib import Path


def kl(ref, cand):
    if not ref or not cand:
        return None
    if "k" in cand:
        return cand["k"]
    p = {k: math.exp(v) for k, v in ref.items()}
    q = {k: math.exp(cand[k]) for k in ref}
    return sum(p[k] * math.log(p[k] / q[k]) for k in p)


def main():
    if sys.argv[1] == "compare":
        with open(Path(sys.argv[3]).parent / "compared.log", "a") as f:
            f.write(" ".join(Path(a).name for a in sys.argv[2:]) + "\n")
        a, b = (json.loads(Path(x).read_text()) for x in sys.argv[2:4])
        if [d["tokens"] for d in a["docs"]] != [d["tokens"] for d in b["docs"]]:
            sys.exit("the two captures do not score the same text in the same tokens")
        ks = [kl(x["top"][i], y["top"][i]) for x, y in zip(a["docs"], b["docs"]) for i in range(1, len(x["tokens"]))]
        nll = lambda c: statistics.fmean(-v for d in c["docs"] for v in d["logprob"][1:])
        print(f"mean KLD {statistics.fmean(ks):.4f} +/- 0.0001   median 0.0000   top-1 agreement 99.6%   "
              f"ppl release {math.exp(nll(a)):.3f} pack {math.exp(nll(b)):.3f}   ({len(ks)} positions)")
        sys.exit(Path(sys.argv[3]).name.startswith("bad."))
    req = urllib.request.Request("http://x/v1/completions", b"{}", {"content-type": "application/json"})
    out = sys.argv[sys.argv.index("--out") + 1]
    if "--chars" in sys.argv and Path(out).name.startswith("bad."):
        raise SystemExit("collect failed")
    Path(out).write_text(json.dumps({"argv": sys.argv[1:], "headers": dict(req.header_items())}))


if __name__ == "__main__":
    main()
"""


def cap(k=0.0012, ppl=8.2):
    """A capture of one scored position whose KLD against any reference is k, at perplexity ppl."""
    return json.dumps({"docs": [{"tokens": [0, 1], "top": [{}, {"k": k, "t": -9.0}], "logprob": [0, -math.log(ppl)]}]})


def capture(ps, lp=-0.7):
    """A KLD capture of one document: a two-token top-K at each position, and each token's own logprob."""
    top = lambda p: {"x": math.log(p), "y": math.log(1 - p)}
    return {"docs": [{"file": "d0", "tokens": ["s"] + ["t"] * len(ps), "top": [{}] + [top(p) for p in ps],
                      "logprob": [None] + [lp] * len(ps)}]}


def with_collector(settings):
    """settings whose mlx-serve source tree (settings src) holds the stand-in collector, in a new folder."""
    src = Path(tempfile.mkdtemp(dir=TMP.name)) / "src"
    (src / "tests").mkdir(parents=True)
    (src / "tests" / "inkling2_kld.py").write_text(FAKE_KLD)
    return {**settings, "src": str(src)}


# ---------------------------------------------------------------- instrument checks

# Inkling's form: A/A 0, a band of 0.004 and a perplexity shift of 0.5%, captures under instrument/.
BOTH = lambda v: {"short": v, "long": v}
CAPS = {"a": {"short": "instrument/a.short.json", "long": "instrument/a.long.json"}}


def inkling_instrument(build, sha="a" * 64, **kld):
    return {"engine": build, "bin_sha256": sha, "t": "2026-12-07 10:00:00",
            "kld": {"aa": BOTH(0.0), "band": BOTH(0.004), "chunk": 128, "captures": CAPS, **kld},
            "ppl": {"a": BOTH(math.exp(0.7)), "chunk": BOTH(math.exp(0.7) * 1.005)},
            "greedy_repeat": {"config": "ctl", "runs": 2, "prompts": 6, "identical": 6, "differ": []}}


def write_inkling_instrument(folder, build, sha="a" * 64, ps=(0.5,), legacy=False, **kld):
    """inkling_instrument for build in folder, with the A captures it names; legacy: marked by hand to cover rows
    that record no sha256."""
    (Path(folder) / "instrument").mkdir(parents=True, exist_ok=True)
    for c in CAPS["a"].values():
        (Path(folder) / c).write_text(json.dumps(capture(list(ps))))
    (Path(folder) / "instrument" / f"{build}.json").write_text(json.dumps(
        inkling_instrument(build, sha, **kld) | ({"legacy": True} if legacy else {})))


# Qwen4's form: A/A 0, a band of 0.015 with a perplexity shift of 8.2 to 8.22 (0.24%), captures under kld/.
INSTRUMENT_FILE = {"engine": "26.12.1-stock", "bin_sha256": "abc", "t": "-", "harness": "h",
                   "kld": {"aa": {"short": 0.0, "long": 0.0}, "band": {"short": 0.015, "long": 0.015}, "chunk": 128,
                           "captures": {arm: {p: f"kld/{n}.{p}.json" for p in ("short", "long")}
                                        for arm, n in (("a", "aa1"), ("b", "aa2"), ("chunk", "c128"))},
                           "builds_recorded": True},
                   "ppl": {"a": {"short": 8.2, "long": 8.2}, "chunk": {"short": 8.22, "long": 8.22}},
                   "greedy_repeat": {"config": "nomtp", "runs": 3, "prompts": 6, "identical": 6, "differ": []}}


def write_instrument(out, name="26.12.1-stock", **change):
    """A complete Qwen4-form instrument file under out for build `name`, with the A capture it names."""
    (Path(out) / "instrument").mkdir(parents=True, exist_ok=True)
    (Path(out) / "kld").mkdir(parents=True, exist_ok=True)
    for part in ("short", "long"):
        (Path(out) / "kld" / f"aa1.{part}.json").write_text(cap())
    (Path(out) / "instrument" / f"{name}.json").write_text(json.dumps(INSTRUMENT_FILE | change))


# ---------------------------------------------------------------- tests

class NoModelRepo(unittest.TestCase):
    def test_imports_without_one(self):
        e = {k: v for k, v in os.environ.items() if k not in ("DEEP_MOUNTAIN_REPO", "BENCH_OUT")}
        got = subprocess.run([sys.executable, "-c", "import bench; print(bench.REPO, bench.OUT, bench.PROBLEMS)"],
                             capture_output=True, text=True, cwd=TMP.name, env={**e, "PYTHONPATH": str(HERE)})
        self.assertEqual(got.stdout.strip(), "None None []", got.stderr)
        for args in (["where"], ["compare", "a", "vs", "b"], ["check"]):
            r = bench_cli(*args)
            self.assertEqual((r.returncode, r.stderr.strip()), (1, b.NO_REPO), args)

    def test_results_home(self):
        self.assertEqual(b.results_home("x", env={"BENCH_OUT": "/tmp/o"}), Path("/tmp/o"))
        self.assertEqual(b.results_home("x", env={}), Path("~/.deep-mountain/bench/x").expanduser())
        self.assertEqual(b.old_home("x"), Path("~/.mlx-serve/bench/x").expanduser())
        self.assertIsNone(b.results_home(None, env={}))

    def test_shared_constants_stay_plain_assignments(self):
        """check-default-model reads THINKDEF and PREFILL_CHARS from bench/bench.py by AST."""
        tree = ast.parse((HERE / "bench.py").read_text())
        top = {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
        self.assertLessEqual({"THINKDEF", "PREFILL_CHARS", "GREEDY", "THINK", "KLD_LONG", "REFUSE", "ODD"}, top)

    def test_low_effort_metrics_are_inklings(self):
        self.assertEqual(b.AT_PANEL_EFFORT, {
            "greedy_med", "t1_med", "t1_tot", "edit_chars_med", "c2_aggregate", "c4_aggregate", "follow_p3k_s",
            "follow_p10k_s", "follow_p30k_s", "depth_0", "depth_1", "drafted_per_round", "copy_per_round",
            "plain_share"})

    def test_run_records_each_field_disturbed_reads_before_it_judges(self):
        """disturbed() reads a run's void flags from its row, so run() records each field it reads first: one left
        unrecorded reads as quiet and voids nothing. cpu_other is the sampler's. (run() needs a server, so this reads
        its source, as the test below does.)"""
        tree = ast.parse(textwrap.dedent(inspect.getsource(b.run)))
        sets = {ast.unparse(t.slice): (n.lineno, ast.unparse(n.value)) for n in ast.walk(tree)
                if isinstance(n, ast.Assign) for t in n.targets
                if isinstance(t, ast.Subscript) and ast.unparse(t.value) == "res"}
        call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "disturbed")
        self.assertEqual(ast.unparse(call), "disturbed(e0, res, cfg)")
        for field in ("env1", "io_mbs", "gpu_faults", "cpu_other", "gpu_shared"):
            self.assertLess(sets[repr(field)][0], call.lineno, field)
        self.assertEqual(sets["'cpu_other'"][1], "mem.cpu_result()")

    def test_run_scans_gpu_reports_from_its_wall_clock_start(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(b.run)))
        call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "gpu_faults")
        sets = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == call.args[0].id for t in n.targets)]
        self.assertEqual([ast.unparse(v) for v in sets], ["time.time()"])


class Settings(unittest.TestCase):
    def test_both_fixtures_are_well_formed(self):
        for s, n in ((inkling_settings(), inkling_noise()), (qwen4_settings(), qwen4_noise())):
            use(s, n)
            self.assertEqual(b.PROBLEMS, [])
            r = bench_cli("check", env={"DEEP_MOUNTAIN_REPO": str(b.REPO), "BENCH_OUT": str(b.OUT)})
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_bad_settings_and_noise_fail_check(self):
        s = inkling_settings()
        s["colour"] = "red"
        s["port"] = "8001"
        s["panel"]["efforts"]["think"] = 3
        s["gates"]["followtools"] = "medium"
        s["efforts"] = ["none", "low"]
        n = inkling_noise()
        n["series"][0]["key"]["build"] = "26.12.2-a"  # not a list
        repo = use(s, n)
        want = ["settings.json: unknown key 'colour'", "settings.json.port must be an integer",
                "settings.json.panel.efforts.think must be a string", "noise.json.series[0].key.build must be a list"]
        for w in want:
            self.assertTrue(any(w in p for p in b.PROBLEMS), (w, b.PROBLEMS))
        r = bench_cli("check", env={"DEEP_MOUNTAIN_REPO": str(repo), "BENCH_OUT": str(b.OUT)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown key 'colour'", r.stderr)
        self.assertNotEqual(bench_cli("compare", "a", "vs", "b", env={"DEEP_MOUNTAIN_REPO": str(repo)}).returncode, 0)
        s = inkling_settings()
        s["efforts"] = ["none", "low"]
        n = inkling_noise()
        n["series"][1]["noise"]["greedy_med"] = 0.1  # in series 0 too
        use(s, n)
        self.assertTrue(any("effort 'minimal' is not one of efforts" in p for p in b.PROBLEMS), b.PROBLEMS)
        self.assertTrue(any("series[1]: holds greedy_med as series 0 does" in p for p in b.PROBLEMS), b.PROBLEMS)
        s = qwen4_settings()
        s["efforts"] = ["low", "high", "xhigh"]  # no "none", which the harness sends itself
        s["panel"]["efforts"] = {w: "low" if e else e for w, e in s["panel"]["efforts"].items()}
        s["gates"].update(graded=["low", "high"], needle={**s["gates"]["needle"], "effort": "low"})
        use(s, qwen4_noise())
        self.assertEqual(b.PROBLEMS, ["bench/settings.json.efforts must hold 'none', which the harness's unscored and "
                                      "long-context requests send"])

    def test_watch_is_optional_and_checked(self):
        s = inkling_settings()
        s["watch"] = {"match": "fix|m1", "commits": {"o/r": "de6fddb2671458a8818fb4ae3b4862e08b4ad9d0"},
                      "releases": ["o/splash"]}
        use(s, inkling_noise())
        self.assertEqual(b.PROBLEMS, [])
        s["watch"] = {"match": "(", "hf": {"o/r": "main"}, "colour": 1}
        use(s, inkling_noise())
        for w in ("settings.json.watch: unknown key 'colour'",):
            self.assertIn(w, " | ".join(b.PROBLEMS))
        del s["watch"]["colour"]
        use(s, inkling_noise())
        self.assertIn("commit 'main' is not a hex commit", " | ".join(b.PROBLEMS))
        self.assertIn("watch.match is not a regex", " | ".join(b.PROBLEMS))

    def test_reference_stream_is_optional_and_needs_a_reference(self):
        """kldref streams the reference a layer at a time only where settings say so, and only a reference it has."""
        s = qwen4_settings()
        use(s, qwen4_noise())
        self.assertEqual((b.PROBLEMS, b.REFERENCE_STREAM), ([], False))
        s.update(reference="~/ref", reference_stream=True)
        use(s, qwen4_noise())
        self.assertEqual((b.PROBLEMS, b.REFERENCE_STREAM), ([], True))
        s["reference"] = None
        use(s, qwen4_noise())
        self.assertEqual(b.PROBLEMS, ["bench/settings.json.reference_stream: no reference to stream"])
        s["reference_stream"] = "yes"
        use(s, qwen4_noise())
        self.assertIn("bench/settings.json.reference_stream must be true or false", " | ".join(b.PROBLEMS))

    def test_where_prints_the_results_home(self):
        """`where` prints the results home alone on stdout; a model repo named by DEEP_MOUNTAIN_REPO is named on
        stderr, so a run never reads another repo than it seems to without saying so."""
        repo = model_repo(inkling_settings(), inkling_noise())
        r = bench_cli("where", env={"DEEP_MOUNTAIN_REPO": str(repo), "BENCH_OUT": "/tmp/somewhere"})
        self.assertEqual(r.stdout.strip(), "/tmp/somewhere")
        self.assertEqual(r.stderr, f"model repo {repo.resolve()} (DEEP_MOUNTAIN_REPO)\n")


class Production(unittest.TestCase):
    def test_argv_from_settings_and_recipe(self):
        repo = use(inkling_settings(), inkling_noise())
        cfg = b.load(repo / "bench" / "configs" / "control.json")
        ex = os.path.expanduser
        self.assertEqual(cfg["argv"], [ex("~/builds/26.12.2-a/mlx-serve"), "--model", ex("~/models/Pack-8bit"),
                                       "--host", "127.0.0.1", "--port", "8001", "--api-key-env", "MLX_SERVE_API_KEY",
                                       "--api-key-strict", "--ctx-size", "262144", "--log-file", "off",
                                       "--warmup-full"])
        self.assertEqual(cfg["env_all"], {"MLX_MAX_OPS_PER_BUFFER": "100"})

    def test_drafting_false_swaps_the_mtp_flag(self):
        repo = use(qwen4_settings(), qwen4_noise())
        (repo / "bench" / "configs" / "nomtp.json").write_text(json.dumps({"drafting": False, "set": {"--x": "1"}}))
        argv = b.load(repo / "bench" / "configs" / "nomtp.json")["argv"]
        self.assertIn("--no-mtp", argv)
        self.assertEqual(argv[argv.index("--x") + 1], "1")

    def test_drafter_registry(self):
        use(inkling_settings(), inkling_noise())
        ok = "[inkling2-dflash2] loaded x: layers=5\n[rounds] plain step 19.4 ms; a round\n"
        self.assertEqual(b.drafting_problems(ok, ["--warmup-full"]), [])
        self.assertEqual(len(b.drafting_problems("Model ready.\n", ["--warmup-full"])), 2)
        use(qwen4_settings(), qwen4_noise())
        self.assertEqual(b.drafting_problems("[qwen4] MTP head loaded x\n  mtp=enabled (streaming, depth=2)\n"), [])
        self.assertIn("no MTP head", b.drafting_problems("Model ready.\n")[0])
        self.assertEqual(b.server_stats("[spec-stats] mode=mtp attempts=4 drafted=8 accepts=6\n")["spec"]["rounds"], 4)


class InklingCompare(unittest.TestCase):
    def rows(self):
        ctrl = [make_row("control", f"2026-12-06 10:0{i}:00", 1.0 + 0.002 * i, effort="minimal") for i in range(3)]
        cand = [make_row("cand", f"2026-12-06 11:0{i}:00", 1.0 + 0.002 * i, effort="minimal") for i in range(3)]
        legacy = [make_row("old", f"2026-11-29 10:0{i}:00", 1.0, harness=None) for i in range(3)]
        return ctrl, cand, legacy

    def test_in_series_arms_get_a_verdict(self):
        ctrl, cand, _ = self.rows()
        use(inkling_settings(), inkling_noise(), ctrl + cand)
        instrument_check(b.OUT, "26.12.2-a")
        out = run_compare("control", "vs", "cand")
        self.assertNotIn("NOISE OUT OF SERIES", out)
        self.assertIn("instrument 26.12.2-a (2026-12-08 00:00:00)", out)
        self.assertRegex(out.splitlines()[-1], r"^VERDICT (NEUTRAL|KEEP|REJECT|TRADE|CONFIRM)")

    def test_no_instrument_check_no_verdict(self):
        ctrl, cand, _ = self.rows()
        use(inkling_settings(), inkling_noise(), ctrl + cand)
        out = run_compare("control", "vs", "cand")
        self.assertIn("no verdict: no instrument check for 26.12.2-a", out)
        self.assertEqual(out.splitlines()[-1], "VERDICT NONE: a build has no instrument check")

    def test_legacy_rows_at_another_effort_leave_the_low_effort_metrics_out(self):
        ctrl, _, legacy = self.rows()
        for r in legacy:
            del r["prov"]  # from before prov: no sha256, so the instrument check is the folder's alone
        use(inkling_settings(), inkling_noise(), legacy + ctrl)
        instrument_check(b.OUT, "26.12.2-a", legacy=True)
        out = run_compare("old", "vs", "control")
        self.assertIn("panel at minimal: control 2026-12-06 10:00:00", out)
        self.assertIn("panel at none: old 2026-11-29 10:00:00", out)
        self.assertIn("mlx-serve 26.12.1 (#1400): their metrics are left out", out)
        self.assertIn("not comparable: the arms asked it at different efforts", line_of(out, "greedy_med"))
        self.assertIn("(legacy: no sha256)", out)
        self.assertIn("NOISE OUT OF SERIES: old: engine unknown, not 26.12.2", line_of(out, "plain_step_ms"))

    def test_a_new_panel_does_not_relabel_old_rows(self):
        """Old rows read through settings.panel.legacy, which never changes with the panel: after panel.name and
        panel.efforts change, a row with no panel, a row with a word and a row with none keep the panel and the
        per-workload efforts they ran, and their noise series; a new row (a dict) reads as it recorded."""
        word = make_row("word", "2026-12-01 10:00:00", effort="minimal")
        bare = make_row("bare", "2026-11-20 10:00:00")
        new = make_row("new", "2026-12-08 10:00:00", effort=dict(WL), panel="ink-1")
        use(inkling_settings(), inkling_noise())
        before = [(b.panel_of(r), b.row_efforts(r), b.series(r), b.outside_series(r, b.NOISE_SERIES[0]["key"]))
                  for r in (word, bare, new)]
        s = inkling_settings()
        s["panel"]["name"] = "ink-2"
        s["panel"]["efforts"] = {**WL, "think": "high", "thinkdef": "low", "prefill": "minimal"}
        use(s, inkling_noise())
        after = [(b.panel_of(r), b.row_efforts(r), b.series(r), b.outside_series(r, b.NOISE_SERIES[0]["key"]))
                 for r in (word, bare, new)]
        self.assertEqual(before, after)
        self.assertEqual(b.row_efforts(word)["think"], "medium")
        self.assertEqual(b.row_efforts(bare)["greedy"], "none")
        self.assertEqual(b.panel_of(bare), "ink-1")
        self.assertEqual(b.panel_of(make_row("x", "2026-12-08 10:00:00", panel="ink-2")), "ink-2")

    def test_effort_keys_match_by_expansion(self):
        use(inkling_settings(), inkling_noise())
        key = b.NOISE_SERIES[0]["key"]
        self.assertIsNone(b.outside_series(make_row("new", "2026-12-08 10:00:00", effort=dict(WL)), key))
        self.assertIsNone(b.outside_series(make_row("old", "2026-12-08 10:00:00", effort="minimal"), key))
        self.assertEqual(b.outside_series(make_row("o", "2026-12-08 10:00:00"), key), "panel effort none, not minimal")
        other = dict(WL, think="high")
        self.assertEqual(b.outside_series(make_row("n", "2026-12-08 10:00:00", effort=other), key),
                         "panel effort conc=minimal depth=minimal edit=minimal follow=minimal greedy=minimal "
                         "prefill=default t1=minimal think=high thinkdef=default, not minimal")
        self.assertEqual(b.outside_series(make_row("h", "2026-12-08 10:00:00", effort="minimal", harness="h2"), key),
                         None)
        self.assertEqual(b.outside_series(make_row("p", "2026-12-08 10:00:00", pack="Other"), key),
                         "pack Other, not Pack-8bit")

    def test_different_panels_never_compare(self):
        ctrl, cand, _ = self.rows()
        for r in cand:
            r["panel"] = "ink-2"
        use(inkling_settings(), inkling_noise(), ctrl + cand)
        instrument_check(b.OUT, "26.12.2-a")
        out = run_compare("control", "vs", "cand")
        self.assertIn("the arms ran different panels (ink-1, ink-2): no metric compares", out)
        self.assertRegex(out.splitlines()[-1], r"^VERDICT NONE: all \d+ metrics left out, above$")

    def test_noise_prints_an_entry_over_inferred_windows(self):
        rows = [make_row("control", t, 1.0 + 0.003 * i, effort="minimal") for i, t in enumerate(
            ["2026-12-05 23:47:00", "2026-12-06 00:20:00", "2026-12-06 14:13:00", "2026-12-06 14:50:00"])]
        use(inkling_settings(), inkling_noise(), rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            b.noise(["control"])
        entry = json.loads(next(l for l in out.getvalue().splitlines() if l.startswith("{")))
        self.assertEqual(entry["windows"], ["2026-12-05T23:47", "2026-12-06T14:13"])
        self.assertEqual(entry["key"]["effort"], ["minimal"])
        self.assertIn("greedy_med", entry["noise"])


def own_noise(a=0.01, c=0.05, **keys):
    """Two series that hold every metric, one a pack: Pack-A's at noise a, Pack-C's at c."""
    entry = lambda pack, cv: {"key": {"model": [pack], **keys}, "noise": {m: cv for m, _ in b.METRICS},
                              "windows": ["w1", "w2"], "source": "fixture", "confound": None}
    return {"source": "fixture", "series": [entry("Pack-A", a), entry("Pack-C", c)]}


class OwnNoise(unittest.TestCase):
    """Each arm is judged against the noise measured on its own setup: several series may hold one metric when no
    row can lie inside two of their keys, and a row is judged by the one whose key holds it."""
    def arms(self, ctrl="Pack-A", cand="Pack-C"):
        return ([make_row("ctl", f"2026-12-09 10:0{i}:00", 1.0 + 0.001 * i, pack=ctrl) for i in range(3)],
                [make_row("cand", f"2026-12-09 11:0{i}:00", 1.0 + 0.001 * i, pack=cand) for i in range(3)])

    def test_series_share_a_metric_only_with_disjoint_keys(self):
        """Keys apart in a dimension both name may hold one metric; keys a row could lie inside both may not: one
        that leaves the dimension out, one launch in two flag orders, or keys apart only in effort."""
        self.assertEqual(b.noise_problems(own_noise()), [])
        launch = lambda l: {**own_noise(), "series": [{**e, "key": {"launch": [l[i]]}}
                                                      for i, e in enumerate(own_noise()["series"])]}
        self.assertEqual(b.noise_problems(launch(["--ctx-size 262144", "--ctx-size 131072"])), [])
        errs = b.noise_problems(launch(["--kv-quant 8 --ctx-size 262144", "--ctx-size 262144 --kv-quant 8"]))
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("series[1]: holds greedy_med", errs[0])
        wide = own_noise()
        del wide["series"][1]["key"]["model"]
        self.assertIn("a row can lie inside both keys", b.noise_problems(wide)[0])
        effort = own_noise()
        for e, label in zip(effort["series"], ("minimal", "none")):
            e["key"] = {"effort": [label]}
        self.assertEqual(len(b.noise_problems(effort)), 1)

    def test_each_arm_is_judged_against_its_own_series(self):
        """Arms of two packs take two figures: the MDE is Z sqrt(a^2/n1 + c^2/n2), 5.9% at 3 v 3 for 1% and 5%,
        and the runs a 3% change needs, Z^2 (a^2 + c^2) / 3%^2, are 12; one arm alone keeps one figure."""
        ctrl, cand = self.arms()
        use(inkling_settings(), own_noise(), ctrl + cand)
        self.assertEqual(b.PROBLEMS, [])
        noise, skip = b.arm_noise((ctrl, cand))
        self.assertEqual((noise["greedy_med"], skip), ([0.01, 0.05], {}))
        line = next(l for l in b.keep_rule(ctrl, cand)[0] if l.startswith("greedy_med "))
        self.assertIn("MDE 5.9% at 3 v 3; 3% needs 12 an arm", line)
        mech = next(l for l in b.keep_rule(ctrl, cand, ["plain_step_ms"])[0] if l.startswith("plain_step_ms "))
        self.assertIn("noise 1.0% control, 5.0% candidate", mech)
        self.assertEqual(b.arm_noise((ctrl, ctrl))[0]["greedy_med"], [0.01, 0.01])
        instrument_check(b.OUT, "26.12.2-a")
        out = run_compare("ctl", "vs", "cand")
        self.assertNotIn("NOISE", out)
        self.assertIn("MDE 5.9% at 3 v 3", line_of(out, "greedy_med"))

    def test_a_row_outside_every_series_inside_two_or_an_arm_across_two_judges_nothing(self):
        ctrl, cand = self.arms()
        other = [make_row("other", "2026-12-09 12:00:00", pack="Pack-X")]
        use(inkling_settings(), own_noise(), ctrl + cand + other)
        why = b.arm_noise((ctrl, other))[1]["greedy_med"]
        self.assertEqual(why, "NOISE OUT OF SERIES: other: pack Pack-X, not Pack-A and pack Pack-X, not Pack-C")
        self.assertEqual(b.arm_noise((ctrl + cand, ctrl))[1]["greedy_med"],
                         "NOISE SPLIT: the control arm's rows lie in series 0 and 1")
        b.NOISE_SERIES[1]["key"] = {}  # overlapping keys, which noise_problems keeps out of a noise file
        self.assertEqual(b.arm_noise((ctrl, cand))[1]["greedy_med"],
                         "NOISE IN TWO SERIES: ctl: series 0 and 1")
        self.assertEqual(b.judging(ctrl[0])["greedy_med"][0], None)
        b.NOISE_SERIES[1]["key"] = {"model": ["Pack-C"]}
        refused = own_noise()
        refused["series"][1]["windows"] = ["w1"]
        use(inkling_settings(), refused, ctrl + cand)
        self.assertEqual(b.arm_noise((ctrl, cand))[1]["greedy_med"],
                         "series 1: NOISE comes from 1 window (w1); it needs 2 or more")
        self.assertNotIn("greedy_med", b.arm_noise((ctrl, ctrl))[1])  # Pack-A's own series judges it
        alone = own_noise()
        del alone["series"][1]
        alone["series"][0]["windows"] = ["w1"]
        use(inkling_settings(), alone, ctrl + cand)  # no row inside the one series: its refusal still shows
        self.assertEqual(b.arm_noise((cand, cand))[1]["greedy_med"],
                         "NOISE comes from 1 window (w1); it needs 2 or more; NOISE OUT OF SERIES: cand: pack Pack-C,"
                         " not Pack-A")
        use(inkling_settings(), own_noise(), ctrl + cand)
        noise, skip = b.arm_noise((ctrl, []))  # an arm with no run still sizes the runs, from the other's figure
        self.assertEqual(noise["greedy_med"], [0.01, None])
        self.assertIsNone(b.mde(noise["greedy_med"], 3, 0))
        self.assertEqual(b.runs_for(noise["greedy_med"], 0.03), b.runs_for([0.01, 0.01], 0.03))

    def test_a_metric_flat_in_its_own_series_is_judged_against_the_loss_bar(self):
        """A metric that read one value in every run of a series is listed in its flat, and compare judges it on that
        series' rows against the loss bar, at a figure of 0 for that arm, and counts no gain on it, as the README
        says. Before, any other series that held the metric made each such row NOISE OUT OF SERIES."""
        ctrl, cand = self.arms()
        noise = own_noise()
        del noise["series"][1]["noise"]["p10k_med"]
        noise["series"][1]["flat"] = ["p10k_med"]
        for r in cand:
            r["p10k_med"] = 55.0
        use(inkling_settings(), noise, ctrl + cand)
        self.assertEqual(b.PROBLEMS, [])
        figures, skip = b.arm_noise((ctrl, cand))
        self.assertEqual((figures["p10k_med"], skip), ([0.01, 0.0], {}))
        self.assertEqual(b.judging(cand[0])["p10k_med"], (b.NOISE_SERIES[1], []))
        line = line_of("\n".join(b.keep_rule(ctrl, cand, ["p10k_med"])[0]), "p10k_med")
        self.assertRegex(line, r"^p10k_med +LOSS ")
        self.assertIn("the candidate read one value in every run of its series, so no gain counts; MDE 1.2%", line)
        instrument_check(b.OUT, "26.12.2-a")
        out = run_compare("ctl", "vs", "cand")
        self.assertNotIn("NOISE", out)
        self.assertRegex(line_of(out, "p10k_med"), r"^p10k_med +LOSS ")
        for r in cand:
            r["p10k_med"] = 70.0
        lines, verdict = b.keep_rule(ctrl, cand, ["p10k_med"])
        self.assertRegex(line_of("\n".join(lines), "p10k_med"), r"^p10k_med +- ")
        self.assertEqual(verdict, "NEUTRAL")
        both = own_noise()
        for e in both["series"]:
            del e["noise"]["p10k_med"]
            e["flat"] = ["p10k_med"]
        use(inkling_settings(), both, ctrl + cand)
        lines, verdict = b.keep_rule(ctrl, cand, ["p10k_med"])
        self.assertIn("the control and the candidate read one value in every run", line_of("\n".join(lines), "p10k_med"))
        self.assertEqual(verdict, "NEUTRAL")
        # A mechanism metric too: a target that moved well past its MDE counts no gain where an arm read it flat.
        noise = own_noise()
        del noise["series"][1]["noise"]["plain_step_ms"]
        noise["series"][1]["flat"] = ["plain_step_ms"]
        use(inkling_settings(), noise, ctrl + cand)
        for r in cand:
            r["server"] = {**r["server"], "plain_step_ms": 15.0}
        lines, _ = b.keep_rule(ctrl, cand, ["plain_step_ms"])
        self.assertRegex(line_of("\n".join(lines), "plain_step_ms"), r"^plain_step_ms +- ")
        use(inkling_settings(), own_noise(c=0.0001), ctrl + cand)
        lines, _ = b.keep_rule(ctrl, cand, ["plain_step_ms"])
        self.assertRegex(line_of("\n".join(lines), "plain_step_ms"), r"^plain_step_ms +GAIN ")  # held by a noise

    def test_a_flat_metric_is_held_as_a_noise_is(self):
        """flat lists metrics the harness scores, none of which has a noise in the same entry, and two series that
        hold one metric, flat or not, still need keys no row can share."""
        self.assertEqual(b.noise_problems({**own_noise(), "series": [{**own_noise()["series"][0], "flat": []}]}), [])
        bad = own_noise()
        bad["series"][0]["flat"] = ["greedy_med", "nope"]
        errs = b.noise_problems(bad)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("flat[1] must be one of", errs[0])
        bad["series"][0]["flat"] = ["greedy_med"]
        self.assertIn("flat.greedy_med: the series holds a noise for it", b.noise_problems(bad)[0])
        wide = own_noise()
        del wide["series"][1]["key"]["model"]
        wide["series"][1]["noise"], wide["series"][1]["flat"] = {}, ["greedy_med"]
        errs = b.noise_problems(wide)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("series[1]: holds greedy_med as series 0 does, and a row can lie inside both keys", errs[0])

    def test_manifest_names_the_series_of_the_arms_own_pack(self):
        ctrl, cand = self.arms()
        use(inkling_settings(), own_noise())
        self.assertEqual(b.judging(ctrl[0])["greedy_med"], (b.NOISE_SERIES[0], []))
        self.assertEqual(b.judging(cand[0])["greedy_med"], (b.NOISE_SERIES[1], []))
        entry, why = b.judging(make_row("x", "-", pack="Pack-X"))["greedy_med"]
        self.assertEqual((entry, why), (None, ["outside each series that holds it: pack Pack-X, not Pack-A; "
                                               "pack Pack-X, not Pack-C"]))
        out = printed(b.plan, "3%", "greedy")
        self.assertIn("greedy_med          1.0%", out)
        self.assertRegex(out, r"greedy_med +5.0% +23 .*series 1")

    def test_a_run_of_fewer_workloads_is_another_setup(self):
        """A prefill-only run times prefill first, a full panel after its decode workloads: the two pool no noise
        and lie in different series, so a series measured over full panels judges no prefill-only row."""
        full = [make_row("full", f"2026-12-09 10:0{i}:00", 1.0 + 0.002 * i) for i in range(3)]
        part = [{**r, "name": "pf", "cfg": {**r["cfg"], "workloads": ["prefill", "follow"]}}
                for r in (make_row("pf", f"2026-12-09 11:0{i}:00", 0.6 + 0.001 * i) for i in range(3))]
        use(inkling_settings(), inkling_noise(), full + part)
        self.assertLess(b.noise_of(full + part)["p3k_med"][0], 0.01)  # pooled as one setup it read 0.23
        self.assertEqual((b.series(full[0])["workloads"], b.series(part[0])["workloads"]), ("all", "prefill follow"))
        self.assertEqual(b.outside_series(part[0], {"workloads": ["all"]}), "workloads prefill follow, not all")
        self.assertIsNone(b.outside_series({**full[0], "cfg": {**full[0]["cfg"], "workloads": list(b.WORKLOADS)}},
                                           {"workloads": ["all"]}))
        bad = own_noise(workloads=["follow prefill"])
        self.assertIn("is not a label workloads_of writes", b.noise_problems(bad)[0])
        self.assertEqual(b.noise_problems(own_noise(workloads=["prefill follow"])), [])

    def test_a_switch_and_its_target_are_part_of_the_setup(self):
        """A panel after a switch times a pack its process just reloaded: a run of the same launch with no switch,
        or with another, is another setup, which pools no noise with it and lies in no series keyed to it."""
        plain = [make_row("s", f"2026-12-09 10:0{i}:00", 1.0 + 0.002 * i) for i in range(3)]
        switched = [{**r, "cfg": {**r["cfg"], "request_model": "o/P", "switch": "o/Q"}} for r in plain]
        use(inkling_settings(), inkling_noise(), plain + switched)
        self.assertNotEqual(b.setup(plain[0]), b.setup(switched[0]))
        self.assertEqual((b.series(plain[0])["switch"], b.series(switched[0])["switch"]), ("none", "o/Q"))
        self.assertEqual(b.outside_series(plain[0], {"switch": ["o/Q"]}), "switch none, not o/Q")
        self.assertIsNone(b.outside_series(switched[0], {"switch": ["o/Q"]}))
        self.assertTrue(b.keys_disjoint({"switch": ["o/Q"]}, {"switch": ["none"]}))
        self.assertIn("switch none", " ".join(b.arm_notes((plain[:1] + switched[:1], plain))))

    def test_a_launch_names_the_home_folder_as_tilde(self):
        """A launch under the home folder (--model-dir) reads from `~` in a row's launch, so a key that holds it names
        no user and matches the row the config writes."""
        r = make_row("s", "2026-12-09 10:00:00")
        home = str(Path.home())
        r["cfg"]["argv"] = r["cfg"]["argv"] + ["--model-dir", home + "/.mlx-serve/models"]
        self.assertIn("--model-dir ~/.mlx-serve/models", b.launch_of(r))
        self.assertNotIn(home, b.launch_of(r))
        self.assertEqual(b.tilde(home + "x/y"), home + "x/y")  # a folder that only starts with the name stays

    def test_noise_is_one_setups(self):
        """`noise` prints a series only from one setup's rows: pooled, a figure would judge each setup's arm by the
        other's runs, and its windows would count the selection's, not the setup's."""
        full = [make_row("full", f"2026-12-0{d} 10:0{i}:00", 1.0 + 0.002 * i) for d in (8, 9) for i in range(2)]
        part = [{**r, "name": "pf", "cfg": {**r["cfg"], "workloads": ["prefill", "follow"]}} for r in
                (make_row("pf", f"2026-12-0{d} 11:0{i}:00", 0.6 + 0.001 * i) for d in (8, 9) for i in range(2))]
        use(inkling_settings(), inkling_noise(), full + part)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            b.noise(["full", "pf"])
        self.assertIn("the rows hold 2 setups", str(e.exception))
        self.assertIn('"workloads": ["all"]', printed(b.noise, "full"))

    def test_arms_of_different_workloads_compare_nothing(self):
        """A prefill-only arm against a full panel times prefill at another point of its run: no metric compares."""
        ctrl = [make_row("ctl", f"2026-12-09 10:0{i}:00", 1.0 + 0.001 * i) for i in range(3)]
        cand = [{**r, "cfg": {**r["cfg"], "workloads": ["prefill", "follow"]}}
                for r in (make_row("cand", f"2026-12-09 11:0{i}:00", 1.0 + 0.001 * i) for i in range(3))]
        nine = [{**r, "name": "nine", "cfg": {**r["cfg"], "workloads": list(reversed(b.WORKLOADS))}} for r in ctrl]
        use(inkling_settings(), inkling_noise(), ctrl + cand + nine)
        out = printed(b.compare, "ctl", "vs", "cand")
        self.assertIn("the arms ran different workloads (all; prefill follow)", out)
        self.assertIn("greedy_med         -      not comparable: the arms ran different workloads", out)
        self.assertNotIn("different workloads", printed(b.compare, "ctl", "vs", "nine"))  # all nine, reordered

    def test_a_config_names_the_pack_it_switches_from(self):
        """request_model and switch are config keys; a switch needs a request_model, and a request_model names the
        config's own pack, as mlx-serve lists it."""
        use(inkling_settings(), inkling_noise())
        d = Path(tempfile.mkdtemp(dir=TMP.name))
        def check(cfg):
            (d / "c.json").write_text(json.dumps(cfg))
            return b.check_config(d / "c.json")
        shared = {"model": "~/m/local/P-8bit", "set": {"--model-dir": "~/m"}}
        self.assertEqual(check({**shared, "request_model": "local/P-8bit", "switch": "o/Q"}), [])
        self.assertEqual(check({"model": "~/m/local/P-8bit", "request_model": "P-8bit"}), [])  # no --model-dir
        self.assertEqual(check({"model": "~/m/P-8bit", "set": {"--model-dir": "~/m"}, "request_model": "P-8bit"}), [])
        self.assertIn("switch needs request_model", check({**shared, "switch": "o/Q"})[0])
        self.assertIn("is not the id mlx-serve lists", check({**shared, "request_model": "o/Q"})[0])
        # a same-named folder of another org is listed too: the panel would time it while the row says P-8bit
        self.assertIn("is not the id mlx-serve lists", check({**shared, "request_model": "elsewhere/P-8bit"})[0])
        self.assertIn("is not the id mlx-serve lists",
                      check({**shared, "set": {"--model-dir": "~/m", "--model": "~/m/o/Q"},
                             "request_model": "local/P-8bit"})[0])  # set's --model wins in load()
        self.assertIn("nothing would switch", check({"model": "~/m/P", "request_model": "P", "switch": "P"})[0])
        self.assertIn("workloads lists none", check({"workloads": []})[0])
        use(inkling_settings(), inkling_noise(), launch={"args": {"--model-dir": "~/m"}, "env": {}})
        self.assertEqual(check({"model": "~/m/local/P-8bit", "request_model": "local/P-8bit"}), [])  # the recipe's
        self.assertIn("is not the id mlx-serve lists", check({"model": "~/m/local/P-8bit", "request_model": "P-8bit"})[0])


class Qwen4Compare(unittest.TestCase):
    def test_a_refused_series_skips_each_of_its_metrics(self):
        ctrl = [make_row("control", f"2026-12-05 10:0{i}:00", build="26.12.1-stock") for i in range(2)]
        cand = [make_row("cand", f"2026-12-05 11:0{i}:00", build="26.12.1-stock") for i in range(2)]
        use(qwen4_settings(), qwen4_noise(), ctrl + cand)
        instrument_check(b.OUT, "26.12.1-stock")
        out = run_compare("control", "vs", "cand")
        self.assertIn("NOISE comes from 1 window (w1b); it needs 2 or more; NOISE is confounded: a download ran "
                      "beside its runs", line_of(out, "greedy_med"))
        self.assertRegex(out.splitlines()[-1], r"^VERDICT NONE: all \d+ metrics left out, above$")
        plan = io.StringIO()
        with contextlib.redirect_stdout(plan):
            b.plan(["3%"])
        self.assertTrue(plan.getvalue().startswith("compare will give no verdict: NOISE comes from 1 window"))

    def test_one_run_arms_use_the_one_run_text_bars(self):
        noise = qwen4_noise()
        noise["series"][0].update(windows=["w1", "w2"], confound=None)
        ctrl = [make_row("control", "2026-12-05 10:00:00", build="26.12.1-stock", think_reasoning=1000)]
        cand = [make_row("cand", "2026-12-05 11:00:00", build="26.12.1-stock", think_reasoning=2400)]
        use(qwen4_settings(), noise, ctrl + cand)
        self.assertEqual(b.different_text(ctrl, cand), {})  # 2.4x is within the one-run bar, 1.5 over
        cand[0]["think"] = requests(60, 2600)
        self.assertIn("think", b.different_text(ctrl, cand))
        b.LEDGER.write_text("".join(json.dumps(r) + "\n" for r in ctrl + cand))
        out = run_compare("control", "vs", "cand")
        self.assertIn("DIFFERENT TEXT: think's median reasoning_chars 2600 candidate vs 1000 control",
                      line_of(out, "think_med"))

    def test_an_effort_that_differs_leaves_its_workload_out(self):
        noise = qwen4_noise()
        noise["series"][0].update(windows=["w1", "w2"], confound=None)
        noise["series"][0]["key"].pop("effort")
        q = qwen4_settings()["panel"]["efforts"]
        ctrl = [make_row("control", f"2026-12-05 10:0{i}:00", build="26.12.1-stock") for i in range(2)]
        cand = [make_row("cand", f"2026-12-05 11:0{i}:00", build="26.12.1-stock", effort=dict(q, think="high"))
                for i in range(2)]
        use(qwen4_settings(), noise, ctrl + cand)
        out = run_compare("control", "vs", "cand")
        self.assertIn("not comparable: the arms asked it at different efforts", line_of(out, "think_med"))
        self.assertNotIn("not comparable", line_of(out, "greedy_med"))
        self.assertNotIn("panel at", out)


class Logs(unittest.TestCase):
    """A boot's log, read for the model's drafter (settings drafter): DFlash's for Inkling, the MTP head's for Qwen4."""
    def dflash(self):
        use(inkling_settings(), inkling_noise())

    def mtp(self):
        use(qwen4_settings(), qwen4_noise())

    def test_timestamps_and_request_ids_preserve_drafting_and_measurements(self):
        for setup, boot in ((self.dflash, DFLASH_BOOT_OK), (self.mtp, MTP_BOOT_OK)):
            setup()
            for prefix in ("01:02:03.004 INFO  ", "23:59:59.999 INFO  #72 "):
                text = "".join(prefix + line for line in boot.splitlines(True))
                with self.subTest(drafter=setup.__name__, prefix=prefix):
                    self.assertEqual(b.drafting_problems(text, ["--warmup-full"]), [])
                    self.assertEqual(b.server_stats(text), b.server_stats(boot))

    def test_echoes_and_malformed_prefixes_are_not_measurements(self):
        for setup, boot in ((self.dflash, DFLASH_BOOT_OK), (self.mtp, MTP_BOOT_OK)):
            setup()
            for prefix in ("  > ", "01:02:03.004 DEBUG #5   > ", "01:02:03.004 INFO  #x ", "01:02:03x004 INFO  "):
                text = "".join(prefix + line for line in boot.splitlines(True))
                with self.subTest(drafter=setup.__name__, prefix=prefix):
                    self.assertEqual(b.drafting_problems(text, ["--warmup-full"]),
                                     b.drafting_problems("", ["--warmup-full"]))
                    self.assertEqual(b.server_stats(text), b.server_stats(""))

    def test_timestamped_warmup_is_counted_only_in_its_own_switch_leg(self):
        first = "[qwen4] ngram table warm: done, 19.1 GB in 8.2 s\n"
        start = "09:34:00.129 INFO  #5 [qwen4] ngram table warm: started, 20.3 GB in the background\n"
        end = "09:34:07.529 INFO  [qwen4] ngram table warm: done, 20.3 GB in 7.4 s, 20.3 GB resident\n"
        text = first + start + end
        self.assertIsNone(b.WARM_START_RE.search(text, 0, len(first)))
        at = b.WARM_START_RE.search(text, len(first)).start()
        self.assertEqual(at, len(first))
        self.assertIsNone(b.WARM_DONE_RE.search(first + start, at))
        self.assertEqual(b.WARM_DONE_RE.search(text, at).groups(), ("20.3", "7.4"))

    def test_dflash_drafting_on(self):
        self.dflash()
        self.assertEqual(b.drafting_problems(DFLASH_BOOT_OK, ["--warmup-full"]), [])

    def test_dflash_no_drafter_fails(self):
        self.dflash()
        p = b.drafting_problems(DFLASH_BOOT_NODRAFT, ["--warmup-full"])
        self.assertEqual(len(p), 2)
        self.assertIn("drafter did not load", p[0])
        self.assertIn("round timing", p[1])

    def test_dflash_rounds_only_with_warmup_full(self):
        """The round timing is asked for only when the argv has --warmup-full."""
        self.dflash()
        no_rounds = "\n".join(l for l in DFLASH_BOOT_OK.splitlines() if not l.startswith("[rounds]"))
        self.assertEqual(b.drafting_problems(no_rounds, []), [])
        self.assertEqual(len(b.drafting_problems(no_rounds, ["--warmup-full"])), 1)

    def test_dflash_server_stats(self):
        self.dflash()
        s = b.server_stats(DFLASH_BOOT_OK)
        self.assertEqual(s["plain_step_ms"], 19.4)
        self.assertEqual(s["hot_cache_mb"], 9200.1)
        self.assertEqual(s["spec"]["requests"], 2)
        self.assertEqual((s["spec"]["rounds"], s["spec"]["accepted"]), (88, 219))
        self.assertEqual(s["spec"]["accepted_per_round"], 2.49)
        self.assertEqual(s["spec"]["plain_ticks"], 72)
        self.assertEqual(s["spec"]["modes"], ["dspark"])
        self.assertEqual(b.scores({"server": s}), {"plain_step_ms": 19.4, "drafted_per_round": 2.489,
                                                   "plain_share": 0.45})

    def test_dflash_mechanism_without_rounds_line(self):
        """Without --warmup-full's [rounds] line, the plain step is the median of the requests' plain_ms."""
        self.dflash()
        no_rounds = "\n".join(l for l in DFLASH_BOOT_OK.splitlines() if not l.startswith("[rounds]"))
        self.assertEqual(b.scores({"server": b.server_stats(no_rounds)})["plain_step_ms"], 19.37)

    def test_mtp_drafting_on(self):
        self.mtp()
        self.assertEqual(b.drafting_problems(MTP_BOOT_OK), [])

    def test_mtp_no_head_fails(self):
        self.mtp()
        p = b.drafting_problems(MTP_BOOT_NOHEAD)
        self.assertEqual(len(p), 1)
        self.assertIn("loaded no MTP head", p[0])

    def test_mtp_head_without_drafting_fails(self):
        self.mtp()
        p = b.drafting_problems(MTP_BOOT_NOMTP)
        self.assertEqual(len(p), 1)
        self.assertIn("did not draft", p[0])

    def test_mtp_server_stats(self):
        """The requests' MTP lines summed: rounds, drafted and accepted tokens, the copy rounds from `lookup`, and
        the requests that turned MTP off. Neither the `lazy` nor the `lookup_table` line counts as a request."""
        self.mtp()
        s = b.server_stats(MTP_BOOT_OK)
        self.assertEqual(s["hot_cache_mb"], 9200.1)
        sp = s["spec"]
        self.assertEqual((sp["requests"], sp["rounds"], sp["drafted"], sp["accepted"]), (3, 101, 305, 160))
        self.assertEqual((sp["drafted_per_round"], sp["accept_rate"]), (1.584, 0.525))
        self.assertEqual((sp["copy_rounds"], sp["copy_accepted"], sp["copy_per_round"]), (6, 40, 6.667))
        self.assertEqual((sp["turned_off"], sp["off_reasons"]), (1, ["acceptance"]))
        self.assertEqual(b.scores({"server": s}), {"drafted_per_round": 1.584, "copy_per_round": 6.667})

    def test_mtp_no_drafting_no_mechanism(self):
        self.mtp()
        s = b.server_stats(MTP_BOOT_NOMTP)
        self.assertEqual((s["spec"]["requests"], s["spec"]["drafted_per_round"]), (0, None))
        self.assertEqual(b.scores({"server": s}), {})
        unlimited = MTP_BOOT_NOMTP.replace("mem-cap=9200.1 MB", "mem-cap=unlimited")
        self.assertIsNone(b.server_stats(unlimited)["hot_cache_mb"])

    def test_a_run_without_the_sampler_prints(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.show_one({"name": "x", "flags": [], "mem_peak": {"sampler": "off"}})
        self.assertIn("peak=off", out.getvalue())

    def test_memory_parsers(self):
        vm = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 342180.\n"
              "Pages wired down:                            1693418.\nPages occupied by compressor:   86499.\n")
        self.assertAlmostEqual(b.parse_vm_stat(vm), (1693418 + 86499) * 16384 / 2**30, places=2)
        self.assertEqual(b.parse_swapouts(vm + "Swapouts:                                    1171383.\n"), 1171383 / 64)
        self.assertEqual(b.parse_swap("vm.swapusage: total = 3072.00M  used = 2279.81M  free = 792.19M  (encrypted)"),
                         2.23)
        self.assertEqual(b.parse_footprint("zsh [56581]: 64-bit    Footprint: 1936 KB (16384 bytes per page)"), 0.0)
        self.assertEqual(b.parse_footprint("mlx-serve [1]: 64-bit    Footprint: 17 GB (16384 bytes per page)"), 17.0)
        self.assertEqual(b.parse_ioreg('"Alloc system memory"=28035940352,"In use system memory"=24794710016'), 23.09)
        self.assertIsNone(b.parse_ioreg(""))
        disks = ('"Statistics" = {"Operations (Write)"=0,"Bytes (Read)"=0,"Bytes (Write)"=0}\n'
                 '"Statistics" = {"Bytes (Read)"=17776174972928,"Errors (Write)"=0,"Bytes (Write)"=2916232654848}\n')
        self.assertEqual(b.disk_bytes(disks), 17776174972928 + 2916232654848)
        self.assertIsNone(b.disk_bytes(""))

    def test_disturbed(self):
        """Power, video, a backup, disk traffic over IO_MAX_MBS (50 MB/s), other processes' CPU over CPU_MAX_CORES
        and a GPU fault each void a run, read from what its row records: io_mbs, cpu_other, gpu_faults, env1."""
        quiet = {"ac": True, "video_cpu": 0.0, "backup_cpu": 0.0}
        cfg = {"argv": ["/b/x/mlx-serve"]}
        row = lambda **k: {"env1": quiet, "io_mbs": 12.0, "gpu_faults": [], "cpu_other": {"peak": 0.4}, **k}
        self.assertEqual(b.IO_MAX_MBS, 50.0)
        self.assertEqual(b.disturbed(quiet, row(), cfg), set())
        self.assertEqual(b.disturbed(quiet, row(io_mbs=None, cpu_other=None), cfg), set())
        self.assertEqual(b.disturbed(quiet, row(io_mbs=50.0), cfg), set())
        self.assertEqual(b.disturbed(quiet, row(env1={**quiet, "ac": False}, io_mbs=51.0, gpu_faults=["gpuEvent-x.ips"]),
                                     cfg), {"ON_BATTERY", "IO_BUSY", "GPU_FAULT"})
        self.assertEqual(b.disturbed(quiet, row(io_mbs=51.0), {"argv": ["/b/x/mlx-serve", "--prefix-cache-disk", "/d"]}),
                         set())
        self.assertEqual(b.disturbed({**quiet, "video_cpu": 6.0}, row(env1={**quiet, "backup_cpu": 21.0}), cfg),
                         {"VIDEO_ENCODING", "BACKUP_RUNNING"})
        self.assertEqual(b.disturbed(quiet, row(cpu_other={"peak": 1.6, "host_peak": 0.2}), cfg), {"CPU_BUSY"})
        self.assertEqual(b.disturbed(quiet, row(cpu_other={"peak": 0.4, "host_peak": 9.0}), cfg), set())
        self.assertEqual(b.disturbed(quiet, row(gpu_shared=[[812, "python3.12"]]), cfg), {"GPU_SHARED"})
        self.assertEqual(b.disturbed(quiet, row(gpu_shared=[]), cfg), set())
        self.assertIn("GPU_SHARED", b.VOID_FLAGS)

    def test_cpu_busy_counts_only_what_the_harness_did_not_start(self):
        """CPU_BUSY sums the CPU time of every process outside the harness between two `ps` reads. The harness is
        told by pid, its own and the server's and their children's, since a name cannot tell it: ps and top name a
        window's python `Python`, so matching "bench.py" never fired. A process that started between the reads
        counts all its time; a pid in both reads counts the difference even when its command reads otherwise, as a
        process may rewrite the argv[0] that `comm` shows; and one whose time fell is another process."""
        self.assertEqual([b.cpu_seconds(t) for t in ("0:01.50", "112:01.59", "1:02:03", "2-00:00:01")],
                         [1.5, 6721.59, 3723.0, 172801.0])
        before = b.parse_cpu_times("    1     0  44:53.00 /sbin/launchd\n  100     1   1:00.00 /bin/zsh\n"
                                   "  200   100   0:10.00 /usr/bin/python3\n  300   200   2:00.00 /x/builds/b/mlx-serve\n"
                                   "  400     1   0:05.00 /Applications/Rex Server.app/Contents/MacOS/rex\n"
                                   "  500     1   0:01.00 /usr/bin/clang\n  garbage\n")
        self.assertEqual(before[400], (1, 5.0, "/Applications/Rex Server.app/Contents/MacOS/rex"))
        after = {**before, 1: (0, 2694.0, "/sbin/launchd"), 100: (1, 61.0, "postgres: checkpointer"),
                 200: (100, 70.0, "/usr/bin/python3"),
                 300: (200, 300.0, "/x/builds/b/mlx-serve"), 310: (300, 9.0, "/x/builds/b/helper"),
                 400: (1, 7.5, "/Applications/Rex Server.app/Contents/MacOS/rex"), 500: (1, 0.5, "/bin/cat"),
                 600: (1, 30.0, "/usr/bin/clang")}
        harness = b.process_tree(after, {200})
        self.assertEqual(harness, {200, 300, 310})
        self.assertEqual(b.other_cpu(before, after, harness),
                         {"launchd": 1.0, "postgres: checkpointer": 1.0, "rex": 2.5, "cat": 0.5, "clang": 30.0})
        self.assertEqual(b.cpu_used({7: (1, 50.0, "a")}, {7: (1, 2.0, "b")}), {7: 2.0})  # a reused pid
        self.assertEqual(b.process_tree(after, {999}), {999})
        self.assertEqual(b.busiest([(5, 5.0)] * 12), 1.0)
        self.assertEqual(b.busiest([(5, 0.0)] * 12 + [(5, 10.0)] * 12 + [(5, 0.0)] * 12), 2.0)
        self.assertEqual(b.busiest([(5, 1.0), (5, 4.0)]), 0.5)  # under CPU_SPAN: the whole run's mean
        self.assertIsNone(b.busiest([]))
        self.assertEqual(b.CPU_MAX_CORES, 1.5)
        self.assertFalse(b.cpu_busy(None))
        self.assertFalse(b.cpu_busy({"peak": 1.5}))
        self.assertTrue(b.cpu_busy({"peak": 1.51}))

    def test_the_sampler_reads_other_processes_cpu_beside_memory(self):
        """A step's Sampler reads every process's CPU time each CPU_EVERY seconds and once more as it ends; the
        server PIDFILE names counts as the harness's own when the server is not this process's child (soak.py)."""
        self.assertIsNone(b.host_busy() if sys.platform != "darwin" else None)  # off macOS, no figure and no error
        reads = iter([
            "  10     1   0:00.00 /bin/zsh\n  20     1   0:00.00 /x/mlx-serve\n  30     1   0:00.00 /usr/bin/clang\n",
            "  10     1   0:00.00 /bin/zsh\n  20     1   9:00.00 /x/mlx-serve\n  30     1   1:30.00 /usr/bin/clang\n",
            "  10     1   0:00.00 /bin/zsh\n  20     1   9:30.00 /x/mlx-serve\n  30     1   1:30.00 /usr/bin/clang\n"])
        times, host = iter([100.0, 160.0, 220.0]), iter([1000.0, 1000.0 + 540 + 90 + 30, 1000.0 + 660 + 30 + 120])
        with tempfile.TemporaryDirectory() as t:
            patch(self, PIDFILE=Path(t) / "server.pid", sh=lambda *cmd: next(reads), host_busy=lambda: next(host),
                  time=type("T", (), {"monotonic": staticmethod(lambda: next(times))}))
            b.PIDFILE.write_text("20\n")
            s = b.Sampler(on=False)
            s.read_cpu()
            s.read_cpu(force=True)
            # The host spent 30 s more than ps saw outside the server: the kernel's, or a process too short to see.
            self.assertEqual(s.cpu_result(), {"mean": 1.5, "peak": 1.5, "host_mean": 2.0, "host_peak": 2.0,
                                              "seconds": 60, "top": [["clang", 90.0]]})
            self.assertEqual(s.cpu_section(), {"mean": 1.5, "peak": 1.5, "host_mean": 2.0, "host_peak": 2.0,
                                               "seconds": 60})
            self.assertIsNone(s.cpu_section())  # no read since
            s.read_cpu(force=True)
            self.assertEqual(s.cpu_section(), {"mean": 0.0, "peak": 0.0, "host_mean": 2.0, "host_peak": 2.0,
                                               "seconds": 60})
            self.assertEqual(s.cpu_result()["peak"], 1.5)
        self.assertIsNone(b.Sampler(on=False).cpu_result())
        self.assertIn("CPU_BUSY", b.VOID_FLAGS)

    def test_gpu_sharers_are_mlx_processes_outside_the_harness(self):
        """A process that maps MLX's library or kernels, or is an mlx-serve, runs MLX; the harness's own (this
        process, its server and what they started) and the system's Metal users, which map other .metallib files,
        do not count."""
        ps = ("  1     0   1:00.00 /sbin/launchd\n  50     1   0:10.00 /usr/bin/python3\n"
              "  60    50   9:00.00 /b/26.12.2-a/mlx-serve\n  70     1   0:30.00 /opt/py/bin/python3.12\n"
              "  80     1   2:00.00 /prod/mlx-serve\n  90     1   0:05.00 /Applications/Rex.app/Contents/MacOS/Rex\n"
              "  95    60   0:01.00 /b/26.12.2-a/helper\n")
        lsof = ("p60\nn/b/26.12.2-a/lib/libmlx.dylib\np70\nn/x/site-packages/mlx/lib/libmlx.dylib\n"
                "n/x/site-packages/mlx/lib/mlx.metallib\np90\nn/System/Library/Frameworks/CoreImage.framework/"
                "Versions/A/Resources/ci_stdlib.metallib\np95\nn/b/26.12.2-a/lib/mlx.metallib\n")
        patch(self, sh=lambda *cmd, **kw: {"ps": ps, "lsof": lsof}[cmd[0]], harness_roots=lambda: {50})
        self.assertEqual(REAL_GPU_SHARERS(), [[70, "python3.12"], [80, "mlx-serve"]])
        self.assertEqual(b.shared_names(REAL_GPU_SHARERS()), "python3.12 (pid 70), mlx-serve (pid 80)")
        for unread in ("ps", "lsof"):
            patch(self, sh=lambda *cmd, **kw: "" if cmd[0] == unread else {"ps": ps, "lsof": lsof}[cmd[0]])
            self.assertEqual(REAL_GPU_SHARERS(), None if unread == "ps" else [[80, "mlx-serve"]], unread)
        patch(self, sh=lambda *cmd, **kw: "" if cmd[0] == "lsof" else ps.replace("/prod/mlx-serve", "/prod/other"))
        self.assertIsNone(REAL_GPU_SHARERS())  # ps alone names no server: still unknown
        patch(self, gpu_sharers=REAL_GPU_SHARERS)
        with self.assertRaisesRegex(SystemExit, "cannot inspect GPU"):
            b.quiet()

    def test_quiet_waits_for_mlx_beside_it_then_refuses(self):
        """A step waits while another process runs MLX, as it waits for the load, and refuses after LOAD_WAIT_S."""
        class Ticks:
            t, strftime = 0.0, staticmethod(time.strftime)
            monotonic = classmethod(lambda c: c.t)
            sleep = classmethod(lambda c, s: setattr(c, "t", c.t + s))
        seen = iter([[[70, "python3.12"]]] * 2 + [[]])
        patch(self, time=Ticks, gpu_sharers=lambda: next(seen))
        patch(self, os=type("O", (), {"getloadavg": staticmethod(lambda: (0.5, 0.5, 0.5)), "environ": os.environ}))
        out = quiet(self)
        b.quiet()
        self.assertEqual(Ticks.t, 20)
        self.assertEqual(out.getvalue().count("GPU_SHARED: python3.12 (pid 70) runs MLX; waiting"), 1)
        patch(self, gpu_sharers=lambda: [[70, "python3.12"]])
        Ticks.t = 0.0
        with self.assertRaises(SystemExit) as e:
            b.quiet()
        self.assertIn("GPU_SHARED: python3.12 (pid 70) still ran MLX after 600 s; refusing", str(e.exception))

    def test_quiet_refuses_at_once_what_no_wait_ends(self):
        """Outside a window another mlx-serve, production's or a window's, will not end while a step waits, and
        another job's lock will not be given back: quiet() refuses both at once, as serve() does, rather than after
        LOAD_WAIT_S. In a window, which waited for every server to end, a new one is waited for."""
        sleeps = []
        patch(self, gpu_sharers=lambda: [[80, "mlx-serve"]], time=type("T", (), {
            "monotonic": staticmethod(lambda: len(sleeps) * 10.0), "strftime": staticmethod(time.strftime),
            "sleep": staticmethod(lambda s: sleeps.append(s))}))
        patch(self, os=type("O", (), {"getloadavg": staticmethod(lambda: (0.5, 0.5, 0.5)), "environ": {}}))
        with self.assertRaises(SystemExit) as e:
            b.quiet()
        self.assertEqual(str(e.exception), "mlx-serve already runs as pid 80: one server fits in memory, so this "
                                           "one does not start. Stop it, or run the step in a window")
        self.assertEqual(sleeps, [])
        quiet(self)
        patch(self, os=type("O", (), {"getloadavg": staticmethod(lambda: (0.5, 0.5, 0.5)),
                                      "environ": {"BENCH_LOCK_HELD": "1"}}))
        with self.assertRaises(SystemExit) as e:
            b.quiet()
        self.assertIn("GPU_SHARED: mlx-serve (pid 80) still ran MLX after 600 s", str(e.exception))
        self.assertEqual(len(sleeps), 61)
        b.LOCK.mkdir(parents=True)  # another job's: no marker of this checkout's
        self.addCleanup(b.LOCK.rmdir)
        patch(self, os=type("O", (), {"getloadavg": staticmethod(lambda: (0.5, 0.5, 0.5)), "environ": {}}))
        sleeps.clear()
        with self.assertRaises(SystemExit) as e:
            b.quiet()
        self.assertEqual(str(e.exception), b.held())
        self.assertEqual(sleeps, [])

    def test_a_failing_memory_read_does_not_stop_the_cpu_reads(self):
        s, got = b.Sampler(on=False), []

        def sample():  # vm_stat failing; the second time, the loop ends whatever happened
            if got.count("mem"):
                s.done.set()
            got.append("mem")
            return 1 / 0
        s.sample = sample
        s.read_cpu = lambda: (got.append("cpu"), s.done.set())
        s.done.wait = lambda t: None
        with contextlib.redirect_stdout(io.StringIO()) as out:
            s.loop()
        self.assertEqual(got, ["mem", "cpu"])
        self.assertIn("division by zero", out.getvalue())

    def test_disk_and_gpu_faults(self):
        """IO_BUSY reads every disk's bytes read and written; GPU_FAULT, gpuEvent reports newer than the run's start.
        Both void a row."""
        s = ('  | |   "Statistics" = {"Bytes (Read)"=1000,"Operations (Write)"=5,"Bytes (Write)"=200}\n'
             '  | |   "Statistics" = {"Bytes (Read)"=30,"Bytes (Write)"=0}\n')
        self.assertEqual(b.disk_bytes(s), 1230)
        self.assertIsNone(b.disk_bytes(""))
        self.assertEqual(b.io_rate(0, 30_000_000, 1.0), 30.0)
        self.assertIsNone(b.io_rate(None, 30_000_000, 1.0))  # a failed first read is no huge rate
        self.assertIsNone(b.io_rate(30_000_000, None, 1.0))
        self.assertIsNone(b.io_rate(30_000_000, 1_000, 1.0))  # an ejected disk image is no negative rate
        cfg = {"argv": ["/b/x/mlx-serve"]}
        self.assertFalse(b.io_busy(30.0, cfg))  # under the 50 MB/s bar (Qwen4's was 20)
        self.assertTrue(b.io_busy(51.0, cfg))
        self.assertFalse(b.io_busy(10.0, cfg))
        self.assertFalse(b.io_busy(None, cfg))
        self.assertFalse(b.io_busy(51.0, {"argv": ["/b/x/mlx-serve", "--prefix-cache-disk", "/c"]}))
        with tempfile.TemporaryDirectory() as t:
            patch(self, DIAG=Path(t))
            for name, age in (("gpuEvent-a.ips", 100), ("gpuEvent-b.ips", 0), ("other-c.ips", 0)):
                (Path(t) / name).write_text("")
                os.utime(Path(t) / name, (time.time() - age, time.time() - age))
            self.assertEqual(b.gpu_faults(time.time() - 50), ["gpuEvent-b.ips"])
            b.DIAG = Path(t) / "gone"
            self.assertEqual(b.gpu_faults(0), [])
        use(qwen4_settings(), qwen4_noise())
        for f in ("IO_BUSY", "GPU_FAULT"):
            self.assertEqual(b.void(make_row("c", "2026-12-05 10:00:00") | {"flags": [f]}), f)

    def test_gpu_faults_since(self):
        """Only gpuEvent reports written after the start count, and none at the start's own second: a report the
        run's own start could not have caused."""
        with tempfile.TemporaryDirectory() as t:
            patch(self, DIAG=Path(t))
            now = time.time()
            for name, age in (("gpuEvent-a-old.ips", 600), ("gpuEvent-b-new.ips", 0), ("other-new.ips", 0),
                              ("gpuEvent-c-at.ips", 60)):
                p = Path(t) / name
                p.write_text("{}")
                os.utime(p, (now - age,) * 2)
            self.assertEqual(b.gpu_faults(now - 60), ["gpuEvent-b-new.ips"])
            b.DIAG = Path(t) / "absent"
            self.assertEqual(b.gpu_faults(0), [])

    @unittest.skipUnless(os.environ.get("BENCH_EVIDENCE"), "set BENCH_EVIDENCE to a window's folder")
    def test_saved_logs(self):
        """Every boot of a window run with --warmup-full and DFlash 2 passes; every boot of the void no-drafter
        window (b3-nodraft) fails. Logs append boot after boot, each opening with the version line."""
        self.dflash()
        logs = Path(os.environ["BENCH_EVIDENCE"]) / "logs"
        banner = b.log_line(r"mlx-serve \S+ \(")
        seen = 0
        for name, good in (("final5.log", True), ("f5-ctl.log", True), ("lc720.log", True), ("b3-nodraft.log", False)):
            if not (logs / name).exists():
                continue
            boots = banner.split((logs / name).read_text(errors="replace"))[1:]
            for i, boot in enumerate(boots):
                with self.subTest(log=name, boot=i):
                    seen += 1
                    self.assertEqual(b.drafting_problems(boot, ["--warmup-full"]) == [], good)
                    if good:
                        s = b.server_stats(boot)
                        self.assertTrue(s["plain_step_ms"] and s["hot_cache_mb"] and s["spec"]["rounds"])
                        sp = s["spec"]
                        self.assertEqual(sp["rounds"], sp["drafted_rounds"] + sp["copy_rounds"])
                        if sp["requests"] == 46:  # a full speed panel: every mechanism metric, in its range
                            m = b.scores({"server": s})
                            self.assertTrue(15 < m["plain_step_ms"] < 25 and 2.3 < m["drafted_per_round"] < 2.9
                                            and 13 < m["copy_per_round"] < 15 and 0.5 < m["plain_share"] < 0.8, m)
        self.assertGreater(seen, 0)
        if (logs / "f5-ctl.log").exists():  # ledger B row 15, the first f5-ctl panel
            boot = banner.split((logs / "f5-ctl.log").read_text(errors="replace"))[1]
            self.assertEqual(b.scores({"server": b.server_stats(boot)}),
                             {"plain_step_ms": 19.2, "drafted_per_round": 2.553, "copy_per_round": 14.099,
                              "plain_share": 0.616})


class Steps(unittest.TestCase):
    """Configs resolve against production: settings bin and pack, which exist here (an executable named mlx-serve
    and an empty folder), and recipe.json's launch. The tokenizer is a stand-in and the corpus is small files."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=TMP.name))
        self.bin = self.d / "mlx-serve"  # an executable under the server's name
        self.bin.symlink_to(sys.executable)
        (self.d / "pack").mkdir()
        self.real = {"bin": str(self.bin), "model": str(self.d / "pack")}  # a candidate that names its own
        self.repo(qwen4_settings(), qwen4_noise())
        patch(self, Tok=lambda model: FakeTok())
        (self.d / "good.json").write_text('{"set": {"--kv-quant": "4"}, "workloads": ["greedy"]}')
        (self.d / "typo.json").write_text('{"sett": {"--kv-quant": "4"}}')
        (self.d / "badbin.json").write_text('{"bin": "/nonexistent/mlx-serve"}')
        (self.d / "badwl.json").write_text('{"workloads": ["greedy", "decode"], "set": {"kv-quant": "4"}}')
        (self.d / "notjson.json").write_text('{"set": ')

    def repo(self, settings, noise, **change):
        """A fixture model repo whose production runs this test's binary and pack, its collector and corpus in
        place; recipe.json's launch sets the drafter's flag and two variables."""
        s = with_collector({**settings, "bin": str(self.bin), "pack": str(self.d / "pack"), **change})
        s["python"] = {**s["python"], "tokenizer": sys.executable}
        args = {"--mtp": None} if s["drafter"] == "mtp" else {"--warmup-full": None}
        use(s, noise, launch={"args": args, "env": {"MLX_X": "100", "KEEP": "1"}})
        for n in b.CORPUS:
            (b.OUT / "corpus" / n).parent.mkdir(parents=True, exist_ok=True)
            (b.OUT / "corpus" / n).write_text("text")
        for f in b.KLD_FILES:
            (b.OUT / "corpus" / "kld" / f).parent.mkdir(parents=True, exist_ok=True)
            (b.OUT / "corpus" / "kld" / f).write_text("x")
        return b.REPO

    def inkling(self, **change):
        """The Inkling-like repo, with reference weights and mlx-lm's python for kldref."""
        (self.d / "ref").mkdir(exist_ok=True)
        return self.repo(inkling_settings(), inkling_noise(), reference=str(self.d / "ref"),
                         python={"mlxlm": sys.executable, "tokenizer": sys.executable, "mlx": None}, **change)

    def test_configs(self):
        for setup in (lambda: None, self.inkling):
            setup()
            self.assertEqual(b.check_config(self.d / "good.json"), [])
            self.assertIn("unknown key 'sett'", b.check_config(self.d / "typo.json")[0])
            self.assertEqual(b.check_config(self.d / "badbin.json"), [])  # a missing binary is check_step's
            self.assertIn("does not exist", b.check_step("badbin.json", [self.d])[1][0])
            errs = b.check_config(self.d / "badwl.json")
            self.assertTrue(any("unknown workload 'decode'" in e for e in errs))
            self.assertTrue(any("name flags" in e for e in errs))
            self.assertEqual(len(b.check_config(self.d / "notjson.json")), 1)
            for good in ("plain_step_ms", "drafted_per_round"):
                (self.d / "target.json").write_text(json.dumps({"targets": [good, "speed"]}))
                self.assertEqual(b.check_config(self.d / "target.json"),
                                 [f"{self.d / 'target.json'}: unknown target 'speed' (known: {', '.join(b.TARGETS)})"])

    def test_missing_binary_or_pack(self):
        """A step fails when the binary or pack it would run is not there: the config's own, or production's."""
        errs = b.check_step("badbin.json", [self.d])[1]
        self.assertEqual(len(errs), 1)
        self.assertIn("bin /nonexistent/mlx-serve does not exist", errs[0])
        (self.d / "plain.json").write_text("{}")
        self.repo(qwen4_settings(), qwen4_noise(), bin="/nonexistent/base/mlx-serve", pack="/nonexistent/pack")
        errs = b.check_step("plain.json", [self.d])[1]
        self.assertEqual(len(errs), 2)
        self.assertIn("bin /nonexistent/base/mlx-serve, production's (settings.json), does not exist", errs[0])
        self.assertIn("model /nonexistent/pack, production's (settings.json), does not exist", errs[1])
        self.repo(qwen4_settings(), qwen4_noise())
        self.assertEqual(b.check_step("good.json", [self.d])[1], [])
        (self.d / "noexec.json").write_text(json.dumps({**self.real, "bin": str(self.d / "typo.json")}))
        self.assertIn("is not executable", b.check_step("noexec.json", [self.d])[1][0])

    def test_binary_is_named_mlx_serve(self):
        """stop() and window.sh find a server by its name, so a binary under another name fails the check."""
        (self.d / "python.json").write_text(json.dumps({**self.real, "bin": sys.executable}))
        errs = b.check_step("python.json", [self.d])[1]
        self.assertEqual(len(errs), 1)
        self.assertIn(f"bin {sys.executable} is not named mlx-serve", errs[0])

    def test_drafting_off(self):
        """`"drafting": false` serves with --no-mtp, since on Metal MTP is on unless told otherwise; a drafter with
        no off switch (DFlash) serves production's flags."""
        (self.d / "nomtp.json").write_text('{"drafting": false}')
        argv = b.load(self.d / "nomtp.json")["argv"]
        self.assertIn("--no-mtp", argv)
        self.assertNotIn("--mtp", argv)
        self.inkling()
        self.assertEqual(b.load(self.d / "nomtp.json")["argv"], b.load(b.REPO / "bench" / "configs" / "control.json")["argv"])

    def test_candidate_changes(self):
        """A candidate replaces the binary and pack, sets and drops flags, and never moves the server's address."""
        (self.d / "cand.json").write_text(json.dumps(
            {"bin": "/x/mlx-serve", "model": "~/pack", "drop": ["--mtp"],
             "set": {"--kv-quant": "4", "--port": "9000", "--host": "0.0.0.0"}}))
        c = b.load(self.d / "cand.json")
        self.assertEqual(c["argv"][0], "/x/mlx-serve")
        self.assertEqual(b.flag(c, "--model"), os.path.expanduser("~/pack"))
        self.assertEqual((b.flag(c, "--kv-quant"), b.flag(c, "--port"), b.flag(c, "--host")),
                         ("4", "8002", "127.0.0.1"))
        self.assertNotIn("--mtp", c["argv"])
        self.assertIn("--mtp", b.load(b.REPO / "bench" / "configs" / "control.json")["argv"])

    def test_env_null_removes(self):
        """A null in env removes production's variable (recipe.json's launch env); a number fails the check."""
        (self.d / "unset.json").write_text('{"name": "u", "env": {"MLX_X": null}}')
        (self.d / "envnum.json").write_text('{"name": "n", "env": {"X": 1}}')
        for setup in (lambda: None, self.inkling):
            setup()
            self.assertEqual(b.check_config(self.d / "unset.json"), [])
            self.assertIn("null to remove it", b.check_config(self.d / "envnum.json")[0])
            self.assertEqual(b.load(self.d / "unset.json")["env_all"], {"KEEP": "1"})

    def test_parse_step(self):
        self.assertEqual(b.parse_step("configs/control.json"), ("run", "configs/control.json", []))
        self.assertEqual(b.parse_step("gates:c.json"), ("gates", "c.json", []))
        self.assertEqual(b.parse_step("grow:c.json:720k:restart"), ("grow", "c.json", ["720k", "restart"]))
        self.assertEqual(b.parse_step("kldref"), ("kldref", None, []))
        self.assertEqual(b.parse_step("probe"), ("probe", None, []))
        self.assertEqual(b.parse_step("kvmem:c.json"), ("kvmem", "c.json", []))
        self.assertEqual(b.parse_target("720k"), 720000)
        self.assertIsNone(b.parse_target("big"))

    def test_resolution(self):
        """A path resolves against the caller's folder first, then the model repo's bench/."""
        dirs = [self.d, b.REPO / "bench"]
        s, errs = b.check_step("good.json", dirs)
        self.assertEqual((s, errs), (f"run:{(self.d / 'good.json').resolve()}", []))
        s, errs = b.check_step("warm:configs/control.json", dirs)
        self.assertEqual((s, errs), (f"warm:{(b.REPO / 'bench' / 'configs' / 'control.json').resolve()}", []))
        self.assertIn("no config", b.check_step("gates:missing.json", dirs)[1][0])

    def test_step_arguments(self):
        ok = lambda s: b.check_step(s, [self.d])[1] == []
        self.assertTrue(ok("grow:good.json:720000"))
        self.assertTrue(ok("grow:good.json:720k:restart"))
        self.assertFalse(ok("grow:good.json"))
        self.assertFalse(ok("grow:good.json:720k:reboot"))
        self.assertTrue(ok("odd:good.json:12"))
        self.assertTrue(ok("seedcheck:good.json"))
        self.assertFalse(ok("seedcheck:good.json:3"))
        self.assertFalse(ok("odd:good.json:x"))
        self.assertFalse(ok("gates:good.json:extra"))
        self.assertIn("takes no arguments after the config", b.check_step("gates:good.json:extra", [self.d])[1][0])
        self.assertFalse(ok("gates:typo.json"))
        self.assertTrue(ok("instrument:good.json") and ok("instrument:good.json:128"))
        self.assertFalse(ok("instrument:good.json:256"))  # at the echo prefill's cap: it would measure nothing
        self.assertIn(f"CHUNK must be under {b.ECHO_CHUNK}", b.check_step("instrument:good.json:256", [self.d])[1][0])

    def test_unmigrated(self):
        """A model repo whose own bench/out is a folder refuses what reads the shared ledger or writes a result there,
        even when BENCH_OUT names that folder; a BENCH_OUT of its own, stop, plan, where, check and --ledger reads
        always run."""
        home = Path(tempfile.mkdtemp(dir=TMP.name))
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home)}):
            shared = b.results_home(b.RECIPE["bench"]["series"], env={})
            self.assertEqual(shared, home / ".deep-mountain" / "bench" / "fixture")
            t = Path(tempfile.mkdtemp(dir=TMP.name))
            patch(self, LEGACY_OUT=t / "out", OUT=shared)
            self.assertIsNone(b.unmigrated("run", []))  # no bench/out of its own
            b.LEGACY_OUT.mkdir()
            self.assertIn("sh ../../bench/migrate-out.sh", b.unmigrated("run", []))
            self.assertIn("migrate-out.sh", b.unmigrated("show", []))
            self.assertIn("migrate-out.sh", b.unmigrated("compare", ["-1", "vs", "--ledger", "x", "-2"]))
            self.assertIn("migrate-out.sh", b.unmigrated("noise", ["control"]))
            for cmd, args in (("stop", []), ("plan", ["3%"]), ("where", []), ("check", []),
                              ("compare", ["--ledger", "x", "1", "vs", "2"]), ("noise", ["--ledger", "x", "c"])):
                self.assertIsNone(b.unmigrated(cmd, args), cmd)
            b.OUT = t / "own"
            self.assertIsNone(b.unmigrated("run", []))
            b.OUT = shared
            b.LEGACY_OUT.rmdir()
            old = home / ".mlx-serve" / "bench" / "fixture"
            old.mkdir(parents=True)  # the series' old home, not yet moved
            self.assertIn("sh ../../bench/migrate-home.sh", b.unmigrated("run", []))
            self.assertIn("migrate-home.sh", b.unmigrated("check", ["control.json"]))
            for cmd, args in (("stop", []), ("where", []), ("check", [])):
                self.assertIsNone(b.unmigrated(cmd, args), cmd)
            old.rmdir()
            shared.mkdir(parents=True)
            old.symlink_to(shared)  # migrated: a link back
            self.assertIsNone(b.unmigrated("run", []))
            old.unlink()
            old.symlink_to(t)  # a link, but to another folder
            self.assertIn("fix the link by hand", b.unmigrated("run", []))
            old.unlink()
            old.symlink_to(shared)
            (t / "link").symlink_to(t)
            b.LEGACY_OUT = t / "link"
            self.assertIsNone(b.unmigrated("run", []))
        (b.REPO / "bench" / "out").mkdir()  # the CLI, with no BENCH_OUT: the results home is under HOME
        r = bench_cli("show", env={"DEEP_MOUNTAIN_REPO": str(b.REPO)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("migrate-out.sh", r.stderr)
        r = bench_cli("where", env={"DEEP_MOUNTAIN_REPO": str(b.REPO)})
        self.assertEqual(r.stdout.strip(), str(HOME / ".deep-mountain" / "bench" / "fixture"))
        self.assertIn("warning:", r.stderr)  # what reads `where` writes there: say so
        self.assertIn("migrate-out.sh", r.stderr)
        r = subprocess.run([sys.executable, str(HERE / "corpus.py")], capture_output=True, text=True,
                           env=child_env(DEEP_MOUNTAIN_REPO=str(b.REPO)), cwd=TMP.name)
        self.assertNotEqual(r.returncode, 0)  # corpus.py writes to the results home: it waits for the migration
        self.assertIn("migrate-out.sh", r.stderr)

    def test_stop_finds_a_pidfile_left_in_the_old_home(self):
        """A serve started before the results home moved left its pidfile in ~/.mlx-serve/bench/SERIES: stop reads
        it there until migrate-home.sh links that path, and a lock taken with it is still this checkout's."""
        home = Path(tempfile.mkdtemp(dir=TMP.name))
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home)}):
            shared = b.results_home(b.RECIPE["bench"]["series"], env={})
            t = Path(tempfile.mkdtemp(dir=TMP.name))
            patch(self, LEGACY_OUT=t / "out", OUT=shared, PIDFILE=shared / "server.pid")
            self.assertEqual(b.own_pidfile(), shared / "server.pid")
            old = home / ".mlx-serve" / "bench" / "fixture"
            old.mkdir(parents=True)
            (old / "server.pid").write_text("1\n")
            self.assertEqual(b.own_pidfile(), old / "server.pid")
            self.assertIn(old / "server.pid", b.old_pidfiles())
            b.OUT = t / "own"  # a BENCH_OUT of its own: the old home is not this run's
            self.assertNotIn(old / "server.pid", b.old_pidfiles())

    def test_check_with_steps_refuses_an_unmigrated_repo(self):
        """window.sh checks its steps before it stops production: in a model repo whose own bench/out still holds
        results, `check STEP...` fails there, so nothing stops. Bare `check`, `check --from DIR` and `check held`
        still run (the real CLI, with no BENCH_OUT: the results home is under HOME)."""
        repo = model_repo(inkling_settings(), inkling_noise())
        (repo / "bench" / "out").mkdir()
        env = {"DEEP_MOUNTAIN_REPO": str(repo)}
        for args in (["configs/control.json"], ["--from", str(repo), "configs/control.json"], ["--from", str(repo), "run:configs/control.json"]):
            r = bench_cli("check", *args, env=env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("migrate-out.sh", r.stderr, args)
            self.assertEqual(r.stdout, "", args)  # no step printed: window.sh gets nothing to run
        for args in ([], ["--from", str(repo)]):
            r = bench_cli("check", *args, env=env)
            self.assertEqual(r.returncode, 0, (args, r.stderr))
        r = bench_cli("check", "held", env=env)
        self.assertNotIn("migrate-out.sh", r.stderr)
        shutil.rmtree(repo / "bench" / "out")
        r = bench_cli("check", "configs/control.json", env=env)
        self.assertNotIn("migrate-out.sh", r.stderr)  # migrated: check goes on to the step (the fixture has no binary)
        self.assertIn("does not exist", r.stderr)

    def test_check_resolves_steps_from_the_calling_folder(self):
        """`bench.py check bench/configs/control.json` from the model repo's top level, the README's first command,
        finds the config there, as `step` does; so do a path in bench/ and one under --from DIR."""
        repo = model_repo(inkling_settings(), inkling_noise())
        env = repo_env(repo) | {"BENCH_OUT": str(Path(tempfile.mkdtemp(dir=TMP.name)))}
        for args, cwd in ((["bench/configs/control.json"], repo), (["configs/control.json"], TMP.name),
                          (["--from", str(repo / "bench" / "configs"), "control.json"], TMP.name)):
            r = bench_cli("check", *args, env=env, cwd=cwd)
            self.assertNotIn("no config", r.stderr, args)
            self.assertIn("does not exist", r.stderr, args)  # found: it goes on to the fixture's missing binary
        r = bench_cli("check", "bench/configs/control.json", env=env, cwd=TMP.name)
        self.assertIn("no config bench/configs/control.json", r.stderr)

    def test_a_stale_launch_hash_refuses_a_run(self):
        """A row records the launch hash check-recipe computes from recipe.json's engine, weights and launch. When the
        recipe's own launch_sha256 is another (a launch flag changed, the hash not updated), check with steps, step
        and serve refuse before any server starts; reading commands still run."""
        repo = model_repo(inkling_settings(), inkling_noise())
        recipe = json.loads((repo / "recipe.json").read_text())
        b.use(repo)
        self.assertIsNone(b.launch_stale())
        self.assertEqual(b.launch_sha256(recipe), recipe["launch_sha256"])
        self.assertEqual(b.launch_sha256(recipe), subprocess.run(
            [sys.executable, str(b.DM / "scripts" / "check-recipe.py"), "--hash", str(repo / "recipe.json")],
            capture_output=True, text=True).stdout.strip())
        recipe["launch"]["args"]["--ctx-size"] = "131072"
        (repo / "recipe.json").write_text(json.dumps(recipe))
        env = repo_env(repo) | {"BENCH_OUT": str(Path(tempfile.mkdtemp(dir=TMP.name)))}
        for args in (("check", "bench/configs/control.json"), ("step", "run:bench/configs/control.json"),
                     ("serve", "bench/configs/control.json")):
            r = bench_cli(*args, env=env, cwd=repo)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("recipe.json: launch_sha256 is", r.stderr, args)
        self.assertEqual(bench_cli("check", env=env, cwd=repo).returncode, 0)
        self.assertEqual(bench_cli("show", env=env, cwd=repo).returncode, 0)

    def test_stop_runs_when_the_settings_broke(self):
        """A window's release runs `bench.py stop` after its step; if recipe.json, the settings or the noise went bad
        meanwhile, stop still runs (it reads none of them), so the step server never stays up beside production."""
        s = inkling_settings()
        s["colour"] = "red"
        repo = model_repo(s, inkling_noise())
        out = Path(tempfile.mkdtemp(dir=TMP.name))
        pidfile = out / "server.pid"
        pid = sleeper(self)
        pidfile.write_text(str(pid))
        r = bench_cli("stop", env={"DEEP_MOUNTAIN_REPO": str(repo), "BENCH_OUT": str(out)})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("cannot verify mlx-serve session leader", r.stderr)
        self.assertTrue(b.alive(pid))
        self.assertEqual(pidfile.read_text(), str(pid))
        r = bench_cli("show", env={"DEEP_MOUNTAIN_REPO": str(repo), "BENCH_OUT": str(out)})
        self.assertEqual(r.returncode, 1)  # every other command still refuses broken settings
        self.assertIn("unknown key 'colour'", r.stderr)
        (repo / "recipe.json").write_text("{}")  # no series, no BENCH_OUT: stop says what it could not read
        r = bench_cli("stop", env={"DEEP_MOUNTAIN_REPO": str(repo)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no results home", r.stdout)

    def test_check_command(self):
        """`bench.py check` prints the resolved steps, or fails with every problem and prints none. `probe` takes no
        config; `kldref` reads settings reference and python.mlxlm, and fails by name when either is null."""
        run = lambda *a: bench_check("--from", str(self.d), *a)
        good = (self.d / "good.json").resolve()
        code, out, err = run("good.json", "gates:good.json")
        self.assertEqual(code, 0, err)
        self.assertIn(f"warning: {good} changes production and declares no `targets`", err)
        self.assertEqual(out.splitlines(), [f"warm:{good}", f"run:{good}", f"gates:{good}"])
        (self.d / "aimed.json").write_text(json.dumps({**self.real, "targets": ["thinkdef_med"]}))
        code, out, err = run("configs/control.json", "aimed.json")
        self.assertEqual(code, 0, err)
        self.assertNotIn("warning", err)
        code, out, err = run("warm:good.json", "good.json")
        self.assertEqual(out.splitlines(), [f"warm:{good}", f"run:{good}"])
        code, out, err = run("kld:good.json", "gates:good.json")
        self.assertEqual(out.splitlines(), [f"kld:{good}", f"gates:{good}"])
        self.assertNotIn("warning", err)
        patch(self, MLX_PY=Path(sys.executable))
        code, out, err = run("probe", "kvmem:good.json")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines(), ["probe", f"kvmem:{good}"])
        code, out, err = run("good.json", "typo.json", "missing.json", "kldref", "probe:good.json")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("unknown key 'sett'", err)
        self.assertIn("no config missing.json", err)
        self.assertIn("settings reference is null: kldref has no reference weights", err)
        self.assertIn("no config probe:good.json", err)
        self.inkling()
        code, out, err = run("good.json", "kldref", "gates:good.json")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines(), [f"warm:{good}", f"run:{good}", "kldref", f"gates:{good}"])

    def test_check_starts_the_tokenizer(self):
        """check fails before anything stops when the pack's tokenizer cannot count: the environment is missing,
        or it starts and dies without a number."""
        patch(self, Tok=REAL_TOK, TOK_PY=Path("/nonexistent/python"))
        code, out, err = bench_check("--from", str(self.d), "gates:good.json")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("cannot start /nonexistent/python", err)
        b.TOK_PY = Path(shutil.which("false"))
        self.assertIn("could not count", b.tok_problem(self.d))

    def test_check_needs_the_corpus(self):
        """A step that serves needs the corpus; probe, which serves no config, needs neither it nor a tokenizer."""
        (b.OUT / "corpus" / "grow.txt").unlink()
        code, _, err = bench_check("--from", str(self.d), "gates:good.json")
        self.assertEqual(code, 1)
        self.assertIn(f"no corpus {b.OUT / 'corpus' / 'grow.txt'}: run python3 ../../bench/corpus.py", err)
        patch(self, MLX_PY=Path(sys.executable), Tok=None)
        self.assertEqual(bench_check("--from", str(self.d), "probe"), (0, "probe\n", ""))

    def test_a_step_without_a_row_says_when_mlx_ran_beside_it_as_it_ended(self):
        """probe, kldref and every config step but run and warm write no ledger row to void: step() logs GPU_SHARED
        when another process runs MLX as one ends. A run's row records it instead (gpu_shared)."""
        ran = []
        patch(self, kld=lambda c: ran.append("kld"), probe=lambda: ran.append("probe"),
              kldref=lambda: ran.append("kldref"), run=lambda c: ran.append("run"), MLX_PY=Path(sys.executable),
              gpu_sharers=lambda: [[70, "python3.12"]])
        out = quiet(self)
        good = self.d / "good.json"
        for st in ("probe", f"kld:{good}", f"run:{good}"):
            b.step(st)
        self.inkling()
        b.step("kldref")
        self.assertEqual(ran, ["probe", "kld", "run", "kldref"])
        said = [line.split("GPU_SHARED")[0].split()[-1] for line in out.getvalue().splitlines()
                if "GPU_SHARED: python3.12 (pid 70) ran MLX as this step ended; its results are suspect" in line]
        self.assertEqual(said, ["probe", "good", "kldref"])

    def test_step_runs_the_new_steps(self):
        """step() sends kld, kvmem, probe and kldref to their functions, a config's loaded; `bench.py probe` goes
        through step(), and kldcompare wants two names."""
        ran = []
        patch(self, kld=lambda c: ran.append(("kld", c["name"])), kvmem=lambda c: ran.append(("kvmem", c["name"])),
              probe=lambda: ran.append(("probe",)), kldref=lambda: ran.append(("kldref",)), MLX_PY=Path(sys.executable))
        good = self.d / "good.json"
        for st in (f"kld:{good}", f"kvmem:{good}", "probe"):
            b.step(st)
        self.inkling()
        b.step("kldref")
        self.assertEqual(ran, [("kld", "good"), ("kvmem", "good"), ("probe",), ("kldref",)])
        r = bench_cli("probe", env={**repo_env(), "BENCH_MLX_PY": "/nonexistent/python"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("no MLX python /nonexistent/python", r.stderr)
        r = bench_cli("kldcompare", "control", env=repo_env())
        self.assertEqual(r.returncode, 1)
        self.assertIn("usage: bench.py kldcompare REF NAME", r.stderr)

    def test_check_needs_the_edit_commit(self):
        """A run with the edit workload needs its files: as they stand when settings.panel.edits.commit is null, at
        that commit when it is a sha. A run without it needs neither."""
        (self.d / "edit.json").write_text(json.dumps({**self.real, "workloads": ["edit"], "targets": ["t1_med"]}))
        self.assertEqual(bench_check("--from", str(self.d), "edit.json")[0], 0)
        b.PANEL["edits"]["commit"] = "0" * 40
        code, _, err = bench_check("--from", str(self.d), "edit.json")
        self.assertEqual(code, 1)
        self.assertIn(f"the edit workload's scripts/lib.sh is not at 000000000000 in {b.REPO}", err)
        self.assertEqual(bench_check("--from", str(self.d), "good.json")[0], 0)
        b.PANEL["edits"]["commit"] = commit_all(b.REPO, "the edit workload's files")
        self.assertEqual(bench_check("--from", str(self.d), "edit.json")[0], 0)
        b.PANEL["edits"]["commit"] = None
        (b.REPO / "scripts" / "lib.sh").unlink()
        code, _, err = bench_check("--from", str(self.d), "edit.json")
        self.assertEqual(code, 1)
        self.assertIn(f"the edit workload's scripts/lib.sh is not in {b.REPO}", err)

    def test_new_steps_check(self):
        """kld and instrument fail by name without upstream's collector or the frozen corpus, probe without an MLX
        python, and neither kld nor kvmem takes an argument."""
        patch(self, KLD_PY=self.d / "src" / "tests" / "inkling2_kld.py", OUT=self.d / "out",
              MLX_PY=self.d / "nopython")
        corpus_msg = lambda f: f"no corpus {b.OUT / 'corpus' / 'kld' / f}: run python3 ../../bench/corpus.py"
        for st in ("kld:good.json", "instrument:good.json"):
            errs = b.check_step(st, [self.d])[1]
            self.assertEqual(len(errs), 1 + len(b.KLD_FILES))
            self.assertIn(f"no {b.KLD_PY}: sh ../../bench/build.sh clones mlx-serve's source there", errs[0])
            self.assertEqual(corpus_msg(b.KLD_FILES[0]), errs[1])
        b.KLD_PY.parent.mkdir(parents=True)
        b.KLD_PY.write_text("")
        for f in b.KLD_FILES[1:]:
            (b.OUT / "corpus" / "kld" / f).parent.mkdir(parents=True, exist_ok=True)
            (b.OUT / "corpus" / "kld" / f).write_text("x")
        self.assertEqual(b.check_step("kld:good.json", [self.d])[1], [corpus_msg(b.KLD_FILES[0])])
        (b.OUT / "corpus" / "kld" / b.KLD_FILES[0]).write_text("x")
        self.assertEqual(b.check_step("kld:good.json", [self.d]), (f"kld:{(self.d / 'good.json').resolve()}", []))
        self.assertIn("takes no arguments", b.check_step("kld:good.json:x", [self.d])[1][0])
        self.assertEqual(b.check_step("kvmem:good.json", [self.d])[1], [])
        self.assertIn("takes no arguments", b.check_step("kvmem:good.json:1", [self.d])[1][0])
        self.assertIn("set settings python.mlx or BENCH_MLX_PY", b.check_step("probe", [self.d])[1][0])
        b.MLX_PY = Path(sys.executable)
        self.assertEqual(b.check_step("probe", [self.d]), ("probe", []))

    def test_drafting_off_is_a_change(self):
        """Measuring without the drafter changes production, so it should name its targets too."""
        (self.d / "nomtp.json").write_text('{"drafting": false}')
        self.assertEqual(b.untargeted([f"run:{self.d / 'nomtp.json'}"]), [str(self.d / "nomtp.json")])

    def test_paths_come_from_settings(self):
        """The collector is settings src's tests/inkling2_kld.py; probe's python is settings python.mlx, or
        BENCH_MLX_PY when set; the tokenizer's, python.tokenizer."""
        s = with_collector(qwen4_settings())
        s["python"] = {**s["python"], "mlx": "~/venv-mlx/bin/python"}
        use(s, qwen4_noise())
        self.assertEqual(b.KLD_PY, Path(s["src"]) / "tests" / "inkling2_kld.py")
        self.assertEqual(b.MLX_PY, Path("~/venv-mlx/bin/python").expanduser())
        self.assertEqual(b.TOK_PY, Path("~/venv/bin/python").expanduser())
        with unittest.mock.patch.dict(os.environ, {"BENCH_MLX_PY": "/opt/py/bin/python"}):
            b.use(b.REPO)
            self.assertEqual(b.MLX_PY, Path("/opt/py/bin/python"))


class Requests(unittest.TestCase):
    """What chat() and the gates send, through a stand-in for the HTTP request: no server."""
    REPLY = [b'data: {"choices": [{"delta": {"content": "Hi there"}}]}',
             b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, '
             b'"prompt_tokens_details": {"cached_tokens": 9}}}',
             b"data: [DONE]"]

    def setUp(self):
        self.sent = []

        @contextlib.contextmanager
        def request(body, timeout):
            self.sent.append(body)
            yield iter(self.REPLY)
        patch(self, request=request, TOK=FakeTok(), corpus=lambda name="gate.txt": "word " * 40000)
        quiet(self)

    def test_effort_words(self):
        """With settings efforts a list (Qwen4's levels), only those go out: `medium` would render as high and `off`
        would turn thinking on, so both fail before anything is sent. No effort sends none, which the server takes
        as its default. With efforts null (Inkling), any word goes out as given."""
        use(qwen4_settings(), qwen4_noise())
        for word in ("medium", "off", "max"):
            with self.subTest(word=word), self.assertRaises(ValueError):
                b.chat([{"role": "user", "content": "x"}], 1, effort=word)
        self.assertEqual(self.sent, [])
        for word in ("none", "low", "high", "xhigh"):
            b.chat([{"role": "user", "content": "x"}], 1, effort=word)
        b.chat([{"role": "user", "content": "x"}], 1)
        self.assertEqual([s.get("reasoning_effort") for s in self.sent], ["none", "low", "high", "xhigh", None])
        use(inkling_settings(), inkling_noise())
        self.sent.clear()
        b.chat([{"role": "user", "content": "x"}], 1, effort="medium")
        self.assertEqual([s.get("reasoning_effort") for s in self.sent], ["medium"])

    def test_graded_rejects_partial_matches_and_unfinished_turns(self):
        use(qwen4_settings(), qwen4_noise())

        def score(number="6", city="Rome.", recall="1. 4\n2. PARIS", unfinished=None):
            replies = ["4", number, "Paris", city, "return s[::-1]", "return s[::-1].upper()", "4", "Paris", recall]
            turns = [{"text": t, "finish": "length" if i == unfinished else "stop"} for i, t in enumerate(replies)]
            with unittest.mock.patch.object(b, "chat", side_effect=turns * 4), unittest.mock.patch.object(b, "emit") as emit:
                b.graded(None)
            cases = [call.args[1] for call in emit.call_args_list]
            total = cases.pop()
            self.assertEqual(total["passed"], sum(r["pass"] for r in cases))
            self.assertEqual(total["pass"], total["passed"] == 16)
            self.assertEqual(len(cases), 16)
            return cases

        self.assertTrue(all(r["pass"] for r in score(" 6. ", "ROME", "4, Paris")))
        for recall in ("14 Paris", "4.5 Paris", "-4 Paris", "4 Parisian"):
            with self.subTest(recall=recall):
                results = score("16", "chrome", recall)
                self.assertEqual([r["pass"] for r in results], [False, False, True, False] * 4)
        for i in (4, 5):
            results = score(unfinished=i)
            self.assertEqual([r["pass"] for r in results], [True, True, False, True] * 4)
            self.assertEqual(results[2]["turn_finishes"][i - 4], "length")

    def test_gates_send_the_settings_levels(self):
        """The graded gate asks at settings gates.graded's two efforts, and the OpenCode-shaped follow-ups at
        gates.followtools, with a tool: none and low, then high, for Qwen4; none and medium, then medium, for
        Inkling."""
        for s, n, graded, follow in ((qwen4_settings(), qwen4_noise(), ["low", "none"], "high"),
                                     (inkling_settings(), inkling_noise(), ["medium", "none"], "medium")):
            use(s, n)
            self.sent.clear()
            b.graded(b.OUT / "g.jsonl")
            self.assertEqual(sorted({s["reasoning_effort"] for s in self.sent}), graded)
            self.sent.clear()
            b.followtools(b.OUT / "g.jsonl")
            self.assertTrue(self.sent)
            self.assertEqual({s["reasoning_effort"] for s in self.sent}, {follow})
            self.assertTrue(all(s["tools"] for s in self.sent))

    def test_needle_records_its_cut(self):
        """A needle records the characters it sent; one that needs more corpus than there is fails and sends
        nothing, rather than run short under its name."""
        use(qwen4_settings(), qwen4_noise())
        path = b.OUT / "g.jsonl"
        b.needle(path, 1000)
        self.assertGreater(rows(path.read_text())[-1]["chars"], 3100)
        self.sent.clear()
        b.needle(path, 100000)  # 310K characters from a 200K corpus
        last = rows(path.read_text())[-1]
        self.assertEqual(self.sent, [])
        self.assertFalse(last["pass"])
        self.assertIn("the corpus holds 200000 characters, under the 310000", last["why"])

    def test_needle_turns_share_one_effort(self):
        """Both needle turns go at settings gates.needle's effort and reply length: the effort heads the prompt, so a
        follow-up at another effort would miss the first turn's cache. Inkling's is the default effort (none sent)
        with 4096 tokens; Qwen4's, none with 1024."""
        for s, n, effort, reply in ((inkling_settings(), inkling_noise(), None, 4096),
                                    (qwen4_settings(), qwen4_noise(), "none", 1024)):
            use(s, n)
            self.sent.clear()
            b.needle(b.OUT / "needle.jsonl", 100)
            self.assertEqual([q.get("reasoning_effort") for q in self.sent], [effort, effort])
            self.assertEqual([q["max_tokens"] for q in self.sent], [reply, reply])


class Prompts(unittest.TestCase):
    def test_nonce_opens_each_prompt(self):
        a, c = b.fresh("same text"), b.fresh("same text")
        self.assertNotEqual(a[:24], c[:24])
        self.assertTrue(a.startswith("Session ") and a.endswith(". same text"))

    def test_plant(self):
        body = "\n".join(f"line {i}" for i in range(1000))
        codes = ["AAAA1111", "BBBB2222", "CCCC3333"]
        out = b.plant(body, codes)
        at = [out.index(f"The secret code number {i + 1} is {c}.") / len(out) for i, c in enumerate(codes)]
        self.assertEqual(at, sorted(at))
        self.assertTrue(0.05 < at[0] < 0.15 and 0.45 < at[1] < 0.55 and 0.85 < at[2] < 0.95)

    def test_edit_check(self):
        want = "#!/bin/sh\nhalt_job() { :; }\n"
        one = f"```sh\n{want}```"
        self.assertTrue(b.edit_ok(one, want))
        self.assertTrue(b.edit_ok(f"Here it is:\n\n{one}\n", want))
        self.assertFalse(b.edit_ok(one + "\n\n" + one, want))  # a doubled reply
        self.assertFalse(b.edit_ok(f"```sh\n{want}extra\n```", want))
        self.assertFalse(b.edit_ok(want, want))

    def test_edit_source(self):
        """The edit workload reads a model repo file as it stands when settings.panel.edits.commit is null, and at
        that commit when it is a sha; a file it cannot read stops the run by name."""
        use(inkling_settings(), inkling_noise())
        sha = commit_all(b.REPO, "edit files")
        (b.REPO / "scripts" / "lib.sh").write_text("stop_job() { :; }\nstop_job\n")
        self.assertEqual(b.edit_source("scripts/lib.sh"), "stop_job() { :; }\nstop_job\n")
        b.PANEL["edits"]["commit"] = sha
        self.assertEqual(b.edit_source("scripts/lib.sh"), "stop_job() { :; }\n")
        with self.assertRaises(SystemExit) as e:
            b.edit_source("scripts/none.sh")
        self.assertIn(f"the edit workload cannot read scripts/none.sh at {sha[:12]}", str(e.exception.code))

    def test_odd_characters(self):
        self.assertEqual(b.ODD.findall("def f(x):\n    return x  # O(1), naïve, café, — “quoted” → ok"), [])
        self.assertEqual(len(b.ODD.findall("return 结果 or значение or λ")), 2 + 8 + 1)

    def test_growth_corpus(self):
        """grow.txt holds tracked source only: no dot folder such as .zig-cache, sorted, each file once."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            for p, s in {".zig-cache/o/x.zig": "cached", "src/b.zig": "const b = 1;", "a.md": "# A",
                         "src/c.txt": "skip", "src/.hidden/d.py": "hidden", "lib/e.h": "int e;"}.items():
                (t / p).parent.mkdir(parents=True, exist_ok=True)
                (t / p).write_text(s)
            text = corpus.source_text(t)
            self.assertEqual(re.findall(r"=== (.*) ===", text), ["a.md", "lib/e.h", "src/b.zig"])
            self.assertNotIn("cached", text)

    def test_kld_corpus_reads_the_pin(self):
        """corpus.py reads mlx-serve's source tree (settings src) at the pin, where a null commit in
        settings.panel.corpus is recipe.json's engine commit: kld/ holds each KLD file as committed there, byte for
        byte, and nothing older, and gate.txt its gate files. The long part reads two of the KLD files."""
        self.assertLessEqual(set(b.KLD_LONG[2:]), set(b.KLD_FILES))
        src = Path(tempfile.mkdtemp(dir=TMP.name)) / "src"
        gate_files = qwen4_settings()["panel"]["corpus"]["gate"]["files"]
        # A KLD file's bytes need not be text; gate.txt's must, and README.md is in both.
        content = lambda f: f"{f}\n".encode() + (b"" if f in gate_files else b"\xff\r\n")
        for f in gate_files + b.KLD_FILES:
            (src / f).parent.mkdir(parents=True, exist_ok=True)
            (src / f).write_bytes(content(f))
        pin = commit_all(src, "pin")
        (src / b.KLD_FILES[0]).write_text("edited after the pin")
        (src / "README.md").write_text("edited after the pin")
        commit_all(src, "after the pin")
        use({**qwen4_settings(), "src": str(src)}, qwen4_noise(), engine=pin)
        (b.OUT / "corpus" / "kld").mkdir(parents=True)
        (b.OUT / "corpus" / "kld" / "stale.md").write_text("old")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            corpus.main()
        self.assertIn(f"from mlx-serve {pin[:8]} (grow) and {pin[:8]} (kld)", out.getvalue())
        kld = b.OUT / "corpus" / "kld"
        got = sorted(str(p.relative_to(kld)) for p in kld.rglob("*") if p.is_file())
        self.assertEqual(got, sorted(b.KLD_FILES))
        for f in b.KLD_FILES:
            self.assertEqual((kld / f).read_bytes(), content(f))
        gate = (b.OUT / "corpus" / "gate.txt").read_text()
        self.assertEqual(gate.count("=== README.md ===\nREADME.md\n"), 16)
        self.assertNotIn("edited after the pin", gate + (b.OUT / "corpus" / "grow.txt").read_text())
        use({**qwen4_settings(), "src": str(src)}, qwen4_noise(), engine="0" * 40)
        with self.assertRaises(SystemExit) as e:
            corpus.main()
        self.assertIn("no mlx-serve commit 00000000 in", str(e.exception.code))
        self.assertIn("run sh ../../bench/build.sh first", str(e.exception.code))

    def test_tokenizer_where_mlx_serve_reads_it(self):
        """The pack's own tokenizer.json, else tokenizer-compat/'s, as in Qwen's release."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "tokenizer-compat").mkdir()
            (t / "tokenizer-compat" / "tokenizer.json").write_text("{}")
            self.assertEqual(b.tokenizer_json(t), t / "tokenizer-compat" / "tokenizer.json")
            (t / "tokenizer.json").write_text("{}")
            self.assertEqual(b.tokenizer_json(t), t / "tokenizer.json")


class Kld(unittest.TestCase):
    """The kld step's collector and verdict, kldcompare, kld_stats and the instrument check, against a stand-in for
    upstream's script (settings src/tests/inkling2_kld.py): no server."""
    def setUp(self):
        use(with_collector(qwen4_settings()), qwen4_noise())
        self.d = b.OUT
        (self.d / "kld").mkdir()

    def inkling(self):
        use(with_collector(inkling_settings()), inkling_noise())
        self.d = b.OUT
        (self.d / "kld").mkdir()
        return self.d

    def test_collect_adds_the_key(self):
        """The one request carries the key as a bearer header, which nothing prints, and the collector reads the
        frozen corpus from the server under test."""
        orig = urllib.request.Request
        out = self.d / "kld" / "x.long.json"
        with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()) as err:
            b.kld_collect(out, b.KLD_LONG)
        got = json.loads(out.read_text())
        self.assertEqual(got["headers"], {"Content-type": "application/json", "Authorization": "Bearer " + FAKE_KEY})
        self.assertEqual(got["argv"], ["collect", "--url", b.BASE, "--root", str(self.d / "corpus" / "kld"),
                                       "--out", str(out), *b.KLD_LONG])
        self.assertNotIn(FAKE_KEY, printed.getvalue() + err.getvalue())
        self.assertIs(urllib.request.Request, orig)

    def test_kld_step(self):
        """kld serves the config, collects the short part then the long one into NAME's pair, and stops the server
        even when a part fails. A run first removes NAME's old pair, so no part of an older run is left to compare;
        the key's wrapper is undone after a failure too. NAME.prov.json records the build (the binary's folder),
        NAME.engine the release the binary names. With no instrument check for the build it prints NO VERDICT and
        returns, so a window runs its next step."""
        calls = []
        patch(self, serve=lambda cfg: calls.append("serve"), stop=lambda: calls.append("stop"),
              provenance=lambda cfg: {"bin_sha256": "abc", "engine": "26.12.1"}, engine_of=lambda p: "26.12.1")
        orig = urllib.request.Request
        (self.d / "kld" / "x.long.json").write_text("old")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.kld({"name": "x", "argv": ["/b/26.12.1-stock/mlx-serve"]})
        self.assertEqual(calls, ["serve", "stop"])
        self.assertEqual(json.loads((self.d / "kld" / "x.prov.json").read_text()),
                         {"engine": "26.12.1-stock", "release": "26.12.1", "prefill_chunk": None,
                          "argv": ["/b/26.12.1-stock/mlx-serve"], "env": None, "env_all": {},
                          "launch": "(no flags)", "bin_sha256": "abc"})
        self.assertEqual(b.kld_builds("x"), ["26.12.1-stock"])  # the build, not provenance()'s release
        self.assertEqual(json.loads((self.d / "kld" / "x.short.json").read_text())["argv"][-2:],
                         ["--out", str(self.d / "kld" / "x.short.json")])
        self.assertEqual(json.loads((self.d / "kld" / "x.long.json").read_text())["argv"][-4:], b.KLD_LONG)
        self.assertEqual((self.d / "kld" / "x.engine").read_text(), "26.12.1\n")
        self.assertIn("NO VERDICT: no instrument check for 26.12.1-stock", out.getvalue())
        calls.clear()
        (self.d / "kld" / "bad.long.json").write_text("old")
        with self.assertRaises(SystemExit) as e:
            b.kld({"name": "bad", "argv": ["/b/26.12.1-stock/mlx-serve"]})
        self.assertEqual((str(e.exception), calls), ("collect failed", ["serve", "stop"]))
        self.assertTrue((self.d / "kld" / "bad.short.json").exists())
        self.assertFalse((self.d / "kld" / "bad.long.json").exists())
        self.assertIs(urllib.request.Request, orig)

    def kld_step(self, ps, lp=-0.7, name="x"):
        """What the kld step prints for captures of NAME on build 26.12.2-x whose positions read ps."""
        patch(self, serve=lambda cfg: None, stop=lambda: None, engine_of=lambda p: "26.12.2",
              provenance=lambda cfg: {"bin_sha256": "a" * 64, "engine": "26.12.2"},
              kld_collect=lambda out, extra: Path(out).write_text(json.dumps(capture(ps, lp))))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.kld({"name": name, "argv": ["/b/26.12.2-x/mlx-serve"]})
        return out.getvalue()

    def test_kld_step_holds_movement_to_the_band(self):
        """After its captures, the kld step reads NAME's movement from its build's instrument capture a, in KLD and
        perplexity: within the band it passes, past it is a TRADE, and a better perplexity always passes. Captures of
        other tokens, or a broken one, print why there is no verdict and the step goes on."""
        out = self.inkling()
        self.assertIn("NO VERDICT: no instrument check for 26.12.2-x", self.kld_step([0.5, 0.51]))
        write_inkling_instrument(out, "26.12.2-x", ps=(0.5, 0.5))
        r = self.kld_step([0.5, 0.51])
        self.assertIn("instrument 26.12.2-x (2026-12-07 10:00:00): A/A KLD", r)
        self.assertRegex(r, r"short: movement KLD 1\.00e-04, band 4\.00e-03; perplexity 2\.0138 to 2\.0138 "
                            r"\(\+0\.0000%\), band 0\.5000%")
        self.assertTrue(r.rstrip().endswith("\nPASS-band"), r)
        self.assertTrue(self.kld_step([0.5, 0.7]).rstrip().endswith(
            "TRADE: movement 4.36e-02 over band 4.00e-03 (short); the user decides"))
        self.assertTrue(self.kld_step([0.5, 0.5], lp=-0.8).rstrip().endswith(
            "TRADE: perplexity +10.5171% over band 0.5000% (short); the user decides"))
        self.assertTrue(self.kld_step([0.5, 0.5], lp=-0.6).rstrip().endswith("PASS-band"))  # better perplexity
        self.assertNotIn("loss", self.kld_step([0.5, 0.7]).lower())
        r = self.kld_step([0.5, 0.5, 0.5])  # another tokenizer, or another corpus
        self.assertIn("NO VERDICT: cannot score x", r)
        self.assertIn("do not score the same text in the same tokens", r)
        (out / "instrument" / "a.short.json").write_text("{\"docs\": [")  # a truncated capture
        self.assertIn("NO VERDICT: cannot score x", self.kld_step([0.5, 0.5]))

    @unittest.skipUnless(REAL_KLD_PY and REAL_KLD_PY.is_file(),
                         "no upstream source tree: sh ../../bench/build.sh clones it (settings src)")
    def test_corpus_is_upstreams(self):
        """The frozen corpus is the collector's own default list, so a short run reads what upstream's does."""
        tree = ast.parse(REAL_KLD_PY.read_text())
        lists = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and any(getattr(t, "id", None) == "CORPUS" for t in n.targets)]
        self.assertEqual(lists, [b.KLD_FILES])

    def test_compare_needs_the_instrument(self):
        """kldcompare gives no numbers for a build without an instrument check, nor for captures that record no
        build unless --engine names it; with one, it prints the build's A/A line after the numbers."""
        for n in ("control", "cand"):
            for part in ("short", "long"):
                (self.d / "kld" / f"{n}.{part}.json").write_text(cap())
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "cand")
        self.assertIn("record no build", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "cand", ["26.12.1-stock"] * 2)
        self.assertIn("NO VERDICT: no instrument check for 26.12.1-stock", str(e.exception))
        self.assertFalse((self.d / "kld" / "compared.log").exists())
        write_instrument(self.d, bin_sha256="abc")
        (self.d / "kld" / "cand.prov.json").write_text(json.dumps({"engine": "26.12.1-stock", "bin_sha256": "abc"}))
        with self.assertRaises(SystemExit) as e:  # one capture records its build, the other none: name it
            b.kld_compare("control", "cand")
        self.assertIn("control record no build", str(e.exception))
        (self.d / "kld" / "control.prov.json").write_text(json.dumps({"engine": "26.12.1-stock", "bin_sha256": "old"}))
        with self.assertRaises(SystemExit) as e:  # a rebuilt binary in the same folder needs its own check
            b.kld_compare("control", "cand")
        self.assertIn("of another binary than old", str(e.exception))
        (self.d / "kld" / "control.prov.json").write_text(json.dumps({"engine": "26.12.1-stock", "bin_sha256": "abc"}))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.kld_compare("control", "cand")
        self.assertIn("instrument 26.12.1-stock (-): A/A KLD 0.00e+00 short", out.getvalue())
        self.assertTrue(out.getvalue().rstrip().endswith("PASS-band"), out.getvalue())
        (self.d / "instrument" / "26.12.1-stock.json").write_text("{}")
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "cand")
        self.assertIn("is incomplete", str(e.exception))

    def test_compare_against_the_reference(self):
        """kldcompare release NAME scores a pack against kldref's capture of the reference weights, which no build
        ran: NAME's build alone needs an instrument check, and it ends SCORED, with no verdict. The two parts must be
        the pair kldref's record names; the reference is never NAME."""
        for n in ("release", "cand"):
            for part in ("short", "long"):
                (self.d / "kld" / f"{n}.{part}.json").write_text(cap())
        with self.assertRaises(SystemExit) as e:  # kldref's from before it kept a record
            b.kld_compare("release", "cand")
        self.assertIn("run bench.py kldref again", str(e.exception))
        rec = {"reference": "/w/Org--Model@abc", "stream": True,
               "sha256": {part: b.sha256(self.d / "kld" / f"release.{part}.json") for part in b.PARTS}}
        (self.d / "kld" / "release.prov.json").write_text(json.dumps(rec))
        (self.d / "kld" / "cand.prov.json").write_text(json.dumps({"engine": "26.12.1-stock", "bin_sha256": "abc"}))
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("release", "cand")
        self.assertIn("NO VERDICT: no instrument check for 26.12.1-stock", str(e.exception))
        write_instrument(self.d, bin_sha256="abc")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.kld_compare("release", "cand")
        lines = out.getvalue().splitlines()
        self.assertIn("instrument 26.12.1-stock (-): A/A KLD 0.00e+00 short", out.getvalue())
        self.assertRegex(out.getvalue(), r"short: KLD 1\.2000e-03, top-1 agreement 100\.0000%, perplexity 8\.2000 to "
                                         r"8\.2000 \(\+0\.0000%\), 1 positions")
        self.assertEqual(lines[-1], "SCORED: cand against the reference weights (streamed, Org--Model@abc); no "
                                    "verdict, the band reads a change between packs")
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("cand", "release")
        self.assertIn("release is the reference weights' capture", str(e.exception))
        (self.d / "kld" / "release.long.json").write_text(cap(0.002))  # a long part of another run
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("release", "cand")
        self.assertIn("release.long.json is not the capture release.prov.json records", str(e.exception))

    def test_kld_stats_at_full_precision(self):
        """The KLD is read at full precision, not from upstream's 4-decimal print: 4e-05 is not 0, nor is a
        difference of 1e-6 at one position."""
        for n, k in (("a", 0.0012), ("x", 0.00004)):
            (self.d / "kld" / f"{n}.short.json").write_text(cap(k))
        got = b.kld_stats(self.d / "kld" / "a.short.json", self.d / "kld" / "x.short.json", "x")
        self.assertEqual((got["mean"], got["positions"]), (0.00004, 1))
        (self.d / "a.json").write_text(json.dumps(capture([0.5, 0.5, 0.5])))
        (self.d / "b.json").write_text(json.dumps(capture([0.5, 0.5, 0.501])))
        got = b.kld_stats(self.d / "a.json", self.d / "b.json", "b")
        self.assertEqual(got["positions"], 3)
        self.assertTrue(0 < got["mean"] < 1e-5, got)

    def test_incomplete_instrument_files(self):
        """A file that is empty, without perplexities, with a band of 0, of another engine, without what the
        instrument line reads, or naming an A capture that is gone is incomplete: no verdict reads it."""
        for change in ({"ppl": {}}, {"kld": {**INSTRUMENT_FILE["kld"], "band": {"short": 0.0, "long": 0.0}}},
                       {"engine": "other"}, {"greedy_repeat": {}}, {"greedy_repeat": {"prompts": 6}},
                       {"kld": {**INSTRUMENT_FILE["kld"], "captures": {"a": {"short": "gone", "long": "gone"}}}}):
            write_instrument(self.d, **change)
            self.assertIn("is incomplete", b.instrument_missing(self.d, "26.12.1-stock", ["abc"]), change)
        (self.d / "instrument" / "26.12.1-stock.json").write_text("{}")
        self.assertIn("the instrument check for 26.12.1-stock is incomplete",
                      b.instrument_missing(self.d, "26.12.1-stock", ["abc"]))
        write_instrument(self.d)
        self.assertIsNone(b.instrument_missing(self.d, "26.12.1-stock", ["abc"]))
        self.assertIn("no instrument check for 26.12.2-x", b.instrument_missing(self.d, "26.12.2-x", ["abc"]))
        (self.d / "kld" / "aa1.long.json").unlink()
        self.assertIn("is incomplete", b.instrument_missing(self.d, "26.12.1-stock", ["abc"]))

    def test_numerics_verdict(self):
        """Within the band on KLD and perplexity is PASS-band; KLD over the band, or perplexity worse by more than
        the band's own shift, is TRADE for the user; a perplexity gain passes; nothing says loss."""
        def got(kld, ppl):
            return {p: {"mean": kld, "ppl_ref": 10.0, "ppl_pack": ppl} for p in ("short", "long")}
        inst = INSTRUMENT_FILE
        self.assertTrue(b.numerics_verdict(got(0.010, 10.01), inst).endswith("\nPASS-band"))
        self.assertTrue(b.numerics_verdict(got(0.010, 9.5), inst).endswith("\nPASS-band"))
        out = b.numerics_verdict(got(0.020, 10.0), inst)
        self.assertIn("TRADE: movement 2.00e-02 over band 1.50e-02 (short); the user decides", out)
        out = b.numerics_verdict(got(0.010, 10.05), inst)
        self.assertIn("TRADE: perplexity +0.5000% over band 0.2439% (short); the user decides", out)
        self.assertIn("short: movement KLD 1.00e-02, band 1.50e-02; perplexity 10.0000 to 10.0500 (+0.5000%), band "
                      "0.2439%", out)
        self.assertNotIn("loss", out.lower())

    def instrument_fakes(self, ps):
        """Stand-ins for the three boots of the instrument step: each boot's captures read ps[arm], and b's greedy
        answers differ from a's."""
        booted, asked = [], iter(range(100))
        boot = iter(["a", "b", "chunk"])
        patch(self, serve=lambda c: booted.append((next(boot), c["argv"])), stop=lambda: None,
              engine_of=lambda p: "26.12.2",
              provenance=lambda c: {"bin_sha256": "f" * 64, "engine": "26.12.2", "harness": "abc",
                                    "harness_repo": "deep-mountain"},
              kld_collect=lambda o, extra: Path(o).write_text(json.dumps(capture(ps[booted[-1][0]]))),
              chat=lambda *a, **k: {"text": "t", "reasoning": str(next(asked)) if booted[-1][0] == "b" else "r"})
        quiet(self)
        return booted

    def test_instrument_step_records_the_band(self):
        """Three boots, a, b and a --prefill-chunk one: aa is a against b, the band a against the chunk boot; greedy
        repeat is counted and gates nothing. The file is instrument/BUILD.json, BUILD the binary's folder."""
        out = self.inkling()
        booted = self.instrument_fakes({"a": [0.5, 0.5], "b": [0.5, 0.5], "chunk": [0.5, 0.52]})
        argv = ["/b/26.12.2-x/mlx-serve", "--prefill-chunk", "8192"]
        b.instrument({"name": "ctl", "argv": argv}, 128)
        self.assertEqual([x[1] for x in booted], [argv] * 2 + [["/b/26.12.2-x/mlx-serve", "--prefill-chunk", "128"]])
        r = json.loads((out / "instrument" / "26.12.2-x.json").read_text())
        self.assertIsNone(b.instrument_missing(out, "26.12.2-x", ["f" * 64]))
        self.assertEqual((r["engine"], r["release"]), ("26.12.2-x", "26.12.2"))
        self.assertEqual(r["kld"]["aa"], {"short": 0.0, "long": 0.0})
        self.assertTrue(0 < r["kld"]["band"]["short"] < 1e-3)
        self.assertEqual((r["kld"]["chunk"], r["kld"]["builds_recorded"]), (128, True))
        self.assertEqual(r["kld"]["captures"]["a"]["short"], "instrument/ctl.26.12.2-x.a.short.json")
        self.assertEqual(r["greedy_repeat"]["differ"], list(range(len(b.GREEDY))))
        self.assertEqual(r["greedy_repeat"]["identical"], 0)

    def test_instrument_step_refuses_a_band_that_measures_nothing(self):
        """A CHUNK at or over the echo prefill's cap, or the config's own width, changes nothing, so it is refused
        before any boot; a chunk capture equal to a writes no file."""
        out = self.inkling()
        booted = self.instrument_fakes({"a": [0.5, 0.5], "b": [0.5, 0.5], "chunk": [0.5, 0.5]})
        for argv, chunk in ((["/b/26.12.2-x/mlx-serve"], 256), (["/b/26.12.2-x/mlx-serve"], 512),
                            (["/b/26.12.2-x/mlx-serve", "--prefill-chunk", "128"], 128)):
            with self.assertRaises(SystemExit) as e:
                b.instrument({"name": "ctl", "argv": argv}, chunk)
            self.assertIn("does not change a KLD capture's prefill", str(e.exception))
        self.assertEqual(booted, [])
        with self.assertRaises(SystemExit) as e:
            b.instrument({"name": "ctl", "argv": ["/b/26.12.2-x/mlx-serve"]}, 128)
        self.assertIn("measured no band; no file written", str(e.exception))
        self.assertFalse((out / "instrument" / "26.12.2-x.json").exists())

    def test_instrument_from(self):
        """`bench.py instrument GREEDY A B CHUNK` reads a config's greedy runs (records of a run time; void rows left
        out), the A/A captures' KLD and the CHUNK capture's band, and writes instrument/BUILD.json; runs on two
        binaries, one run, captures on another build or of another binary, or a capture named twice refuse."""
        argv = ["/b/26.12.1-stock/mlx-serve"]
        led = [{"name": "nomtp", "t": t, "cfg": {"argv": argv}, "prov": {"bin_sha256": "abc", "harness": "h"}}
               for t in ("t1", "t2")]
        void = {**led[0], "t": "t0", "flags": ["BACKUP_RUNNING"], "prov": {"bin_sha256": "zzz"}}
        (self.d / "outputs").mkdir()
        recs = [{"w": "greedy", "text": f"a{i}", "reasoning": ""} for i in range(6)]  # a warm-up before `t`
        recs += [{"w": "greedy", "t": t, "text": f"a{i}" if i or t == "t1" else "b", "reasoning": ""}
                 for t in ("t1", "t2") for i in range(6)] + [{"w": "t1", "t": "t1", "text": "x", "reasoning": ""}]
        (self.d / "outputs" / "nomtp.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
        for n, body in (("aa1", cap()), ("aa2", cap(0.0)), ("c128", cap(0.015, 8.22))):
            for part in ("short", "long"):
                (self.d / "kld" / f"{n}.{part}.json").write_text(body)
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps({"prefill_chunk": "128"}))
        b.LEDGER.write_text("".join(json.dumps(r) + "\n" for r in [void] + led))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.instrument_from(["nomtp", "aa1", "aa2", "c128"])
        got = json.loads((self.d / "instrument" / "26.12.1-stock.json").read_text())
        self.assertEqual(got["greedy_repeat"], {"config": "nomtp", "runs": 2, "prompts": 6, "identical": 5,
                                                "differ": [0]})  # the warm-up's block before the runs left out
        self.assertEqual(got["kld"]["aa"], {"short": 0.0, "long": 0.0})
        self.assertEqual(got["kld"]["band"], {"short": 0.015, "long": 0.015})
        self.assertEqual(got["kld"]["chunk"], 128)
        self.assertAlmostEqual(got["ppl"]["a"]["long"], 8.2)
        self.assertAlmostEqual(got["ppl"]["chunk"]["short"], 8.22)
        self.assertFalse(got["kld"]["builds_recorded"])
        self.assertIsNone(b.instrument_missing(self.d, "26.12.1-stock", ["abc"]))
        self.assertIn("greedy 5/6 prompts repeat over 2 runs (reported, not gated)", out.getvalue())
        p = self.d / "instrument" / "26.12.1-stock.json"
        p.write_text(json.dumps({**got, "legacy": True}))  # marked by hand: a new check of the same binary keeps it
        with contextlib.redirect_stdout(io.StringIO()):
            b.instrument_from(["nomtp", "aa1", "aa2", "c128"])
        self.assertIs(json.loads(p.read_text()).get("legacy"), True)
        p.write_text(json.dumps({**got, "legacy": True, "bin_sha256": "other"}))  # of another binary: dropped
        with contextlib.redirect_stdout(io.StringIO()):
            b.instrument_from(["nomtp", "aa1", "aa2", "c128"])
        self.assertNotIn("legacy", json.loads(p.read_text()))
        def refuse(*args):
            with self.assertRaises(SystemExit) as e:
                b.instrument_from(list(args or ["nomtp", "aa1", "aa2", "c128"]))
            return str(e.exception)
        for width in ("256", None):
            (self.d / "kld" / "c128.prov.json").write_text(json.dumps({"prefill_chunk": width}))
            self.assertIn("needs one under 256", refuse())
        (self.d / "kld" / "aa1.prov.json").write_text(json.dumps({"prefill_chunk": "128"}))
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps({"prefill_chunk": "128"}))
        self.assertIn("other than aa1's (128)", refuse())
        (self.d / "kld" / "aa1.prov.json").write_text(json.dumps({"argv": ["x", "--port", "1"]}))
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps(
            {"prefill_chunk": "128", "argv": ["x", "--port", "1", "--kv-bits", "8", "--prefill-chunk", "128"]}))
        self.assertIn("differs from aa1 in more than --prefill-chunk", refuse())
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps({"prefill_chunk": "128"}))
        (self.d / "kld" / "aa1.prov.json").unlink()
        for part in ("short", "long"):
            (self.d / "kld" / f"c128.{part}.json").write_text(cap(0.0))
        self.assertIn("reads KLD 0: no band", refuse())
        self.assertIn("must be three captures", refuse("nomtp", "aa1", "aa1", "c128"))
        (self.d / "kld" / "aa1.prov.json").write_text(json.dumps({"bin_sha256": "abc"}))
        (self.d / "kld" / "aa2.prov.json").write_text(json.dumps({"bin_sha256": "def"}))
        self.assertIn("aa2 ran on another binary than nomtp's runs (abc)", refuse())
        (self.d / "kld" / "aa2.prov.json").write_text(json.dumps({"engine": "26.12.2-stock"}))
        self.assertIn("the captures ran on 26.12.2-stock", refuse())
        b.LEDGER.write_text(json.dumps(led[0]) + "\n" + json.dumps({**led[1], "prov": {"bin_sha256": "x"}}) + "\n")
        self.assertIn("2 ledger rows on 2 binaries", refuse())
        self.assertIn("0 ledger rows", refuse("gone", "aa1", "aa2", "c128"))

    def test_instrument_records_each_capture_and_the_band_its_pack_and_launch(self):
        """Each boot's capture gets a record beside it, as kld's NAME.prov.json and kldref's release.prov.json do:
        what ran, its pack, its launch and environment, and each part's sha256. BUILD.json names the pack and the
        launch its band was measured on. Before, a capture held only upstream's {top, docs}, and a band no pack."""
        out = self.inkling()
        self.instrument_fakes({"a": [0.5, 0.5], "b": [0.5, 0.5], "chunk": [0.5, 0.52]})
        ident = {"pack_config_sha256": "c" * 64, "pack_index_sha256": None, "pack_recipe_sha256": None,
                 "pack_files_sha256": "d" * 64, "pack_files": 7}
        patch(self, provenance=lambda c: {"bin_sha256": "f" * 64, "engine": "26.12.2", "harness": "abc",
                                          "harness_repo": "deep-mountain", **ident})
        argv = ["/b/26.12.2-x/mlx-serve", "--model", "/m/Pack-8bit", "--port", "8001", "--ctx-size", "262144",
                "--prefill-chunk", "8192"]
        b.instrument({"name": "ctl", "argv": argv, "env_all": {"A": "1", "MLX_SERVE_API_KEY": "k"}}, 128)
        r = json.loads((out / "instrument" / "26.12.2-x.json").read_text())
        self.assertEqual(r["pack"], {"name": "Pack-8bit", **ident})
        self.assertEqual(r["launch"], {"flags": "--ctx-size 262144 --prefill-chunk 8192", "env": {"A": "1"}})
        for arm, width in (("a", "8192"), ("b", "8192"), ("chunk", "128")):
            self.assertEqual(r["kld"]["records"][arm], f"instrument/ctl.26.12.2-x.{arm}.prov.json")
            rec = json.loads((out / r["kld"]["records"][arm]).read_text())
            self.assertEqual((rec["pack_files_sha256"], rec["prefill_chunk"], rec["engine"], rec["release"]),
                             ("d" * 64, width, "26.12.2-x", "26.12.2"))
            self.assertEqual(rec["sha256"], {p: b.sha256(out / r["kld"]["captures"][arm][p]) for p in b.PARTS})
            self.assertNotIn("MLX_SERVE_API_KEY", json.dumps(rec))
        self.assertIsNone(b.instrument_missing(out, "26.12.2-x", ["f" * 64]))

    def test_instrument_from_names_the_pack_and_launch_of_its_a_capture(self):
        """`bench.py instrument GREEDY A B CHUNK` names the band's pack and launch from A's record (kld's
        NAME.prov.json), and each capture's record; a capture from before kld kept one names neither."""
        argv = ["/b/26.12.1-stock/mlx-serve"]
        led = [{"name": "nomtp", "t": t, "cfg": {"argv": argv}, "prov": {"bin_sha256": "abc", "harness": "h"}}
               for t in ("t1", "t2")]
        b.LEDGER.write_text("".join(json.dumps(r) + "\n" for r in led))
        (self.d / "outputs").mkdir()
        (self.d / "outputs" / "nomtp.jsonl").write_text("".join(
            json.dumps({"w": "greedy", "t": t, "text": f"a{i}", "reasoning": ""}) + "\n" for t in ("t1", "t2")
            for i in range(6)))
        for n, body in (("aa1", cap()), ("aa2", cap(0.0)), ("c128", cap(0.015, 8.22))):
            for part in ("short", "long"):
                (self.d / "kld" / f"{n}.{part}.json").write_text(body)
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps({"prefill_chunk": "128"}))
        with contextlib.redirect_stdout(io.StringIO()):
            b.instrument_from(["nomtp", "aa1", "aa2", "c128"])
        got = json.loads((self.d / "instrument" / "26.12.1-stock.json").read_text())
        self.assertEqual((got["pack"], got["launch"]), (None, None))
        a_argv = [argv[0], "--model", "/m/Pack-8bit", "--ctx-size", "262144"]
        rec = {"bin_sha256": "abc", "pack_files_sha256": "d" * 64, "env_all": {"A": "1"}}
        (self.d / "kld" / "aa1.prov.json").write_text(json.dumps({**rec, "argv": a_argv}))
        (self.d / "kld" / "c128.prov.json").write_text(json.dumps(
            {**rec, "argv": a_argv + ["--prefill-chunk", "128"], "prefill_chunk": "128"}))
        with contextlib.redirect_stdout(io.StringIO()):
            b.instrument_from(["nomtp", "aa1", "aa2", "c128"])
        got = json.loads((self.d / "instrument" / "26.12.1-stock.json").read_text())
        self.assertEqual(got["pack"], {"name": "Pack-8bit", "pack_config_sha256": None, "pack_index_sha256": None,
                                       "pack_recipe_sha256": None, "pack_files_sha256": "d" * 64, "pack_files": None})
        self.assertEqual(got["launch"], {"flags": "--ctx-size 262144", "env": {"A": "1"}})
        self.assertEqual(got["kld"]["records"], {"a": "kld/aa1.prov.json", "b": None, "chunk": "kld/c128.prov.json"})

    def test_compare_both_parts(self):
        """kldcompare scores NAME against REF, short then long; a missing run or a failed compare exits by name."""
        for n in ("control", "cand", "bad"):
            for part in ("short", "long"):
                (self.d / "kld" / f"{n}.{part}.json").write_text(cap())
        write_instrument(self.d, bin_sha256="abc")
        builds = ["26.12.1-stock"] * 2
        with self.assertRaises(SystemExit) as e:  # captures with no sha256, named by --engine, are legacy
            b.kld_compare("control", "cand", builds)
        self.assertIn("legacy", str(e.exception))
        write_instrument(self.d, bin_sha256="abc", legacy=True)
        with contextlib.redirect_stdout(io.StringIO()):
            b.kld_compare("control", "cand", builds)
        self.assertEqual((self.d / "kld" / "compared.log").read_text().splitlines(),
                         ["control.short.json cand.short.json", "control.long.json cand.long.json"])
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "missing", builds)
        self.assertIn("missing.short.json", str(e.exception))
        self.assertIn("run kld:CONFIG for control and for missing", str(e.exception))
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "bad", builds)
        self.assertIn("compare failed: bad against control, short", str(e.exception))
        b.KLD_PY = self.d / "gone.py"
        with self.assertRaises(SystemExit) as e:
            b.kld_compare("control", "cand", builds)
        self.assertIn("sh ../../bench/build.sh", str(e.exception))

    def test_engine_of(self):
        """A binary's release, from the one version string inside it; none when it names two, or is gone."""
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "mlx-serve"
            p.write_bytes(b"\0lib 1.2.3-x\0mlx-serve %s\x0026.12.2-dev-v26122i\0 (fast)\0")
            self.assertEqual(b.engine_of(p), "26.12.2")
            p.write_bytes(b"\x0026.11.4-inkling2-m1-0d116a86\0" b"26.12.2-stock\0")
            self.assertIsNone(b.engine_of(p))  # two releases named: no answer
            self.assertIsNone(b.engine_of(Path(t) / "absent"))



def setUpModule():
    # serve() leaves its server's Popen and log file to the process's end, as a window does, and bench.py reads a
    # ledger with open() in a comprehension. Set here, inside the runner's own warning filters, so it holds.
    warnings.simplefilter("ignore", ResourceWarning)


class KvMem(unittest.TestCase):
    """kvmem's readings, cut and arithmetic, and the step against stand-ins for the server and ioreg."""
    def setUp(self):
        use(qwen4_settings(), qwen4_noise())
        patch(self, time=Clock, TOK=FakeTok(), SETTLE_SPAN=b.SETTLE_SPAN, SETTLE_MAX_S=b.SETTLE_MAX_S)

    def test_settled(self):
        """The median of the first five reads in a row within the span; a missing read is skipped; reads that never
        hold give the last five's median, marked unsettled. The clock moves only when settled() sleeps, one read a
        second, so how many reads fit does not depend on how fast this machine runs (it read 500, the median of four,
        at background QoS)."""
        class Ticks:
            t = 0.0
            monotonic = classmethod(lambda c: c.t)
            sleep = classmethod(lambda c, s: setattr(c, "t", c.t + s))
        patch(self, time=Ticks)
        b.SETTLE_SPAN = 32
        reads = iter([100, 600, 1000, None, 1010, 1005, 1000, 1020, 2000])
        self.assertEqual(b.settled(lambda: next(reads)), (1005, True, 7))
        b.SETTLE_MAX_S, Ticks.t = 6, 0.0
        flip = iter([0, 1000] * 100)
        self.assertEqual(b.settled(lambda: next(flip)), (1000, False, 7))  # the last five: 1000 0 1000 0 1000

    def test_cut_to_tokens(self):
        for text in ("ab " * 200000, "abcdefgh " * 100000):
            with self.subTest(chars_a_token=len(text.split(" ")[0]) + 1):
                n = b.TOK.count(b.cut_to_tokens(text, 64000))
                self.assertLessEqual(abs(n - 64000), 640)
        with self.assertRaises(SystemExit):
            b.cut_to_tokens("ab " * 1000, 64000)

    @staticmethod
    def point(n, gpu, kv=None, active=None, cached=None, ok=True):
        props = {k: v for k, v in (("kv_cache_bytes", kv), ("active_bytes", active)) if v is not None}
        return {"prompt_tokens": n, "cached": cached, "gpu_in_use": gpu, "settled": ok, "props": props}

    def test_rates(self):
        """Bytes a token from 64K to 128K, from idle to 64K, and from 64K to 128K in MLX's active memory and the
        server's KV count; None without a reading."""
        p = self.point
        rates = b.kv_rates([p(0, 40_000_000_000), p(64_000, 41_400_000_000, 1_350_000_000, 30_000_000_000),
                            p(128_000, 42_750_000_000, 2_700_000_000, 31_280_000_000)])
        self.assertEqual(rates, {"bytes_per_token": 21094, "bytes_per_token_from_idle": 21875,
                                 "active_bytes_per_token": 20000, "server_kv_bytes_per_token": 21094})
        self.assertEqual(b.kv_rates([p(0, 1), p(10, 2), p(None, 3)])["bytes_per_token"], None)
        self.assertEqual(b.kv_rates([p(0, 1), p(None, 2), p(20, 3)])["bytes_per_token"], None)
        self.assertIsNone(b.kv_rates([p(0, 1), p(10, 2), p(20, 3)])["server_kv_bytes_per_token"])

    def test_doubts(self):
        """A clean run has none. A missing or unsettled reading, a follow-up that re-read the first prompt, in-use
        memory that grew apart from the server's KV count, and a KV count holding two copies each say so."""
        p = self.point
        doubts = lambda pts: b.kv_doubts(pts, b.kv_rates(pts))
        idle = p(0, 40_000_000_000)
        first = p(64_000, 41_280_000_000, 1_280_000_000)
        self.assertEqual(doubts([idle, first, p(128_000, 42_560_000_000, 2_560_000_000, cached=64_000)]), [])
        got = doubts([p(0, None), first, p(128_000, 42_560_000_000, 2_560_000_000, cached=64_000, ok=False)])
        self.assertEqual(got, ["no in-use memory from ioreg at 0 tokens",
                               f"in-use memory at 128000 tokens did not settle in {b.SETTLE_MAX_S} s"])
        got = doubts([idle, first, p(128_000, 43_840_000_000, 2_560_000_000, cached=0)])
        self.assertEqual(got, ["the follow-up reused 0 of the first 64000 tokens, so the first prompt's KV may be "
                               "held twice", "in-use memory grew 40000 B a token, the server's KV count 20000"])
        two = doubts([idle, first, p(128_000, 43_840_000_000, 3_840_000_000, cached=64_000)])
        self.assertEqual(len(two), 1)
        self.assertTrue(two[0].startswith("the server's KV count grew 40000 B a token but holds 30000 a token at "
                                          "128000: it counts more than one copy"), two)
        self.assertIn("no prompt token count from the server for request 1",
                      doubts([idle, p(None, 41_280_000_000, 1_280_000_000), p(128_000, 1, 2, cached=64_000)]))
        self.assertEqual(doubts([idle, p(64_000, 1), p(128_000, 2, cached=64_000)]),
                         ["no KV count from the server's /props"])

    def test_props(self):
        """/props with the key: its memory and its KV quant, or nothing when the server does not answer."""
        seen = []

        def urlopen(req, timeout):
            seen.append(dict(req.header_items()))
            return io.BytesIO(json.dumps({"memory": {"active_bytes": 5, "kv_cache_bytes": 3},
                                          "settings": {"kv_quant": "8"}}).encode())
        patch(self, urllib.request, urlopen=urlopen)
        self.assertEqual(b.props(), {"active_bytes": 5, "kv_cache_bytes": 3, "kv_quant": "8"})
        self.assertEqual(seen, [{"Authorization": "Bearer " + FAKE_KEY}])
        urllib.request.urlopen = lambda req, timeout: (_ for _ in ()).throw(ConnectionRefusedError())
        self.assertEqual(b.props(), {})

    def test_served_ctx(self):
        """The context the server serves, from /props; None when it does not say, says 0, or does not answer."""
        answers = [{"default_generation_settings": {"model": "qwen4", "n_ctx": 100352}},
                   {"default_generation_settings": {"model": "qwen4"}}, {"default_generation_settings": {"n_ctx": 0}},
                   ConnectionRefusedError()]

        def urlopen(req, timeout):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return io.BytesIO(json.dumps(a).encode())
        patch(self, urllib.request, urlopen=urlopen)
        self.assertEqual([b.served_ctx() for _ in range(4)], [100352, None, None, None])

    def kvmem(self, fail_second=False, n_ctx=None):
        """kvmem() against a server stand-in of context n_ctx whose memory grows 20,000 bytes a token of context, the
        follow-up reusing the first prompt: what it sent, the order of its cuts and reads, its stops, and its row.
        self.written says whether it wrote one."""
        sent, held, events = [], {"tokens": 0, "prev": 0}, []
        self.events = events

        @contextlib.contextmanager
        def request(body, timeout):
            sent.append(body)
            if fail_second and len(sent) == 2:
                raise ConnectionResetError("server gone")
            n = sum(FakeTok().count(m["content"]) + 8 for m in body["messages"]) + 16  # and the chat template's
            held.update(tokens=n, prev=n, cached=held["prev"])
            usage = {"prompt_tokens": n, "prompt_tokens_details": {"cached_tokens": held["cached"]}}
            yield iter([b'data: {"choices": [{"delta": {"content": "OK"}}]}',
                        b'data: {"choices": [{"delta": {}, "finish_reason": "length"}], "usage": ' +
                        json.dumps(usage).encode() + b"}", b"data: [DONE]"])
        cut = b.cut_to_tokens
        out = Path(tempfile.mkdtemp(dir=TMP.name))
        saved = {k: getattr(b, k) for k in ("serve", "stop", "request", "props", "corpus", "cut_to_tokens",
                                            "gpu_in_use", "provenance", "served_ctx", "OUT")}
        b.serve, b.stop, b.request = lambda cfg: events.append("serve"), lambda: events.append("stop"), request
        b.props, b.corpus = lambda: {"kv_cache_bytes": 20_000 * held["tokens"]}, lambda name="gate.txt": "word " * 400000
        b.cut_to_tokens = lambda text, n: events.append("cut") or cut(text, n * 101 // 100)  # 1% over
        b.gpu_in_use = lambda: events.append("read") or 40_000_000_000 + 20_000 * held["tokens"]
        b.provenance, b.served_ctx, b.OUT = lambda cfg: {"pack": "p"}, lambda: n_ctx, out
        try:
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                b.kvmem({"name": "fake", "argv": [sys.executable, "--model", str(out)], "env_all": {}})
            row = rows((out / "kvmem-fake.jsonl").read_text())[-1]
        finally:
            for k, v in saved.items():
                setattr(b, k, v)
            self.written = (out / "kvmem-fake.jsonl").exists()
        self.printed = printed.getvalue()
        return sent, events, row

    def test_kvmem_step(self):
        """One session: a cold unique prompt of ~64K tokens, then a follow-up that grows it to ~128K, each with one
        token out and thinking off, both cut before the first read; memory that grows 20,000 bytes a token of
        context reads as 20,000, with nothing to doubt. The row and the log carry settings kv_theory when the model
        has one."""
        sent, events, row = self.kvmem()
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[1]["messages"][0] == sent[0]["messages"][0])  # ~200K characters: no diff on failure
        self.assertTrue(sent[0]["messages"][0]["content"].startswith("Session "))
        self.assertEqual({(s["max_tokens"], s["reasoning_effort"], s["temperature"]) for s in sent}, {(1, "none", 0)})
        self.assertEqual(events[:3], ["serve", "cut", "cut"])
        self.assertNotIn("cut", events[3:])
        self.assertEqual(events[-1], "stop")
        tokens = [pt["prompt_tokens"] for pt in row["points"]]
        self.assertTrue(63_000 < tokens[1] < 65_500 and 127_000 < tokens[2] < 130_000, tokens)
        self.assertEqual((row["bytes_per_token"], row["bytes_per_token_from_idle"], row["server_kv_bytes_per_token"]),
                         (20_000, 20_000, 20_000))
        self.assertTrue(all(pt["settled"] for pt in row["points"]))
        self.assertEqual((row["doubts"], row["theory"], row["note"], row["prov"]),
                         ([], {"bf16": 21120, "kv8": 11520}, b.KVMEM_NOTE, {"pack": "p"}))
        self.assertIn("in theory (settings kv_theory): 21120 BF16 KV, 11520 8-bit", self.printed)
        use(inkling_settings(), inkling_noise())
        _, _, row = self.kvmem()
        self.assertEqual((row["bytes_per_token"], row["theory"]), (20_000, None))
        self.assertNotIn("in theory", self.printed)

    def test_kvmem_stops_on_failure(self):
        """A request that fails stops the server and writes no row."""
        with self.assertRaises(ConnectionResetError):
            self.kvmem(fail_second=True)
        self.assertEqual(self.events[-1], "stop")
        self.assertFalse(self.written)

    def test_kvmem_fits_the_context(self):
        """Under a context that cannot hold two ~64K prompts, both shrink alike so the grown session and its reply
        fit it, filling most of it; the row records the context and each prompt's size. A context that holds them,
        or one the server does not say, gets ~64K."""
        _, _, row = self.kvmem(n_ctx=100352)
        tokens = [pt["prompt_tokens"] for pt in row["points"]]
        self.assertTrue(0.95 * 100352 < tokens[2] + 1 <= 100352, tokens)
        self.assertLess(abs(tokens[2] - 2 * tokens[1]), 100, tokens)
        self.assertEqual((row["n_ctx"], row["bytes_per_token"]), (100352, 20_000))
        self.assertLess(abs(row["tokens_per_prompt"] - tokens[1]), 0.02 * tokens[1], tokens)
        for n_ctx in (None, 1_048_576):
            with self.subTest(n_ctx=n_ctx):
                _, _, row = self.kvmem(n_ctx=n_ctx)
                self.assertEqual((row["n_ctx"], row["tokens_per_prompt"]), (n_ctx, 64_000))


class Probe(unittest.TestCase):
    def test_timed_rotates_and_skips_the_warm_rounds(self):
        """Each round runs every arm once, starting one later each round; warm rounds are not timed."""
        import probe
        clock, order = [0.0], []
        steps = {"a": iter([0.001, 5, 3, 4]), "b": iter([0.001, 2, 6, 1]), "c": iter([0.001, 7, 7, 7])}

        def arm(name):
            def run():
                order.append(name)
                clock[0] += next(steps[name])
            return run
        patch(self, probe, time=type("T", (), {"perf_counter": staticmethod(lambda: clock[0])}))
        times = probe.timed({n: arm(n) for n in "abc"}, rounds=3, warm=1)
        self.assertEqual("".join(order), "abc" "bca" "cab" "abc")
        self.assertEqual(times, {"a": [5, 3, 4], "b": [2, 6, 1], "c": [7, 7, 7]})


SLEEP_C = "#include <unistd.h>\nint main(void) { sleep(30); return 0; }\n"


def sleeper(test, name="sleep"):
    """The pid of a process that sleeps 30 s under `name`, in a process group of its own: sleep itself, or a program
    built here under the server's name (a copy of sleep will not do: macOS kills a copied system binary, and a script
    runs as its shell). Its parent exits at once, so the system reaps it once killed: pgrep -g never sees a zombie."""
    exe = shutil.which("sleep")
    if name != "sleep":
        if not shutil.which("cc"):
            test.skipTest("no C compiler to build a stand-in named mlx-serve")
        d = Path(tempfile.mkdtemp(dir=TMP.name))
        (d / "s.c").write_text(SLEEP_C)
        exe = str(d / name)
        subprocess.run(["cc", "-o", exe, str(d / "s.c")], check=True, capture_output=True)
    spawn = ("import subprocess, sys; print(subprocess.Popen(sys.argv[1:], start_new_session=True, "
             "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)")
    pid = int(subprocess.run([sys.executable, "-c", spawn, exe, "30"], capture_output=True, text=True,
                             check=True).stdout)
    test.addCleanup(lambda: b.alive(pid) and os.kill(pid, signal.SIGKILL))
    return pid


def gone(pid, wait=10):
    """Whether pid has ended within `wait` seconds."""
    end = time.monotonic() + wait
    while b.alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not b.alive(pid)


@unittest.mock.patch("sys.platform", "darwin")
@unittest.mock.patch("subprocess.run")
class Admission(unittest.TestCase):
    def test_all_jobs_absent(self, run):
        admitted = unittest.mock.Mock(returncode=0, stdout="legacy\n")
        run.side_effect = [admitted] + [unittest.mock.Mock(returncode=113)] * 3
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("DM_LOGIN_GENERATION", None)
            REAL_OFFLINE()
            self.assertEqual(os.environ["DM_LOGIN_GENERATION"], "legacy")
        self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/python3", "-I", str(b.DM / "serve" / "ownership.py")])
        self.assertEqual([call.args[0] for call in run.call_args_list[1:]],
                         [["/bin/launchctl", "print", job] for job in (
                             "system/com.llmserver.mlx-serve", "system/com.llmserver.mlx-serve-trial",
                             f"gui/{os.getuid()}/com.llmserver.mlx-serve")])

    def test_loaded_or_unknown_job_blocks_start(self, run):
        absent = unittest.mock.Mock(returncode=113)
        for failure in (unittest.mock.Mock(returncode=0), unittest.mock.Mock(returncode=5), OSError(), subprocess.TimeoutExpired([], 10)):
            for prefix in ([], [absent], [absent, absent]):
                run.side_effect = [unittest.mock.Mock(returncode=0, stdout="legacy\n"), *prefix, failure]
                with unittest.mock.patch.dict(os.environ), self.assertRaisesRegex(SystemExit, "refusing to start"):
                    REAL_OFFLINE()

    def test_stale_inherited_owner_blocks_even_if_checker_prints_current(self, run):
        run.side_effect = [unittest.mock.Mock(returncode=0, stdout="a" * 32 + "\n")]
        with unittest.mock.patch.dict(os.environ, DM_LOGIN_GENERATION="legacy"), self.assertRaisesRegex(SystemExit, "login ownership"):
            REAL_OFFLINE()

    def test_refused_or_unknown_owner_blocks_before_job_checks(self, run):
        for failure in (unittest.mock.Mock(returncode=1, stdout="legacy\n"), unittest.mock.Mock(returncode=0, stdout=""),
                        unittest.mock.Mock(returncode=0, stdout="A" * 32 + "\n"), unittest.mock.Mock(returncode=0, stdout="legacy\nextra\n"),
                        OSError(), subprocess.TimeoutExpired([], 10)):
            run.side_effect = [failure]
            with self.assertRaisesRegex(SystemExit, "login ownership"):
                REAL_OFFLINE()


class Lock(unittest.TestCase):
    """The GPU lock's protocol, which needs no macOS tool: serve() refuses before it starts anything. The lock,
    the pidfile, the results home and the model repo's old bench/out are all in a temporary folder."""
    def setUp(self):
        use(inkling_settings(), inkling_noise())
        self.d = Path(tempfile.mkdtemp(dir=TMP.name))
        patch(self, LOCK=self.d / "window.lock", PIDFILE=self.d / "server.pid", OUT=self.d,
              LEGACY_OUT=self.d / "checkout" / "bench" / "out", MLX_PY=Path(sys.executable), time=Clock, SERVER_CHILD=None)

    def serve(self):
        return b.serve({"name": "fake", "argv": [], "env_all": {}})

    def test_every_path_is_temporary(self):
        """No test takes the machine's lock or reads its key: bench's lock, key file, pidfile and results lie in this
        run's temporary folder, outside ~/.mlx-serve, and so do a child bench.py's, whose HOME is in it too."""
        machine = str(Path("~/.mlx-serve").expanduser().resolve())
        self.assertEqual(MACHINE_LOCK, Path("~/.mlx-serve/window.lock").expanduser())
        tmp = str(Path(TMP.name).resolve())
        for p in (b.LOCK, b.KEYFILE, b.PIDFILE, b.OUT, b.LEGACY_OUT, Path(os.environ["BENCH_OUT"]), HOME):
            self.assertTrue(str(p.resolve()).startswith(tmp + os.sep), p)
            self.assertFalse(str(p.resolve()).startswith(machine), p)
        r = subprocess.run([sys.executable, "-c", "import bench; print(bench.LOCK); print(bench.KEYFILE)"],
                           capture_output=True, text=True, cwd=TMP.name, env=child_env(PYTHONPATH=str(HERE)))
        self.assertEqual(r.stdout.split(), [str(HOME / ".mlx-serve" / "window.lock"),
                                            str(HOME / MACHINE_KEYFILE.relative_to(Path.home()))], r.stderr)

    def test_holders(self):
        self.assertFalse(b.held_by_another())
        b.LOCK.mkdir()
        self.assertTrue(b.held_by_another())  # a bare lock: a holder that left no marker
        (b.LOCK / "bench.py").write_text(f"{b.PIDFILE}\n{os.getpid()}\n{b.REPO}\n")
        self.assertTrue(b.lock_is_ours())
        self.assertFalse(b.held_by_another())
        (b.LOCK / "window").write_text(f"{os.getpid()}\n/some/checkout\n")
        self.assertTrue(b.held_by_another())
        self.assertIn("window.sh pid", b.held())

    def test_no_start_beside_another_jobs_lock(self):
        """While another job holds the lock, bench.py starts only as that window's child (BENCH_LOCK_HELD=1) or as a
        CPU slot's job (BENCH_CPU_SLOT); a lock whose window no longer runs does not stop it."""
        with unittest.mock.patch.dict(os.environ):
            for k in ("BENCH_LOCK_HELD", "BENCH_CPU_SLOT"):
                os.environ.pop(k, None)
            self.assertIsNone(b.gpu_busy())
            b.LOCK.mkdir()
            (b.LOCK / "window").write_text(f"{os.getpid()}\n/some/checkout\n")
            self.assertIn("does not start beside it", b.gpu_busy())
            self.assertIn("window.sh pid", b.gpu_busy())
            for k, v in (("BENCH_CPU_SLOT", "a-check"), ("BENCH_LOCK_HELD", "1")):
                with unittest.mock.patch.dict(os.environ, {k: v}):
                    self.assertIsNone(b.gpu_busy(), k)
            with unittest.mock.patch.dict(os.environ, {"BENCH_CPU_SLOT": "", "BENCH_LOCK_HELD": "0"}):
                self.assertIn("does not start beside it", b.gpu_busy())
            gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                                  text=True).stdout.strip()
            (b.LOCK / "window").write_text(f"{gone}\n/some/checkout\n")
            self.assertIsNone(b.gpu_busy())

    def test_a_marker_removed_while_read_is_no_traceback(self):
        """Every bench.py start reads the lock's markers now. A holder that removes its marker between the check that
        it exists and its read leaves a lock with no marker, held as any bare lock is, not a traceback."""
        b.LOCK.mkdir()
        for marker in ("window", "bench.py"):
            (b.LOCK / marker).write_text(f"{os.getpid()}\n/another/checkout\n")
            with unittest.mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
                self.assertEqual(b.holder(), (None, None, None), marker)
                self.assertTrue(b.held_by_another(), marker)
            (b.LOCK / marker).unlink()
        with unittest.mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertIsNone(b.lock_marker())
        (b.LOCK / "bench.py").write_text("")  # take_lock between creating its marker and writing it
        self.assertFalse(b.held_by_another())
        (b.LOCK / "bench.py").write_text(f"{b.LOCK}\n\n/another/checkout\n")  # a pidfile path that is a folder
        self.assertFalse(b.held_by_another())
        (b.LOCK / "bench.py").unlink()
        b.LOCK.rmdir()
        self.assertIsNone(b.holder())

    def test_the_command_line_does_not_start_beside_a_window(self):
        """The real CLI, with a live window's lock in its HOME: every command but `where`, `stop`, `check held` and
        bare usage exits at once and prints nothing, unless it is the window's child or a CPU slot's job."""
        repo = model_repo(inkling_settings(), inkling_noise())
        lock = HOME / ".mlx-serve" / "window.lock"
        lock.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, lock)
        (lock / "window").write_text(f"{os.getpid()}\n/some/checkout\n")
        env = repo_env(repo)
        for args in (["check"], ["noise", "1", "2", "3"], ["plan", "3%"], ["show"]):
            r = bench_cli(*args, env=env)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("does not start beside it", r.stderr, args)
            self.assertEqual(r.stdout, "", args)
        r = bench_cli("check", "held", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("window.sh pid", r.stdout)
        self.assertEqual(bench_cli("where", env=env).returncode, 0)
        r = bench_cli("stop", env=env)  # stop refuses a live window by its own rule, with its own words
        self.assertNotIn("does not start beside it", r.stderr)
        self.assertIn("Stop the window instead", r.stderr)
        r = bench_cli(env=env)  # bare: the usage
        self.assertNotIn("does not start beside it", r.stderr)
        self.assertIn("Measure a model's setup on mlx-serve", r.stderr)
        for extra in ({"BENCH_CPU_SLOT": "a-check"}, {"BENCH_LOCK_HELD": "1"}):
            r = bench_cli("check", env=env | extra)
            self.assertEqual(r.returncode, 0, (extra, r.stderr))
            self.assertNotIn("does not start beside it", r.stderr, extra)

    def test_lock_held_elsewhere(self):
        b.LOCK.mkdir()
        with self.assertRaises(SystemExit) as e:
            self.serve()
        self.assertIn("holds", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())
        self.assertTrue(b.LOCK.is_dir())

    def test_stop_frees_own_stale_lock(self):
        """A lock left by this checkout's serve() with no server running is freed by stop(); another's is kept."""
        quiet(self)
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text(str(b.PIDFILE))
        b.stop()
        self.assertFalse(b.LOCK.exists())
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text("/elsewhere/server.pid")
        b.stop()
        self.assertTrue(b.LOCK.is_dir())

    def test_marker_names_the_checkout(self):
        """Every checkout of a model shares its results home's pidfile, so the marker also names the model repo, and
        the refusal names it."""
        quiet(self)
        b.take_lock()
        self.assertEqual(b.lock_marker(), (str(b.PIDFILE), os.getpid(), str(b.REPO)))
        (b.LOCK / "bench.py").write_text(f"{b.PIDFILE}\n{os.getppid()}\n/another/checkout\n")
        self.assertIn("in /another/checkout", b.held())
        b.stop()
        self.assertTrue(b.LOCK.is_dir())  # a live holder is never ours

    def test_stop_finds_a_server_started_before_migration(self):
        """In a model repo not yet migrated, stop() stops the server its bench/out records, and frees that lock."""
        quiet(self)
        pid = sleeper(self, "mlx-serve")
        b.LEGACY_OUT.mkdir(parents=True)
        (b.LEGACY_OUT / "server.pid").write_text(str(pid))
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text(str(b.LEGACY_OUT / "server.pid"))
        b.stop()
        self.assertTrue(gone(pid))
        self.assertFalse((b.LEGACY_OUT / "server.pid").exists())
        self.assertFalse(b.LOCK.exists())

    def test_held_lock_kills_nothing(self):
        """Another job's lock refuses before stop(), so the server this checkout started keeps running."""
        b.PIDFILE.write_text("999999999")
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text("/elsewhere/server.pid")
        with self.assertRaises(SystemExit) as e:
            self.serve()
        self.assertIn("holds", str(e.exception))
        self.assertIn("/elsewhere/server.pid", str(e.exception))
        self.assertTrue(b.PIDFILE.exists())

    def test_live_holder_in_this_checkout_is_not_ours(self):
        """A lock a running kldref or probe, or a serve still booting, holds in this checkout survives stop() and
        refuses serve(); once its holder has exited, stop() frees it."""
        quiet(self)
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text(f"{b.PIDFILE}\n{os.getppid()}\n")
        b.stop()
        self.assertTrue(b.LOCK.is_dir())
        with self.assertRaises(SystemExit) as e:
            self.serve()
        self.assertIn(f"pid {os.getppid()}", str(e.exception))
        done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        (b.LOCK / "bench.py").write_text(f"{b.PIDFILE}\n{done.stdout.strip()}\n")
        b.stop()
        self.assertFalse(b.LOCK.exists())

    def test_stop_refuses_under_a_live_window(self):
        """Run outside it, stop() leaves a live window's step server alone; the window's own stop kills it."""
        pid = sleeper(self, "mlx-serve")
        b.PIDFILE.write_text(str(pid))
        b.LOCK.mkdir()
        (b.LOCK / "window").write_text(f"{os.getppid()}\n/elsewhere/bench\n")
        with self.assertRaises(SystemExit) as e:
            b.stop()
        self.assertIn(f"window.sh pid {os.getppid()} in /elsewhere/bench", str(e.exception))
        self.assertTrue(b.PIDFILE.exists())
        self.assertTrue(b.alive(pid))
        self.assertIn(f"window.sh pid {os.getppid()}", b.held())
        with unittest.mock.patch.dict(os.environ, {"BENCH_LOCK_HELD": "1"}), \
                contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        self.assertFalse(b.PIDFILE.exists())
        self.assertTrue(gone(pid))

    def test_stop_kills_only_mlx_serve(self):
        """A different session leader at the recorded pid needs investigation."""
        pid = sleeper(self)
        b.PIDFILE.write_text(str(pid))
        with self.assertRaisesRegex(SystemExit, "cannot verify"):
            b.stop()
        time.sleep(0.2)
        self.assertTrue(b.alive(pid))
        self.assertTrue(b.PIDFILE.exists())

    def simulated_group(self):
        quiet(self)
        sent = unittest.mock.Mock()
        patch(self, b.os, killpg=sent, getpgid=lambda pid: pid, getsid=lambda pid: pid)
        patch(self, group_alive=lambda pid: True, comm=lambda pid, recorded: "/bin/mlx-serve", sh=lambda *cmd: "",
              time=unittest.mock.Mock(), other_servers=lambda: [], quiet=lambda: None)
        return sent

    def test_invalid_or_uncertain_group_is_never_signalled(self):
        sent = self.simulated_group()
        b.take_lock()
        for raw in ("", "0", "1", "-2", "2147483648", str(os.getpgrp()), str(os.getpid())):
            b.PIDFILE.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(SystemExit):
                b.stop()
        b.PIDFILE.write_text("424242")
        with unittest.mock.patch.object(b, "group_alive", return_value=False), \
                unittest.mock.patch.object(b, "alive", return_value=True), self.assertRaisesRegex(SystemExit, "cannot verify"):
            b.stop()
        for name in ("", "/tmp/another-mlx-serve"):
            with unittest.mock.patch.object(b, "comm", return_value=name), self.assertRaises(SystemExit):
                b.stop()
        with unittest.mock.patch.object(os, "getpgid", return_value=42), self.assertRaises(SystemExit):
            b.stop()
        with unittest.mock.patch.object(os, "getsid", side_effect=ProcessLookupError), self.assertRaises(SystemExit):
            b.stop()
        sent.assert_not_called()
        self.assertTrue(b.LOCK.exists() and b.PIDFILE.exists())

    def test_reused_pid_with_the_same_name(self):
        ps = subprocess.CompletedProcess([], 0, "Thu Jan  1 00:00:30 1970    /tmp/mlx-serve\n", "")
        with unittest.mock.patch.object(subprocess, "run", return_value=ps):
            self.assertEqual(b.comm(424242, 30), "/tmp/mlx-serve")
            self.assertEqual(b.comm(424242, 29), "")
            ps.stdout = "unreadable date /tmp/mlx-serve\n"
            self.assertEqual(b.comm(424242, 30), "")

    def test_stop_requires_group_exit_even_after_kill(self):
        sent = self.simulated_group()
        b.take_lock()
        b.PIDFILE.write_text("424242")
        sent.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            b.stop()
        self.assertTrue(b.LOCK.exists() and b.PIDFILE.exists())
        sent.reset_mock(side_effect=True)
        with self.assertRaisesRegex(SystemExit, "survived SIGKILL"):
            b.stop()
        self.assertEqual([c.args[1] for c in sent.call_args_list], [signal.SIGTERM, signal.SIGKILL])
        self.assertTrue(b.LOCK.exists() and b.PIDFILE.exists())
        sent.reset_mock()
        patch(self, group_alive=lambda pid: sent.call_count < 2)
        b.stop()
        self.assertEqual(sent.call_count, 2)
        self.assertFalse(b.LOCK.exists() or b.PIDFILE.exists())

    def test_force_checks_the_leader_again(self):
        sent = self.simulated_group()
        b.take_lock()
        b.PIDFILE.write_text("424242")
        patch(self, comm=lambda pid, recorded: "" if sent.called else "mlx-serve")
        with self.assertRaisesRegex(SystemExit, "cannot verify"):
            b.stop()
        sent.assert_called_once_with(424242, signal.SIGTERM)
        self.assertTrue(b.LOCK.exists() and b.PIDFILE.exists())

    def test_failed_pid_publication_stops_child_before_unlock(self):
        sent = self.simulated_group()
        child = unittest.mock.Mock(pid=424242)
        patch(self, subprocess, Popen=unittest.mock.Mock(return_value=child),
              run=lambda *a, **kw: subprocess.CompletedProcess([], 1, b"", b""))
        pending = b.PIDFILE.with_suffix(".pid.pending")
        for window in (False, True):
            with self.subTest(window=window), unittest.mock.patch.dict(os.environ, BENCH_LOCK_HELD=str(int(window))), \
                    unittest.mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
                if window:
                    b.LOCK.mkdir()
                    (b.LOCK / "window").write_text(f"{os.getpid()}\n{b.REPO}\n")
                sent.reset_mock()
                sent.side_effect = lambda *a: self.assertTrue(b.LOCK.exists())
                patch(self, group_alive=lambda pid: not sent.called)
                with self.assertRaisesRegex(OSError, "disk full"):
                    self.serve()
                sent.assert_called_once_with(child.pid, signal.SIGTERM)
                self.assertFalse(b.PIDFILE.exists() or pending.exists())
                self.assertEqual(b.LOCK.exists(), window)
        sent.side_effect = PermissionError
        patch(self, group_alive=lambda pid: True)
        with unittest.mock.patch.dict(os.environ, BENCH_LOCK_HELD="1"), contextlib.redirect_stderr(io.StringIO()), \
                unittest.mock.patch.object(Path, "replace", side_effect=OSError), self.assertRaises(PermissionError):
            self.serve()
        self.assertEqual(pending.read_text(), str(child.pid))
        with unittest.mock.patch.dict(os.environ, BENCH_LOCK_HELD="1"), self.assertRaisesRegex(SystemExit, "incomplete"):
            b.stop()
        self.assertTrue(b.LOCK.exists())

    def test_failed_inspection_refuses_launch(self):
        quiet(self)
        with unittest.mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 2, "", "")):
            with self.assertRaisesRegex(SystemExit, "cannot inspect running"):
                self.serve()
            patch(self, other_servers=lambda: [], quiet=lambda: None)
            with self.assertRaisesRegex(SystemExit, "cannot inspect port"):
                self.serve()
        self.assertFalse(b.LOCK.exists())

    def test_failed_group_lookup_keeps_record(self):
        quiet(self)
        b.take_lock()
        b.PIDFILE.write_text("424242")
        with unittest.mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 2, "", "")), \
                unittest.mock.patch.object(os, "killpg") as sent, self.assertRaisesRegex(SystemExit, "cannot inspect"):
            b.stop()
        sent.assert_not_called()
        self.assertTrue(b.LOCK.exists() and b.PIDFILE.exists())

    def test_service_admission_even_in_a_window(self):
        self.reference()
        patch(self, require_service_offline=unittest.mock.Mock(side_effect=SystemExit("loaded job")),
              env_state=lambda: {"ac": True})
        with unittest.mock.patch.dict(os.environ, BENCH_LOCK_HELD="1"):
            for start in (self.serve, b.probe, b.kldref):
                with self.subTest(start=start), self.assertRaisesRegex(SystemExit, "loaded job"):
                    start()

    def test_handoff_during_quiet_blocks_launch_and_frees_lock(self):
        quiet(self)
        def handoff():
            b.require_service_offline.side_effect = SystemExit("stale generation")
        patch(self, require_service_offline=unittest.mock.Mock(), other_servers=lambda: [], quiet=handoff,
              key=unittest.mock.Mock())
        with unittest.mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "")), \
                unittest.mock.patch.object(subprocess, "Popen") as launch, self.assertRaisesRegex(SystemExit, "stale"):
            self.serve()
        launch.assert_not_called()
        b.key.assert_not_called()
        self.assertFalse(b.LOCK.exists() or b.PIDFILE.exists())

    def test_handoff_between_captures_refuses_delayed_collector(self):
        self.reference()
        quiet(self)
        got = []
        self.collector(got)
        def owner():
            if got:
                sys.exit("stale generation")
        patch(self, REFERENCE_STREAM=False, require_service_offline=owner)
        with self.assertRaisesRegex(SystemExit, "stale"):
            b.kldref()
        self.assertEqual(len(got), 1)
        self.assertFalse(b.LOCK.exists())

    def test_recovery_blocks_starts_but_not_stop(self):
        quiet(self)
        b.take_lock()
        (b.LOCK / "recovery").touch()
        self.assertTrue(b.held_by_another())
        with unittest.mock.patch.dict(os.environ, BENCH_LOCK_HELD="1", BENCH_CPU_SLOT="test"):
            self.assertIn("recovery", b.gpu_busy())
            for start in (self.serve, b.take_lock):
                with self.assertRaisesRegex(SystemExit, "recovery"):
                    start()
            b.stop()
        self.assertTrue((b.LOCK / "recovery").exists())
        self.assertTrue((b.LOCK / "bench.py").exists())

    def reference(self):
        """What kldref reads, in the test's folder: reference weights, mlx-lm's python and the frozen corpus."""
        (self.d / "ref").mkdir()
        for f in b.KLD_FILES:
            (self.d / "corpus" / "kld" / f).parent.mkdir(parents=True, exist_ok=True)
            (self.d / "corpus" / "kld" / f).write_text("x")
        patch(self, REFERENCE=self.d / "ref", MLXLM_PY=Path(sys.executable), quiet=lambda: None)

    def driver(self, call):
        """A bench.py process on this test's fixture model repo, its lock, pidfile and results in the test's folder
        and its helpers (probe.py, mlxlm_collect.py) the stand-ins there, that runs `call`."""
        code = (f"import sys; sys.path.insert(0, {str(HERE)!r}); import bench as b; from pathlib import Path\n"
                f"d = Path({str(self.d)!r}); b.LOCK, b.PIDFILE, b.OUT, b.HERE = d / 'window.lock', d / 'server.pid', d, d\n"
                f"b.REFERENCE, b.MLXLM_PY, b.MLX_PY = d / 'ref', Path(sys.executable), Path(sys.executable)\n"
                f"b.require_service_offline = lambda: None\n"
                f"b.gpu_sharers, b.MAX_LOAD1 = (lambda: []), 1e9\n{call}\n")  # the machine's MLX and load are not the test's
        return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=child_env(**repo_env()))

    def term_stops_the_child(self, p, pidfile):
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.05)
        child = int(pidfile.read_text())
        self.assertTrue(b.LOCK.is_dir())
        p.send_signal(signal.SIGTERM)
        p.wait(10)
        time.sleep(0.2)
        self.assertFalse(b.LOCK.exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_kldref_term_stops_its_child(self):
        """A TERM to kldref's bench.py alone stops mlx-lm before the lock is freed, not after."""
        self.reference()
        (self.d / "mlxlm_collect.py").write_text(
            "import os, sys, time\nopen(sys.argv[-1] + '.pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
        p = self.driver("b.kldref()")
        self.term_stops_the_child(p, self.d / "kld" / "release.short.json.pid")

    def collector(self, seen, fail=None):
        """A stand-in for kldref's subprocess: each mlxlm_collect.py or test_mlxlm_collect.py command and whether
        the lock was held go to seen; the collector writes its JSON and, with --prov, its record, except where its
        command holds fail, which exits 1 as subprocess.run reports it: CalledProcessError with check=True, else a
        return code that only a caller who reads it sees. git answers nothing."""
        class Sub:
            @staticmethod
            def run(c, check=False, **kw):
                if c[0] == "git":
                    return type("R", (), {"stdout": ""})
                seen.append((c, b.LOCK.is_dir()))
                if fail and fail in c:
                    if check:
                        raise subprocess.CalledProcessError(1, c)
                    return subprocess.CompletedProcess(c, 1)
                if "--gate" in c:
                    return
                i = c.index(str(b.REFERENCE)) + 1
                if c[i] == "--prov":
                    Path(c[i + 1]).write_text(json.dumps({"mlx": "0.32.5", "stream": "--stream" in c}))
                    i += 2
                Path(c[i]).write_text(cap())
        patch(self, subprocess=Sub)

    def test_the_stream_test_loads_mlx_only_when_asked(self):
        """test_mlxlm_collect.py imports mlx only with DM_METAL_TESTS=1 or kldref's --gate: check.sh runs every
        test_*.py, beside scored windows too, and must load nothing that touches the GPU. A stand-in mlx records each
        import, and fails it, so the real one never loads here."""
        fake = Path(tempfile.mkdtemp(dir=TMP.name))
        (fake / "mlx").mkdir()
        seen = fake / "imported"
        (fake / "mlx" / "__init__.py").write_text(
            f"open({str(seen)!r}, 'a').write('mlx\\n')\nraise ImportError('stand-in')\n")
        env = {k: v for k, v in os.environ.items() if k != "DM_METAL_TESTS"}
        run = lambda *args, **extra: subprocess.run([sys.executable, str(b.HERE / "test_mlxlm_collect.py"), *args],
                                                    env={**env, "PYTHONPATH": str(fake), **extra}, capture_output=True)
        self.assertEqual(run().returncode, 0)  # every test skips
        self.assertFalse(seen.exists(), "imported mlx without DM_METAL_TESTS=1")
        self.assertEqual(run(DM_METAL_TESTS="1").returncode, 0)
        self.assertEqual(seen.read_text(), "mlx\n")
        self.assertEqual(run("--gate").returncode, 1)  # the gate fails a skip
        self.assertEqual(seen.read_text(), "mlx\nmlx\n")

    def test_kldref_takes_lock(self):
        """kldref runs the reference weights on the GPU, so it holds the lock while it runs and refuses another
        job's."""
        self.reference()
        quiet(self)
        got = []
        self.collector(got)
        patch(self, quiet=lambda: got.append(("quiet", b.LOCK.is_dir())))  # it waits for the load and MLX, as every step
        b.kldref()
        self.assertEqual([c if c == "quiet" else "collect" for c, _ in got], ["quiet", "collect", "collect"])
        self.assertEqual([held for _, held in got], [True, True, True])
        self.assertFalse(b.LOCK.exists())
        b.LOCK.mkdir()
        with self.assertRaises(SystemExit):
            b.kldref()
        self.assertEqual(len(got), 3)
        self.assertTrue(b.LOCK.is_dir())
        b.LOCK.rmdir()

        def refuse():
            got.append(("quiet", b.LOCK.is_dir()))
            sys.exit("load average 9.0 stayed over 4.0 for 600 s; refusing")
        patch(self, quiet=refuse)
        with self.assertRaises(SystemExit):
            b.kldref()
        self.assertEqual(got[-1], ("quiet", True))
        self.assertEqual(len(got), 4)  # no collector runs
        self.assertFalse(b.LOCK.exists())  # a refusal gives the lock back

    def test_kldref_streams_where_settings_say(self):
        """settings reference_stream runs both of kldref's passes a layer at a time (mlxlm_collect.py --stream),
        after the exactness test passes with the same python (test_mlxlm_collect.py --gate, where a skip fails)."""
        self.reference()
        quiet(self)
        got = []
        self.collector(got)
        for stream in (False, True):
            patch(self, REFERENCE_STREAM=stream)
            b.kldref()
        self.assertEqual([("--gate" in c, "--stream" in c) for c, _ in got],
                         [(False, False), (False, False), (True, False), (False, True), (False, True)])
        self.assertEqual(got[2][0], [str(b.MLXLM_PY), "-I", str(b.HERE / "test_mlxlm_collect.py"), "--gate"])
        got.clear()
        self.collector(got, fail="--gate")
        with self.assertRaises(subprocess.CalledProcessError):  # a gate run without check=True would return 1
            b.kldref()
        self.assertEqual(len(got), 1)  # no collector runs after a failed gate
        self.assertFalse(b.LOCK.exists())

    def test_kldref_records_one_run(self):
        """kldref removes the old pair and its record first, so a failed run leaves no part of an older one; the
        record, written last, names the reference, what ran and each part's sha256."""
        self.reference()
        quiet(self)
        got = []
        self.collector(got)
        patch(self, REFERENCE_STREAM=True)
        b.kldref()
        kld = self.d / "kld"
        rec = json.loads((kld / "release.prov.json").read_text())
        self.assertEqual((rec["reference"], rec["mlx"], rec["stream"]), (str(b.REFERENCE), "0.32.5", True))
        self.assertEqual(rec["sha256"], {part: b.sha256(kld / f"release.{part}.json") for part in b.PARTS})
        self.assertFalse((kld / "release.run.json").exists())
        self.collector(got, fail=str(kld / "release.long.json"))
        with self.assertRaises(subprocess.CalledProcessError):
            b.kldref()
        self.assertEqual(sorted(p.name for p in kld.iterdir()), ["release.short.json"])
        self.collector(got, fail=str(kld / "release.short.json"))  # each collector call stops kldref when it fails
        with self.assertRaises(subprocess.CalledProcessError):
            b.kldref()
        self.assertEqual(list(kld.iterdir()), [])

    def run_probe(self, others=(), ac=True):
        """probe() with stand-ins for its two commands, the probe and git, and for the running servers and the power:
        each run's argv and whether the lock was held (also in self.seen), and the row it wrote."""
        self.seen = seen = []

        class Sub:
            PIPE = subprocess.PIPE

            @staticmethod
            def run(cmd, **kw):
                seen.append((cmd, b.LOCK.is_dir()))
                row = {"device": "gpu", "matmul_tflops": {"4096": 9.1}, "read_gbps": {"2": 361.0},
                       "read_gbps_median": {"2": 358.0}}
                return type("R", (), {"stdout": json.dumps(row) + "\n" if "probe.py" in cmd[-1] else "0123456789abcdef\n"})
        saved = {k: getattr(b, k) for k in ("subprocess", "env_state", "quiet", "other_servers")}
        b.subprocess, b.env_state, b.quiet = Sub, (lambda: {"ac": ac}), (lambda: None)
        b.other_servers = lambda: list(others)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                b.probe()
        finally:
            for k, v in saved.items():
                setattr(b, k, v)
        return seen, rows((self.d / "probe.jsonl").read_text())[-1]

    def test_probe_takes_lock(self):
        """Outside a window the probe holds the lock while MLX runs, frees it after, and refuses another job's."""
        seen, row = self.run_probe()
        self.assertEqual(seen[0], ([str(b.MLX_PY), "-I", str(HERE / "probe.py")], True))
        self.assertFalse(b.LOCK.exists())
        self.assertEqual((row["matmul_tflops"], row["read_gbps"], row["harness"], row["harness_repo"]),
                         ({"4096": 9.1}, {"2": 361.0}, "0123456789ab", "deep-mountain"))
        b.LOCK.mkdir()
        with self.assertRaises(SystemExit) as e:
            self.run_probe()
        self.assertIn("holds", str(e.exception))
        self.assertTrue(b.LOCK.is_dir())

    def test_probe_refuses(self):
        """On battery, or outside a window beside a running mlx-serve, the probe runs nothing and takes no lock."""
        for kw, why in (({"ac": False}, "on battery"), ({"others": ["4242"]}, "mlx-serve runs as pid 4242")):
            with self.subTest(**kw), self.assertRaises(SystemExit) as e:
                self.run_probe(**kw)
            self.assertIn(why, str(e.exception))
            self.assertFalse(b.LOCK.exists())
            self.assertEqual(self.seen, [])

    def test_probe_frees_its_own_stale_lock(self):
        """A lock this checkout left behind, its holder gone, is freed and taken anew, as serve() does; another
        checkout's stays and refuses the probe."""
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text(f"{b.PIDFILE}\n999999\n")
        seen, _ = self.run_probe()
        self.assertEqual(seen[0][1], True)
        self.assertFalse(b.LOCK.exists())
        b.LOCK.mkdir()
        (b.LOCK / "bench.py").write_text(f"/elsewhere/server.pid\n{os.getpid()}\n")
        with self.assertRaises(SystemExit):
            self.run_probe()
        self.assertTrue((b.LOCK / "bench.py").exists())

    def test_probe_in_a_window(self):
        """Inside a window the lock is the window's: the probe runs under it, leaves it alone, and asks for no other
        server's end, which the window's own steps see to."""
        b.LOCK.mkdir()
        with unittest.mock.patch.dict(os.environ, {"BENCH_LOCK_HELD": "1"}):
            seen, _ = self.run_probe(others=["4242"])
        self.assertEqual(seen[0][1], True)
        self.assertEqual(list(b.LOCK.iterdir()), [])

    def test_probe_term_stops_its_child(self):
        """A TERM to the probe's bench.py alone stops the MLX process before the lock is freed, not after."""
        (self.d / "probe.py").write_text(
            "import os, sys, time\nopen(sys.argv[0] + '.pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
        p = self.driver("b.MAX_LOAD1, b.env_state = 1e9, lambda: {'ac': True}\nb.other_servers = lambda: []\n"
                        "b.probe()")
        self.term_stops_the_child(p, self.d / "probe.py.pid")


# A stand-in for mlx-serve: it prints a boot log, answers /health, and streams one canned reply whose shape the
# MODE argument picks. It listens on the port it is given, never a production one.
FAKE = r"""
import json, os, random, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
port, mode, boot = int(sys.argv[1]), sys.argv[2], sys.argv[3]
args = sys.argv[4:]
key = os.environ.get(args[args.index("--api-key-env") + 1]) if "--api-key-env" in args else None
strict = "--api-key-strict" in args and mode != "keyless"  # keyless: a build that ignores the key
print(open(boot).read(), flush=True)
if mode == "crash":
    sys.exit(3)
if mode == "warm":  # the n-gram table's read ends a moment after ready
    threading.Thread(target=lambda: (time.sleep(0.5), print("[qwen4] ngram table warm: done, 20.3 GB in 7.4 s "
                                                            "(page cache)", flush=True))).start()
EVENTS = {"ok": [{"choices": [{"delta": {"content": "Hi"}}]}, {"choices": [{"delta": {}, "finish_reason": "length"}]}],
          "error-event": [{"choices": [{"delta": {"content": "Hi"}}]}, {"error": {"message": "GenerationOutOfMemory"}}],
          "no-finish": [{"choices": [{"delta": {"content": "Hi"}}]}],
          "finish-error": [{"choices": [{"delta": {"content": "Hi"}}]}, {"choices": [{"delta": {}, "finish_reason": "error"}]}]}
# ctxN: a context of N tokens, in /props, that each request's prompt and max_tokens must fit (mlx-serve refuses only
# a prompt past it, and cuts max_tokens to fit); ctx: a server whose /props does not say. A word is a token, and a
# message's template 8 more. The answer is max_tokens words, the longest a follow-up then carries.
n_ctx = int(mode[3:]) if mode.startswith("ctx") and mode[3:] else None
# multi: a process that lists two models, its --model pack as org/<folder> and org/other, and loads the one each
# request names (an unlisted name gets the default, the first); org/other logs a [spec-stats] line of its own.
# multi-one lists only the first; multi-other-first lists org/other first; multi-warm starts an n-gram table read when
# its pack reloads, done 1.5 s later; multi-evict starts that read and unloads the pack before it is done, so no
# `done` line comes; multi-drop reloads its pack without its MTP head. Each request's model goes to BOOT.models.
pack = args[args.index("--model") + 1] if "--model" in args else "pack"
ids = ["org/" + os.path.basename(pack), "org/other"][:1 if mode == "multi-one" else 2]
state = {"loaded": None, "dropped": False}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        self.send_response(200); self.end_headers()
        if self.path == "/v1/models" and mode.startswith("multi"):
            self.wfile.write(json.dumps({"data": [{"id": i, "loaded": i == state["loaded"], "bytes_resident":
                                                   7 if i == state["loaded"] else 0, "context_length": 4096,
                                                   "meta": {"kv_quant": "8", "mtp_loaded": not state["dropped"]}}
                                                  for i in (ids[::-1] if mode == "multi-other-first" else ids)]}
                                        ).encode())
        elif self.path == "/props" and mode.startswith("ctx"):
            self.wfile.write(json.dumps({"default_generation_settings": {"model": "qwen4",
                                                                         **({"n_ctx": n_ctx} if n_ctx else {})}}).encode())
        else:
            self.wfile.write(b"ok")
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if mode == "drop-keyless" and "Authorization" not in self.headers:  # hang up without an answer
            self.close_connection = True; return
        if mode == "404" or (key and strict and self.headers.get("Authorization") != "Bearer " + key):
            self.send_response(401 if mode != "404" else 404); self.end_headers(); return
        if mode.startswith("multi"):
            was, state["loaded"] = state["loaded"], body.get("model") if body.get("model") in ids else ids[0]
            if state["loaded"] == "org/other":
                print("[spec-stats] mode=mtp attempts=50 drafted=50 accepts=50", flush=True)
            elif was == "org/other" and mode == "multi-warm":
                print("[qwen4] ngram table warm: started, 20.3 GB in the background (page cache)", flush=True)
                threading.Thread(target=lambda: (time.sleep(1.5), print("[qwen4] ngram table warm: done, 20.3 GB in "
                                                                        "1.5 s (page cache)", flush=True))).start()
            elif was == "org/other" and mode == "multi-evict":
                print("[qwen4] ngram table warm: started, 20.3 GB in the background (page cache)", flush=True)
                threading.Thread(target=lambda: (time.sleep(0.3), state.update(loaded=None))).start()
            elif was == "org/other" and mode == "multi-drop":
                state["dropped"] = True
            with open(boot + ".models", "a") as f:
                f.write(str(body.get("model")) + "\n")
        prompt = sum(len(m["content"].split()) + 8 for m in body["messages"]) + 16 if mode.startswith("ctx") else 0
        if n_ctx and prompt + body["max_tokens"] > n_ctx:
            self.send_response(400); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        if mode == "garbage":
            self.wfile.write(b"data: {not json\n\n"); return
        sampled = random.Random(body["seed"]) if mode == "seed" and "seed" in body else random
        events = EVENTS.get(mode, EVENTS["ok"])
        if mode.startswith("seed"):  # a sampled answer: the same under one seed only where the mode honours it
            events = [{"choices": [{"delta": {"content": str(sampled.random())}}]}, EVENTS["ok"][1]]
        if mode.startswith("ctx"):
            events = [{"choices": [{"delta": {"content": "w " * body["max_tokens"]}}]},
                      {"choices": [{"delta": {}, "finish_reason": "length"}], "usage": {"prompt_tokens": prompt}}]
        for e in events:
            self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
# Avoid a reverse DNS lookup during server_bind consuming the test's startup timeout.
from unittest.mock import patch
with patch("socket.getfqdn", return_value="localhost"):
    server = HTTPServer(("127.0.0.1", port), H)
server.serve_forever()
"""


@unittest.skipUnless(sys.platform == "darwin", "serve() and the sampler read macOS tools")
class Server(unittest.TestCase):
    """serve() and chat() against the stand-in: what a boot or a stream must show before a number counts. The model
    is the Qwen4-like fixture (an MTP head) unless a test says dflash(), the Inkling-like one (DFlash and
    --warmup-full)."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=TMP.name))
        (self.d / "fake.py").write_text(FAKE)
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            self.port = sk.getsockname()[1]
        patch(self, **{k: getattr(b, k) for k in ("PORT", "BASE", "OUT", "PIDFILE", "LEGACY_OUT", "LOCK", "Tok", "TOK",
                                                  "MAX_LOAD1", "time", "other_servers", "SERVER_COMM", "WARM_MAX_S")})
        self.servers = []  # what pgrep would find running besides
        self.fixture(qwen4_settings(), qwen4_noise())

    def fixture(self, settings, noise, extra=()):
        """Point bench at a fixture model repo, then at this test's port, folder and stand-ins."""
        use(settings, noise)
        self.extra = list(extra)
        b.PORT, b.BASE = self.port, f"http://127.0.0.1:{self.port}"
        b.OUT, b.PIDFILE, b.LOCK = self.d, self.d / "server.pid", self.d / "window.lock"
        b.Tok, b.TOK, b.MAX_LOAD1, b.time = (lambda model: FakeTok()), FakeTok(), 1e9, Clock
        b.other_servers = lambda: self.servers
        b.SERVER_COMM = Path(b.comm(os.getpid())).name  # the stand-in runs this Python
        os.environ.pop("BENCH_LOCK_HELD", None)

    def dflash(self):
        self.fixture(inkling_settings(), inkling_noise(), ["--warmup-full"])

    def tearDown(self):
        with contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        os.environ.pop("BENCH_LOCK_HELD", None)

    def cfg(self, mode, name=None, keyed=False):
        return {"name": name or f"fake-{mode}", "argv": [sys.executable, "-I", str(self.d / "fake.py"), str(self.port),
                                                        mode, str(self.d / "boot.txt"), "--model", str(self.d)] +
                self.extra + (["--api-key-env", "MLX_SERVE_API_KEY", "--api-key-strict"] if keyed else []),
                "env_all": {}}

    def serve(self, mode, boot, **kw):
        (self.d / "boot.txt").write_text(boot)
        with contextlib.redirect_stdout(io.StringIO()):
            return b.serve(self.cfg(mode, **kw))

    def test_ready(self):
        """Ready under either drafter once its boot log shows it drafting: serve() gives the time to the first reply
        and the n-gram read (none here), and chat() answers."""
        for setup, boot in ((lambda: None, MTP_BOOT_OK), (self.dflash, DFLASH_BOOT_OK)):
            setup()
            got = self.serve("ok", boot)
            self.assertLess(got["ready_s"], 30)
            self.assertEqual((got["ngram_warm_s"], got["warm_wait_s"]), (None, None))
            r = b.chat([{"role": "user", "content": "x"}], 4)
            self.assertEqual((r["text"], r["finish"]), ("Hi", "length"))
            with contextlib.redirect_stdout(io.StringIO()):
                b.stop()

    def test_lock_held_for_the_server(self):
        """A server takes the GPU lock and stop() gives it back; a 4xx boot gives it back too."""
        self.serve("ok", MTP_BOOT_OK)
        self.assertTrue(b.LOCK.is_dir())
        with contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        self.assertFalse(b.LOCK.exists())
        with self.assertRaises(SystemExit):
            self.serve("404", MTP_BOOT_OK)
        self.assertFalse(b.LOCK.exists())

    def test_lock_given_back_before_boot(self):
        """An exit before the server starts (port taken, load too high) gives the lock back."""
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", self.port))
            sk.listen()
            with self.assertRaises(SystemExit) as e:
                self.serve("ok", MTP_BOOT_OK)
        self.assertIn("is taken", str(e.exception))
        self.assertFalse(b.LOCK.exists())

    def test_crash_at_boot_gives_lock_back(self):
        with self.assertRaises(SystemExit) as e:
            self.serve("crash", MTP_BOOT_OK)
        self.assertIn("server exited 3", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())
        self.assertFalse(b.LOCK.exists())

    def test_window_holds_lock(self):
        os.environ["BENCH_LOCK_HELD"] = "1"
        self.serve("ok", MTP_BOOT_OK)
        self.assertFalse(b.LOCK.exists())

    def test_4xx_stops_at_once(self):
        with self.assertRaises(SystemExit) as e:
            self.serve("404", MTP_BOOT_OK)
        self.assertIn("HTTP 404", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_failed_generation_stops_at_once(self):
        with self.assertRaises(SystemExit) as e:
            self.serve("finish-error", MTP_BOOT_OK)
        self.assertIn("the first request failed", str(e.exception))

    def test_no_drafter_stops(self):
        """A DFlash boot whose drafter never loaded fails the step."""
        self.dflash()
        with self.assertRaises(SystemExit) as e:
            self.serve("ok", DFLASH_BOOT_NODRAFT)
        self.assertIn("the drafter did not load", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_no_mtp_head_stops(self):
        with self.assertRaises(SystemExit) as e:
            self.serve("ok", MTP_BOOT_NOHEAD)
        self.assertIn("loaded no MTP head", str(e.exception))

    def test_drafting_off_skips_the_check(self):
        (self.d / "boot.txt").write_text(MTP_BOOT_NOHEAD)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertLess(b.serve({**self.cfg("ok"), "drafting": False})["ready_s"], 30)

    def test_drafting_off_must_not_draft(self):
        """A config that measures without MTP fails when its first request drafted anyway."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stdout(io.StringIO()):
            b.serve({**self.cfg("ok"), "drafting": False})
        self.assertIn("yet the first request drafted", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_key_is_required(self):
        """With --api-key-strict the server must refuse a request without the key: a build that serves it anyway
        fails the step. The key reaches the server through MLX_SERVE_API_KEY, and requests carry it."""
        self.assertLess(self.serve("ok", MTP_BOOT_OK, keyed=True)["ready_s"], 30)
        with contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        with self.assertRaises(SystemExit) as e:
            self.serve("keyless", MTP_BOOT_OK, keyed=True)
        self.assertIn("a request without the key got HTTP 200, not HTTP 401", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_a_dropped_keyless_probe_stops_the_server(self):
        """A keyless request that the server drops, rather than refuses, fails the step, and stops the server
        and gives back the lock: no error leaves either behind."""
        with self.assertRaises(SystemExit) as e:
            self.serve("drop-keyless", MTP_BOOT_OK, keyed=True)
        self.assertIn("a request without the key got RemoteDisconnected", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())
        self.assertFalse(b.LOCK.exists())

    def test_waits_for_the_ngram_table(self):
        """A boot that starts reading the n-gram table is ready only once the read is done, and records it; one
        whose read never ends fails after WARM_MAX_S."""
        started = MTP_BOOT_OK + "[qwen4] ngram table warm: started, 20.3 GB in the background (page cache)\n"
        boot = self.serve("warm", started)
        self.assertEqual(boot["ngram_warm_s"], 7.4)
        self.assertIsNotNone(boot["warm_wait_s"])
        with contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        b.WARM_MAX_S = 0.5
        with self.assertRaises(SystemExit) as e:
            self.serve("ok", started)
        self.assertIn("logged no `done` line", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_a_bad_reply_is_not_retried(self):
        """Only a connection that fails while the server comes up is asked again; a malformed reply fails the
        step at once."""
        t0 = time.monotonic()
        with self.assertRaises(SystemExit) as e:
            self.serve("garbage", MTP_BOOT_OK)
        self.assertIn("the first request raised JSONDecodeError", str(e.exception))
        self.assertLess(time.monotonic() - t0, 20)
        self.assertFalse(b.PIDFILE.exists())

    def test_another_server_refuses_outside_a_window(self):
        """Outside a window, serve() starts nothing while any mlx-serve runs; in one, window.sh has waited for
        them all to end already."""
        self.servers.append("4242")
        with self.assertRaises(SystemExit) as e:
            self.serve("ok", MTP_BOOT_OK)
        self.assertIn("mlx-serve already runs as pid 4242", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())
        self.assertFalse(b.LOCK.exists())
        os.environ["BENCH_LOCK_HELD"] = "1"
        self.assertLess(self.serve("ok", MTP_BOOT_OK)["ready_s"], 30)

    def test_stream_errors_raise(self):
        """An error event, a stream with no finish, and a finish of "error" each raise, so no run scores them."""
        self.serve("ok", MTP_BOOT_OK)
        for mode in ("error-event", "no-finish", "finish-error"):
            with self.subTest(mode=mode):
                with contextlib.redirect_stdout(io.StringIO()):
                    b.stop()
                p = subprocess.Popen([sys.executable, "-I", str(self.d / "fake.py"), str(self.port), mode,
                                      str(self.d / "boot.txt")], stdout=subprocess.DEVNULL, start_new_session=True)
                b.SERVER_CHILD = p
                b.PIDFILE.write_text(str(p.pid))
                deadline = time.monotonic() + 10
                while b.health() != 200:
                    self.assertTrue(p.poll() is None and time.monotonic() < deadline, "stand-in did not start")
                    b.time.sleep(0.05)
                with self.assertRaises(b.StreamError):
                    b.chat([{"role": "user", "content": "x"}], 4)

    def test_seedcheck(self):
        """seedcheck reports honoured from a server whose sampling follows `seed`, and ignored from one whose
        sampling does not."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        quiet(self)
        for mode, want in (("seed", "honoured"), ("seed-ignored", "ignored")):
            with self.subTest(mode=mode):
                b.seedcheck(self.cfg(mode))
                out = rows((self.d / f"seedcheck-fake-{mode}.jsonl").read_text())
                self.assertEqual([r.get("seed") for r in out[:4]], [b.SEED, b.SEED, None, None])
                self.assertEqual(out[-1]["verdict"], want)
        self.assertEqual(b.seed_verdict(["a", "a"], ["b", "b"]), "inconclusive")

    def test_gate_step_fails_loudly(self):
        """A gate step prints a verdict line per gate, records the run's provenance, server stats (the drafter's)
        and memory peak, and exits non-zero when a gate fails."""
        quiet(self)
        for setup, boot, stat in ((lambda: None, MTP_BOOT_OK, ("spec", "drafted_per_round", 1.584)),
                                  (self.dflash, DFLASH_BOOT_OK, ("plain_step_ms", None, 19.4))):
            setup()
            (self.d / "boot.txt").write_text(boot)
            (self.d / "config.json").write_text("{}")
            cfg = self.cfg("ok", "fake")
            path = self.d / "gates-fake.jsonl"
            path.unlink(missing_ok=True)
            bad = {"gate": "needle", "prompt_tokens": 1000, "found": [True, False, True], "followup_ttft_s": 1.0,
                   "followup": "X", "followup_ok": True, "followup_cached": 990}
            with self.assertRaises(SystemExit) as e:
                b.gate_step(cfg, path, lambda: [("needle", lambda: b.emit(path, b.judged(dict(bad))))])
            self.assertIn("a gate failed", str(e.exception))
            last = rows(path.read_text())[-1]
            self.assertEqual(last["gate"], "run")
            self.assertLess(last["ready_s"], 30)
            self.assertEqual(last["prov"]["bin_sha256"], b.sha256(sys.executable))
            self.assertEqual(last["prov"]["pack_config_sha256"], b.sha256(self.d / "config.json"))
            got = last["server"][stat[0]]
            self.assertEqual(got[stat[1]] if stat[1] else got, stat[2])
            self.assertGreater(last["mem_peak"]["samples"], 0)
            self.assertGreater(last["mem_peak"]["wired_compressed_gib"], 0)

    def shared(self, mode, **cfg):
        """A config of the multi stand-in that names the pack under test, org/<folder>, and switches to org/other."""
        return {**self.cfg(mode), "request_model": f"org/{self.d.name}", "switch": "org/other", **cfg}

    def test_a_switch_loads_the_other_pack_and_comes_back_before_the_panel(self):
        """In a process that lists several models, every request names the config's request_model, and before the
        step serve() sends one request to the switch and one back, each leaving its model loaded; the boot records
        both legs and what the pack under test serves after them."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        with contextlib.redirect_stdout(io.StringIO()):
            got = b.serve(self.shared("multi"))
        me = f"org/{self.d.name}"
        sent = (self.d / "boot.txt.models").read_text().split()
        self.assertEqual(sent, [me, "org/other", me])  # the first reply, then the switch and back
        self.assertEqual([(leg["to"], leg["loaded"]) for leg in got["switch"]["legs"]],
                         [("org/other", {"org/other": 7}), (me, {me: 7})])
        self.assertEqual(got["switch"]["served"]["context_length"], 4096)
        self.assertIsNone(got["switch"]["warm_wait_s"])
        b.chat([{"role": "user", "content": "x"}], 4)
        self.assertEqual((self.d / "boot.txt.models").read_text().split()[-1], me)
        self.assertIn("attempts=50", b.boot_log())  # the other pack's drafting stays out of the row's stats
        self.assertNotIn("attempts=50", b.panel_log())
        self.assertEqual(b.server_stats(b.panel_log())["spec"]["rounds"],
                         b.server_stats(MTP_BOOT_OK)["spec"]["rounds"])

    def test_a_reload_that_reads_the_ngram_table_is_waited_for(self):
        """The pack under test's reload starts its n-gram table read again: serve() returns once it is done, as
        until_ready waits for the boot's, so its disk reads land before the panel's."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        with contextlib.redirect_stdout(io.StringIO()):
            got = b.serve(self.shared("multi-warm"))
        self.assertIn("ngram table warm: done", b.boot_log())
        self.assertGreater(got["switch"]["warm_wait_s"], 0)

    def test_a_switch_must_bring_back_the_pack_it_booted(self):
        """The pack under test must be the default model, listed first, and come back from the switch as it booted:
        a reload without its MTP head would time another server."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        for mode, said in (("multi-other-first", "lists org/other first"),
                           ("multi-drop", "mtp_loaded True at boot, False after the switch"),
                           ("multi-evict", "was unloaded while it read its n-gram table")):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
                b.serve(self.shared(mode))
            self.assertIn(said, str(e.exception))
            self.assertFalse(b.PIDFILE.exists())

    def test_an_unlisted_id_stops_the_boot(self):
        """An id /v1/models does not list stops the server before any step: mlx-serve would answer it with its
        default model, so the panel would time a pack it does not name."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            b.serve(self.shared("multi-one"))
        self.assertIn("lists no org/other", str(e.exception))
        self.assertFalse(b.PIDFILE.exists())

    def test_a_gpu_fault_fails_the_gates(self):
        """A gate step reads the GPU fault reports as run() does: one written while it ran is a failed gpu gate."""
        quiet(self)
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        path = self.d / "gates-fake.jsonl"
        fns = lambda: [("odd", lambda: b.emit(path, b.judged({"gate": "odd", "answers": 2, "odd_answers": 0})))]
        patch(self, gpu_faults=b.gpu_faults)
        b.gpu_faults = lambda since: ["gpuEvent-2026-12-09-000000.ips"]
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as e:
            b.gate_step(self.cfg("ok", "fake"), path, fns)
        self.assertIn("a gate failed", str(e.exception))
        self.assertIn("FAIL gpu: 0 of 1 rows\n  the GPU faulted: gpuEvent-2026-12-09-000000.ips", out.getvalue())
        b.gpu_faults = lambda since: []
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.suppress(SystemExit):
            b.gate_step(self.cfg("ok", "fake"), path, fns)
        self.assertIn("gpu: 1 of 1 rows", out.getvalue())
        b.gpu_faults = lambda since: ["gpuEvent-2026-12-09-000001.ips"]

        def fails():  # a fault most often ends the step with a failed generation, and so no row of its own
            raise b.StreamError("generation failed")
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(b.StreamError):
            b.gate_step(self.cfg("ok", "fake"), path, lambda: [("odd", fails)])
        self.assertIn("FAIL gpu: the GPU faulted: gpuEvent-2026-12-09-000001.ips", out.getvalue())
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["faults"], ["gpuEvent-2026-12-09-000001.ips"])

    def test_a_pass_needs_the_instrument(self):
        """Without an instrument check for the build, a gate that passes prints NO VERDICT and why; with one, PASS."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        (self.d / "config.json").write_text("{}")
        cfg = self.cfg("ok", "fake")
        path = self.d / "gates-fake.jsonl"
        fns = lambda: [("odd", lambda: b.emit(path, b.judged({"gate": "odd", "answers": 2, "odd_answers": 0})))]

        def gate_lines():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                b.gate_step(cfg, path, fns)
            return out.getvalue()
        eng = Path(sys.executable).parent.name
        self.assertIn(f"NO VERDICT mem: 1 of 1 rows (no instrument check for {eng}:", gate_lines())
        (self.d / "instrument").mkdir()
        (self.d / "instrument" / f"{eng}.json").write_text("{}")
        self.assertIn("is incomplete", gate_lines())
        write_instrument(self.d, eng, engine=eng, bin_sha256="other")
        self.assertIn("of another binary", gate_lines())
        write_instrument(self.d, eng, engine=eng, bin_sha256=b.sha256(cfg["argv"][0]))
        self.assertIn("PASS mem: 1 of 1 rows", gate_lines())

    def longgates(self, mode, *flags):
        """longgates against the stand-in in mode, over a corpus of 3.2 characters a word, and argv flags added: each
        gate's label, the size, size asked for and context of each longctx row and each needle row, and the needle
        rows. The stand-in finds no needle, so a gate fails."""
        (self.d / "boot.txt").write_text(MTP_BOOT_OK)
        (self.d / "corpus").mkdir(exist_ok=True)
        (self.d / "corpus" / "gate.txt").write_text("ab ab ab ab abc " * 45000)
        (self.d / "gates-fake.jsonl").unlink(missing_ok=True)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            b.gates({**self.cfg(mode, "fake"), "argv": self.cfg(mode)["argv"] + list(flags)}, long_only=True)
        self.assertIn("a gate failed", str(e.exception))
        got = rows((self.d / "gates-fake.jsonl").read_text())
        needles = [r for r in got if r["gate"] == "needle" and "skip" not in r]
        return ([r["of"] for r in got if r["gate"] == "mem"],
                [(r["tokens"], r["unfitted"], r["n_ctx"]) for r in got if r["gate"] == "longctx"],
                [(r["tokens"], r["unfitted"], r["n_ctx"]) for r in needles], needles)

    def test_long_gates_fit_the_context(self):
        """At 100,352 tokens of context every long request fits with room for its max_tokens, where the stand-in
        refuses one that does not. The two sessions shrink alike and stay apart; both needles cut to the one size
        that fits, so it runs once. Labels and rows give the size sent, and rows the context and the size asked
        for."""
        self.serve("ctx100352", MTP_BOOT_OK)
        with self.assertRaises(urllib.error.HTTPError) as e:
            b.chat([{"role": "user", "content": "w " * 100_000}], 1024)
        self.assertEqual(e.exception.code, 400)
        with contextlib.redirect_stdout(io.StringIO()):
            b.stop()
        labels, sessions, needles, rs = self.longgates("ctx100352")
        self.assertEqual(labels, ["longctx 94K and 82K", "needle 94K", "needle at the window"])
        self.assertEqual(sessions, [(98591, 115000, 100352), (85731, 100000, 100352)] * 2)  # cold, then follow-ups
        self.assertEqual(needles, [(98591, [115000, 215000], 100352)])
        self.assertGreater(rs[0]["prompt_tokens"], 0.9 * 100352)

    def test_long_gates_keep_their_sizes(self):
        """A server whose /props does not say its context, or whose context holds the long gates, gets their own
        sizes; the rows record its context, if it says."""
        for mode, n_ctx in (("ctx", None), ("ctx262144", 262144)):
            with self.subTest(mode=mode):
                labels, sessions, needles, _ = self.longgates(mode)
                self.assertEqual(labels, ["longctx 110K and 96K", "needle 110K", "needle 206K", "needle at the window"])
                self.assertEqual(sessions, [(115000, 115000, n_ctx), (100000, 100000, n_ctx)] * 2)
                self.assertEqual(needles, [(115000, [115000], n_ctx), (215000, [215000], n_ctx)])

    def test_long_gates_between(self):
        """A context that holds the smaller needle but not the larger cuts only the larger, and the needle at a
        --ctx-size over 250K records the context the server serves."""
        labels, sessions, needles, _ = self.longgates("ctx131072", "--ctx-size", "300000")
        self.assertEqual(labels, ["longctx 110K and 96K", "needle 110K", "needle 125K", "needle 293K"])
        self.assertEqual(sessions, [(115000, 115000, 131072), (100000, 100000, 131072)] * 2)
        self.assertEqual(needles[:2], [(115000, [115000], 131072), (130691, [215000], 131072)])
        self.assertEqual(needles[2][2], 131072)


# Gate rows in the shapes the harness writes (Inkling's windows final5 and lc720m4 wrote these): one set that passes
# every gate, follow-ups that reused little of their sessions, and needles and odd answers that fail.
PASSING = rows("""
{"gate": "graded", "passed": 16, "of": 16}
{"gate": "followtools", "size": "p30k", "cold_s": 80.9, "prompt_tokens": 38557, "follow1_s": 0.55, "follow1_cached": 38526, "follow1_prompt": 38567, "follow2_s": 1.18, "follow2_cached": 38536, "follow2_prompt": 38797}
{"gate": "longctx", "session": 0, "prompt_tokens": 128679, "cached": 0, "cold_s": 370.1}
{"gate": "longctx", "session": 0, "followup_ttft_s": 1.02, "cached": 128648, "prompt_tokens": 128701, "cold_prompt": 128679}
{"gate": "needle", "tokens": 215000, "prompt_tokens": 241670, "found": [true, true, true], "followup_ttft_s": 6.52, "followup": "TR7BZYZL", "followup_ok": true, "followup_cached": 241639}
""")
UNCACHED = rows("""
{"gate": "longctx", "session": 0, "prompt_tokens": 128679, "cached": 35686, "cold_s": 300.8}
{"gate": "longctx", "session": 0, "followup_ttft_s": 298.64, "cached": 35686, "prompt_tokens": 128717, "cold_prompt": 128679}
{"gate": "longctx", "session": 1, "followup_ttft_s": 311.21, "cached": 0, "prompt_tokens": 111455, "cold_prompt": 111438}
""")
FAILING = rows("""
{"gate": "needle", "tokens": 115000, "prompt_tokens": 128743, "found": [false, false, false], "followup_ttft_s": 1.1, "followup": "", "followup_ok": false, "followup_cached": 128712}
{"gate": "odd", "total": true, "answers": 20, "tokens": 30000, "odd_chars": 9, "answers_with_odd": 4}
""")
FIXTURES = ((inkling_settings, inkling_noise), (qwen4_settings, qwen4_noise))


class Gates(unittest.TestCase):
    """Gate verdicts, the same for either model but for the note on provisional bounds (settings gates)."""
    def setUp(self):
        use(inkling_settings(), inkling_noise())

    def summary(self, rs):
        return {label: ok for label, ok, _ in b.gate_summary([b.judged(dict(r)) for r in rs])}

    def test_passing_rows_pass(self):
        for s, n in FIXTURES:
            use(s(), n())
            self.assertEqual(self.summary(PASSING), {"graded": True, "followtools": True, "longctx": True,
                                                     "needle": True})

    def test_uncached_follow_up_fails(self):
        """Follow-ups that read their 129K and 111K tokens again fail, and say how little they reused and how
        long they waited."""
        self.assertEqual(self.summary(UNCACHED), {"longctx": False})
        why = b.judged(dict(UNCACHED[1]))["why"]
        self.assertIn("reused 35686 of the previous 128679", why)
        self.assertIn("298.64 s", why)
        self.assertIn("cold session reused 35686", b.judged(dict(UNCACHED[0]))["why"])

    def test_failed_needles_and_odd_fail(self):
        self.assertEqual(self.summary(FAILING), {"needle": False, "odd": False})

    def test_needle_needs_ordered_complete_replies(self):
        row = next(r for r in PASSING if r["gate"] == "needle")
        for change in ({"ordered": False}, {"finish": "length"}, {"followup_finish": "length"}):
            self.assertEqual(self.summary([{**row, **change}]), {"needle": False})

    def test_overflow_needs_the_expected_http_error_for_the_configured_context(self):
        def refusal(requested=201, available=200, status=400):
            message = f"Prompt exceeds maximum context length: {requested} tokens requested, {available} available"
            body = json.dumps({"error": {"type": "invalid_request_error", "message": message}})
            return urllib.error.HTTPError("http://example.invalid", status, "", {}, io.BytesIO(body.encode()))

        with unittest.mock.patch.object(b, "health", return_value=200) as health, \
                unittest.mock.patch.object(b, "chat") as chat:
            chat.side_effect = refusal()
            self.assertIsNone(b.overflow_problem([], 200))
            for bad in (ConnectionResetError(), TimeoutError(), b.StreamError("failed"), refusal(status=500),
                        refusal(200), refusal(201, 190), None):
                chat.side_effect = bad
                self.assertTrue(b.overflow_problem([], 200))
            health.return_value = None
            chat.side_effect = refusal()
            self.assertTrue(b.overflow_problem([], 200))

    def test_growth_rejects_echoed_followup_and_probe_failure(self):
        def run(replies):
            rows = []
            with unittest.mock.patch.object(b, "corpus", return_value="lines\n" * 100), \
                    unittest.mock.patch.object(b, "new_codes", return_value=["BBB", "AAA", "CCC"]), \
                    unittest.mock.patch.object(b, "sh", return_value=""), \
                    unittest.mock.patch.object(b, "emit", side_effect=lambda path, r: rows.append(r)), \
                    unittest.mock.patch.object(b, "chat", side_effect=replies):
                b.grow(None, {"argv": []}, 100000, False)
            return {r["kind"]: r["pass"] for r in rows if "pass" in r}

        ok = dict(text="OK", prompt_tokens=50000, cached=0, ttft=1, wall=2, decode=1, tokens=2, finish="stop")
        codes = dict(ok, text="BBB AAA CCC")
        self.assertEqual(run([dict(ok, prompt_tokens=None)]), {"end": False})
        self.assertEqual(run([dict(ok, prompt_tokens=30000)]), {"end": False})
        self.assertEqual(run([ok, ConnectionResetError()]), {"end": False})
        self.assertEqual(run([ok, dict(ok, text="")]), {"end": False})
        self.assertEqual(run([ok, dict(ok, text="repeat " * 100)]), {"end": False})
        self.assertEqual(run([ok, ok, codes, codes]), {"end": True, "needle": True, "followup-order": False})
        self.assertTrue(run([ok, ok, codes, dict(ok, text="AAA BBB CCC")])["followup-order"])

    def test_summary_lines(self):
        lines = [line for _, _, line in b.gate_summary([b.judged(dict(r)) for r in PASSING + UNCACHED])]
        self.assertIn("PASS graded: 1 of 1 rows", lines)
        self.assertTrue(any(l.startswith("FAIL longctx: 2 of 5 rows") for l in lines))

    def test_swap_during_a_gate_fails(self):
        """Swap in use can predate a gate; what the gate wrote to swap is what fails it."""
        calm = {"gate": "mem", "of": "needle 242K", "swap_gib": 2.18, "swapped_out_mib": 0}
        busy = {**calm, "of": "needle 255K", "swapped_out_mib": 900}
        self.assertEqual(self.summary([calm]), {"mem": True})
        self.assertEqual(self.summary([calm, busy]), {"mem": False})
        self.assertIn("900 MiB went to swap during needle 255K", b.judged(dict(busy))["why"])

    def test_full_window_needle_fits_the_window(self):
        """The needle under the window stays under --ctx-size with room for the template, its answer and its
        follow-up, and fills most of it, at each model's tokens a target token (settings gates.needle): Inkling's
        241,680 prompt tokens for a 215,000 target with 4096 tokens a reply, Qwen4's 0.957 with 1024."""
        ctx = 262144
        for s, n in FIXTURES:
            use(s(), n())
            per, reply = b.GATES["needle"]["tokens_per_target"], b.GATES["needle"]["reply"]
            target = int((ctx - 6000) / per)
            prompt = target * per + 100
            self.assertLess(prompt + 128 + reply, ctx)  # 128: the first answer and the follow-up's question
            self.assertLess(prompt + 2 * 1024, ctx)
            self.assertGreater(prompt, 0.95 * ctx)
        use(inkling_settings(), inkling_noise())
        self.assertLess(int((ctx - 6000) / b.GATES["needle"]["tokens_per_target"]) * 241680 / 215000 + 128 + 4096, ctx)

    def test_graded_cases_carry_no_second_verdict(self):
        case = {"gate": "graded", "effort": "none", "chat": "x", "pass": False}
        self.assertEqual(b.gate_summary([case]), [])

    def test_a_skipped_gate_says_so(self):
        """A gate the config gives nothing to test prints SKIP with its reason and fails nothing."""
        skip = b.judged({"gate": "needle", "kind": "at the window", "skip": "the config sets no --ctx-size"})
        summary = b.gate_summary([skip] + [b.judged(dict(r)) for r in PASSING])
        self.assertIn(("needle at the window", True, "SKIP needle at the window: the config sets no --ctx-size"),
                      summary)
        self.assertTrue(all(ok for _, ok, _ in summary))

    def test_timed_bounds_say_they_are_provisional(self):
        """While settings gates.bounds_provisional (Qwen4), the gates timed against ttft_bound and CACHE_SLACK say
        their bounds were set on another model; the others do not. Without it (Inkling, whose bounds they are),
        none does."""
        use(qwen4_settings(), qwen4_noise())
        lines = {label: line for label, _, line in b.gate_summary([b.judged(dict(r)) for r in PASSING])}
        for label in ("followtools", "longctx", "needle"):
            self.assertIn("(bounds provisional: ttft_bound and CACHE_SLACK were set on another model)", lines[label])
        self.assertNotIn("provisional", lines["graded"])
        use(inkling_settings(), inkling_noise())
        lines = [line for _, _, line in b.gate_summary([b.judged(dict(r)) for r in PASSING])]
        self.assertFalse([l for l in lines if "provisional" in l])

    @unittest.skipUnless(os.environ.get("BENCH_EVIDENCE"), "set BENCH_EVIDENCE to a window's folder")
    def test_saved_gates(self):
        """Every saved needle, followtools and graded row gets a verdict."""
        for f in sorted(Path(os.environ["BENCH_EVIDENCE"]).glob("gates-*.jsonl")):
            for r in rows(f.read_text()):
                if r["gate"] in ("needle", "followtools") or "passed" in r:
                    with self.subTest(file=f.name, row=r):
                        self.assertIsNotNone(b.judge(r))


class Provenance(unittest.TestCase):
    def test_a_merged_pack_reads_apart(self):
        """Two packs with the same config, index, names and sizes, one merged later from an adapter, record
        different identities; the same pack records the same one twice."""
        with tempfile.TemporaryDirectory() as t:
            packs = []
            for n, recipe in enumerate(({"release": "r"}, {"release": "r", "adapter": "a", "scale": 1.8})):
                d = Path(t) / f"pack{n}"
                d.mkdir()
                for f, text in (("config.json", "{}"), ("model.safetensors.index.json", "{}"),
                                ("model-00001-of-00001.safetensors", "w" * 64), (".converted", json.dumps(recipe))):
                    (d / f).write_text(text)
                os.utime(d / "model-00001-of-00001.safetensors", ns=(n * 10**9, n * 10**9))
                packs.append(d)
            ids = [b.pack_identity(d) for d in packs]
            self.assertEqual(b.pack_identity(packs[0]), ids[0])
        self.assertEqual(ids[0]["pack_config_sha256"], ids[1]["pack_config_sha256"])
        self.assertEqual(ids[0]["pack_index_sha256"], ids[1]["pack_index_sha256"])
        self.assertNotEqual(ids[0]["pack_recipe_sha256"], ids[1]["pack_recipe_sha256"])
        self.assertNotEqual(ids[0]["pack_files_sha256"], ids[1]["pack_files_sha256"])

    def test_a_dirty_submodule_leaves_the_model_repo_clean(self):
        """A change inside deep-mountain, the model repo's submodule, makes the harness dirty, not the model repo:
        repo_dirty is the model repo's own files. Its own change, or the submodule at another commit, is."""
        model = Path(tempfile.mkdtemp(dir=TMP.name))
        (model / "recipe.json").write_text("{}")
        commit_all(model, "model")
        (model / "dm").mkdir()
        (model / "dm" / "bench.py").write_text("v1\n")
        commit_all(model / "dm", "dm")
        git(model, "-c", "protocol.file.allow=always", "submodule", "add", "-q", "./dm", "dm")
        commit_all(model, "submodule")
        self.assertFalse(b.commit_of(model)[1])
        (model / "dm" / "bench.py").write_text("v2\n")
        self.assertTrue(b.commit_of(model / "dm")[1])
        self.assertFalse(b.commit_of(model)[1])
        commit_all(model / "dm", "dm v2")
        self.assertTrue(b.commit_of(model)[1])  # the submodule moved: the model repo records another commit
        git(model, "add", "dm")
        commit_all(model, "move the submodule")
        (model / "recipe.json").write_text('{"x": 1}')
        self.assertTrue(b.commit_of(model)[1])

    def test_server_env_never_holds_the_key(self):
        """A row records the MLX_SERVE_* variables the server starts with, from the shell and the config, and never
        the key."""
        with unittest.mock.patch.dict(os.environ, {"MLX_SERVE_API_KEY": FAKE_KEY, "MLX_SERVE_ROUND_COST_PERSIST": "1",
                                                   "OTHER": "x"}):
            got = b.server_env({"env_all": {"MLX_SERVE_PREFIX_CACHE_PRESSURE": "0"}})
        self.assertEqual(got, {"MLX_SERVE_PREFIX_CACHE_PRESSURE": "0", "MLX_SERVE_ROUND_COST_PERSIST": "1"})


# ---------------------------------------------------------------- the keep rule, on each old suite's numbers

# Inkling 2 Mini's noise as its repo measured it (its bench/noise.json), written out so no test reads a model repo:
# the low-effort metrics from the minimal panels of two windows, the rest from the 26.11.4 r1 panels.
INK_NOISE = {"source": "fixture", "series": [
    {"key": {"model": ["Inkling-2-Mini-Uncensored-8bit"], "release": ["26.11.4", "26.12.2"], "effort": ["minimal"],
             "harness": ["b12c1c2"], "harness_also": ["090883b3fb18"]},
     "noise": {"greedy_med": 0.018, "t1_med": 0.009, "t1_tot": 0.026, "edit_chars_med": 0.009, "c2_aggregate": 0.02,
               "c4_aggregate": 0.009, "follow_p3k_s": 0.019, "follow_p10k_s": 0.017, "follow_p30k_s": 0.011,
               "depth_0": 0.039, "depth_1": 0.044, "plain_step_ms": 0.007, "drafted_per_round": 0.025,
               "copy_per_round": 0.012, "plain_share": 0.048},
     "windows": ["2026-12-05T23:47", "2026-12-06T14:13"], "source": "fixture", "confound": None},
    {"key": {"model": ["Inkling-2-Mini-Uncensored-8bit", "Inkling-2-Mini-Uncensored-8bit-df2"], "release": ["26.11.4"]},
     "noise": {"think_med": 0.05, "think_tot": 0.026, "thinkdef_med": 0.029, "thinkdef_tot": 0.026,
               "p3k_med": 0.045, "p10k_med": 0.037, "p30k_med": 0.021, "startup_s": 0.072},
     "windows": ["2026-11-29T00:52", "2026-11-29T10:29", "2026-11-29T14:11"], "source": "fixture", "confound": None}]}
INK_BUILD = "26.11.4-final5"

# The noise Qwen4's keep-rule tests ran at, whatever its repo measured. Its follow_p10k_s read 0.0, which noise.json
# refuses (a noise must be over 0), so it has no row. The key: the panel and efforts of a row that records no more.
Q_NOISE = {"greedy_med": 0.011, "t1_med": 0.009, "t1_tot": 0.020, "edit_chars_med": 0.025, "think_med": 0.050,
           "think_tot": 0.026, "thinkdef_med": 0.029, "thinkdef_tot": 0.026, "c2_aggregate": 0.040,
           "c4_aggregate": 0.037, "p3k_med": 0.045, "p10k_med": 0.037, "p30k_med": 0.021, "follow_p3k_s": 0.018,
           "follow_p30k_s": 0.010, "depth_0": 0.025, "depth_1": 0.015, "startup_s": 0.072}
Q_LABEL = "conc=none depth=none edit=none follow=none greedy=none prefill=default t1=none think=low thinkdef=default"
Q_KEY = {"panel": ["qwen4-1"], "effort": [Q_LABEL]}


def q_noise(**entry):
    return {"source": "fixture", "series": [{"key": dict(Q_KEY), "noise": dict(Q_NOISE), "windows": ["wa", "wb"],
                                             "source": "fixture", "confound": None, **entry}]}


def ink_row(name, flags=(), load=1.5, **scores):
    """A row as Inkling's ledger holds it, inside both its noise series: the pack, a 26.11.4 engine (in the final5
    build folder), the minimal panel and the first window's harness. No sha256: the instrument check is the
    folder's alone."""
    return {"name": name, "t": "-", "flags": list(flags), "env0": {"load1": load},
            "cfg": {"argv": [f"/b/{INK_BUILD}/mlx-serve", "--model", "models/Inkling-2-Mini-Uncensored-8bit"]},
            "prov": {"engine": "26.11.4", "harness": "090883b3fb18"}, "panel_effort": "minimal", **scores}


def q_row(name, flags=(), load=1.5, **scores):
    """A row as Qwen4's keep-rule tests built it: scores and nothing that places it."""
    return {"name": name, "t": "-", "flags": list(flags), "env0": {"load1": load}, **scores}


# Six thinkdef rates in the shape of a sampled workload (Inkling's ledger B row 12): one prompt runs far from the rest.
THINKDEF_RATES = [53.3, 53.2, 55.1, 76.1, 57.5, 55.6]
# Ten runs whose speeds spread as thinkdef's do: the normal quantiles of 5%, 15% ... 95%, times its noise.
Z10 = [-1.645, -1.036, -0.674, -0.385, -0.126, 0.126, 0.385, 0.674, 1.036, 1.645]


def thinkdef_row(row, name, scale):
    rates = [round(v * scale, 2) for v in THINKDEF_RATES]
    return row(name, thinkdef_med=statistics.median(rates), thinkdef=[{"decode": v} for v in rates])


BUILT = "/b/26.12.1-stock/mlx-serve"


def built(r, **cfg):
    """Row r as run() writes it: its cfg names the binary, on the build write_instrument checks."""
    return {**r, "cfg": {"argv": [BUILT], **cfg}, "prov": {"bin_sha256": "abc", **(r.get("prov") or {})}}


def history(root):
    """A git history in root: before, base and after on one line, and a side branch off before. Their shas."""
    Path(root).mkdir(parents=True, exist_ok=True)
    shas = {}
    for name in ("before", "base", "after"):
        (Path(root) / "h").write_text(name)
        shas[name] = commit_all(root, name)[:12]
    git(root, "checkout", "-q", "-b", "side", shas["before"])
    (Path(root) / "h").write_text("side")
    shas["side"] = commit_all(root, "side")[:12]
    return shas


def keep_ledger(rows, build=None, legacy=True):
    """rows as a ledger in a folder of their own, with build's instrument check (Inkling's form) beside it. Inkling's
    2026-11-28 rows record no sha256: the check covers them only marked legacy, as by hand."""
    d = Path(tempfile.mkdtemp(dir=TMP.name))
    if build:
        write_inkling_instrument(d, build, legacy=legacy)
    (d / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return d / "ledger.jsonl"


def compare_ledger(ledger, *args):
    return printed(b.compare, "--ledger", str(ledger), *args)


class KeepRuleTests:
    def verdicts(self, ctrl, cand, targets=()):
        lines, verdict = b.keep_rule(ctrl, cand, targets)
        return {l.split()[0]: l.split()[1] for l in lines if not l.startswith("no targets")}, verdict

    def line(self, ctrl, cand, metric):
        return next(l for l in b.keep_rule(ctrl, cand)[0] if l.startswith(metric + " "))


class InklingKeepRule(KeepRuleTests, unittest.TestCase):
    """The rule on Inkling's noise and ledger values from its 2026-11-28 decode window: ctl-dec3 three times, h100
    and h090 twice each."""
    CTRL = [ink_row("ctl-dec3", greedy_med=53.8, t1_med=52.3), ink_row("ctl-dec3", greedy_med=52.8, t1_med=51.9),
            ink_row("ctl-dec3", greedy_med=53.0, t1_med=51.0)]
    H100 = [ink_row("h100", greedy_med=54.4, t1_med=53.3), ink_row("h100", greedy_med=54.5, t1_med=53.5)]
    H090 = [ink_row("h090", greedy_med=53.0, t1_med=50.2), ink_row("h090", greedy_med=53.5, t1_med=49.6)]

    def setUp(self):
        s = inkling_settings()
        s["panel"]["name"] = "inkling-1"
        self.repo = use(s, INK_NOISE)
        self.assertEqual(b.PROBLEMS, [])

    def mech(self, name, plain, **kw):
        return {**ink_row(name, **kw), "server": {"plain_step_ms": plain, "spec": {"drafted_per_round": 2.57}}}

    def test_gain_counts_on_a_declared_target(self):
        """h100 beat every control on both. t1's interval lies above 1 at its 1.6% MDE; greedy's 2.7% stays inside
        its 3.3% MDE at 2 v 3. Only a declared target's gain counts."""
        both = ["greedy_med", "t1_med"]
        self.assertEqual(self.verdicts(self.CTRL, self.H100, both), ({"greedy_med": "-", "t1_med": "GAIN"}, "KEEP"))
        lines, verdict = b.keep_rule(self.CTRL, self.H100)
        self.assertEqual(verdict, "NEUTRAL")
        self.assertIn("no targets declared: no gain can count", lines)
        self.assertTrue(self.line(self.CTRL, self.H100, "t1_med").endswith("(not a target)"))

    def test_gain_on_both(self):
        """A greedy gain of 5% clears its 3.3% MDE at 2 v 3 beside h100's t1 gain: both targets gain."""
        cand = [ink_row("x", greedy_med=55.6, t1_med=53.3), ink_row("x", greedy_med=55.8, t1_med=53.5)]
        self.assertEqual(self.verdicts(self.CTRL, cand, ["greedy_med", "t1_med"]),
                         ({"greedy_med": "GAIN", "t1_med": "GAIN"}, "KEEP"))

    def test_loss_over_the_bar(self):
        """h090's sampled decode lost 3.9% of the median, over max(3%, its 1.6% MDE), and its interval reached
        0.984. On its target that counts; as the one loss on another metric, inside 1.5 bars, it asks for a
        rerun sized to resolve its 0.9% past the bar."""
        self.assertEqual(self.verdicts(self.CTRL, self.H090, ["t1_med"]),
                         ({"greedy_med": "-", "t1_med": "LOSS"}, "REJECT"))
        self.assertEqual(self.verdicts(self.CTRL, self.H090, ["greedy_med"])[1],
                         "CONFIRM: rerun t1_med with 7 runs an arm, for its 3.9% loss")

    def test_trade(self):
        """A 5.1% loss passes 1.5 bars, so it counts on a metric that is not a target."""
        cand = [ink_row("x", greedy_med=55.6, t1_med=49.0), ink_row("x", greedy_med=55.8, t1_med=49.5)]
        self.assertEqual(self.verdicts(self.CTRL, cand, ["greedy_med"])[1], "TRADE")

    def test_two_weak_losses_count(self):
        ctrl = [ink_row("c", t1_med=52.3, thinkdef_med=56.0), ink_row("c", t1_med=51.9, thinkdef_med=55.2),
                ink_row("c", t1_med=51.0, thinkdef_med=56.0)]
        cand = [ink_row("x", t1_med=50.2, thinkdef_med=52.5), ink_row("x", t1_med=49.6, thinkdef_med=52.8)]
        self.assertEqual(self.verdicts(ctrl, cand, ["greedy_med"]),
                         ({"t1_med": "LOSS", "thinkdef_med": "LOSS"}, "REJECT"))

    def test_gain_with_a_lone_loss_asks_for_a_rerun(self):
        ctrl = [ink_row("c", greedy_med=v, t1_med=w) for v, w in ((53.8, 52.3), (52.8, 51.9), (53.0, 51.0))]
        cand = [ink_row("x", greedy_med=v, t1_med=w) for v, w in ((55.6, 50.2), (55.8, 49.6))]
        v, verdict = self.verdicts(ctrl, cand, ["greedy_med"])
        self.assertEqual((v["greedy_med"], v["t1_med"]), ("GAIN", "LOSS"))
        self.assertTrue(verdict.startswith("CONFIRM: rerun t1_med"))

    def test_td_loss(self):
        """td-1.0's reasoning ran 6% under its controls. thinkdef's noise is 2.9% a run, so at 2 v 3 runs the bar is
        max(3%, 5.3% MDE). On its target it counts; alone elsewhere it asks for 8 runs an arm."""
        ctrl = [ink_row("ctl-td", thinkdef_med=v) for v in (55.2, 56.0, 56.0)]
        cand = [ink_row("td-1.0", thinkdef_med=v) for v in (52.5, 52.8)]
        self.assertEqual(self.verdicts(ctrl, cand, ["thinkdef_med"]), ({"thinkdef_med": "LOSS"}, "REJECT"))
        self.assertEqual(self.verdicts(ctrl, cand)[1],
                         "CONFIRM: rerun thinkdef_med with 8 runs an arm, for its 6.0% loss")
        self.assertIn("loss bar 5.3%", self.line(ctrl, cand, "thinkdef_med"))

    def test_lower_is_better(self):
        """A follow-up 0.18 s slower is a loss on any metric: past its bar and its interval below 0.97."""
        ctrl = [ink_row("c", follow_p3k_s=0.46), ink_row("c", follow_p3k_s=0.47)]
        cand = [ink_row("x", follow_p3k_s=0.28), ink_row("x", follow_p3k_s=0.29)]
        self.assertEqual(self.verdicts(ctrl, cand, ["follow_p3k_s"]), ({"follow_p3k_s": "GAIN"}, "KEEP"))
        self.assertEqual(self.verdicts(cand, ctrl), ({"follow_p3k_s": "LOSS"}, "REJECT"))

    def test_one_rounding_step_is_no_loss(self):
        """Follow-ups are recorded to 10 ms: 0.28 s to 0.29 s is one step, 3.6%, and not a loss."""
        ctrl = [ink_row("c", follow_p3k_s=0.28) for _ in range(3)]
        cand = [ink_row("x", follow_p3k_s=0.29) for _ in range(3)]
        self.assertEqual(self.verdicts(ctrl, cand), ({"follow_p3k_s": "-"}, "NEUTRAL"))

    def test_one_run_an_arm_decides_nothing(self):
        lines, verdict = b.keep_rule(self.CTRL, self.H100[:1], ["greedy_med"])
        self.assertTrue(all("too few runs" in l for l in lines))
        self.assertIn("MDE 4.2% at 1 v 3; 3% needs 3 an arm", lines[0])
        self.assertEqual(verdict, "NEUTRAL")

    def test_thinkdef_gain_at_two_runs_is_neutral(self):
        """A real 3% thinkdef gain at 2 runs an arm cannot show: the MDE is 5.8%, and compare says 8 would do."""
        ctrl = [thinkdef_row(ink_row, "c", s) for s in (0.98, 1.02)]
        cand = [thinkdef_row(ink_row, "x", 1.03 * s) for s in (0.98, 1.02)]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_med"])
        self.assertEqual((v["thinkdef_med"], verdict), ("-", "NEUTRAL"))
        line = self.line(ctrl, cand, "thinkdef_med")
        self.assertIn("ratio 1.030", line)
        self.assertIn("paired by prompt", line)
        self.assertIn("MDE 5.8% at 2 v 2; 3% needs 8 an arm", line)

    def test_thinkdef_gain_at_ten_runs(self):
        """The same 3% gain at 10 runs an arm, each arm spread by thinkdef's noise: its interval clears 1."""
        ctrl = [thinkdef_row(ink_row, "c", 1 + figure("thinkdef_med") * z) for z in Z10]
        cand = [thinkdef_row(ink_row, "x", 1.03 * (1 + figure("thinkdef_med") * z)) for z in Z10]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_med"])
        self.assertEqual((v["thinkdef_med"], verdict), ("GAIN", "KEEP"))
        self.assertIn("MDE 2.6% at 10 v 10", self.line(ctrl, cand, "thinkdef_med"))

    def test_targeted_mechanism(self):
        """A 2.6% faster plain step clears its 1.4% MDE at 2 v 2: a gain only when the change targets it. A
        mechanism gain with a tok/s loss is a trade."""
        ctrl = [self.mech("c", 19.3), self.mech("c", 19.4)]
        cand = [self.mech("x", 18.8), self.mech("x", 18.9)]
        self.assertEqual(self.verdicts(ctrl, cand, ["plain_step_ms"]),
                         ({"plain_step_ms": "GAIN", "drafted_per_round": "info"}, "KEEP"))
        self.assertEqual(self.verdicts(ctrl, cand)[1], "NEUTRAL")
        ctrl = [self.mech("c", 19.3, t1_med=51.9), self.mech("c", 19.4, t1_med=52.3)]
        cand = [self.mech("x", 18.8, t1_med=49.0), self.mech("x", 18.9, t1_med=49.5)]
        self.assertEqual(self.verdicts(ctrl, cand, ["plain_step_ms"])[1], "TRADE")

    def test_zero_mechanism_has_no_ratio(self):
        """A sampled-only panel can run no copy round: copy_per_round reads 0 and gets no ratio, not a crash."""
        mk = lambda name, plain, cp: {**ink_row(name), "server": {"plain_step_ms": plain, "spec": {"copy_per_round": cp}}}
        ctrl = [mk("c", 18.8, 0), mk("c", 18.7, 7.0)]
        cand = [mk("x", 18.8, 0), mk("x", 18.8, 0)]
        lines, _ = b.keep_rule(ctrl, cand, ["plain_step_ms"])
        self.assertIn("a run reads 0", next(l for l in lines if l.startswith("copy_per_round ")))

    def test_mechanism_needs_the_same_workloads(self):
        ctrl = [{**self.mech("c", 19.3), "cfg": {}} for _ in range(2)]
        cand = [{**self.mech("x", 18.8), "cfg": {"workloads": ["greedy"]}} for _ in range(2)]
        lines, verdict = b.keep_rule(ctrl, cand, ["plain_step_ms"])
        self.assertTrue(all("not comparable" in l for l in lines))
        self.assertEqual(verdict, "NEUTRAL")

    def test_depth_and_totals(self):
        ctrl = [{**ink_row("c", thinkdef_tot=50.0), "depth": [{"decode": 41.0}, {"decode": 36.0}]} for _ in range(2)]
        cand = [{**ink_row("x", thinkdef_tot=56.0), "depth": [{"decode": d}, {"decode": 30.0}]} for d in (41.2, 40.8)]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_tot"])
        self.assertEqual((v["thinkdef_tot"], v["depth_0"], v["depth_1"], verdict), ("GAIN", "-", "LOSS", "TRADE"))

    def test_tot_from_requests(self):
        """A row from before KEY_tot scores it from its requests: every token after the first over every second."""
        r = ink_row("old", t1=[{"n": 385, "decode": 48.0}, {"n": 193, "decode": 64.0, "gen_s": 3.0}])
        self.assertEqual(b.scores(r)["t1_tot"], round((384 + 192) / (8.0 + 3.0), 1))

    def test_startup_decides_nothing(self):
        ctrl = [ink_row("c", greedy_med=53.0, startup_s=2.2), ink_row("c", greedy_med=53.1, startup_s=3.3)]
        cand = [ink_row("x", greedy_med=53.0, startup_s=12.3), ink_row("x", greedy_med=53.2, startup_s=12.3)]
        self.assertEqual(self.verdicts(ctrl, cand), ({"greedy_med": "-", "startup_s": "info"}, "NEUTRAL"))

    def test_void_rows(self):
        self.assertIsNone(b.void(ink_row("c")))
        self.assertIn("BACKUP_RUNNING", b.void(ink_row("c", flags=["BACKUP_RUNNING", "LOOP:edit"])))
        self.assertIn("load 11.8", b.void(ink_row("final-think", load=11.8)))
        self.assertEqual(b.void(ink_row("c", flags=["IO_BUSY", "GPU_FAULT"])), "GPU_FAULT, IO_BUSY")

    def test_compare_command(self):
        """`bench.py compare` from the command line: a void row printed and left out, the rerun it asks for, a
        declared target, --effect, and a seedcheck beside the ledger."""
        ledger = keep_ledger([self.CTRL[0], self.H090[0], self.CTRL[1], self.H090[1], self.CTRL[2],
                              ink_row("ctl-dec3", ["BACKUP_RUNNING"], greedy_med=40.0, t1_med=40.0)], INK_BUILD)
        run = lambda *a: bench_cli("compare", "--ledger", str(ledger), *a, env=repo_env())
        r = run("1", "3", "-2", "-1", "vs", "h090")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("row 6 ctl-dec3 -: VOID, BACKUP_RUNNING", r.stdout)
        self.assertNotIn("seed:", r.stdout)
        self.assertIn("VERDICT CONFIRM: rerun t1_med", r.stdout)
        aimed = [{**x, "cfg": {**x["cfg"], "targets": ["t1_med"]}} for x in self.H090]
        ledger.write_text(ledger.read_text() + "".join(json.dumps(x) + "\n" for x in aimed))
        r = run("1", "3", "5", "vs", "7", "8")
        self.assertIn("targets: t1_med", r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith("VERDICT REJECT"), r.stdout)
        self.assertIn("1% needs 26 an arm", run("--effect", "1%", "1", "3", "vs", "h090").stdout)
        (ledger.parent / "seedcheck-control.jsonl").write_text(
            json.dumps({"gate": "seedcheck", "seed": 1234, "sha256": "x"}) + "\n" +
            json.dumps({"gate": "seedcheck", "name": "control", "t": "2026-11-30 10:00:00", "verdict": "honoured"}) + "\n")
        self.assertIn("can use the paired interval", run("1", "3", "vs", "h090").stdout)

    def test_compare_leaves_out_metrics_of_mixed_panel_efforts(self):
        """Rows from before panel_effort ran the low-effort workloads at `none`, which times other text on a build
        with upstream's #1400: across efforts compare drops those workloads' metrics and judges the rest."""
        ctrl = [{**x, "thinkdef_med": v} for x, v in zip(self.CTRL, (55.0, 55.5, 56.0))]
        for x in ctrl:
            del x["panel_effort"]
        new = [{**x, "thinkdef_med": v} for x, v in zip(self.H090, (55.2, 55.8))]
        ledger = keep_ledger(ctrl + new, INK_BUILD)
        out = compare_ledger(ledger, "1", "2", "3", "vs", "h090")
        self.assertIn("panel at minimal: h090", out)
        self.assertIn("panel at none: ctl-dec3", out)
        self.assertRegex(out, r"greedy_med +- +not comparable: the arms asked it at different efforts")
        self.assertRegex(out, r"thinkdef_med +- +candidate 55.2-55.8")
        lines, _ = b.keep_rule(ctrl, new, ["greedy_med", "thinkdef_med"], skip={"greedy_med": "not comparable"})
        self.assertIn("targets not judged: greedy_med", lines)
        self.assertNotIn("not comparable", compare_ledger(ledger, "4", "vs", "5"))
        self.assertNotIn("OUT OF SERIES", compare_ledger(ledger, "4", "vs", "5"))
        self.assertRegex(compare_ledger(ledger, "1", "2", "vs", "3"),
                         r"greedy_med +- +NOISE OUT OF SERIES: ctl-dec3: panel effort none, not minimal")
        n = bench_cli("noise", "--ledger", str(ledger), "1", "4", env=repo_env())
        self.assertNotEqual(n.returncode, 0)
        self.assertIn("different efforts", n.stderr)

    def test_compare_refuses_rows_outside_the_noise_series(self):
        """A metric's noise is judged only on rows of its series: another pack, an engine it was not measured on or
        a harness before its window leave that metric without a verdict."""
        other = [{**x, "prov": {"engine": "26.12.1", "harness": "090883b3fb18"}} for x in self.H090]
        out = compare_ledger(keep_ledger(self.CTRL + other, INK_BUILD), "1", "2", "3", "vs", "h090")
        self.assertRegex(out, r"greedy_med +- +NOISE OUT OF SERIES: h090: engine 26.12.1, not 26.11.4 or 26.12.2; "
                              r"candidate 53.25 vs control 53 \(\+0.5%\)")
        self.assertTrue(out.rstrip().endswith("VERDICT NONE: all 2 metrics left out, above"), out)
        # one candidate run: too few runs judges nothing either
        out = compare_ledger(keep_ledger(self.CTRL + self.H090[:1], INK_BUILD), "1", "2", "3", "vs", "h090")
        self.assertIn("too few runs", out)
        self.assertTrue(out.rstrip().endswith("metrics left out, above"), out)
        r = ink_row("x")
        self.assertIsNone(b.outside_series(r, key_of("greedy_med")))
        self.assertIn("pack Other", b.outside_series({**r, "cfg": {"argv": ["s", "--model", "m/Other"]}},
                                                     key_of("think_med")))
        self.assertIn("engine unknown", b.outside_series({**r, "prov": {}}, key_of("think_med")))
        # The harness: a commit before the key's (Inkling's #80, before #81) is outside; one after it (#82) inside.
        h = history(self.repo)
        key = {**key_of("greedy_med"), "harness": [h["base"]]}
        at = lambda c: {**r, "prov": {"engine": "26.11.4", "harness": c}}
        self.assertEqual(b.outside_series(at(h["before"]), key), f"harness {h['before']}, not from {h['base']}")
        self.assertIsNone(b.outside_series(at(h["after"]), key))

    def test_windows(self):
        at = lambda t, **kw: {"t": t, **kw}
        self.assertEqual(b.windows([at("2026-12-05 23:47:02"), at("2026-12-06 00:22:54")]), 1)
        self.assertEqual(b.windows([at("2026-12-05 23:47:02"), at("2026-12-06 14:13:57")]), 2)
        self.assertEqual(b.windows([at("-", window="a"), at("-", window="a"), at("-", window="b")]), 2)
        ledger = keep_ledger([{**r, "t": "2026-12-06 10:00:00"} for r in self.CTRL])
        n = bench_cli("noise", "--ledger", str(ledger), "1", "2", "3", env=repo_env())
        self.assertEqual(n.returncode, 0, n.stderr)
        self.assertIn("no entry: the rows come from 1 window; a NOISE series pools 2 or more", n.stdout)
        self.assertNotIn('{"key"', n.stdout)

    def test_compare_gives_no_verdict_without_an_instrument_check(self):
        out = compare_ledger(keep_ledger(self.CTRL + self.H090), "1", "2", "3", "vs", "h090")
        self.assertIn(f"no verdict: no instrument check for {INK_BUILD}", out)
        self.assertTrue(out.rstrip().endswith("VERDICT NONE: a build has no instrument check"), out)
        self.assertIn("t1_med", out)  # the lines still print, for reading
        out = compare_ledger(keep_ledger(self.CTRL + self.H090, INK_BUILD, legacy=False), "1", "2", "3", "vs", "h090")
        self.assertIn(f"no verdict: the instrument check for {INK_BUILD} does not cover rows that record no sha256 of "
                      f"their binary: if {INK_BUILD} still holds the binary they ran, set \"legacy\": true in", out)
        self.assertTrue(out.rstrip().endswith("VERDICT NONE: a build has no instrument check"), out)
        out = compare_ledger(keep_ledger(self.CTRL + self.H090, INK_BUILD), "1", "2", "3", "vs", "h090")
        self.assertRegex(out, r"VERDICT CONFIRM")
        self.assertIn(f"instrument {INK_BUILD} (2026-12-07 10:00:00): A/A KLD 0.00e+00 short, 0.00e+00 long; band "
                      "(prefill chunk 128 alone changed) KLD 4.00e-03 short, 4.00e-03 long; greedy 6/6 prompts repeat "
                      "over 2 runs (reported, not gated) (legacy: no sha256)", out)

    def test_compare_refuses_different_text(self):
        """r5 reasons at `none` and a 26.12.1 build does not (#1400): their greedy timings are of different text, so
        greedy, the concurrency metrics, which send its prompts, and the other metrics the panel effort moves get
        DIFFERENT TEXT. With greedy's text the same, t1 is judged."""
        reasons = lambda k: [{"reasoning_chars": k, "n": 384}] * 6
        ctrl = [{**x, "greedy": reasons(900), "t1": reasons(800), "c2_aggregate": 92.0} for x in self.CTRL]
        new = [{**x, "greedy": reasons(0), "t1": reasons(820), "c2_aggregate": 90.0} for x in self.H090]
        out = compare_ledger(keep_ledger(ctrl + new, INK_BUILD), "1", "2", "3", "vs", "h090")
        self.assertRegex(out, r"greedy_med +- +DIFFERENT TEXT: greedy's median reasoning_chars 0 candidate "
                              r"vs 900 control, past its 35% bar")
        self.assertRegex(out, r"c2_aggregate +- +DIFFERENT TEXT")
        self.assertRegex(out, r"t1_med +- +DIFFERENT TEXT: greedy's")  # the panel effort reads differently
        self.assertIn("VERDICT NONE: all 3 metrics left out, above", out)  # nothing judged
        same = [{**x, "greedy": reasons(900)} for x in new]
        out = compare_ledger(keep_ledger(ctrl + same, INK_BUILD), "1", "2", "3", "vs", "h090")
        self.assertRegex(out, r"t1_med +LOSS +candidate")
        self.assertNotIn("not judged", out)

    def test_text_bar_edges(self):
        rows_ = lambda k, n=384: [{"thinkdef": [{"reasoning_chars": k, "n": n}]}]
        self.assertEqual(b.different_text(rows_(1000), rows_(2070)), {})  # 1.07: at the bar, not past it
        self.assertIn("reasoning_chars 2080", b.different_text(rows_(1000), rows_(2080))["thinkdef"])
        self.assertIn("median n 300", b.different_text(rows_(1000, 384), rows_(1000, 300))["thinkdef"])
        self.assertEqual(b.different_text(rows_(0), rows_(0)), {})
        self.assertEqual(b.different_text([{}], rows_(5)), {})  # a row that did not run the workload decides nothing

    def test_plan_counts_the_runs_of_each_series_on_its_own(self):
        """An arm is judged on its own series' figures, so one series' wide figure must not size another's runs:
        plan gives each series its own count, as noise.json numbers them."""
        noise = inkling_noise()
        noise["series"][1]["noise"]["think_med"] = 0.25  # an outlier-widened figure in the second series
        del noise["series"][0]["noise"]["depth_0"]
        noise["series"][0]["flat"] = ["depth_0"]
        use(inkling_settings(), noise)
        out = printed(b.plan, "3%", "greedy_med", "think_med")
        n0, n1 = b.runs_for([0.02] * 2, 0.03), b.runs_for([0.25] * 2, 0.03)
        self.assertLess(n0, n1)
        self.assertRegex(out, rf"\ngreedy_med .*  series 0\n")
        self.assertRegex(out, rf"\nthink_med .*  series 1\n")
        self.assertIn(f"\nseries 0: {n0} runs an arm, {2 * n0 + 1} full panels, about", out)
        self.assertIn(f"\nseries 1: {n1} runs an arm, {2 * n1 + 1} full panels, about", out)
        last = out.splitlines()[-1]  # a full panel may lie in both, as when series split the metrics
        self.assertTrue(last.startswith("an arm needs the most runs of the series its rows lie in"), last)
        self.assertIn(f"in all of these, {n1} runs an arm, alternated, plus the warm-up: {2 * n1 + 1} full panels", last)
        out = printed(b.plan, "3%", "greedy_med")  # one series: one count, unnamed, as before
        self.assertTrue(out.splitlines()[-1].startswith(f"{n0} runs an arm"), out)
        out = printed(b.plan, "3%", "depth_0")  # held as flat: a line, no runs to size
        self.assertIn("depth_0             flat  judged against the loss bar, sizes no runs", out)
        self.assertEqual(len(out.splitlines()), 2, out)

    def test_an_excluded_row_stays_out_when_selected_by_name(self):
        """A row left out for a reason no flag records (a reviewer's disk reads beside it) is recorded beside the
        ledger by `exclude`, so compare and noise leave it out whether it is selected by line or by name."""
        rows = [make_row("control", f"2026-12-05 10:0{i}:00") for i in range(3)] + \
               [make_row("cand", f"2026-12-05 11:0{i}:00") for i in range(3)]
        use(inkling_settings(), inkling_noise(), rows)
        why = "a reviewer's disk reads ran during it"
        out = printed(b.exclude, "2", "-1", why)
        self.assertEqual(out, f"row 2 control 2026-12-05 10:01:00: excluded, {why}\n"
                              f"row 6 cand 2026-12-05 11:02:00: excluded, {why}\n")
        self.assertIn("row 2 control 2026-12-05 10:01:00: already excluded", printed(b.exclude, "2", "again"))
        self.assertEqual(len(b.LEDGER.read_text().splitlines()), 6)  # the ledger itself is never rewritten
        with contextlib.redirect_stdout(io.StringIO()) as out:
            (ctrl, cand), _ = b.select(["control", "vs", "cand"])
        self.assertEqual([r["t"] for r in ctrl], ["2026-12-05 10:00:00", "2026-12-05 10:02:00"])
        self.assertEqual(len(cand), 2)
        self.assertIn(f"row 2 control 2026-12-05 10:01:00: VOID, excluded: {why}", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(b.select(["2"])[0], [[]])
        self.assertIn(f"row 6 cand 2026-12-05 11:02:00: VOID, excluded: {why}", run_compare("control", "vs", "cand"))
        for bad in ([], ["2"], [why], ["2", "3"], ["x", why]):
            with self.subTest(bad), self.assertRaises(SystemExit):
                b.exclude(bad)
        with self.assertRaises(SystemExit) as e:
            b.exclude(["7", why])
        self.assertEqual(str(e.exception), f"no ledger row 7: {b.LEDGER} has 6")
        r = bench_cli("exclude", "9", why, env=repo_env())
        self.assertEqual(r.returncode, 1)
        self.assertIn("no ledger row 9", r.stderr)
        self.assertIn(f"EXCLUDED: {why}", printed(b.show).splitlines()[1])  # where line numbers are read
        other = b.OUT / "other.jsonl"
        other.write_text(b.LEDGER.read_text())
        printed(b.exclude, "--ledger", str(other), "1", "beside a build")
        self.assertEqual([e["row"] for e in map(json.loads, b.excluded_file(other).read_text().splitlines())], [1])
        self.assertEqual(len(b.excluded_file(b.LEDGER).read_text().splitlines()), 2)
        side = b.excluded_file(b.LEDGER)
        side.write_text(side.read_text() + "\n")  # a line deleted by hand, leaving it blank
        self.assertEqual(len(printed(b.select, "control").splitlines()), 3)
        side.write_text(side.read_text() + "{not json\n")
        with self.assertRaises(SystemExit) as e:  # refused, not skipped: skipped, it would put a row back unseen
            b.select(["control"])
        self.assertIn("line 4 is not an exclusion", str(e.exception))

    def test_plan(self):
        r = bench_cli("plan", "3%", "thinkdef", "edit_chars_med", env=repo_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        need = {l.split()[0]: int(l.split()[2]) for l in r.stdout.splitlines() if l.split()[0] in dict(b.METRICS)}
        self.assertEqual(need, {"thinkdef_med": 8, "thinkdef_tot": 7, "edit_chars_med": 2})
        self.assertIn("8 runs an arm", r.stdout)
        self.assertEqual(b.runs_for([figure("t1_med")] * 2, 0.03), b.MIN_RUNS)

    def test_noise_of(self):
        rows_ = [ink_row("c", greedy_med=v) for v in (52.0, 53.0, 54.0)]
        self.assertEqual(b.noise_of(rows_), {"greedy_med": (round(1 / 53, 3), 3)})

    def test_noise_rows_are_known(self):
        """noise.json names no metric outside METRICS and no key dimension outside DIMS: check refuses either."""
        self.assertEqual(b.noise_problems(INK_NOISE), [])
        bad = copy.deepcopy(INK_NOISE)
        bad["series"][0]["noise"]["tok_s"] = 0.01
        bad["series"][1]["key"]["engine"] = ["26.11.4"]
        errs = b.noise_problems(bad)
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("tok_s", errs[0] + errs[1])
        self.assertIn("engine", errs[0] + errs[1])

    @unittest.skipUnless(EVIDENCE, "set BENCH_EVIDENCE to a window's folder")
    def test_saved_ledger(self):
        """Replay the historical arithmetic separately from today's evidence requirements."""
        ledger = Path(EVIDENCE) / "ledger.jsonl"
        rows_ = b.ledger_rows(ledger)
        pick = lambda name: [r for r in rows_ if r["name"] == name and not b.void(r)]
        # The fixture predates setup-specific eligibility. Using no noise when the
        # historical binaries are gone silently changes the minimum detectable effect.
        fixed = {m: [v, v] for entry in INK_NOISE["series"] for m, v in entry["noise"].items()}
        lines, verdict = b.keep_rule(pick("ctl-td"), pick("td-1.0"), noise=fixed)
        self.assertEqual(verdict, "REJECT")
        self.assertTrue(any("paired by prompt" in l for l in lines))
        ctrl = [rows_[n - 1] for n in (15, 17, 19)]
        cand = [rows_[n - 1] for n in (21, 23)]
        self.assertFalse(any(b.void(r) for r in ctrl + cand))
        self.assertTrue(b.void(rows_[17]))
        lines, verdict = b.keep_rule(ctrl, cand, noise=fixed)
        self.assertEqual(verdict, "NEUTRAL")
        # Never provide fixture noise to the live comparison. Missing engine
        # identities and an absent instrument still prevent an actual verdict.
        out = compare_ledger(ledger, "15", "17", "18", "19", "vs", "21", "23")
        self.assertIn("row 18 f5-ctl", out)
        if any(b.row_engine(r) is None for r in ctrl + cand):
            noise, skip = b.arm_noise((ctrl, cand))
            self.assertEqual(noise, {})
            for metric in ("think_med", "thinkdef_med"):
                self.assertIn("engine unknown", skip[metric])
                self.assertRegex(out, rf"{metric} +- +NOISE OUT OF SERIES: f5-ctl: engine unknown")
        self.assertIn("VERDICT NONE: a build has no instrument check", out)

    @unittest.skipUnless(EVIDENCE and (Path(EVIDENCE or "/").parent / "ledger.jsonl").exists(),
                         "set BENCH_EVIDENCE to ledger B's folder, beside ledger A")
    def test_text_bar_from_the_ledger(self):
        """text_bar is the largest split of two 2-run arms of one setup in ledger A's first 219 rows, rounded up."""
        rows_ = b.ledger_rows(Path(EVIDENCE).parent / "ledger.jsonl")[:219]
        setups = {}
        for r in rows_:
            if not b.void(r):
                key = (r["name"], r.get("panel_effort", "none"),
                       (r.get("prov") or {}).get("bin_sha256") or r["cfg"]["argv"][0])
                setups.setdefault(key, []).append(r)
        got = {w: [0.0] * len(b.TEXT_FIELDS) for w in b.TEXT_BAR}
        for g in (g for g in setups.values() if len(g) >= 4):
            for one in itertools.combinations(range(len(g)), 2):
                for two in itertools.combinations([j for j in range(len(g)) if j not in one], 2):
                    for w, bars in got.items():
                        for i, f in enumerate(b.TEXT_FIELDS):
                            x, y = (b.text_median([g[j] for j in arm], w, f) for arm in (one, two))
                            if x is not None and y is not None:
                                bars[i] = max(bars[i], b.text_split(x, y))
        self.assertEqual({w: [math.ceil(v * 100) / 100 for v in bars] for w, bars in got.items()}, b.TEXT_BAR)

    @unittest.skipUnless(EVIDENCE and (Path(EVIDENCE or "/").parent / "ledger.jsonl").exists(),
                         "set BENCH_EVIDENCE to ledger B's folder beside ledger A")
    def test_noise_from_the_ledgers(self):
        """Rebuild the original noise fixture from 26 saved rows, independent of later recipe series."""
        ev = Path(EVIDENCE)
        a, b_ = b.ledger_rows(ev.parent / "ledger.jsonl"), b.ledger_rows(ev / "ledger.jsonl")
        pick = lambda rows, *ns: [rows[n - 1] for n in ns]
        rows_ = pick(a, 74, 75, 77, 79) + pick(b_, 12, 15, 17, 19, 21, 23, 24, 26, 27, 29)
        r5 = pick(a, 204, 205, 209, 213, 214, 218)
        v26122i = pick(a, 202, 206, 210, 212, 216, 217)
        for rows, count, metric in ((rows_, 14, "think_med"), (r5, 6, "greedy_med"), (v26122i, 6, "greedy_med")):
            self.assertEqual(len(rows), count)
            self.assertFalse(any(b.void(r) for r in rows))
            self.assertGreaterEqual(b.windows(rows), b.MIN_WINDOWS)
            # The fixture repo lacks the original Git graph. Check the recorded
            # harness revisions below, independently of local binary availability.
            key = {k: v for k, v in key_of(metric).items() if k not in ("harness", "harness_also")}
            for r in rows:
                self.assertIn(b.pack_of(r), key["model"])
                if b.row_engine(r) is None:
                    self.assertIn("engine unknown", b.outside_series(r, key))
                else:
                    self.assertIsNone(b.outside_series(r, key))
        builds = set()
        for name, rows in (("r5", r5), ("v26122i", v26122i)):
            self.assertEqual({r["name"] for r in rows}, {name})
            self.assertEqual({r.get("panel_effort") for r in rows}, set(key_of("greedy_med")["effort"]))
            digests = {r["prov"]["bin_sha256"] for r in rows}
            self.assertEqual(len(digests), 1)
            self.assertRegex(next(iter(digests)), r"^[0-9a-f]{64}$")
            builds.update(digests)
            self.assertFalse(any(r["prov"].get("harness_dirty") or r["prov"].get("repo_dirty") for r in rows))
            self.assertEqual(sorted(r["prov"]["harness"] for r in rows), ["090883b3fb18"] * 3 + ["600c78af0586"] * 3)
        self.assertEqual(len(builds), 2)
        # Historical Inkling pooled the r1 rows from two binaries into one group.
        low = b.AT_PANEL_EFFORT | {"plain_step_ms"}
        got = {m: cv for m, (cv, n) in b.noise_of([{**r, "cfg": {}} for r in rows_]).items() if m not in low}
        two = [b.noise_of(r5), b.noise_of(v26122i)]
        got.update({m: max(s[m][0] for s in two) for m in low})
        self.assertEqual(got, {m: v for e in INK_NOISE["series"] for m, v in e["noise"].items()})


class Qwen4KeepRule(KeepRuleTests, unittest.TestCase):
    """The rule on synthetic arms at Qwen4's fixture noise: a control three times, a candidate that gains on both
    greedy and sampled decode, and one that loses on sampled decode."""
    CTRL = [q_row("ctl", greedy_med=53.8, t1_med=52.3), q_row("ctl", greedy_med=52.8, t1_med=51.9),
            q_row("ctl", greedy_med=53.0, t1_med=51.0)]
    UP = [q_row("up", greedy_med=54.4, t1_med=53.3), q_row("up", greedy_med=54.5, t1_med=53.5)]
    DOWN = [q_row("down", greedy_med=53.0, t1_med=50.2), q_row("down", greedy_med=53.5, t1_med=49.6)]

    def setUp(self):
        self.repo = use(qwen4_settings(), q_noise())
        self.assertEqual(b.PROBLEMS, [])

    def noise(self, **entry):
        """Rewrite the noise series with entry's fields, and read it again."""
        (self.repo / "bench" / "noise.json").write_text(json.dumps(q_noise(**entry)))
        b.use(self.repo)
        self.assertEqual(b.PROBLEMS, [])

    def mech(self, name, drafted, **kw):
        return {**q_row(name, **kw), "server": {"spec": {"drafted_per_round": drafted, "copy_per_round": 6.6}}}

    def test_gain_on_both(self):
        """UP beats every control on both: each interval lies above 1, at 2.0% and 1.6% MDE. Only a declared
        target's gain counts."""
        both = ["greedy_med", "t1_med"]
        self.assertEqual(self.verdicts(self.CTRL, self.UP, both), ({"greedy_med": "GAIN", "t1_med": "GAIN"}, "KEEP"))
        lines, verdict = b.keep_rule(self.CTRL, self.UP)
        self.assertEqual(verdict, "NEUTRAL")
        self.assertIn("no targets declared: no gain can count", lines)
        self.assertTrue(lines[0].endswith("(not a target)"))

    def test_loss_over_the_bar(self):
        """DOWN's sampled decode loses 3.9% of the median, over max(3%, its 1.6% MDE), and its interval reaches
        0.984. On its target that counts; as the one loss on another metric, inside 1.5 bars, it asks for a
        rerun sized to resolve its 0.9% past the bar."""
        self.assertEqual(self.verdicts(self.CTRL, self.DOWN, ["t1_med"]),
                         ({"greedy_med": "-", "t1_med": "LOSS"}, "REJECT"))
        self.assertEqual(self.verdicts(self.CTRL, self.DOWN, ["greedy_med"])[1],
                         "CONFIRM: rerun t1_med with 7 runs an arm, for its 3.9% loss")

    def test_trade(self):
        """A 5.1% loss passes 1.5 bars, so it counts on a metric that is not a target."""
        cand = [q_row("x", greedy_med=54.4, t1_med=49.0), q_row("x", greedy_med=54.6, t1_med=49.5)]
        self.assertEqual(self.verdicts(self.CTRL, cand, ["greedy_med"])[1], "TRADE")

    def test_two_weak_losses_count(self):
        ctrl = [q_row("c", t1_med=52.3, thinkdef_med=56.0), q_row("c", t1_med=51.9, thinkdef_med=55.2),
                q_row("c", t1_med=51.0, thinkdef_med=56.0)]
        cand = [q_row("x", t1_med=50.2, thinkdef_med=52.5), q_row("x", t1_med=49.6, thinkdef_med=52.8)]
        self.assertEqual(self.verdicts(ctrl, cand, ["greedy_med"]),
                         ({"t1_med": "LOSS", "thinkdef_med": "LOSS"}, "REJECT"))

    def test_gain_with_a_lone_loss_asks_for_a_rerun(self):
        ctrl = [q_row("c", greedy_med=v, t1_med=w) for v, w in ((53.8, 52.3), (52.8, 51.9), (53.0, 51.0))]
        cand = [q_row("x", greedy_med=v, t1_med=w) for v, w in ((54.4, 50.2), (54.5, 49.6))]
        self.assertTrue(self.verdicts(ctrl, cand, ["greedy_med"])[1].startswith("CONFIRM: rerun t1_med"))

    def test_reasoning_loss(self):
        """A candidate whose reasoning runs 6% under its controls: at thinkdef's 2.9% noise and 2 v 3 runs the bar
        is max(3%, 5.3% MDE). On its target it counts; alone elsewhere it asks for 8 runs an arm."""
        ctrl = [q_row("c", thinkdef_med=v) for v in (55.2, 56.0, 56.0)]
        cand = [q_row("x", thinkdef_med=v) for v in (52.5, 52.8)]
        self.assertEqual(self.verdicts(ctrl, cand, ["thinkdef_med"]), ({"thinkdef_med": "LOSS"}, "REJECT"))
        self.assertEqual(self.verdicts(ctrl, cand)[1],
                         "CONFIRM: rerun thinkdef_med with 8 runs an arm, for its 6.0% loss")
        self.assertIn("loss bar 5.3%", self.line(ctrl, cand, "thinkdef_med"))

    def test_lower_is_better(self):
        """A follow-up 0.18 s slower is a loss on any metric: past its bar and its interval below 0.97."""
        ctrl = [q_row("c", follow_p3k_s=0.46), q_row("c", follow_p3k_s=0.47)]
        cand = [q_row("x", follow_p3k_s=0.28), q_row("x", follow_p3k_s=0.29)]
        self.assertEqual(self.verdicts(ctrl, cand, ["follow_p3k_s"]), ({"follow_p3k_s": "GAIN"}, "KEEP"))
        self.assertEqual(self.verdicts(cand, ctrl), ({"follow_p3k_s": "LOSS"}, "REJECT"))

    def test_one_rounding_step_is_no_loss(self):
        """Follow-ups are recorded to 10 ms: 0.28 s to 0.29 s is one step, 3.6%, and not a loss."""
        ctrl = [q_row("c", follow_p3k_s=0.28) for _ in range(3)]
        cand = [q_row("x", follow_p3k_s=0.29) for _ in range(3)]
        self.assertEqual(self.verdicts(ctrl, cand), ({"follow_p3k_s": "-"}, "NEUTRAL"))

    def test_one_run_an_arm_decides_nothing(self):
        lines, verdict = b.keep_rule(self.CTRL, self.UP[:1], ["greedy_med"])
        self.assertTrue(all("too few runs" in l for l in lines))
        self.assertIn("MDE 2.5% at 1 v 3; 3% needs 2 an arm", lines[0])
        self.assertEqual(verdict, "NEUTRAL")

    def test_thinkdef_gain_at_two_runs_is_neutral(self):
        """A real 3% thinkdef gain at 2 runs an arm cannot show: the MDE is 5.8%, and compare says 8 would do."""
        ctrl = [thinkdef_row(q_row, "c", s) for s in (0.98, 1.02)]
        cand = [thinkdef_row(q_row, "x", 1.03 * s) for s in (0.98, 1.02)]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_med"])
        self.assertEqual((v["thinkdef_med"], verdict), ("-", "NEUTRAL"))
        line = self.line(ctrl, cand, "thinkdef_med")
        self.assertIn("ratio 1.030", line)
        self.assertIn("paired by prompt", line)
        self.assertIn("MDE 5.8% at 2 v 2; 3% needs 8 an arm", line)

    def test_thinkdef_gain_at_ten_runs(self):
        """The same 3% gain at 10 runs an arm, each arm spread by thinkdef's noise: its interval clears 1."""
        ctrl = [thinkdef_row(q_row, "c", 1 + figure("thinkdef_med") * z) for z in Z10]
        cand = [thinkdef_row(q_row, "x", 1.03 * (1 + figure("thinkdef_med") * z)) for z in Z10]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_med"])
        self.assertEqual((v["thinkdef_med"], verdict), ("GAIN", "KEEP"))
        self.assertIn("MDE 2.6% at 10 v 10", self.line(ctrl, cand, "thinkdef_med"))

    def test_mechanism_without_noise_cannot_gain(self):
        """Until the repo measures a mechanism metric's noise, even a large change in it decides nothing."""
        ctrl = [self.mech("c", 1.80), self.mech("c", 1.81)]
        cand = [self.mech("x", 1.95), self.mech("x", 1.96)]
        self.assertEqual(self.verdicts(ctrl, cand, ["drafted_per_round"]),
                         ({"drafted_per_round": "-", "copy_per_round": "info"}, "NEUTRAL"))
        self.assertIn("no noise row", self.line(ctrl, cand, "drafted_per_round"))

    def test_targeted_mechanism(self):
        """With a noise row, an 8% rise in tokens a drafted round clears its 2% MDE at 2 v 2: a gain only when the
        change targets it. A mechanism gain with a tok/s loss is a trade."""
        self.noise(noise={**Q_NOISE, "drafted_per_round": 0.01})
        ctrl = [self.mech("c", 1.80), self.mech("c", 1.81)]
        cand = [self.mech("x", 1.95), self.mech("x", 1.96)]
        self.assertEqual(self.verdicts(ctrl, cand, ["drafted_per_round"]),
                         ({"drafted_per_round": "GAIN", "copy_per_round": "info"}, "KEEP"))
        self.assertEqual(self.verdicts(ctrl, cand)[1], "NEUTRAL")
        ctrl = [self.mech("c", 1.80, t1_med=51.9), self.mech("c", 1.81, t1_med=52.3)]
        cand = [self.mech("x", 1.95, t1_med=49.0), self.mech("x", 1.96, t1_med=49.5)]
        self.assertEqual(self.verdicts(ctrl, cand, ["drafted_per_round"])[1], "TRADE")

    def ledger(self, rows):
        d = Path(tempfile.mkdtemp(dir=TMP.name))
        (d / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        return d / "ledger.jsonl"

    def test_noise_judges_only_its_series(self):
        """A noise series gives a verdict only on rows of its series, from two windows or more, with nothing beside
        its runs. Otherwise each of its metrics says why and gets no verdict, and plan warns first."""
        both = ["greedy_med", "t1_med"]
        key = {**Q_KEY, "build": ["26.12.1-stock"]}
        self.noise(key=key)
        ledger = self.ledger([built(r, targets=both) for r in self.CTRL + self.UP])
        write_instrument(ledger.parent)
        self.assertTrue(compare_ledger(ledger, "1", "2", "3", "vs", "up").rstrip().endswith("VERDICT KEEP"))
        self.assertEqual(printed(b.plan, "3%", "greedy").splitlines()[0][:6], "metric")
        for change, why in (({"windows": ["w1b"]}, "NOISE comes from 1 window (w1b); it needs 2 or more"),
                            ({"confound": "a download ran"}, "NOISE is confounded: a download ran"),
                            ({"key": {**key, "harness": ["abc"]}},
                             "NOISE OUT OF SERIES: ctl: harness unrecorded, not from abc; up: harness unrecorded, "
                             "not from abc")):
            self.noise(**{"key": key, **change})
            out = compare_ledger(ledger, "1", "2", "3", "vs", "up")
            for m in both:
                self.assertIn(why, line_of(out, m))
            self.assertEqual(out.splitlines()[-1], "VERDICT NONE: all 2 metrics left out, above")
            if "key" not in change:
                self.assertIn("compare will give no verdict: " + why, printed(b.plan, "3%", "greedy"))

    def test_series(self):
        """A row's series: the pack's and the binary's folders, the release, the launch and the environment it
        served at, the panel, the panel's efforts (from before rows recorded them, the settings' legacy ones) and
        the harness commit."""
        r = {"cfg": {"argv": [BUILT, "--model", "/m/Qwen4-35B-A3B-8bit", "--port", "8002"]},
             "prov": {"harness": "b3b56a8f60f3"}}
        self.assertEqual(b.series(r), {"model": "Qwen4-35B-A3B-8bit", "release": None, "build": "26.12.1-stock",
                                       "launch": "(no flags)", "env": "unknown, with the config's own none",
                                       "panel": "qwen4-1", "workloads": "all", "switch": "none", "effort": Q_LABEL,
                                       "harness": "b3b56a8f60f3"})
        self.assertIn("unknown", b.series(r)["env"])  # it records no env_all and its repo commit cannot be read
        self.assertEqual(b.series({**r, "cfg": {**r["cfg"], "env_all": {"A": "1"}}})["env"], "A=1")
        self.assertEqual(b.series({**r, "cfg": {**r["cfg"], "env_all": {}}})["env"], "none")
        self.assertEqual(b.series({**r, "prov": {**r["prov"], "engine": "26.12.1"}})["release"], "26.12.1")
        self.assertEqual(b.series({**r, "panel": "qwen4-2"})["panel"], "qwen4-2")
        self.assertEqual(b.series({**r, "panel_effort": b.PANEL["efforts"]}), b.series(r))
        self.assertIn("think=none", b.series({**r, "panel_effort": {**b.PANEL["efforts"], "think": "none"}})["effort"])
        self.assertEqual(b.series({**r, "panel_effort": "minimal"})["effort"], "minimal")  # a word as it stands
        self.assertIsNone(b.series({**r, "prov": {"harness": "b3b56a8f60f3", "harness_dirty": True}})["harness"])
        self.assertIsNone(b.series({**r, "prov": {"harness": "b3b56a8f60f3", "repo_dirty": True}})["harness"])

    def test_harness_in_series(self):
        """A harness commit is in the series when the key names it, descends from one the key names, or
        harness_also names it: later commits stay in; an earlier one, a branch's, an unrecorded one, a dirty harness
        or a dirty model repo do not. A row whose harness is deep-mountain's is looked up in deep-mountain's history, else in the model
        repo's."""
        h = history(self.repo)
        dm = Path(tempfile.mkdtemp(dir=TMP.name))
        d = history(dm)
        patch(self, DM=dm)
        key = {"harness": [h["base"]], "harness_also": ["090883b3fb18"]}
        at = lambda c, **p: {"prov": {"harness": c, **p}}
        for c in (h["base"], h["after"], "090883b3fb18"):
            self.assertIsNone(b.outside_series(at(c), key), c)
        for c in (h["before"], h["side"]):
            self.assertEqual(b.outside_series(at(c), key), f"harness {c}, not from {h['base']}")
        self.assertEqual(b.outside_series(at(None), key), f"harness unrecorded, not from {h['base']}")
        self.assertEqual(b.outside_series(at(h["after"], harness_dirty=True), key),
                         f"harness {h['after']} (uncommitted), not from {h['base']}")
        # a clean harness run from a model repo with uncommitted settings, configs or edit files
        self.assertEqual(b.outside_series(at(d["after"], harness_repo="deep-mountain", repo="abc123", repo_dirty=True),
                                          {"harness": [d["base"]]}),
                         f"model repo abc123 (uncommitted), not from {d['base']}")
        self.assertIsNone(b.outside_series(at(d["after"], harness_repo="deep-mountain", repo="abc123",
                                              repo_dirty=False), {"harness": [d["base"]]}))
        dm_key = {"harness": [d["base"]]}
        self.assertIsNone(b.outside_series(at(d["after"], harness_repo="deep-mountain"), dm_key))
        self.assertIsNotNone(b.outside_series(at(d["after"]), dm_key))  # not in the model repo's history
        self.assertIsNotNone(b.outside_series(at(h["after"], harness_repo="deep-mountain"), key))

    def test_zero_mechanism_has_no_ratio(self):
        """A sampled-only panel can run no copy round: copy_per_round reads 0 and gets no ratio, not a crash."""
        mk = lambda name, cp: {**q_row(name), "server": {"spec": {"drafted_per_round": 1.8, "copy_per_round": cp}}}
        ctrl = [mk("c", 0), mk("c", 7.0)]
        cand = [mk("x", 0), mk("x", 0)]
        lines, _ = b.keep_rule(ctrl, cand, ["copy_per_round"])
        self.assertIn("a run reads 0", next(l for l in lines if l.startswith("copy_per_round ")))

    def test_mechanism_needs_the_same_workloads(self):
        ctrl = [{**self.mech("c", 1.80), "cfg": {}} for _ in range(2)]
        cand = [{**self.mech("x", 1.95), "cfg": {"workloads": ["greedy"]}} for _ in range(2)]
        lines, verdict = b.keep_rule(ctrl, cand, ["drafted_per_round"])
        self.assertTrue(all("not comparable" in l for l in lines))
        self.assertEqual(verdict, "NEUTRAL")

    def test_depth_and_totals(self):
        ctrl = [{**q_row("c", thinkdef_tot=50.0), "depth": [{"decode": 41.0}, {"decode": 36.0}]} for _ in range(2)]
        cand = [{**q_row("x", thinkdef_tot=56.0), "depth": [{"decode": d}, {"decode": 30.0}]} for d in (41.2, 40.8)]
        v, verdict = self.verdicts(ctrl, cand, ["thinkdef_tot"])
        self.assertEqual((v["thinkdef_tot"], v["depth_0"], v["depth_1"], verdict), ("GAIN", "-", "LOSS", "TRADE"))

    def test_tot_from_requests(self):
        """A row without KEY_tot scores it from its requests: every token after the first over every second."""
        r = q_row("old", t1=[{"n": 385, "decode": 48.0}, {"n": 193, "decode": 64.0, "gen_s": 3.0}])
        self.assertEqual(b.scores(r)["t1_tot"], round((384 + 192) / (8.0 + 3.0), 1))

    def test_startup_decides_nothing(self):
        ctrl = [q_row("c", greedy_med=53.0, startup_s=2.2), q_row("c", greedy_med=53.1, startup_s=3.3)]
        cand = [q_row("x", greedy_med=53.0, startup_s=12.3), q_row("x", greedy_med=53.2, startup_s=12.3)]
        self.assertEqual(self.verdicts(ctrl, cand), ({"greedy_med": "-", "startup_s": "info"}, "NEUTRAL"))

    def test_compare_needs_the_instrument(self):
        """A row's build without BENCH_OUT/instrument/BUILD.json beside the ledger gets VERDICT NONE; with it, the
        verdict and the build's A/A line."""
        both = ["greedy_med", "t1_med"]
        self.noise(key={**Q_KEY, "build": ["26.12.1-stock"]})
        ledger = self.ledger([built(r, targets=both) for r in self.CTRL + self.UP])
        out = compare_ledger(ledger, "ctl", "vs", "up")
        self.assertIn("no verdict: no instrument check for 26.12.1-stock", out)
        self.assertTrue(out.rstrip().endswith("VERDICT NONE: a build has no instrument check"), out)
        write_instrument(ledger.parent)
        out = compare_ledger(ledger, "ctl", "vs", "up")
        self.assertIn("instrument 26.12.1-stock (-): A/A KLD 0.00e+00 short", out)
        self.assertTrue(out.rstrip().endswith("VERDICT KEEP"), out)

    def test_different_text_gets_no_verdict(self):
        """Arms whose reasoning or generated length differs past the workload's bar time different work: the
        workload's metrics, and the others its panel effort moves, get DIFFERENT TEXT and no verdict. At the bar,
        or with neither arm reasoning, the rule runs as before. An arm of one run reads against the wider one-run
        bars."""
        req = lambda rc, n=384: [{"decode": 50.0, "n": n, "reasoning_chars": rc} for _ in range(6)]
        both = ["greedy_med", "t1_med"]
        ctrl = [{**r, "greedy": req(1000)} for r in self.CTRL]
        for cand in ([{**r, "greedy": req(1000)} for r in self.UP], [{**r, "greedy": req(1700)} for r in self.UP]):
            self.assertEqual(b.different_text(ctrl, cand), {})
            self.assertEqual(b.keep_rule(ctrl, cand, both)[1], "KEEP")
        for cand, why in (([{**r, "greedy": req(0)} for r in self.UP],
                           "median reasoning_chars 0 candidate vs 1000 control, past its 70% bar"),
                          ([{**r, "greedy": req(1701)} for r in self.UP],
                           "median reasoning_chars 1701 candidate vs 1000 control, past its 70% bar"),
                          ([{**r, "greedy": req(1000, n=290)} for r in self.UP],
                           "median n 290 candidate vs 384 control, past its 30% bar")):
            self.assertEqual(b.different_text(ctrl, cand), {"greedy": why})
            ledger = self.ledger([built(r) for r in ctrl] + [built(r, targets=both) for r in cand])
            write_instrument(ledger.parent)
            out = compare_ledger(ledger, "ctl", "vs", "up")
            for m in both:
                self.assertIn("DIFFERENT TEXT: greedy's " + why, line_of(out, m))
            self.assertNotIn("KEEP", out.splitlines()[-1])
        none = [{**r, "greedy": req(0)} for r in self.CTRL]
        self.assertEqual(b.different_text(none, [{**r, "greedy": req(0)} for r in self.UP]), {})
        self.assertEqual(b.different_text(self.CTRL, self.UP), {})  # rows with no requests: nothing to compare
        self.assertEqual(b.different_text(ctrl, [{**self.UP[0], "greedy": req(1740)}]), {})
        self.assertIn("past its 75% bar", b.different_text(ctrl, [{**self.UP[0], "greedy": req(1760)}])["greedy"])

    def test_void_rows(self):
        self.assertIsNone(b.void(q_row("c")))
        self.assertIn("BACKUP_RUNNING", b.void(q_row("c", flags=["BACKUP_RUNNING", "LOOP:edit"])))
        self.assertIn("load 11.8", b.void(q_row("busy", load=11.8)))
        for f in ("IO_BUSY", "GPU_FAULT"):
            self.assertEqual(b.void(q_row("c", flags=[f])), f)

    def test_a_row_with_no_binary_gets_no_verdict(self):
        """A row that records no binary, or one in no build folder, has no build to check the instrument of: compare
        gives VERDICT NONE. A row with no sha256 is checked by its folder alone, marked legacy."""
        self.noise(key=dict(Q_KEY))
        for r, why in ((self.UP[1], "the row records no binary"),
                       ({**built(self.UP[1]), "cfg": {"argv": ["mlx-serve"]}}, "its binary is in no build folder"),
                       ({**built(self.UP[1]), "cfg": {"argv": [None]}}, "the row records no binary")):
            ledger = self.ledger([built(x) for x in self.CTRL + self.UP[:1]] + [r])
            write_instrument(ledger.parent)
            out = compare_ledger(ledger, "ctl", "vs", "up")
            self.assertIn(f"no verdict: no instrument check for up -: {why}", out)
            self.assertTrue(out.rstrip().endswith("VERDICT NONE: a build has no instrument check"), out)
        ledger = self.ledger([built(x) for x in self.CTRL + self.UP[:1]] + [{**built(self.UP[1]), "prov": {}}])
        write_instrument(ledger.parent)  # the build was checked, but a row records no sha256 of its binary
        out = compare_ledger(ledger, "ctl", "vs", "up")
        self.assertIn("does not cover rows that record no sha256", out)
        self.assertTrue(out.rstrip().endswith("VERDICT NONE: a build has no instrument check"), out)
        write_instrument(ledger.parent, legacy=True)  # marked by hand: the folder still holds the binary they ran
        out = compare_ledger(ledger, "ctl", "vs", "up")
        self.assertIn("(legacy: no sha256)", out)
        self.assertNotIn("VERDICT NONE", out)

    def test_compare_command(self):
        self.noise(key={**Q_KEY, "build": ["26.12.1-stock"]})
        ledger = self.ledger([built(r) for r in [self.CTRL[0], self.DOWN[0], self.CTRL[1], self.DOWN[1], self.CTRL[2],
                                                 q_row("ctl", ["BACKUP_RUNNING"], greedy_med=40.0, t1_med=40.0)]])
        write_instrument(ledger.parent)
        out = compare_ledger(ledger, "1", "3", "-2", "-1", "vs", "down")
        self.assertIn("row 6 ctl -: VOID, BACKUP_RUNNING", out)
        self.assertNotIn("seed:", out)
        self.assertIn("VERDICT CONFIRM: rerun t1_med", out)
        aimed = [built(x, targets=["t1_med"]) for x in self.DOWN]
        ledger.write_text(ledger.read_text() + "".join(json.dumps(x) + "\n" for x in aimed))
        out = compare_ledger(ledger, "1", "3", "5", "vs", "7", "8")
        self.assertIn("targets: t1_med", out)
        self.assertTrue(out.rstrip().endswith("VERDICT REJECT"), out)
        self.assertIn("1% needs 10 an arm", compare_ledger(ledger, "--effect", "1%", "1", "3", "vs", "down"))
        (ledger.parent / "seedcheck-control.jsonl").write_text(
            json.dumps({"gate": "seedcheck", "seed": 1234, "sha256": "x"}) + "\n" +
            json.dumps({"gate": "seedcheck", "name": "control", "t": "2026-11-30 10:00:00", "verdict": "honoured"}) + "\n")
        self.assertIn("can use the paired interval", compare_ledger(ledger, "1", "3", "vs", "down"))

    def test_plan(self):
        out = printed(b.plan, "3%", "thinkdef", "edit_chars_med")
        need = {l.split()[0]: int(l.split()[2]) for l in out.splitlines() if l.split()[0] in dict(b.METRICS)}
        self.assertEqual(need, {"thinkdef_med": 8, "thinkdef_tot": 7, "edit_chars_med": 6})
        self.assertIn("8 runs an arm", out)
        self.assertEqual(b.runs_for([figure("greedy_med")] * 2, 0.03), b.MIN_RUNS)

    def test_noise_of(self):
        rows_ = [q_row("c", greedy_med=v) for v in (52.0, 53.0, 54.0)]
        self.assertEqual(b.noise_of(rows_), {"greedy_med": (round(1 / 53, 3), 3)})
        other = [{**q_row("d", greedy_med=v), "cfg": {"argv": ["/b/26.12.2-stock/mlx-serve"]}} for v in (63.0, 63.0, 63.0)]
        self.assertEqual(b.noise_of(rows_ + other), {"greedy_med": (round(math.sqrt(2 * (1 / 53) ** 2 / 4), 3), 6)})

    def test_one_setup_across_harnesses(self):
        """Runs of one setup pool whatever form an older harness wrote: a word or the dict it expands to for the
        efforts, and the server's flags in either order. Another effort, flag value or environment is another setup."""
        use(inkling_settings(), inkling_noise())
        old = {"name": "c", "panel_effort": "minimal",
               "cfg": {"argv": ["/b/x/mlx-serve", "--model", "/m/P", "--api-key-env", "K", "--api-key-strict",
                                "--host", "127.0.0.1", "--port", "8001", "--ctx-size", "262144"], "env": {"A": "1"}}}
        new = {"name": "c", "panel_effort": dict(WL),
               "cfg": {"argv": ["/b/x/mlx-serve", "--model", "/m/P", "--host", "127.0.0.1", "--port", "8001",
                                "--api-key-env", "K", "--api-key-strict", "--ctx-size", "262144"], "env": {"A": "1"}}}
        self.assertEqual(b.setup(old), b.setup(new))
        for change in ({"panel_effort": {**WL, "think": "high"}},
                       {"cfg": {**new["cfg"], "argv": new["cfg"]["argv"][:-1] + ["131072"]}},
                       {"cfg": {**new["cfg"], "env": {"A": "2"}}},
                       {"cfg": {**new["cfg"], "argv": new["cfg"]["argv"] + ["--no-mtp"]}}):
            self.assertNotEqual(b.setup(old), b.setup({**new, **change}), change)
        scored = lambda r, v: {**r, "greedy": requests(v), "t1": requests(v), "greedy_med": v}
        rows_ = [scored(old, 52.0), scored(new, 53.0), scored(old, 54.0)]
        self.assertEqual(b.noise_of(rows_)["greedy_med"], (round(1 / 53, 3), 3))  # one setup of three runs

    def test_noise_prints_the_replacement(self):
        """`bench.py noise` over control rows of two windows prints a series entry for bench/noise.json: their
        noise, the key of the dimensions every row records, and their windows. A row that names no window takes
        --window's, else one from its time; rows of one window print no entry."""
        times = ("2026-12-05 10:00:00", "2026-12-06 10:00:00", "2026-12-06 10:30:00")
        ctrl = [{**r, "t": t} for r, t in zip(self.CTRL, times)]
        ledger = self.ledger([{**r, "window": w} for r, w in zip(ctrl, ("wa", None, None))])
        entry = lambda out: json.loads(next(l for l in out.splitlines() if l.startswith("{")))
        out = printed(b.noise, "--ledger", str(ledger), "1", "--window", "wb", "2", "3")
        self.assertIn("windows: wa, wb", out)
        e = entry(out)
        self.assertEqual(e["noise"], {m: cv for m, (cv, _) in b.noise_of(ctrl).items()})
        self.assertEqual(e["key"], {k: [v] for k, v in b.series(ctrl[0]).items() if v is not None})
        self.assertEqual(e["windows"], ["wa", "wb"])
        self.assertEqual(b.noise_problems({"source": "x", "series": [e]}), [])  # it pastes into noise.json as it is
        lone = {**q_row("new", greedy_med=60.0), "t": "2026-12-06 11:00:00",
                "cfg": {"argv": ["/b/26.12.2-stock/mlx-serve"]}, "window": "wc"}
        with open(ledger, "a") as f:
            f.write(json.dumps(lone) + "\n")
        out = printed(b.noise, "--ledger", str(ledger), "1", "--window", "wb", "2", "3", "4")
        self.assertIn("left out, the only run of its setup: new 2026-12-06 11:00:00", out)
        self.assertIn("windows: wa, wb", out)
        self.assertNotIn("build", entry(out)["key"])  # the rows it pools record no build
        out = printed(b.noise, "--ledger", str(ledger), "1", "2", "3")
        self.assertIn("2026-12-06T10:00 named from the rows' times", out)
        self.assertEqual(entry(out)["windows"], ["2026-12-06T10:00", "wa"])
        out = printed(b.noise, "--ledger", str(ledger), "--window", "wa", "1", "2", "3")
        self.assertIn("no entry: the rows come from 1 window", out)
        self.assertFalse(any(l.startswith("{") for l in out.splitlines()))

    def test_noise_rows_are_known(self):
        """noise.json names no metric outside METRICS and no key dimension outside DIMS: check refuses either."""
        bad = q_noise()
        bad["series"][0]["noise"]["tok_s"] = 0.01
        bad["series"][0]["key"]["engine"] = ["26.12.1-stock"]
        errs = b.noise_problems(bad)
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("tok_s", errs[0] + errs[1])
        self.assertIn("engine", errs[0] + errs[1])


class RealModelRepo(unittest.TestCase):
    """Check real recipes even when the caller runs from the unified repository root."""

    def test_noise_rows_are_known(self):
        """Its noise names only metrics and dimensions the harness knows, and has a row for every metric its rows
        record: each tok/s, time and info metric, and each mechanism metric its drafter's log reports."""
        if REAL_REPO:
            folders = [REAL_REPO]
        else:
            registry = json.loads((HERE.parent / "recipes.json").read_bytes())
            folders = [HERE.parent / pin["path"] for pin in registry["recipes"].values()]
        self.assertTrue(folders)
        self.addCleanup(b.use, REAL_REPO)
        for folder in folders:
            with self.subTest(recipe=folder.name):
                b.use(folder)
                self.assertEqual(b.PROBLEMS, [])
                noise = json.loads((folder / b.RECIPE["bench"]["noise"]).read_text())
                self.assertEqual(b.noise_problems(noise), [])
                stats = b.DRAFTER["stats"]("")
                logged = {m for m in b.MECHANISM if m in stats or m in (stats.get("spec") or {})}
                want = {m for m, _ in b.METRICS if m not in b.MECHANISM} | logged
                self.assertEqual(want - set(b.NOISE), set())


class Paths(unittest.TestCase):
    def test_shown_paths_outside_the_repo(self):
        """A log path under the results folder, outside the repo, shows relative to it; one under the model repo
        relative to that; one under neither whole. With no model repo, the same."""
        use(qwen4_settings(), qwen4_noise())
        patch(self, OUT=Path("/elsewhere/out"))
        self.assertEqual(b.shown(Path("/elsewhere/out/logs/c.log")), Path("logs/c.log"))
        self.assertEqual(b.shown(b.REPO / "bench" / "x"), Path("bench/x"))
        self.assertEqual(b.shown(Path("/other/x")), Path("/other/x"))
        patch(self, REPO=None)
        self.assertEqual(b.shown(Path("/other/x")), Path("/other/x"))


class KeepRuleEdges(unittest.TestCase):
    """The rule's edges: a metric with no noise row, a score's own resolution, and a run that never moved."""

    def arms(self, noise=None, metric=None, values=()):
        ctrl = [make_row("control", f"2026-12-06 10:0{i}:00", effort="minimal") for i in range(3)]
        cand = [make_row("cand", f"2026-12-06 11:0{i}:00", effort="minimal") for i in range(3)]
        for r, v in zip(cand, values):
            r[metric] = v
        use(inkling_settings(), noise or inkling_noise(), ctrl + cand)
        return ctrl, cand

    def test_a_lone_weak_loss_with_no_noise_row_names_the_runs_it_cannot_size(self):
        """A metric the noise does not hold can still show a loss, and the rerun it asks for cannot be sized from a
        noise it has not got. It used to raise TypeError on max(None, n + 1)."""
        noise = inkling_noise()
        for series in noise["series"]:
            series["noise"].pop("depth_0", None)
        ctrl, cand = self.arms(noise, "depth_0", (57.0, 58.0, 59.4))
        lines, verdict = b.keep_rule(ctrl, cand)
        self.assertIn("no noise row", line_of("\n".join(lines), "depth_0"))
        self.assertTrue(verdict.startswith("CONFIRM: rerun depth_0 with more than 3 runs an arm"), verdict)
        self.assertIn("so how many it takes is unmeasured", verdict)

    def test_one_recorded_step_on_a_follow_up_is_no_gain(self):
        """follow_*_s is recorded to 0.01 s, and 0.01 s on a 0.3 s follow-up is 3%, just over the MDE at three runs
        an arm. The interval is no narrower than the resolution, so one tick reads as neither gain nor loss."""
        ctrl, cand = self.arms(None, "follow_p3k_s", (0.29, 0.29, 0.29))
        lines, verdict = b.keep_rule(ctrl, cand, targets=["follow_p3k_s"])
        line = line_of("\n".join(lines), "follow_p3k_s")
        self.assertNotIn("GAIN", line)
        self.assertEqual(verdict, "NEUTRAL", line)

    def test_a_loss_the_resolution_must_not_soften_still_counts(self):
        """The resolution floors the gain side only, because the loss bar already carries it. Widening the loss side
        too charged it twice and turned this case -- a lone non-target loss past its bar, whose interval sits just
        under 1 - LOSS_BAR -- from the REJECT it is into a CONFIRM. 0.28 s against 0.30 s on a follow-up: the loss
        is 7.1% against a 5.4% bar, and the interval's top is 0.966."""
        ctrl, cand = self.arms(None, "follow_p3k_s", (0.30, 0.30, 0.30))
        for r in ctrl:
            r["follow_p3k_s"] = 0.28
        lines, verdict = b.keep_rule(ctrl, cand, targets=["greedy_med"])
        line = line_of("\n".join(lines), "follow_p3k_s")
        self.assertIn("LOSS", line)
        self.assertEqual(verdict, "REJECT", line + "\n" + verdict)

    def test_a_metric_that_moved_a_little_holds_the_smallest_figure_and_is_not_flat(self):
        """noise rounded each figure to 3 decimals and called a 0 flat, so a metric that moved by under 0.05% was
        judged against the loss bar as if it never moved. The unrounded figure decides: only one value in every run
        is flat, and a metric that moved holds at least 0.001."""
        self.assertEqual([b.noise_figure(cv) for cv in (0.0, 1e-9, 0.0004, 0.0123)], [0.0, 0.001, 0.001, 0.012])
        rows = [make_row("control", t, effort="minimal") for t in
                ("2026-12-05 23:47:00", "2026-12-06 00:20:00", "2026-12-06 14:13:00", "2026-12-06 14:50:00")]
        for i, r in enumerate(rows):
            r["depth_1"] = 60.0 + i * 0.001  # a spread of about 0.002%
        use(inkling_settings(), inkling_noise(), rows)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.noise(["control"])
        entry = json.loads(next(l for l in out.getvalue().splitlines() if l.startswith("{")))
        self.assertEqual(entry["noise"]["depth_1"], 0.001)
        self.assertNotIn("depth_1", entry["flat"])
        self.assertIn("greedy_med", entry["flat"])  # one value in every run
        self.assertEqual(b.noise_problems({"source": "x", "series": [entry]}), [])

    def test_a_metric_with_no_spread_is_left_out_of_the_noise_entry(self):
        """noise_problems refuses a noise of 0 and no MDE can divide by one, so a metric that read the same value in
        every run is left out of the entry, named in a line of its own."""
        rows = [make_row("control", t, effort="minimal") for t in
                ("2026-12-05 23:47:00", "2026-12-06 00:20:00", "2026-12-06 14:13:00", "2026-12-06 14:50:00")]
        for i, r in enumerate(rows):  # one metric that moves, so the entry is not empty
            r["depth_1"] = 60.0 + i
        use(inkling_settings(), inkling_noise(), rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            b.noise(["control"])
        text = out.getvalue()
        said = "left out of the entry's noise and listed as flat, the same value in every run: "
        self.assertIn(said, text)
        self.assertIn("Keep the replaced entry's figure for", text,
                      "the paste instruction must carry its own exception: the model repos' tests want a noise row "
                      "for every metric, and the entry holds none for a metric it left out")
        self.assertIn("greedy_med", text.split(said)[1])
        entry = json.loads(next(l for l in text.splitlines() if l.startswith("{")))
        self.assertNotIn("greedy_med", entry["noise"])
        self.assertIn("greedy_med", entry["flat"])  # so compare judges it on these rows against the loss bar
        self.assertNotIn("depth_1", entry["flat"])
        self.assertIn("depth_1", entry["noise"])
        self.assertTrue(all(cv > 0 for cv in entry["noise"].values()))
        self.assertEqual(b.noise_problems({"source": "x", "series": [entry]}), [])
        for r in rows:  # every metric flat: the entry is all flat, which still judges these rows
            r["depth_1"] = 60.0
        use(inkling_settings(), inkling_noise(), rows)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            b.noise(["control"])
        entry = json.loads(next(l for l in out.getvalue().splitlines() if l.startswith("{")))
        self.assertEqual(entry["noise"], {})
        self.assertIn("depth_1", entry["flat"])
        self.assertEqual(b.noise_problems({"source": "x", "series": [entry]}), [])


class NeedleCodes(unittest.TestCase):
    def test_no_echo_of_the_planted_order_answers_the_follow_up(self):
        """The follow-up asks for all three codes in alphabetical order, so the three are drawn until that order is
        neither the planted order nor its reverse: a reply that repeats the list either way round is wrong, and no
        fixed answer is right. Letters only, so the order asked for is unambiguous."""
        seen = set()
        for _ in range(200):
            codes = b.new_codes()
            self.assertEqual(len(codes), 3)
            self.assertNotEqual(sorted(codes), codes, "echoing the planted order must never be right")
            self.assertNotEqual(sorted(codes), codes[::-1], "echoing it reversed must never be right")
            self.assertTrue(all(len(c) == 8 and c.isalpha() and c.isupper() for c in codes), codes)
            seen.add(tuple(codes.index(c) for c in sorted(codes)))
        # The property is that no one permutation is always the answer. A draw pinned to a single position, or to
        # the two orders that put one code in the middle, passes every assertion above: this is what fails on it.
        self.assertGreaterEqual(len(seen), 3, f"only {len(seen)} orders drawn: a fixed answer would pass too often")
        self.assertIn("all three codes", b.FOLLOWUP_Q)
        self.assertIn("alphabetical order", b.FOLLOWUP_Q)

    def test_the_gate_checks_the_order_not_that_a_code_appears(self):
        """in_order passes only when all three appear, their first appearances in the order asked for: the old
        containment test passed a reply that echoed the codes in any order at all."""
        want = ["AAA", "BBB", "CCC"]
        self.assertTrue(b.in_order(want, "AAA BBB CCC"))
        self.assertTrue(b.in_order(want, "the order is: AAA, then BBB, then CCC."))
        self.assertTrue(b.in_order(want, "You listed CCC, AAA, BBB. In alphabetical order: AAA BBB CCC"),
                        "a correct answer that restates the list first must pass: the gate blocks a release")
        self.assertFalse(b.in_order(want, "CCC BBB AAA"), "the reverse must not pass")
        self.assertFalse(b.in_order(want, "AAA CCC"), "a missing code must not pass")
        self.assertFalse(b.in_order(want, "BBB AAA CCC"), "the planted order must not pass")


class OriginRef(unittest.TestCase):
    """prov.repo_ref and prov.harness_ref: which origin ref holds a checkout's commit, so a window run from a
    branch to qualify a pull request can be told from one run on main."""

    def repo(self, *refs):
        d = Path(tempfile.mkdtemp(dir=TMP.name))
        git = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
            "commit", "-qm", "x", "--allow-empty")
        for r in refs:
            git("update-ref", f"refs/remotes/origin/{r}", "HEAD")
        return d

    def test_main_wins_a_branch_names_itself_and_an_unpushed_commit_has_none(self):
        self.assertEqual(b.ref_of(self.repo("main", "a-branch")), "main")
        self.assertEqual(b.ref_of(self.repo("a-branch")), "a-branch")
        self.assertIsNone(b.ref_of(self.repo()))

    def test_a_branch_name_keeps_its_slashes(self):
        self.assertEqual(b.ref_of(self.repo("feature/qualify-the-recipe")), "feature/qualify-the-recipe")

    def test_only_origin_counts_and_only_its_branches(self):
        """What window.sh refuses, ref_of must also decline to name: a commit held by another remote, or by a tag
        alone, is one the next reader cannot fetch by name."""
        d = self.repo()
        subprocess.run(["git", "-C", str(d), "update-ref", "refs/remotes/fork/wip", "HEAD"], check=True)
        subprocess.run(["git", "-C", str(d), "tag", "v1"], check=True)
        self.assertIsNone(b.ref_of(d))

    def test_provenance_records_the_ref_of_both_checkouts(self):
        """A row carries both checkouts' refs, each read from its own repo: provenance must not swap them."""
        dm, repo = self.repo("main"), self.repo("a-branch")
        keep = {k: getattr(b, k) for k in ("DM", "REPO", "sha256", "engine_of", "pack_identity", "launch_sha256")}
        try:
            b.DM, b.REPO = dm, repo
            b.sha256, b.engine_of = (lambda *a: "sha"), (lambda *a: "engine")
            b.pack_identity, b.launch_sha256 = (lambda *a: {}), (lambda *a: None)
            prov = b.provenance({"argv": [str(dm / "mlx-serve")]})
        finally:
            for k, v in keep.items():
                setattr(b, k, v)
        self.assertEqual((prov["harness_ref"], prov["repo_ref"]), ("main", "a-branch"))



class LaunchInTheKey(unittest.TestCase):
    """A row's launch is a key dimension. Every config inherits the recipe's launch args unless it drops them, so a
    recipe that gains a flag changes what its configs serve; before the dimension, such a row pooled with rows
    measured at the old launch and the key could not see it."""

    BASE = ["/b/26.12.2-a/mlx-serve", "--model", "/m/Pack-8bit", "--host", "127.0.0.1", "--port", "8001",
            "--api-key-env", "K", "--api-key-strict", "--ctx-size", "262144", "--kv-quant", "8",
            "--log-file", "off"]

    def row(self, *extra, argv=None, env=None, harness="h1"):
        cfg = {"argv": list(argv if argv is not None else self.BASE + list(extra))}
        if env is not None:
            cfg["env_all"] = env
        return {"name": "c", "t": "-", "panel": "ink-1", "panel_effort": dict(WL), "cfg": cfg,
                "prov": {"engine": "26.12.2", "harness": harness, "harness_dirty": False}}

    def test_the_launch_is_the_tuning_flags_alone(self):
        """It names what was tuned, not the pack (its own dimension) nor where the server listened."""
        self.assertEqual(b.launch_of(self.row()), "--ctx-size 262144 --kv-quant 8")
        self.assertEqual(b.launch_of(self.row("--warmup-full")), "--ctx-size 262144 --kv-quant 8 --warmup-full")
        self.assertEqual(b.launch_of(self.row(argv=["/b/x/mlx-serve"])), "(no flags)")
        self.assertIsNone(b.launch_of({"cfg": {}}))

    def test_two_orders_of_one_command_are_one_launch(self):
        swapped = ["/b/26.12.2-a/mlx-serve", "--kv-quant", "8", "--api-key-strict", "--ctx-size", "262144",
                   "--port", "8001", "--model", "/m/Pack-8bit", "--host", "127.0.0.1", "--api-key-env", "K",
                   "--log-file", "off"]
        self.assertEqual(b.launch_of(self.row()), b.launch_of(self.row(argv=swapped)))

    def test_a_series_does_not_judge_a_row_served_at_another_launch(self):
        key = {"model": ["Pack-8bit"], "launch": ["--ctx-size 262144 --kv-quant 8"]}
        self.assertIsNone(b.outside_series(self.row(), key))
        self.assertEqual(b.outside_series(self.row("--warmup-full"), key), "launch with --warmup-full")
        self.assertEqual(b.outside_series(self.row("--prefix-cache-mem", "8GB", "--warmup-full"), key),
                         "launch with --prefix-cache-mem 8GB --warmup-full")

    def test_a_key_that_names_no_launch_judges_a_row_served_any_way(self):
        """Every entry written before the dimension existed names no launch, and keeps judging what it judged."""
        key = {"model": ["Pack-8bit"]}
        for r in (self.row(), self.row("--warmup-full"), self.row("--prefix-cache-mem", "8GB")):
            self.assertIsNone(b.outside_series(r, key))

    def test_the_reason_names_the_flags_that_differ_not_two_commands(self):
        want = ["--ctx-size 262144 --kv-quant 8 --warmup-full"]
        self.assertEqual(b.launch_why("--ctx-size 262144 --kv-quant 8", want), "launch without --warmup-full")
        self.assertEqual(b.launch_why("--ctx-size 131072 --kv-quant 8 --warmup-full", want),
                         "launch at --ctx-size 131072 not 262144")
        self.assertEqual(b.launch_why("--ctx-size 262144 --kv-quant 8 --no-mtp", want),
                         "launch with --no-mtp; without --warmup-full")
        self.assertEqual(b.launch_why(None, want), f"launch unrecorded, not {want[0]}")

    def test_the_reason_takes_the_nearest_launch_a_key_names(self):
        key = ["--ctx-size 262144", "--ctx-size 262144 --kv-quant 8 --prefill-chunk 4096 --warmup-full"]
        self.assertEqual(b.launch_why("--ctx-size 262144 --kv-quant 8", key), "launch with --kv-quant 8")

    def test_compare_leaves_out_a_metric_whose_series_was_measured_at_another_launch(self):
        """The hazard end to end: control rows and candidate rows that differ only in a flag the recipe gained.
        Judged by a series keyed to the old launch, no metric gets a verdict."""
        noise = {"source": "fixture", "series": [
            {"key": {"model": ["Pack-8bit"], "launch": ["--ctx-size 262144"]},
             "noise": {m: 0.02 for m, _ in b.METRICS}, "windows": ["w1", "w2"], "source": "fixture",
             "confound": None}]}
        flagged = lambda r, *extra: {**r, "cfg": {**r["cfg"],
                                                  "argv": r["cfg"]["argv"] + ["--ctx-size", "262144", *extra]}}
        ctrl = [flagged(make_row("c", f"2026-12-0{k} 10:00:00", panel="ink-1", effort=dict(WL))) for k in (5, 6, 7)]
        cand = [flagged(make_row("x", f"2026-12-0{k} 11:00:00", panel="ink-1", effort=dict(WL), scale=0.90),
                        "--warmup-full") for k in (5, 6, 7)]
        use(inkling_settings(), noise, rows=ctrl + cand)
        instrument_check(b.OUT, "26.12.2-a")
        out = run_compare("1", "2", "3", "vs", "4", "5", "6")
        self.assertIn("NOISE OUT OF SERIES", out)
        self.assertIn("launch with --warmup-full", out)
        self.assertIn("VERDICT NONE", out)

    def test_compare_says_when_the_rows_did_not_all_serve_in_one_environment(self):
        self.assertEqual(b.env_notes([self.row(env={"A": "1"}), self.row(env={"A": "1"})]), [])
        said = b.env_notes([self.row(env={"A": "1"}), self.row(env={})])
        self.assertEqual(len(said), 1, said)
        self.assertIn("A=1 (1 row)", said[0])
        self.assertIn("none (1 row)", said[0])
        self.assertIn("judges no row of another", said[0])

    def test_an_unknown_environment_pools_with_nothing_known_and_compare_says_so(self):
        """A row that records no env_all and whose recipe commit cannot be read knows only its config's own
        additions: it does not pool with a row whose environment is known, and compare names it."""
        unknown = self.row()
        self.assertFalse(b.env_of(unknown)[0])
        self.assertIn("unknown", b.env_label(unknown))
        self.assertNotEqual(b.setup(unknown), b.setup(self.row(env={})))
        self.assertEqual(b.setup(unknown), b.setup(self.row()))
        key = {"env": ["none"]}
        self.assertIsNone(b.outside_series(self.row(env={}), key))
        self.assertIn("environment unknown", b.outside_series(unknown, key))
        said = b.env_notes([unknown, self.row(env={})])
        self.assertEqual(len(said), 2, said)
        self.assertIn("pool with no row whose environment is known", said[1])

    def test_an_older_row_takes_the_environment_of_the_recipe_it_ran(self):
        """Derived, not blank: the recipe's launch.env at the model-repo commit the row recorded, plus the config's
        own additions. So rows written before env_all keep pooling with rows written after it."""
        repo = use(inkling_settings(), inkling_noise())
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c",
                        "commit.gpgsign=false", "commit", "-qm", "fixture"], check=True)
        at = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                            check=True).stdout.strip()
        b.ENVS.clear()
        old = {**self.row(), "prov": {**self.row()["prov"], "repo": at}}
        self.assertEqual(b.env_of(old), (True, {"MLX_MAX_OPS_PER_BUFFER": "100"}))
        self.assertEqual(b.env_label(old), "MLX_MAX_OPS_PER_BUFFER=100")
        new = self.row(env={"MLX_MAX_OPS_PER_BUFFER": "100"})
        self.assertEqual(b.setup(old), b.setup(new))  # the point: they pool
        own = {**self.row(), "cfg": {**self.row()["cfg"], "env": {"EXTRA": "1"}},
               "prov": {**self.row()["prov"], "repo": at}}
        self.assertEqual(b.env_label(own), "EXTRA=1 MLX_MAX_OPS_PER_BUFFER=100")
        b.ENVS.clear()


class Manifest(unittest.TestCase):
    """`bench.py manifest` answers, before a window runs, what each arm would serve and what would judge it."""

    PROV = {"bin_sha256": "b" * 64, "engine": "26.12.2", "lib_sha256": None, "harness": "h1", "harness_dirty": False,
            "harness_repo": "deep-mountain", "harness_ref": "main", "repo": "r1", "repo_dirty": False,
            "repo_ref": "main", "launch_sha256": "c" * 64, "pack_files": 13, "pack_config_sha256": "d" * 64,
            "pack_index_sha256": "e" * 64}

    def setUp(self):
        patch = unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV))
        patch.start()
        self.addCleanup(patch.stop)

    def repo(self, rows=()):
        """A repo whose series was measured at production's own launch, and one arm that adds a flag to it."""
        noise = {"source": "fixture", "series": [
            {"key": {"model": ["Pack-8bit"], "launch": ["--ctx-size 262144 --warmup-full"]},
             "noise": {m: 0.02 for m, _ in b.METRICS}, "windows": ["w1", "w2"], "source": "f", "confound": None}]}
        self.assertEqual(b.noise_problems(noise), [])
        repo = use(inkling_settings(), noise, rows=rows)
        (repo / "bench" / "configs" / "arm.json").write_text(json.dumps(
            {"decision": "whether the cache earns its memory", "set": {"--prefix-cache-mem": "8GB"}}))
        return repo

    def row(self, name, *flags):
        """A row as today's harness writes one: it records the environment it served in."""
        r = make_row(name, "2026-12-05 10:00:00", panel="ink-1", effort=dict(WL))
        r["cfg"]["argv"] += list(flags)
        r["cfg"]["env_all"] = {"MLX_MAX_OPS_PER_BUFFER": "100"}
        return r

    def test_it_names_the_command_the_pack_and_the_harness_it_would_run(self):
        repo = self.repo()
        out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
        self.assertIn("arm 1 of 1: run control", out)
        self.assertIn("--ctx-size 262144", out)
        self.assertIn("\n  env       MLX_MAX_OPS_PER_BUFFER=100\n", out)  # the env line, not the key line
        self.assertIn("harness   h1 (deep-mountain, ref main)", out)
        self.assertIn("pack      Pack-8bit: NOT HERE", out)  # the fixture's pack is not on this machine
        self.assertIn("whether the cache earns", printed(b.manifest, str(repo / "bench" / "configs" / "arm.json")))

    def test_it_says_which_series_would_judge_each_metric_and_which_would_not(self):
        """control resolves to the launch the series names, so every metric is judged; arm adds a flag, so none is."""
        repo = self.repo()
        good = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
        self.assertIn(f"{len(b.METRICS)} metrics judged, measured over windows w1, w2", good)
        bad = printed(b.manifest, str(repo / "bench" / "configs" / "arm.json"))
        self.assertIn(f"{len(b.METRICS)} metrics NOT judged", bad)
        self.assertIn("launch with --prefix-cache-mem 8GB", bad)

    def test_it_names_a_row_it_would_pool_with_at_another_launch(self):
        """The drift a key could not see: a row of this config measured before the recipe gained a flag."""
        repo = self.repo(rows=[self.row("arm", "--ctx-size", "262144")])
        out = printed(b.manifest, str(repo / "bench" / "configs" / "arm.json"))
        self.assertIn("MISMATCH  row 1 arm 2026-12-05 10:00:00 would pool with this arm but recorded another"
                      " setup", out)
        self.assertIn("--prefix-cache-mem 8GB", out)
        self.assertIn("--warmup-full", out)
        self.assertIn("0 of this arm's rows are at this setup + 1 planned = 1", out)

    def test_it_counts_the_runs_a_repeated_arm_would_reach(self):
        repo = self.repo(rows=[self.row("control", "--ctx-size", "262144", "--warmup-full")])
        control = str(repo / "bench" / "configs" / "control.json")
        out = printed(b.manifest, control, control)
        self.assertIn("planned 2 times", out)
        self.assertIn("1 of this arm's 1 rows served this launch and environment: 1 control", out)
        self.assertIn("1 of this arm's rows are at this setup + 2 planned = 3", out)
        self.assertNotIn("MISMATCH", out)

    def test_a_void_row_pools_with_nothing(self):
        void = self.row("control", "--ctx-size", "262144", "--warmup-full")
        void["flags"] = ["GPU_FAULT"]
        repo = self.repo(rows=[void])
        self.assertIn("0 of this arm's 0 rows served this launch",
                      printed(b.manifest, str(repo / "bench" / "configs" / "control.json")))

    def test_drift_reads_every_config_not_only_the_arms(self):
        repo = self.repo(rows=[self.row("arm", "--ctx-size", "262144")])
        out = printed(b.manifest, "--drift", str(repo / "bench" / "configs" / "control.json"))
        self.assertIn("1 resolve differently from a row they would pool with", out)
        self.assertIn("arm.json", out)
        self.assertNotIn("arm.json", out.split("drift:")[0])

    def test_a_key_may_not_name_a_flag_a_row_never_records(self):
        """A hand-written launch naming --log-file or the pack would match no row at all: check refuses it."""
        bad = {"source": "f", "series": [{"key": {"launch": ["--ctx-size 262144 --log-file off"]},
                                          "noise": {"greedy_med": 0.02}, "windows": ["w1", "w2"], "source": "f",
                                          "confound": None}]}
        errs = b.noise_problems(bad)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("--log-file", errs[0])
        self.assertIn("would match no row", errs[0])


class GuardGaps(unittest.TestCase):
    """The cases three reviewers found the first cut of the launch and environment key got wrong: a row from before
    the environment was recorded, a config that removes a variable, a window named by inference, a step that writes
    no row, and a key a hand edit could leave empty."""

    PROV = dict(Manifest.PROV)

    def repo(self, rows=(), launch=None, flat=()):
        noise = {"source": "f", "series": [
            {"key": {"model": ["Pack-8bit"], "launch": ["--ctx-size 262144 --warmup-full"]},
             "noise": {m: 0.02 for m, _ in b.METRICS if m not in flat}, **({"flat": list(flat)} if flat else {}),
             "windows": ["w1", "w2"], "source": "f", "confound": None}]}
        return use(inkling_settings(), noise, rows=rows, launch=launch)

    def historical(self, name, *flags):
        """A row as the harness wrote them before 2026-12-09: no cfg.env_all, and no prov.repo either, which is
        every row but 14 of the Inkling ledger's 233."""
        r = make_row(name, "2026-12-05 10:00:00", panel="ink-1", effort=dict(WL))
        r["cfg"]["argv"] += list(flags)
        r["prov"] = {k: v for k, v in self.PROV.items() if k != "repo"}
        self.assertNotIn("env_all", r["cfg"])
        return r

    def test_a_row_from_before_the_environment_was_recorded_still_shows_as_a_mismatch(self):
        """The environment is the question `pooling` asks, so it cannot be something the rows must already share:
        requiring it hid every row written before env_all, which is where the drift actually is."""
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            repo = self.repo(rows=[self.historical("control", "--ctx-size", "262144")])
            out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
            self.assertIn("MISMATCH  row 1 control", out)
            self.assertIn("without --warmup-full", out)
            self.assertIn("0 of this arm's 1 rows served this launch and environment", out)
            drift = printed(b.manifest, "--drift", str(repo / "bench" / "configs" / "control.json"))
            self.assertIn("1 resolve differently from a row they would pool with", drift)
            self.assertNotIn("1 have no row to pool with", drift)

    def test_a_config_that_removes_a_variable_derives_no_such_variable(self):
        """`null` in a config's env removes a variable the recipe sets, as load() resolves it. Deriving it as the
        string "None" would claim a server ran with a variable set to None, and split two runs of one environment."""
        self.repo()
        recipe = {"MLX_MAX_OPS_PER_BUFFER": "100", "KEEP": "1"}
        self.assertEqual(b.env_merge(recipe, {"MLX_MAX_OPS_PER_BUFFER": None}), {"KEEP": "1"})
        self.assertEqual(b.env_merge({}, {"A": "~/x"}), {"A": os.path.expanduser("~/x")})
        row = {"cfg": {"argv": ["/b/26.12.2-a/mlx-serve", "--model", "/m/Pack-8bit"],
                       "env": {"MLX_MAX_OPS_PER_BUFFER": None}},
               "prov": {"repo": "deadbeef"}}
        with unittest.mock.patch.object(b, "env_at", lambda commit: dict(recipe)):
            self.assertEqual(b.env_of(row), (True, {"KEEP": "1"}))
            self.assertEqual(b.env_label(row), "KEEP=1")
        self.assertNotIn("None", b.env_label(row))

    def test_the_row_records_what_it_served_in_and_never_the_key(self):
        self.assertEqual(b.served_env({"env_all": {"A": "1", "MLX_SERVE_API_KEY": "secret"}}), {"A": "1"})
        self.assertEqual(b.served_env({}), {})

    def test_a_flagged_row_is_found_in_a_window_named_by_inference(self):
        """219 of the Inkling ledger's rows record no window, and its second series' windows are names inferred
        from row times. Reading the raw field found nothing for exactly those rows."""
        rows = [make_row("control", f"2026-12-0{d} {h}:00:00", panel="ink-1", effort=dict(WL))
                for d, h in ((5, 10), (5, 11), (6, 10))]
        rows[1]["flags"] = ["ODD:thinkdef"]
        names = b.window_names(rows)
        entry = {"key": {"model": ["Pack-8bit"]}, "windows": sorted(set(names)), "noise": {"greedy_med": 0.02},
                 "confound": None}
        self.repo(rows=rows)
        got = b.flagged_in(entry, list(enumerate(rows, 1)))
        self.assertEqual([(i, void) for i, _, _, void in got], [(2, False)])
        rows[1]["flags"] = ["GPU_FAULT"]  # a void row was never in any noise figure
        self.assertEqual([void for _, _, _, void in b.flagged_in(entry, list(enumerate(rows, 1)))], [True])

    def test_a_flagged_row_the_key_holds_is_found_though_the_window_was_renamed(self):
        """Inkling row 213's case. An entry records the name a window had when `noise` ran over a selection; naming
        the whole ledger can call it something else, because a row that was outside the selection joins the run and
        moves the name. Matching on the window alone then found nothing, and row 213 is flagged, not void, and in
        the pool the entry was measured over."""
        rows = [make_row("control", t, panel="ink-1", effort=dict(WL))
                for t in ("2026-12-05 10:00:00", "2026-12-05 10:30:00", "2026-12-05 11:00:00")]
        rows[2]["flags"] = ["ODD:thinkdef"]
        self.repo(rows=rows)
        entry = {"key": {"model": ["Pack-8bit"]}, "windows": ["2026-12-05T09:12"],  # a name no row carries now
                 "noise": {"greedy_med": 0.02}, "confound": None}
        self.assertNotIn("2026-12-05T09:12", b.window_names(rows))
        got = b.flagged_in(entry, list(enumerate(rows, 1)))
        self.assertEqual([(i, inside, void) for i, _, inside, void in got], [(3, True, False)])

    def test_a_flagged_row_that_records_another_window_is_not_reported(self):
        """Qwen4 rows 47 and 52: in the key, flagged, but recorded in window mm1, which the entry was not measured
        over. A recorded window cannot be renamed, so it decides, and the row is not reported as possibly pooled."""
        rows = [make_row("control", t, panel="ink-1", effort=dict(WL))
                for t in ("2026-12-05 10:00:00", "2026-12-05 10:30:00", "2026-12-06 11:00:00")]
        for r in rows[:2]:
            r["window"] = "nq8a"
        rows[2]["window"], rows[2]["flags"] = "mm1", ["BAD:edit"]
        self.repo(rows=rows)
        entry = {"key": {"model": ["Pack-8bit"]}, "windows": ["nq8a"], "noise": {"greedy_med": 0.02},
                 "confound": None}
        self.assertEqual(b.flagged_in(entry, list(enumerate(rows, 1))), [])

    def test_the_flagged_line_names_the_row_own_window_when_ledger_lines_are_skipped(self):
        """manifest keeps ledger line numbers when it skips an unreadable line, so numbering has gaps. The FLAGGED
        line must name the window of the flagged row itself: by list position it named the next row's window."""
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            rows = [self.historical("control", "--ctx-size", "262144", "--warmup-full") for _ in range(3)]
            for r, t in zip(rows, ("2026-12-05 10:00:00", "2026-12-07 10:00:00", "2026-12-09 10:00:00")):
                r["t"] = t
            rows[1]["flags"] = ["ODD:thinkdef"]
            repo = self.repo(rows=rows)
            lines = b.LEDGER.read_text().splitlines()
            b.LEDGER.write_text("\n".join([lines[0], "{not json", *lines[1:]]) + "\n")  # line 2 is unreadable
            out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
            self.assertIn("ledger line 2 is not readable", out)
            flagged = [l for l in out.splitlines() if "FLAGGED" in l]
            self.assertEqual(len(flagged), 1, out)
            self.assertIn("row 3 control 2026-12-07 10:00:00", flagged[0])
            self.assertIn("in window 2026-12-07T10:00 (inferred)", flagged[0])

    def test_a_flagged_line_says_the_row_is_void_not_the_key(self):
        """A void row's FLAGGED line said "the key is void". The row is what is void; the key holds it or not
        whatever it carries, as the line for a row that is not void says."""
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            rows = [self.historical("control", "--ctx-size", "262144", "--warmup-full") for _ in range(2)]
            rows[0]["flags"], rows[1]["flags"] = ["GPU_FAULT"], ["ODD:thinkdef"]
            rows[1]["t"] = "2026-12-07 10:00:00"
            repo = self.repo(rows=rows)
            out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
            flagged = [l for l in out.splitlines() if "FLAGGED" in l]
            self.assertEqual(len(flagged), 2, out)
            self.assertTrue(flagged[0].endswith("carries GPU_FAULT in window 2026-12-05T10:00 (inferred), and the row"
                                                " is void, so no noise pooled it"), flagged[0])
            self.assertTrue(flagged[1].endswith("and the key HOLDS IT, so it may be among the rows the noise was"
                                                " pooled over"), flagged[1])
            self.assertNotIn("the key is void", out)

    def test_the_manifest_names_the_metrics_its_series_read_flat(self):
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            repo = self.repo(flat=("p10k_med", "plain_step_ms"))
            out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
        self.assertRegex(out, rf"\n  noise     {len(b.METRICS) - 2} metrics judged, measured over ")
        self.assertRegex(out, r"\n  flat      2 metrics read one value in every run over .*, judged against the loss bar"
                              r" with no gain: p10k_med, plain_step_ms\n")
        self.assertNotIn("p10k_med", next(l for l in out.splitlines() if l.startswith("  noise ")))

    def test_a_step_that_writes_no_row_brings_no_metric_closer(self):
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            repo = self.repo()
            out = printed(b.manifest, "gates:" + str(repo / "bench" / "configs" / "control.json"))
            self.assertIn("a gates step writes no ledger row", out)
            self.assertNotIn("planned =", out)

    def test_an_empty_dimension_matches_no_row_and_check_says_so(self):
        bad = {"source": "f", "series": [{"key": {"launch": []}, "noise": {"greedy_med": 0.02},
                                          "windows": ["w1", "w2"], "source": "f", "confound": None}]}
        errs = b.noise_problems(bad)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("an empty list matches no row", errs[0])
        row = {"cfg": {"argv": ["/b/x/mlx-serve", "--ctx-size", "262144"]}, "prov": {}}
        self.assertIn("empty list", b.outside_series(row, {"launch": []}))  # it said TypeError before

    def test_a_key_matches_its_launch_in_any_order(self):
        row = {"cfg": {"argv": ["/b/x/mlx-serve", "--ctx-size", "262144", "--kv-quant", "8"]}, "prov": {}}
        self.assertIsNone(b.outside_series(row, {"launch": ["--kv-quant 8 --ctx-size 262144"]}))
        self.assertIsNone(b.outside_series({"cfg": {}}, {}))  # no key, nothing to fail
        self.assertIn("unrecorded", b.outside_series({"cfg": {}}, {"launch": ["--ctx-size 262144"]}))

    def test_compare_says_when_one_arm_served_two_setups(self):
        """Between arms a difference is the point of an A/B; inside one arm it is a mistake, and the arm's spread
        then holds it as well as the machine's."""
        one = make_row("c", "2026-12-05 10:00:00", panel="ink-1", effort=dict(WL))
        two = make_row("c", "2026-12-06 10:00:00", panel="ink-1", effort=dict(WL))
        two["cfg"] = {**two["cfg"], "argv": two["cfg"]["argv"] + ["--warmup-full"]}
        self.repo()
        said = b.arm_notes(([one, two], [one]))
        self.assertEqual(len(said), 1, said)
        self.assertIn("control arm's rows did not all serve one setup", said[0])
        self.assertEqual(b.arm_notes(([one, one], [two])), [])

    def test_a_binary_that_is_not_here_leaves_its_hashes_unread(self):
        """planned() must not refuse: a manifest is read before the window that would fetch the binary."""
        repo = self.repo()
        out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
        self.assertIn("NOT HERE", out)
        self.assertIn("sha8 unreadable", out)
        self.assertIn("pack      Pack-8bit: NOT HERE", out)

    def test_a_manifest_runs_on_a_results_home_with_no_ledger(self):
        with unittest.mock.patch.object(b, "provenance", lambda cfg: dict(self.PROV)):
            repo = self.repo()
            b.LEDGER.unlink()
            out = printed(b.manifest, str(repo / "bench" / "configs" / "control.json"))
            self.assertIn("no ledger rows", out)
            self.assertIn("arm 1 of 1: run control", out)

if __name__ == "__main__":
    unittest.main(verbosity=1)
