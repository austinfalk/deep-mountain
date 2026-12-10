#!/usr/bin/env python3
"""soak.py against a stub server on this machine: no GPU, no mlx-serve. python3 bench/test_soak.py"""
import contextlib, io, json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import soak  # noqa: E402
b = soak.bench


class Stub(BaseHTTPRequestHandler):
    """Lists m-a and m-b. A first turn with tools gets a read call on note.txt, a later one text. m-b is answered
    as m-a, as mlx-serve answers a name it does not serve with its default model. The third request gets an error
    event, and the first writes a gpuEvent report."""
    seen, lock, reports = [], threading.Lock(), None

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


class Soak(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.d, ignore_errors=True))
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
        Stub.seen, Stub.reports = [], self.d / "reports"
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        sampler = b.Sampler
        saved = {"OUT": b.OUT, "BASE": b.BASE, "key": b.key, "Sampler": b.Sampler}
        self.addCleanup(lambda: [setattr(b, k, v) for k, v in saved.items()])
        b.OUT, b.key, b.Sampler = self.d / "out", (lambda: "k"), (lambda: sampler(on=False))  # CI has no vm_stat
        reports = soak.REPORTS
        self.addCleanup(lambda: setattr(soak, "REPORTS", reports))
        soak.REPORTS = [self.d / "reports"]

    def soak(self, *args):
        out = self.d / "soak.jsonl"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            soak.main(["--base", self.base, "--captures", str(self.d / "cap"), "--out", str(out),
                       "--proj", str(self.d / "proj"), *args])
        return [json.loads(l) for l in out.read_text().splitlines()], printed.getvalue()

    def test_each_worker_sends_its_own_model_until_the_budget_ends(self):
        """Every request names its worker's model id, never the captured name, and the soak stops at the budget,
        title requests counted. Answers from another model, errors and gpuEvent reports are rows, and the summary
        has a line per model and client."""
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
        self.assertTrue(any(r["kind"] == "session" and r["long"] for r in rows))
        end = rows[-1]
        self.assertEqual((end["kind"], end["stopped_by"], end["requests"]), ("end", "requests", 9))
        self.assertEqual(len(end["summary"]), 2)
        self.assertIn("m-b opencode: ", printed)
        self.assertRegex(printed, r"m-b opencode: \d+ requests, \d+ errors, \d+ from another model")
        self.assertIn("mem_total", [r["kind"] for r in rows])

    def test_a_model_the_server_does_not_list_or_a_used_file_refuses(self):
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-x")
        self.assertIn("/v1/models does not list m-x", str(e.exception))
        self.assertEqual(Stub.seen, [])
        (self.d / "soak.jsonl").write_text("")
        with self.assertRaises(SystemExit) as e:
            self.soak("--worker", "pi=m-a")
        self.assertIn("exists", str(e.exception))
        for bad in ("pi", "claude=m-a"):
            with self.assertRaises(SystemExit) as e:
                self.soak("--worker", bad)
            self.assertIn("--worker takes CLIENT=MODEL", str(e.exception))

    def test_tool_answers_stay_inside_the_project(self):
        t = soak.Tools(self.d / "proj", "pi")
        self.assertEqual(t.run("read", {"path": "note.txt"}), "blue heron\n")
        self.assertIn("file not found", t.run("read", {"path": "../cap/cap-pi/001.json"}))
        self.assertEqual(t.run("bash", {"command": "rm -rf note.txt"}), "(this command was not run)\n\nCommand "
                         "exited with code 1")
        self.assertTrue((self.d / "proj" / "note.txt").exists())
        self.assertEqual(t.run("grep", {"pattern": "heron"}), "note.txt:1: blue heron")


if __name__ == "__main__":
    unittest.main()
