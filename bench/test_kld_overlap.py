import json
import math
import tempfile
import unittest
from pathlib import Path

from kld_overlap import compare


class Overlap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "doc").write_text("a ▸b")
        self.paths = [self.root / str(i) for i in range(3)]
        for i in range(3):
            tokens = ["a", " �", "�", "b"] if i < 2 else ["a", r"bytes:\x20\xe2\x96", r"bytes:\xb8", "b"]
            self.save(i, tokens, [{}, {"x": -1}, {"y": -1}, {"b": -1}])

    def save(self, i, tokens, top):
        doc = {"file": "doc", "tokens": tokens, "top": top, "logprob": [None, -1, -2, -3]}
        self.paths[i].write_text(json.dumps({"top": 1, "docs": [doc]}))

    def score(self):
        return compare(*self.paths, self.root, 100, lambda a, b: float(a != b))

    def test_mask_is_shared_and_perplexity_keeps_every_position(self):
        self.save(0, ["a", " �", "�", "b"], [{}, {"�": -1}, {"y": -1}, {"b": -1}])
        self.save(2, ["a", r"bytes:\x20\xe2\x96", r"bytes:\xb8", "b"],
                  [{}, {"x": -1}, {r"bytes:\xb8": -1}, {"c": -1}])
        r = self.score()
        self.assertEqual((r["positions"], r["excluded"], r["total"]), (1, 2, 3))
        self.assertEqual(r["control"]["top1"], 1)
        self.assertEqual(r["candidate"]["top1"], 0)
        self.assertEqual(r["ppl"], [math.exp(2)] * 3)

    def test_changed_byte_hidden_by_old_label(self):
        self.save(2, ["a", r"bytes:\x20\xe2\x96", r"bytes:\xb9", "b"],
                  [{}, {"x": -1}, {"y": -1}, {"b": -1}])
        with self.assertRaisesRegex(ValueError, "source text"):
            self.score()

    def test_chunk_control_uses_the_same_positions_as_the_candidate(self):
        chunk = self.root / "chunk"
        doc = json.loads(self.paths[0].read_text())
        doc["docs"][0]["top"][1] = {"�": -1}
        doc["docs"][0]["top"][2] = {"other": -1}
        chunk.write_text(json.dumps(doc))
        r = compare(*self.paths, self.root, 100, lambda a, b: float(a != b), chunk)
        self.assertEqual((r["positions"], r["excluded"]), (2, 1))
        self.assertEqual(r["chunk"]["mean"], .5)
        self.assertEqual(r["movement"]["mean"], 0)
        self.assertEqual(len(r["ppl"]), 4)

    def test_different_boundaries_and_missing_documents(self):
        self.save(0, ["a", " ▸", "b"], [{}, {"x": -1}, {"b": -1}])
        with self.assertRaisesRegex(ValueError, "boundaries"):
            self.score()
        self.paths[0].write_text('{"top": 1, "docs": []}')
        with self.assertRaises(ValueError):
            self.score()


if __name__ == "__main__":
    unittest.main()
