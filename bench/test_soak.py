#!/usr/bin/env python3
"""soak.py against a stub server on this machine: no GPU, no mlx-serve. python3 bench/test_soak.py"""
import contextlib, io, json, shutil, subprocess, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import soak  # noqa: E402
b = soak.bench


class Stub(BaseHTTPRequestHandler):
    """Lists m-a and m-b. A first turn with tools gets a read call on note.txt, a later one text. m-b is answered
    as m-a, as mlx-serve answers a name it does not serve with its default model. The third request gets an error
    event, and the first writes a gpuEvent report. on_post(k, request), when set, runs before the k-th request's
    answer and may return a status to answer with instead."""
    seen, lock, reports, on_post = [], threading.Lock(), None, None

    def log_message(self, *a):
        pass

    def reply(self, code, body, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        self.reply(200, json.dumps({"object": "list", "data": [{"id": "m-a"}, {"id": "m-b"}]}))

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with Stub.lock:
            Stub.seen.append(req)
            k = len(Stub.seen)
        if k == 1:
            (Stub.reports / "gpuEvent-stub.ips").write_text('{"restart_reason_desc":"stub hang"}')
        status = Stub.on_post(k, req) if Stub.on_post else None
        if status:
            return self.reply(status, '{"error": "stub"}')
        chunk = lambda delta, finish=None: "data: " + json.dumps({
            "model": "m-a", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            "usage": {"prompt_tokens": 100 * k, "completion_tokens": 3,
                      "prompt_tokens_details": {"cached_tokens": 100 * k - 120}}}) + "\n\n"
        msgs = req["messages"]
        if k == 3:
            out = ['data: {"error": {"message": "stub failure"}}\n\n']
        elif req.get("tools") and not any(m["role"] == "tool" for m in msgs):
            call = {"index": 0, "id": f"c{k}", "type": "function",
                    "function": {"name": "read", "arguments": json.dumps({"path": "note.txt"})}}
            out = [chunk({"tool_calls": [call]}, "tool_calls")]
        else:
            out = [chunk({"reasoning_content": "r"}), chunk({"content": "blue heron"}, "stop")]
        self.reply(200, "".join(out) + "data: [DONE]\n\n", "text/event-stream")


class FakeSampler:
    """bench.Sampler's interface with fixed figures: CI has no vm_stat or ps to read, and test_bench tests the
    real one."""
    sections = 0

    def __init__(self, on=True):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def section(self):
        FakeSampler.sections += 1
        return {"wired_compressed_gib": 2.0}

    def cpu_section(self):
        return {"mean": 0.1, "peak": 0.2}

    def result(self):
        return {"wired_compressed_gib": 3.0}

    def cpu_result(self):
        return {"mean": 0.3, "peak": 0.4, "top": [["clang", 1.0]]}


class Summary(unittest.TestCase):
    def test_late_hits_misses_and_large_additions_have_separate_denominators(self):
        row = dict(kind="request", model="m", client="pi", session=1, prev_prompt=1000,
                   cached=950, prompt_tokens=5046, wrong_model=False, bad_calls=[], odd_chars=0, looping=False)
        rows = [dict(row, ttft_s=i, wall_s=i+1) for i in range(1, 21)]
        rows += [dict(row, cached=0, ttft_s=50, wall_s=51), dict(row, prompt_tokens=5047, ttft_s=70, wall_s=71),
                 dict(row, error="timeout")]
        line, = soak.summary(rows)
        self.assertIn("1 errors", line)
        self.assertIn("1 of 22 follow-ups", line)
        self.assertIn("first token n=22 p95 50.00 s max 70.00 s", line)
        self.assertIn("completion n=22 p95 51.00 s max 71.00 s", line)
        self.assertIn("<=4096 new tokens first token n=20 p95 19.00 s max 20.00 s", line)

    def test_zero_reuse_is_a_miss_even_for_a_short_prompt(self):
        row = dict(kind="request", model="m", client="pi", session=1, prev_prompt=20, cached=None,
                   prompt_tokens=30, wrong_model=False, bad_calls=[], odd_chars=0, looping=False, ttft_s=2, wall_s=4)
        line, = soak.summary([row])
        self.assertIn("1 of 1 follow-ups", line)
        self.assertIn("cached first token median -", line)


class Soak(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        for client, folder in soak.CAPTURES.items():
            (self.d / "cap" / folder).mkdir(parents=True)
        tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
        system = {"role": "system", "content": "You are a coding agent."}
        (self.d / "cap" / "cap-oc" / "001.json").write_text(json.dumps({"body": {
            "model": "Captured-Name", "stream": True, "tools": tools, "max_completion_tokens": 32768,
            "messages": [system, {"role": "user", "content": "Read note.txt"}]}}))
        (self.d / "cap" / "cap-oc" / "002.json").write_text(json.dumps({"body": {
            "model": "Captured-Name", "stream": True, "messages": [system, {"role": "user", "content":
                "<message>\nRead note.txt\n</message>\nReply with only the title."}]}}))
        (self.d / "cap" / "cap-pi" / "001.json").write_text(json.dumps({"body": {
            "model": "Captured-Name", "stream": True, "tools": tools, "reasoning_effort": "high",
            "messages": [system, {"role": "user", "content": [{"type": "text", "text": "Read note.txt"}]}]}}))
        (self.d / "proj").mkdir()
        (self.d / "proj" / "note.txt").write_text("blue heron\n")
        (self.d / "out" / "corpus").mkdir(parents=True)
        (self.d / "out" / "corpus" / "gate.txt").write_text("=== a.zig ===\nconst x = 1;\n")
        (self.d / "reports").mkdir()
        Stub.seen, Stub.reports, Stub.on_post, FakeSampler.sections = [], self.d / "reports", None, 0
        with patch("socket.getfqdn", return_value="localhost"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        saved = {k: getattr(b, k) for k in ("OUT", "BASE", "PIDFILE", "key", "Sampler")}
        self.addCleanup(lambda: [setattr(b, k, v) for k, v in saved.items()])
        b.OUT, b.PIDFILE, b.key, b.Sampler = self.d / "out", self.d / "out" / "server.pid", (lambda: "k"), FakeSampler
        kept = {k: getattr(soak, k) for k in ("REPORTS", "ERROR_PAUSE_S", "MEM_EVERY_S")}
        self.addCleanup(lambda: [setattr(soak, k, v) for k, v in kept.items()])
        soak.REPORTS, soak.ERROR_PAUSE_S = [self.d / "reports"], 0

    def soak(self, *args, server=None):
        out = self.d / "soak.jsonl"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            soak.main([*(server or ["--base", self.base]), "--captures", str(self.d / "cap"), "--out", str(out),
                       "--proj", str(self.d / "proj"), *args])
        return [json.loads(l) for l in out.read_text().splitlines()], printed.getvalue()

    def test_each_worker_sends_its_own_model_until_the_budget_ends(self):
        """Every request names its worker's model id, never the captured name, and the soak stops at the budget,
        title requests counted. Answers from another model, errors and gpuEvent reports are rows; each worker opens
        its long session; memory and CPU rows come each MEM_EVERY_S and at the end; and the summary has a line per
        model and client."""
        soak.MEM_EVERY_S = 0.2
        Stub.on_post = lambda k, req: time.sleep(0.1)  # a soak long enough for a memory row
        rows, printed = self.soak("--requests", "9", "--worker", "pi=m-a", "--worker", "opencode=m-b")
        reqs = [r for r in rows if r["kind"] == "request"]
        self.assertEqual(len(reqs), 9)
        self.assertEqual(len(Stub.seen), 9)
        self.assertEqual({(r["client"], r["model"]) for r in reqs}, {("pi", "m-a"), ("opencode", "m-b")})
        self.assertEqual({q["model"] for q in Stub.seen}, {"m-a", "m-b"})
        self.assertTrue(all(q.get("reasoning_effort") == "high" for q in Stub.seen if q["model"] == "m-a"))
        self.assertTrue(any(r["what"] == "title" for r in reqs))
        ok = [r for r in reqs if "error" not in r]
        self.assertEqual(len(ok), 8)
        self.assertEqual([r for r in reqs if "error" in r][0]["error"].count("stub failure"), 1)
        self.assertEqual({r["model"] for r in ok if r["wrong_model"]}, {"m-b"})
        self.assertFalse(any(r["wrong_model"] for r in ok if r["model"] == "m-a"))
        self.assertIn({"report": "gpuEvent-stub.ips", "reason": "stub hang"},
                      [{k: r[k] for k in ("report", "reason")} for r in rows if r["kind"] == "gpuEvent"])
        self.assertEqual({r["client"] for r in rows if r["kind"] == "session" and r["long"]}, {"pi", "opencode"})
        mem = [r for r in rows if r["kind"] == "mem"]
        self.assertEqual(len(mem), FakeSampler.sections)
        self.assertGreater(len(mem), 0)
        self.assertEqual(mem[0]["cpu_other"], {"mean": 0.1, "peak": 0.2})
        total = next(r for r in rows if r["kind"] == "mem_total")
        self.assertEqual((total["wired_compressed_gib"], total["cpu_other"]["peak"]), (3.0, 0.4))
        end = rows[-1]
        self.assertEqual((end["kind"], end["stopped_by"], end["requests"]), ("end", "requests", 9))
        self.assertEqual(len(end["summary"]), 2)
        self.assertRegex(printed, r"m-b opencode: \d+ requests, \d+ errors, \d+ from another model")

    def test_a_server_that_fails_every_request_stops_the_soak(self):
        """A refusing server fails each request at once: the soak stops after ERRORS_IN_A_ROW, not at the budget."""
        Stub.on_post = lambda k, req: 503
        rows, _ = self.soak("--requests", "1100", "--worker", "pi=m-a", "--worker", "opencode=m-b")
        end = rows[-1]
        self.assertEqual(end["stopped_by"], f"errors: {soak.ERRORS_IN_A_ROW} in a row")
        self.assertLess(end["requests"], soak.ERRORS_IN_A_ROW + 4)

    def test_a_bench_server_is_watched_by_its_pid_and_log(self):
        """With --config, the server bench.py serve started: its death stops the soak at the next failed request,
        and a fault in its log is a row, but not a line that echoes a request or merely says "default"."""
        server = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (server.kill(), server.wait()))
        b.PIDFILE.write_text(f"{server.pid}\n")
        (self.d / "out" / "logs").mkdir()
        log = self.d / "out" / "logs" / "shared.log"
        log.write_text("[server] listening\n")
        cfg = self.d / "shared.json"
        cfg.write_text("{}")
        b.BASE = self.base

        def on_post(k, req):
            if k == 2:
                with open(log, "a") as f:
                    f.write("PLD speculative decoding: ENABLED (n=3; default for new requests)\n"
                            '  > "Error: file not found: docs/notes.md"\n'
                            '01:02:03.004 DEBUG #52   > "Error: file not found"\n'
                            "01:02:04.005 ERROR #52 failed to load model\n"
                            "[mlx] [METAL] Command buffer execution failed: Discarded (victim of GPU error/recovery)\n")
            if k >= 4:
                server.kill()
                server.wait()
                return 503
        Stub.on_post = on_post
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-a", server=["--config", "other"])
        self.assertIn("no server log", str(e.exception))
        rows, _ = self.soak("--requests", "1100", "--worker", "pi=m-a", server=["--config", str(cfg)])
        self.assertEqual(rows[0]["config"], "shared")
        self.assertEqual([r["line"] for r in rows if r["kind"] == "server_log"],
                         ["01:02:04.005 ERROR #52 failed to load model",
                          "[mlx] [METAL] Command buffer execution failed: Discarded (victim of GPU error/recovery)"])
        self.assertEqual([r["pid"] for r in rows if r["kind"] == "server_dead"], [server.pid])
        self.assertEqual((rows[-1]["stopped_by"], rows[-1]["server_dead"]), ("server_dead", True))
        self.assertLess(rows[-1]["requests"], 8)
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-a", server=["--config", str(cfg)])
        self.assertIn("exists", str(e.exception))
        (self.d / "soak.jsonl").unlink()
        b.BASE = "http://127.0.0.1:9"  # nothing answers: the pid is checked first, with a message, not a traceback
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-a", server=["--config", str(cfg)])
        self.assertIn("no live bench server", str(e.exception))

    def test_a_slow_model_still_opens_its_long_session(self):
        """Workers share one budget, so a worker opens its long session at a share of the whole budget spent, not
        of its own requests: a slow model that sends few still opens one."""
        Stub.on_post = lambda k, req: time.sleep(0.6 if req["model"] == "m-b" else 0.1)
        rows, _ = self.soak("--requests", "40", "--worker", "opencode=m-a", "--worker", "pi=m-b")
        slow = [r for r in rows if r["kind"] == "request" and r["model"] == "m-b"]
        # The second worker's long session waits for 55% of the budget: 22 of 40 spent, or 11 of its own half.
        self.assertLess(len(slow), 11, "the slow worker sent fewer requests than its own half's 55%")
        self.assertIn("pi", {r["client"] for r in rows if r["kind"] == "session" and r["long"]})

    def test_a_model_the_server_does_not_list_or_a_bad_worker_refuses(self):
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-x")
        self.assertIn("/v1/models does not list m-x", str(e.exception))
        self.assertEqual(Stub.seen, [])
        for bad in ("pi", "claude=m-a"):
            with self.assertRaises(SystemExit) as e:
                self.soak("--worker", bad)
            self.assertIn("--worker takes CLIENT=MODEL", str(e.exception))

    def test_tool_answers_read_only_what_git_tracks_inside_the_project(self):
        proj = self.d / "proj"
        (proj / ".gitignore").write_text("config.env\n")
        (proj / "config.env").write_text("SECRET=heron\n")
        (self.d / "outside.txt").write_text("heron outside\n")
        (proj / "link.txt").symlink_to(self.d / "outside.txt")
        (proj / "env-link").symlink_to("config.env")
        (proj / "note-link").symlink_to("note.txt")
        git = lambda *a: subprocess.run(["git", "-C", str(proj), *a], check=True, capture_output=True)
        git("init", "-q")
        git("add", "note.txt", ".gitignore", "link.txt", "env-link", "note-link")
        t = soak.Tools(proj, "pi")
        self.assertEqual(t.run("read", {"path": "note.txt"}), "blue heron\n")
        self.assertEqual(t.run("read", {"path": "note-link"}), "blue heron\n")
        for path in ("config.env", "env-link", "link.txt", "../outside.txt"):
            self.assertIn("file not found", t.run("read", {"path": path}))
        # As the client finds it: on a disk that ignores case, NOTE.TXT is note.txt; elsewhere there is none.
        self.assertEqual(t.run("read", {"path": "NOTE.TXT"}),
                         "blue heron\n" if (proj / "NOTE.TXT").exists() else "Error: file not found: NOTE.TXT")
        self.assertEqual(t.run("grep", {"pattern": "heron"}), "note.txt:1: blue heron")
        self.assertEqual(t.run("glob", {"pattern": "../*"}), "No files found")
        self.assertEqual(t.run("bash", {"command": "ls"}), ".gitignore\nnote-link\nnote.txt")
        self.assertEqual(t.run("bash", {"command": "rm -rf note.txt"}),
                         "(this command was not run)\n\nCommand exited with code 1")
        self.assertTrue((proj / "note.txt").exists())


if __name__ == "__main__":
    unittest.main()
