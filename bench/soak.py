#!/usr/bin/env python3
"""A production-shaped soak of a running bench server, a request budget long, with each model it serves getting its
own traffic:

    python3 deep-mountain/bench/bench.py serve CONFIG    # in the model repo: takes the GPU lock
    python3 deep-mountain/bench/soak.py --config CONFIG --captures DIR --out FILE \\
        --worker pi=MODEL_ID --worker opencode=MODEL_ID [--worker ...] [--requests 1100] [--minutes 300]
    python3 deep-mountain/bench/bench.py stop            # stops the server and gives the lock back

Each worker replays one client's captured request as that client sends a turn (system prompt, tool schemas,
sampling keys, effort, message format) against one model id, which every request names, so a shared server's
models each carry their own load. DIR holds the captures stub.py-style recorders write, one {"body": ...} JSON a
request: cap-oc/ for OpenCode, cap-pi/ for pi. OpenCode sends no effort (the template's default) and a title request
at effort none with each new session; pi sends the effort its capture holds. A worker keeps two sessions open and
alternates turns between them, as a user switching between two conversations, and opens one long session (about
110K tokens of the gate corpus pasted in the first turn) once 15% of the budget is spent (every other worker: 55%).
Tool calls are answered here, read-only, from the files git tracks in --proj (the model repo by default): read, grep,
glob and ls/cat-like commands read them; edits and writes change nothing and answer as the client would; other
commands are not run.

Every model id must be one /v1/models lists: mlx-serve answers an unlisted name with its default model, so the soak
would load the wrong one. Watched and written to --out as rows: each request (its model, the model that answered,
timings, cache reuse, tool calls and malformed ones, out-of-script characters, looping, errors and hangs), new
gpuEvent reports, the server's death, error lines in its log (not the lines that echo a request), and memory peaks,
swap writes and other processes' CPU (bench.py's Sampler) every 10 minutes and over the whole run. It stops at the
budget, at --minutes, when the server dies, or after ERRORS_IN_A_ROW failed requests. It ends with one line per
model and client. --base URL soaks another server, such as a stub for a dry run, with no process or log to watch."""
import argparse, collections, glob, json, math, random, re, statistics, subprocess, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench  # noqa: E402  the harness beside this file, the one the soak's rows name

LIMIT_S = 1800  # a request past 30 min is a hang: a cold 120K read takes ~6 min, 32K tokens of reasoning ~13 min
IDLE_S = 300  # no byte for 5 min: the server sends a keepalive every 5 s while it reads a prompt
REPORTS = [Path("/Library/Logs/DiagnosticReports"), Path.home() / "Library/Logs/DiagnosticReports"]
CAPTURES = {"opencode": "cap-oc", "pi": "cap-pi"}
# A server log line that reads as a fault: a failed Metal command buffer, an aborted decode, a failed load. A line
# that echoes a request ("  > ...") is the client's text, such as a tool answer's "Error: file not found".
LOG_RE = re.compile(r"(?i)\berror\b|\bfault\b|\babort|panic|IOGPU|command buffer|metal.*fail|out of memory|insufficient memory")
ECHO_RE = re.compile(r"^\s*>")
ERRORS_IN_A_ROW = 20  # a dead or refusing server fails each request at once: stop before the budget is spent on it
ERROR_PAUSE_S = 2  # a worker waits this long after a failed request
MEM_EVERY_S = 600  # a memory and CPU row this often
# Asks over a model repo's own files, each with its follow-ups: what a user asks in a session on the repo.
TASKS = [
    ("Read recipe.json and explain what each launch flag does.",
     ["Which of those flags changes memory use? Check deep-mountain/bench/README.md with grep.",
      "Summarize that in three bullets."]),
    ("Find where the GPU lock is taken in deep-mountain/bench/bench.py and describe the locking protocol.",
     ["What happens if the holder dies? Look at deep-mountain/bench/window.sh too."]),
    ("Look at deep-mountain/bench/test_bench.py and add a test for keep_rule() when both arms have one run. Make the "
     "edit.", ["Now explain the test you added in two sentences."]),
    ("Read bench/noise.json and list each series with the windows it was measured over.",
     ["Which metric has the largest noise?", "Write that answer as a short note in docs/notes.md."]),
    ("Use grep to find every place that reads the API key file, then tell me whether any of them prints it.",
     ["Shorter, please: one line per file."]),
    ("Read README.md and summarize how this repo serves its model.",
     ["Which of those steps would a client like OpenCode notice?"]),
    ("What does deep-mountain/scripts/check.sh check? Read it and the scripts it calls.",
     ["Add a check that fails when a tracked file contains a tab character. Edit the script."]),
]
LONG_FOLLOWUPS = ["Which file in the pasted source restarts the server, and how?",
                  "Name two functions in the pasted source that handle the prefix cache, with a one-line summary each.",
                  "What is the last file in the paste? One line."]


class Budget:
    """The requests the soak may still send, shared by every worker; how many it has sent; the failures in a row; and
    why it stopped taking them."""

    def __init__(self, n, deadline):
        self.n, self.left, self.deadline, self.lock, self.why, self.fails = n, n, deadline, threading.Lock(), None, 0

    def spent(self):
        return self.n - self.left

    def result(self, ok):
        with self.lock:
            self.fails = 0 if ok else self.fails + 1
            if self.fails >= ERRORS_IN_A_ROW:
                self.why = self.why or f"errors: {self.fails} in a row"

    def take(self):
        with self.lock:
            if self.why is None and time.time() > self.deadline:
                self.why = "minutes"
            if self.why is None and self.left <= 0:
                self.why = "requests"
            if self.why:
                return False
            self.left -= 1
            return True

    def stop(self, why):
        with self.lock:
            self.why = self.why or why


class Watch:
    """New gpuEvent reports, the server's death and error lines in its log, polled every 15 s; and every row."""

    def __init__(self, out, log=None, pid=None):
        self.out, self.log, self.pid = out, log, pid
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.t0 = time.time()
        self.seen = self.reports()
        self.gpu_events, self.server_dead, self.log_hits = [], False, 0
        self.logpos = log.stat().st_size if log and log.exists() else 0

    @staticmethod
    def reports():
        return {p for d in REPORTS for p in glob.glob(str(d / "gpuEvent*"))}

    def emit(self, row):
        with self.lock:
            bench.emit(self.out, {"t": round(time.time() - self.t0, 1), **row})

    def dead(self):
        """Whether the server watched has died; the first time, its row."""
        with self.lock:
            if not self.pid or self.server_dead or bench.alive(self.pid):
                return self.server_dead
            self.server_dead = True
        self.emit({"kind": "server_dead", "pid": self.pid})
        return True

    def poll(self):
        for p in sorted(self.reports() - self.seen):
            self.seen.add(p)
            try:
                desc = re.search(r'"restart_reason_desc":"([^"]*)"', Path(p).read_text(errors="replace"))
            except OSError:
                desc = None
            ev = {"report": Path(p).name, "reason": desc[1] if desc else None}
            self.gpu_events.append(ev)
            self.emit({"kind": "gpuEvent", **ev})
        self.dead()
        if self.log and self.log.exists():
            with open(self.log, "rb") as f:
                f.seek(self.logpos)
                new = f.read().decode("utf-8", "replace")
                self.logpos = f.tell()
            for line in new.splitlines():
                if LOG_RE.search(line) and not ECHO_RE.match(line):
                    self.log_hits += 1
                    if self.log_hits <= 50:
                        self.emit({"kind": "server_log", "line": line[:300]})

    def loop(self):
        while not self.stop.wait(15):
            try:
                self.poll()
            except Exception as e:
                self.emit({"kind": "watch_error", "error": repr(e)[:200]})


def stream(body, *, priority=False):
    """One streamed request: content, reasoning, tool calls, finish, usage, the model that answered, timings. Raises
    on an error event, a finish of error or none, LIMIT_S in all, or IDLE_S with no byte."""
    t0, tf, text, reasoning, calls, usage, finish, served = time.monotonic(), None, [], [], {}, {}, None, None
    with bench.request(body, IDLE_S, priority=priority) as r:
        for raw in r:
            if time.monotonic() - t0 > LIMIT_S:
                raise bench.StreamError(f"over {LIMIT_S} s")
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            d = line[5:].strip()
            if d == "[DONE]":
                break
            j = json.loads(d)
            if j.get("error"):
                raise bench.StreamError(json.dumps(j["error"])[:200])
            usage, served = j.get("usage") or usage, j.get("model") or served
            for c in j.get("choices") or []:
                delta = c.get("delta") or {}
                piece, rp = delta.get("content") or "", delta.get("reasoning_content") or delta.get("reasoning") or ""
                if (piece or rp or delta.get("tool_calls")) and tf is None:
                    tf = time.monotonic()
                text.append(piece)
                reasoning.append(rp)
                for tc in delta.get("tool_calls") or []:
                    e = calls.setdefault(tc.get("index", 0), {"id": None, "name": "", "arguments": ""})
                    e["id"] = tc.get("id") or e["id"]
                    fn = tc.get("function") or {}
                    e["name"] += fn.get("name") or ""
                    e["arguments"] += fn.get("arguments") or ""
                finish = c.get("finish_reason") or finish
    if finish is None or finish == "error":
        raise bench.StreamError(f"the stream ended with finish {finish!r}")
    t1, n = time.monotonic(), usage.get("completion_tokens") or 0
    gen = t1 - tf if tf else None
    return {"text": "".join(text), "reasoning": "".join(reasoning), "calls": [calls[k] for k in sorted(calls)],
            "finish": finish, "served": served, "ttft": (tf or t1) - t0, "wall": t1 - t0,
            "decode": (n - 1) / gen if gen and n > 1 else None, "completion_tokens": n,
            "prompt_tokens": usage.get("prompt_tokens"),
            "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens")}


def tracked(root):
    """The files git tracks under root, its submodules' included, resolved; None when root is no git checkout. A
    tracked link is not one: what it points at is readable only when git tracks that too."""
    r = subprocess.run(["git", "-C", str(root), "ls-files", "--recurse-submodules", "-z"], capture_output=True)
    if r.returncode:
        return None
    return {(root / f).resolve() for f in r.stdout.decode("utf-8", "replace").split("\0")
            if f and not (root / f).is_symlink()}


class Tools:
    """Read-only answers to a client's tool calls, in that client's result format, over a folder of files: in a git
    checkout, only the files it tracks, so an ignored one (a local env file, settings) never reaches the model or a
    row; never a path that leaves the folder, through `..` or a link."""

    def __init__(self, root, client):
        self.root, self.client = Path(root).resolve(), client
        self.tracked = tracked(self.root)
        self.dirs = None if self.tracked is None else {d for f in self.tracked for d in f.parents}
        # A disk that ignores case (macOS's, by default) opens README.md as readme.md, as the client would.
        self.folded = None if self.tracked is None else {str(f).casefold() for f in self.tracked | self.dirs}

    def shown(self, q):
        """Whether a resolved path may be read or listed."""
        if not (q == self.root or self.root in q.parents) or ".git" in q.relative_to(self.root).parts:
            return False
        return (self.tracked is None or q in self.tracked or q in self.dirs
                or q.exists() and str(q).casefold() in self.folded)

    def path(self, p):
        q = (self.root / (p or ".")).resolve()
        return q if self.shown(q) else None

    def files(self):
        return sorted({q for q in (p.resolve() for p in self.root.rglob("*")) if q.is_file() and self.shown(q)}
                      if self.tracked is None else (f for f in self.tracked if f.is_file() and self.shown(f)))

    def read(self, a):
        p = self.path(a.get("path") or a.get("filePath"))
        if not p or not p.is_file():
            return f"Error: file not found: {a.get('path') or a.get('filePath')}"
        lines = p.read_text("utf-8", "replace").splitlines()
        off, lim = max(int(a.get("offset") or 1), 1), int(a.get("limit") or 2000)
        part = lines[off - 1:off - 1 + lim]
        if self.client == "pi":
            more = off - 1 + lim < len(lines)
            s = ("\n".join(part) + ("" if more else "\n"))[:50000]
            return s + (f"\n\n[Showing lines {off}-{off + len(part) - 1} of {len(lines)}. Use offset={off + lim} to "
                        "continue.]" if more else "")
        body = "\n".join(f"{off + i}: {l[:2000]}" for i, l in enumerate(part))
        return f"Read file {a.get('path') or a.get('filePath')}, lines {off}-{off + len(part) - 1}\n{body}"

    def grep(self, a):
        try:
            rx = re.compile(re.escape(a["pattern"]) if a.get("literal") else a["pattern"],
                            0 if a.get("caseSensitive", True) else re.I)
        except (KeyError, re.error) as e:
            return f"Error: bad pattern: {e}"
        base, hits = self.path(a.get("path")) or self.root, []
        for f in self.files():
            if not (f == base or base in f.parents) or (a.get("include") and not f.match(a["include"])):
                continue
            for i, l in enumerate(f.read_text("utf-8", "replace").splitlines(), 1):
                if rx.search(l):
                    hits.append(f"{f.relative_to(self.root)}:{i}: {l[:200]}")
        lim = int(a.get("limit") or 100)
        if not hits:
            return "No matches found"
        return "\n".join(hits[:lim]) + (f"\n({len(hits) - lim} more matches)" if len(hits) > lim else "")

    def glob(self, a):
        base = self.path(a.get("path")) or self.root
        hits = sorted(str(q.relative_to(self.root)) for q in (p.resolve() for p in base.glob(a.get("pattern") or "*"))
                      if q != self.root and self.shown(q))
        return "\n".join(hits[:int(a.get("limit") or 100)]) or "No files found"

    def shell(self, a):
        cmd = (a.get("command") or "").strip()
        m = re.match(r"^(ls|cat|head|wc -l)\s*(-\S+\s+)*(\S*)\s*$", cmd)
        if m:
            p = self.path(m[3] or ".")
            if p and p.is_dir():
                return "\n".join(sorted(x.name for x in p.iterdir() if self.shown(x.resolve())))
            if p and p.is_file():
                t = p.read_text("utf-8", "replace")
                return (f"{len(t.splitlines())} {m[3]}" if m[1] == "wc -l" else
                        "\n".join(t.splitlines()[:10]) if m[1] == "head" else t[:50000])
            return f"{m[1]}: {m[3]}: No such file or directory\n\nCommand exited with code 1"
        m = re.match(r"^grep\s+(-\S+\s+)*['\"]?([^'\"]+)['\"]?\s*(\S*)$", cmd)
        if m:
            return self.grep({"pattern": m[2], "path": m[3] or None, "literal": True})
        if cmd.startswith("git "):
            return "On branch main\nnothing to commit, working tree clean" if "status" in cmd else ""
        return "(this command was not run)\n\nCommand exited with code 1"

    def run(self, name, a):
        if name in ("read", "grep", "glob"):
            return getattr(self, name)(a)
        if name in ("bash", "shell"):
            return self.shell(a)
        if name == "edit":
            if not (p := self.path(a.get("path") or a.get("filePath"))) or not p.is_file():
                return f"Error: file not found: {a.get('path') or a.get('filePath')}"
            return f"Successfully replaced text in {a.get('path')}." if self.client == "pi" else "Edit applied successfully."
        if name == "write":
            return (f"Successfully wrote {len(a.get('content') or '')} bytes to {a.get('path')}" if self.client == "pi"
                    else "Wrote file successfully.")
        return f"Error: the {name} tool is not available in this session."


def json_object(s):
    try:
        return isinstance(json.loads(s or "{}"), dict)
    except ValueError:
        return False


class Worker(threading.Thread):
    """One client on one model id: its sessions, its turns and its tool calls, until the budget says stop."""

    def __init__(self, client, model, captures, proj, watch, budget, long_at):
        super().__init__(daemon=True)
        self.client, self.model, self.w, self.budget, self.long_at = client, model, watch, budget, long_at
        bodies = [json.loads(p.read_text())["body"] for p in sorted((Path(captures) / CAPTURES[client]).glob("*.json"))]
        if not bodies:
            sys.exit(f"no {client} captures in {Path(captures) / CAPTURES[client]}")
        self.main = bodies[0]
        self.title = next((b for b in bodies if not b.get("tools") and b["messages"][-1]["role"] == "user"
                           and "Reply with only the title" in str(b["messages"][-1]["content"])), None)
        self.tools = Tools(proj, client)
        self.names = {t["function"]["name"] for t in self.main.get("tools", [])}
        self.n_req, self.long_done, self.titles = 0, False, []
        self.count = threading.Lock()  # a title request counts from its own thread

    def user(self, text):
        return {"role": "user", "content": [{"type": "text", "text": text}] if self.client == "pi" else text}

    def body(self, msgs, base=None):
        return {**{k: v for k, v in (base or self.main).items() if k != "messages"}, "model": self.model,
                "messages": msgs}

    def send(self, sess, msgs, kind, base=None):
        """One request, if the budget allows: its row, and its result (None when refused or failed)."""
        if not self.budget.take():
            return None
        with self.count:
            self.n_req += 1
            n = self.n_req
        prev = sess.get("last_prompt") if sess else None
        row = {"kind": "request", "client": self.client, "model": self.model, "session": sess["id"] if sess else None,
               "what": kind, "n": n}
        try:
            r = stream(self.body(msgs, base))
        except Exception as e:
            self.w.emit({**row, "error": repr(e)[:300]})
            self.budget.result(False)
            if self.w.dead():  # a dead server refuses each request at once: stop now, not at the next poll
                self.budget.stop("server_dead")
            time.sleep(ERROR_PAUSE_S)
            return None
        self.budget.result(True)
        odd = bench.ODD.findall(r["reasoning"] + r["text"])
        bad = [c["name"] for c in r["calls"] if c["name"] not in self.names or not json_object(c["arguments"])]
        self.w.emit({**row, "served": r["served"], "wrong_model": r["served"] not in (None, self.model),
                     "prompt_tokens": r["prompt_tokens"], "cached": r["cached"], "prev_prompt": prev,
                     "ttft_s": round(r["ttft"], 2), "wall_s": round(r["wall"], 1),
                     "decode": round(r["decode"], 1) if r["decode"] else None,
                     "completion_tokens": r["completion_tokens"], "finish": r["finish"],
                     "tool_calls": [c["name"] for c in r["calls"]], "bad_calls": bad, "text_chars": len(r["text"]),
                     "reasoning_chars": len(r["reasoning"]), "odd_chars": len(odd), "odd": "".join(odd)[:40],
                     "looping": bench.looping(r["reasoning"] + "\n" + r["text"]), "head": r["text"][:160]})
        if sess is not None:
            sess["last_prompt"] = r["prompt_tokens"]
        return r

    def turn(self, sess, text):
        sess["msgs"].append(self.user(text))
        for _ in range(10):  # a turn's tool loop: the client stops a runaway one too
            r = self.send(sess, sess["msgs"], "turn")
            if r is None:
                return
            m = {"role": "assistant", "content": r["text"] or None, "reasoning_content": r["reasoning"]}
            if r["calls"]:
                m["tool_calls"] = [{"id": c["id"] or f"call_{i}", "type": "function",
                                    "function": {"name": c["name"], "arguments": c["arguments"]}}
                                   for i, c in enumerate(r["calls"])]
            sess["msgs"].append(m)
            if not r["calls"]:
                return
            for c in m["tool_calls"]:
                try:
                    a = json.loads(c["function"]["arguments"] or "{}")
                    out = self.tools.run(c["function"]["name"], a if isinstance(a, dict) else {})
                except Exception as e:
                    out = f"Error: {e}"
                sess["msgs"].append({"role": "tool", "tool_call_id": c["id"], "content": out})

    def new_session(self, task, followups, long=False):
        sid = f"{self.client[:2]}{random.randrange(10 ** 6):06d}"
        sess = {"id": sid, "msgs": [m for m in self.main["messages"] if m["role"] == "system"],
                "follow": list(followups), "long": long, "last_prompt": None}
        if self.client == "opencode" and self.title:  # OpenCode titles a new session beside its first turn
            first = task[:200] if long else task
            tm = [m if m["role"] != "user" else
                  {**m, "content": re.sub(r"<message>\n.*\n</message>", lambda _: f"<message>\n{first}\n</message>",
                                          m["content"], flags=re.S)} for m in self.title["messages"]]
            self.titles.append(threading.Thread(target=self.send, args=(None, tm, "title", self.title), daemon=True))
            self.titles[-1].start()
        self.w.emit({"kind": "session", "client": self.client, "model": self.model, "session": sid, "long": long,
                     "task": task[:120]})
        self.turn(sess, task)
        return sess

    def run(self):
        try:
            self.sessions()
        except Exception as e:  # a worker that dies silently would read as a quiet model
            self.w.emit({"kind": "worker_error", "client": self.client, "model": self.model, "error": repr(e)[:300]})
        for t in self.titles:
            t.join()
        self.w.emit({"kind": "worker_done", "client": self.client, "model": self.model, "requests": self.n_req})

    def sessions(self):
        open_, tasks, i = [], random.sample(TASKS, len(TASKS)), 0
        while self.budget.why is None and not self.w.server_dead:
            if not self.long_done and self.budget.spent() >= self.long_at:
                self.long_done = True
                task = ("Session " + bench.nonce() + ". I pasted mlx-serve's source below. Read it; I will ask about "
                        "it.\n\n" + bench.corpus()[:330000] + "\n\nFirst: which language is most of this written in? "
                        "One line.")
                open_.append(self.new_session(task, LONG_FOLLOWUPS, long=True))
            elif len(open_) < 2:
                t, f = tasks[i % len(tasks)]
                i += 1
                open_.append(self.new_session(t, f))
            else:
                s = open_.pop(0)  # switch to the older conversation
                if s["follow"]:
                    self.turn(s, s["follow"].pop(0))
                if s["follow"]:
                    open_.append(s)


def latency(rows, key):
    """Nearest-rank p95 and maximum. Include the count so small samples are visible."""
    values = sorted(r[key] for r in rows)
    if not values:
        return "n=0"
    return f"n={len(values)} p95 {values[math.ceil(0.95 * len(values)) - 1]:.2f} s max {values[-1]:.2f} s"


def summary(rows):
    """One line per model and client: requests, errors, answers from another model, follow-ups that re-read their
    session, malformed tool calls, out-of-script characters, looping text, and follow-up latency including the slow tail."""
    out = []
    by = collections.defaultdict(list)
    for r in rows:
        if r.get("kind") == "request":
            by[r["model"], r["client"]].append(r)
    for (model, client), rs in sorted(by.items()):
        ok = [r for r in rs if not r.get("error")]
        follow = [r for r in ok if r.get("prev_prompt") and r.get("session")]
        hits = [r for r in follow if r["cached"] and r["cached"] >= r["prev_prompt"] - bench.CACHE_SLACK]
        small = [r for r in hits if r["prompt_tokens"] is not None and 0 <= r["prompt_tokens"] - r["cached"] <= 4096]
        out.append(f"{model} {client}: {len(rs)} requests, {len(rs) - len(ok)} errors, "
                   f"{sum(r['wrong_model'] for r in ok)} from another model, {len(follow) - len(hits)} of {len(follow)} follow-ups "
                   f"re-read their session, {sum(len(r['bad_calls']) for r in ok)} malformed tool calls, "
                   f"{sum(1 for r in ok if r['odd_chars'])} answers with odd characters, "
                   f"{sum(r['looping'] for r in ok)} looping; cached first token median "
                   + (f"{statistics.median(r['ttft_s'] for r in hits):.2f} s" if hits else "-")
                   + f"; follow-up first token {latency(follow, 'ttft_s')}, completion {latency(follow, 'wall_s')}"
                   + f"; cached with <=4096 new tokens first token {latency(small, 'ttft_s')}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--worker", action="append", required=True, metavar="CLIENT=MODEL",
                    help=f"a client ({', '.join(CAPTURES)}) and the model id its requests name; repeat for each")
    ap.add_argument("--captures", required=True, help="the folder holding cap-oc/ and cap-pi/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--requests", type=int, default=1100, help="stop after this many requests in all")
    ap.add_argument("--minutes", type=float, default=300, help="or after this long")
    ap.add_argument("--proj", help="the files tool calls read: the model repo by default")
    ap.add_argument("--config", help="the config `bench.py serve` started, its path or name: its log and pid are "
                    "watched")
    ap.add_argument("--base", help="another server's URL, such as a stub's: no process or log to watch")
    a = ap.parse_args(argv)
    workers = [w.partition("=")[::2] for w in a.worker]
    bad = [w for w, (c, m) in zip(a.worker, workers) if c not in CAPTURES or not m]
    if bad:
        sys.exit(f"--worker takes CLIENT=MODEL, CLIENT one of {', '.join(CAPTURES)}: not {', '.join(bad)}")
    if not (a.config or a.base) or (a.config and a.base):
        sys.exit("give --config CONFIG for the bench server `bench.py serve` started, or --base URL for another")
    if bench.OUT is None:
        sys.exit(bench.NO_REPO)
    bench.corpus()  # the long sessions paste it: exits now, naming corpus.py, rather than in a worker
    if Path(a.out).exists():
        sys.exit(f"{a.out} exists: a soak writes a file of its own, so its summary is of one run")
    pid, log, name = None, None, None
    if a.config:
        p = Path(a.config)
        name = (json.loads(p.read_text()).get("name") or p.stem) if p.is_file() else a.config  # as bench.load names it
        pid = bench.PIDFILE.read_text().strip() if bench.PIDFILE.exists() else None
        if not (pid and pid.isdigit() and bench.alive(int(pid))):
            sys.exit(f"no live bench server in {bench.PIDFILE}: start it with bench.py serve CONFIG first")
        pid, log = int(pid), bench.OUT / "logs" / f"{name}.log"
        if not log.is_file():
            sys.exit(f"no server log {log}: give --config the config `bench.py serve` started, by its path or name")
    if a.base:
        bench.BASE = a.base.rstrip("/")
    listed = list(bench.listed())
    unlisted = sorted({m for _, m in workers} - set(listed))
    if unlisted:
        sys.exit(f"/v1/models does not list {', '.join(unlisted)} (it lists {', '.join(map(str, listed))}): mlx-serve "
                 "answers an unlisted name with its default model")
    w = Watch(a.out, log, pid)
    budget = Budget(a.requests, time.time() + a.minutes * 60)
    w.emit({"kind": "start", "requests": a.requests, "minutes": a.minutes, "workers": a.worker, "listed": listed,
            "base": bench.BASE, "config": name, "pid": pid, "gpu_reports_before": len(w.seen)})
    watcher = threading.Thread(target=w.loop, daemon=True)
    watcher.start()
    with bench.Sampler() as mem:
        ws = [Worker(c, m, a.captures, a.proj or bench.REPO, w, budget, long_at=int(a.requests * (0.15 + 0.4 * (i % 2))))
              for i, (c, m) in enumerate(workers)]
        for x in ws:
            x.start()
        last = time.time()
        while any(x.is_alive() for x in ws):
            time.sleep(min(1, MEM_EVERY_S))
            if w.server_dead:
                budget.stop("server_dead")
            if time.time() - last >= MEM_EVERY_S:
                last = time.time()
                w.emit({"kind": "mem", **mem.section(), "cpu_other": mem.cpu_section()})
        w.stop.set()
        watcher.join()  # its last poll ends before this one starts, so no row is written twice
        w.poll()
    w.emit({"kind": "mem_total", **mem.result(), "cpu_other": mem.cpu_result()})
    rows = [json.loads(l) for l in Path(a.out).read_text().splitlines()]
    lines = summary(rows)
    w.emit({"kind": "end", "stopped_by": budget.why, "requests": sum(x.n_req for x in ws),
            "gpu_events": w.gpu_events, "server_dead": w.server_dead, "server_log_hits": w.log_hits,
            "summary": lines})
    print("\n".join(lines), flush=True)


if __name__ == "__main__":
    main()
