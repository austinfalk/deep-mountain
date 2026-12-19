"""Deterministic tests for the mixed-prefill screen."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import mixed


class Mixed(unittest.TestCase):
    def setUp(self):
        self.prime = dict(start=0, correct=True, cached=0, prompt_tokens=1000, ttft=2, wall=3)
        self.cold = dict(self.prime, start=5, prompt_tokens=12000, ttft=20, wall=21)
        self.follow = dict(self.prime, start=5.5, cached=936, prompt_tokens=3000, ttft=4, wall=5)

    def test_completion_is_measured_from_the_first_request(self):
        self.assertEqual(mixed.assess(self.prime, self.follow, self.cold),
                         dict(offset_s=0.5, tail=2064, pair_s=21, follow_first=True, problems=[]))
        late = mixed.assess(self.prime, dict(self.follow, ttft=23, wall=24), self.cold)
        self.assertFalse(late["follow_first"])
        self.assertEqual(late["pair_s"], 24.5)
        self.assertEqual(late["problems"], [])
        self.assertEqual(mixed.assess(self.prime, self.follow), dict(tail=2064, problems=[]))

    def test_invalid_runs_are_visible(self):
        for fields, issue in [({"cached": 935}, "prefix_lost"), ({"cached": None}, "follow_usage"),
                              ({"cached": 3100}, "follow_usage"), ({"start": 25}, "no_overlap"),
                              ({"start": 4}, "no_overlap"), ({"correct": False}, "follow_wrong")]:
            r = mixed.assess(self.prime, {**self.follow, **fields}, self.cold)
            self.assertIn(issue, r["problems"])
        self.assertIn("cold_warm", mixed.assess(self.prime, self.follow, dict(self.cold, cached=500))["problems"])

    def test_wrong_model_reasoning_or_truncation_fails_even_with_right_number(self):
        reply = dict(served="model", finish="stop", text="91", reasoning="", calls=[], cached=0,
                     prompt_tokens=100, completion_tokens=2, ttft=1, wall=2)
        for change in [{}, {"served": "other"}, {"finish": "length"}, {"reasoning": "thinking"}, {"text": "92"}]:
            with patch.object(mixed.soak, "stream", return_value={**reply, **change}):
                self.assertEqual(mixed.send("model", [], "91")["correct"], not change)

    def test_priority_is_request_local(self):
        with patch.object(mixed.bench, "key", return_value="stub"), patch("urllib.request.urlopen") as opened:
            for priority in (False, True, False):
                mixed.bench.request({}, 1, priority=priority)
                req = opened.call_args.args[0]
                self.assertEqual(req.get_header("X-mlx-priority"), "high" if priority else None)

    def test_recall_keeps_effort_fixed_and_checks_both_caches_after_overlap(self):
        def run(wrong=False, cached=12000):
            def answer(model, ms, label, *, effort, other):
                self.assertEqual(effort, "high")
                self.assertIn(label, ms[0]["content"])
                self.assertNotIn(other, json.dumps(ms))
                if len(ms) > 1:
                    self.assertEqual(ms[-2], {"role": "assistant", "content": label})
                long = len(ms[0]["content"]) > 5000
                if len(ms) == 1:
                    return self.cold if long else self.prime
                if len(ms) == 3 and not long:
                    return self.follow
                return dict(self.follow, prompt_tokens=13000, cached=cached if long else 12000,
                            correct=not (wrong and not long))

            with patch.object(mixed, "send", side_effect=answer) as send, patch.object(mixed.time, "sleep"):
                result = mixed.recall("a", "x" * 50000, 500, 48000, .5, "high", "trial")
                self.assertEqual(send.call_count, 5)
                return result

        self.assertEqual(run()["problems"], [])
        self.assertEqual(run(wrong=True, cached=0)["problems"], ["cold_post_prefix_lost", "follow_post_wrong"])
        for invalid in (None, -1, 13001):
            self.assertEqual(run(cached=invalid)["problems"], ["cold_post_usage"])

    def test_match_replays_zero_seed_and_stops_on_different_work(self):
        with tempfile.TemporaryDirectory() as d, patch.object(mixed.bench, "OUT", Path(d)), \
                patch.object(mixed.bench, "corpus", return_value="a" * 50000), \
                patch.object(mixed.bench, "listed", return_value={"a": {}}), patch.object(mixed, "recall") as trial:
            ref = Path(d) / "reference"
            args = ["--model", "a", "--recall", "high"]
            request = dict(effort="high", messages_sha256="a" * 64, prompt_tokens=3000, cached=1000)
            row = dict.fromkeys(("prime", "follow", "cold", "cold_post", "follow_post"), request)
            trial.return_value = dict(row, problems=[])
            mixed.main(args + ["--seed", "0", "--out", str(ref)])
            for i, (change, expected) in enumerate([({"ttft": 4}, None), ({"messages_sha256": "b" * 64}, "messages_sha256"),
                                                    ({"prompt_tokens": 3001}, "prompt_tokens"), ({"cached": 990}, "cached")]):
                trial.return_value = dict(row, follow_post={**request, **change}, problems=[])
                out = Path(d) / str(i)
                replay = args + ["--match", str(ref), "--out", str(out)]
                if expected:
                    fault = "unmatched_follow_post_" + expected
                    with self.assertRaisesRegex(SystemExit, fault):
                        mixed.main(replay)
                    self.assertEqual(json.loads(out.read_text())["problems"], [fault])
                else:
                    mixed.main(replay)
                    self.assertEqual(json.loads(out.read_text())["problems"], [])
                self.assertEqual(trial.call_args.args[-1], "0:0:recall")

    def test_priority_replay_includes_solo_and_checks_reference_before_sending(self):
        with tempfile.TemporaryDirectory() as d, patch.object(mixed.bench, "OUT", Path(d)), \
                patch.object(mixed.bench, "corpus", return_value="a" * 50000), \
                patch.object(mixed.bench, "listed", return_value={"a": {}}), \
                patch.object(mixed.time, "sleep"), patch.object(mixed, "send") as send:
            def reply(model, messages, answer, priority=False):
                r = {"91": self.prime, "119": self.follow, "133": self.cold}[answer]
                return dict(r, effort="none", messages_sha256="a" * 64)

            send.side_effect = reply
            ref, out = Path(d) / "reference", Path(d) / "replay"
            args = ["--model", "a", "--priority", "--rounds", "2"]
            mixed.main(args + ["--seed", "1", "--out", str(ref)])
            mixed.main(args + ["--match", str(ref), "--out", str(out)])
            self.assertEqual(ref.read_text(), out.read_text())
            rows = [json.loads(line) for line in ref.read_text().splitlines()]
            self.assertIsNone(rows[0]["cold"])
            self.assertEqual(len(rows), 6)
            send.reset_mock()
            for field in ("prime", "cold"):
                broken = rows[:-1] + [{**rows[-1], field: None}]
                ref.write_text("\n".join(map(json.dumps, broken)))
                with self.assertRaises(SystemExit) as e, patch("sys.stderr"):
                    mixed.main(args + ["--match", str(ref), "--out", str(Path(d) / "invalid")])
                self.assertEqual(e.exception.code, 2)
                send.assert_not_called()

    def test_marker_in_reasoning_fails_even_with_an_exact_visible_answer(self):
        reply = dict(served="a", finish="stop", text="123456", reasoning="654321", calls=[], cached=0,
                     prompt_tokens=100, completion_tokens=5, ttft=1, wall=2)
        with patch.object(mixed.soak, "stream", return_value=reply) as stream:
            r = mixed.send("a", [], "123456", other="654321", effort="high")
        self.assertEqual(stream.call_args.args[0]["reasoning_effort"], "high")
        self.assertEqual(r["faults"], ["other_marker"])
        self.assertFalse(r["correct"])
        self.assertNotIn("654321", json.dumps(r))

    def test_seed_replays_identical_messages_without_sharing_cold_prefixes(self):
        def run(seed):
            messages = {}

            def record(model, ms, answer, priority=False):
                messages[answer] = json.dumps(ms)
                return {"91": self.prime, "119": self.follow, "133": self.cold}[answer]

            with patch.object(mixed, "send", side_effect=record), patch.object(mixed.time, "sleep"):
                result = mixed.trial("a", "x" * 50000, 6000, 48000, .5, seed=seed)
            self.assertEqual(result["problems"], [])
            self.assertEqual(json.loads(messages["91"])[0], json.loads(messages["119"])[0])
            self.assertNotEqual(json.loads(messages["91"])[0]["content"][:25],
                                json.loads(messages["133"])[0]["content"][:25])
            return messages

        self.assertEqual(run(0), run(0))
        self.assertNotEqual(run(0), run(1))

    def test_failure_diagnostics_do_not_relax_exact_answers_or_record_free_text(self):
        reply = dict(served="model", finish="stop", reasoning="", calls=[], cached=0,
                     prompt_tokens=100, completion_tokens=2, ttft=1, wall=2)
        for text, fault in [("The answer is 91.", "extra_text"), ("-91", "answer"), ("91 or 12", "answer")]:
            with patch.object(mixed.soak, "stream", return_value=dict(reply, text=text)):
                result = mixed.send("model", [{"role": "user", "content": "excerpt"}], "91")
            self.assertFalse(result["correct"])
            self.assertEqual(result["faults"], [fault])
            self.assertEqual(len(result["messages_sha256"]), 64)
            self.assertNotIn("text", result)
            self.assertNotIn("excerpt", json.dumps(result))

    def test_arms_alternate_and_failed_trials_stop_without_overwriting(self):
        with tempfile.TemporaryDirectory() as d, patch.object(mixed.bench, "OUT", Path(d)), \
                patch.object(mixed.bench, "corpus", return_value="a" * 50000), \
                patch.object(mixed.bench, "listed", return_value={"a": {}}), \
                patch.object(mixed, "trial", side_effect=[{"problems": []}] * 5 + [{"problems": ["prefix_lost"]}]) as trial:
            out = Path(d) / "screen.jsonl"
            args = ["--model", "a", "--out", str(out), "--priority", "--rounds", "3", "--seed", "0"]
            with self.assertRaisesRegex(SystemExit, "prefix_lost"):
                mixed.main(args)
            with self.assertRaises(FileExistsError):
                mixed.main(args)
            rows = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual({r["seed"] for r in rows}, {0})
            self.assertEqual(len({c.args[-1] for c in trial.call_args_list}), 6)
            self.assertEqual([(r["cold_chars"], r["priority"]) for r in rows],
                             [(0, False), (48000, False), (48000, True), (0, False), (48000, True), (48000, False)])


if __name__ == "__main__":
    unittest.main()
