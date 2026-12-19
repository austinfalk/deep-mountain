"""Offline checks for the image and model-switch probe."""
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

import vision


def response(model, color):
    return dict(served=model, finish="stop", text=color, reasoning="", calls=[], ttft=1, wall=2)


class Vision(unittest.TestCase):
    def test_pixels_change_while_the_question_stays_fixed(self):
        calls = []

        def stream(body):
            content = body["messages"][0]["content"]
            calls.append(content[1]["text"])
            raw = base64.b64decode(content[0]["image_url"]["url"].split(",")[1])
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(raw[37:41], b"IDAT")
            pixels = zlib.decompress(raw[41:])
            red, blue = b"\xff\0\0" * 128, b"\0\0\xff" * 128
            halves = red + blue if len(calls) == 1 else blue + red
            self.assertEqual(pixels, (b"\0" + halves) * 128)
            return response("a", "Red." if len(calls) == 1 else "blue")

        with patch.object(vision.bench, "listed", return_value={"a": {"loaded": True}}), \
                patch.object(vision.soak, "stream", side_effect=stream):
            for pair in [("red", "blue"), ("blue", "red")]:
                self.assertEqual(vision.probe("a", *pair)["problems"], [])
        self.assertEqual(calls[0], calls[1])

    def test_rejects_fallback_and_malformed_responses(self):
        for changes, problem in [({"served": "other"}, "model"), ({"reasoning": "hidden"}, "format"),
                                 ({"text": "red or blue"}, "color"), ({"finish": "length"}, "format"),
                                 ({"calls": [{}]}, "format")]:
            with patch.object(vision.bench, "listed", return_value={"a": {"loaded": True}}), \
                    patch.object(vision.soak, "stream", return_value={**response("a", "red"), **changes}):
                self.assertEqual(vision.probe("a", "red", "blue")["problems"], [problem])

    def test_switch_must_change_residency_and_failure_preserves_evidence(self):
        models = {"a": {"loaded": True}, "b": {"loaded": False}}
        replies = [response("a", "red"), response("a", "blue"), response("b", "red")]
        with tempfile.TemporaryDirectory() as d, patch.object(vision.bench, "OUT", Path(d)), \
                patch.object(vision.bench, "listed", return_value=models), \
                patch.object(vision.soak, "stream", side_effect=replies):
            out = Path(d) / "vision"
            args = ["--model", "a", "--model", "b", "--out", str(out)]
            with self.assertRaisesRegex(SystemExit, "model"):
                vision.main(args)
            with self.assertRaises(FileExistsError):
                vision.main(args)
            rows = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual([row["problems"] for row in rows], [[], [], ["model"]])
            self.assertNotIn("image_url", out.read_text())


if __name__ == "__main__":
    unittest.main()
