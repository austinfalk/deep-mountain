"""Exercise the synthetic read_file exchange without a server."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tool_roundtrip as tools


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.call = dict(id="abc", name="read_file", arguments='{"path":"examples/measurement-1.txt"}')
        self.final = dict(served="test", text="123456", finish="stop", calls=[],
                          prompt_tokens=120, cached=72, completion_tokens=4, ttft=0.2, wall=1)
        self.first = dict(self.final, text="", calls=[self.call], finish="tool_calls")

    def run_case(self, *replies, follow=False):
        with patch.object(tools.soak, "stream", side_effect=replies) as stream, \
                patch.object(tools.secrets, "randbelow", return_value=23456):
            row = tools.trial("test", "low", 1, follow=follow)
        self.assertEqual(stream.call_count, len(replies))
        self.assertEqual(row["correct"], row["issue"] is None)
        return row, [call.args[0] for call in stream.call_args_list]

    def test_followup_carries_the_call_id_and_grades_only_the_tool_value(self):
        row, bodies = self.run_case(dict(self.final, text="670001"), self.first, self.final, follow=True)
        self.assertTrue(row["correct"])
        self.assertEqual(row["seconds"], 3)
        self.assertEqual([len(b["messages"]) for b in bodies], [1, 3, 5])
        self.assertNotIn("123456", json.dumps(bodies[:2]))
        self.assertNotIn("123456", json.dumps(row))
        self.assertNotIn("measurement-1", json.dumps(row))
        self.assertNotIn("measurement-1", bodies[1]["messages"][-1]["content"])
        self.assertEqual(bodies[-1]["messages"][-2]["tool_calls"][0]["id"], "abc")
        self.assertEqual(bodies[-1]["messages"][-1],
                         {"role": "tool", "tool_call_id": "abc", "content": "value=123456"})
        self.assertTrue(all(b["reasoning_effort"] == "low" for b in bodies))

    def test_no_result_for_a_missing_extra_or_malformed_call(self):
        bad = [self.final, dict(self.first, finish="length"), dict(self.first, served="other"),
               dict(self.first, calls=[self.call, self.call])]
        for change in [dict(id=""), dict(name="write_file"), dict(arguments="{"),
                       dict(arguments='{"path":"../file"}'),
                       dict(arguments='{"path":"x","path":"examples/measurement-1.txt"}'),
                       dict(arguments='{"path":"examples/measurement-1.txt","extra":1}')]:
            bad.append(dict(self.first, calls=[dict(self.call, **change)]))
        for response in bad:
            with self.subTest(response=response):
                self.assertFalse(self.run_case(response)[0]["correct"])

    def test_require_correct_model_complete_answer_and_no_repeat_call(self):
        self.assertTrue(self.run_case(self.first, self.final)[0]["correct"])
        for change in [dict(served="other"), dict(finish="length"), dict(text="value=123456"),
                       dict(text="123457"), dict(calls=[self.call])]:
            self.assertFalse(self.run_case(self.first, dict(self.final, **change))[0]["correct"])
        self.assertEqual(self.run_case(self.final, follow=True)[0]["issue"], "workspace")

    def test_cli_preserves_failures_and_refuses_to_clobber(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tools.bench, "OUT", Path(tmp)), \
                patch.object(tools.bench, "listed", return_value={"test": {}}), \
                patch.object(tools, "trial", side_effect=lambda m, e, i, follow: dict(correct=i != 2, follow=follow)):
            path = Path(tmp) / "result"
            args = ["--model", "test", "--effort", "low", "--out", str(path)]
            self.assertEqual(tools.main(args), 1)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([r["follow"] for r in rows], [False, True] * 3)
            self.assertFalse(rows[2]["correct"])
            with self.assertRaises(FileExistsError):
                tools.main(args)


if __name__ == "__main__":
    unittest.main()
