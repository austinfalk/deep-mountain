"""Exercise the real CPU kernel on synthetic shards. No model files or network."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import spellbreaker as sb


def encoded(value):
    return json.dumps(value).encode()


def header(entries):
    data = encoded(entries)
    return len(data).to_bytes(8, "little") + data


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Spellbreaker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Compile the real kernel once for this batch of tiny, independent packs.
        with tempfile.TemporaryDirectory() as tmp:
            kernel = sb._quantizer(Path(tmp).resolve())
        compiler = patch.object(sb, "_quantizer", return_value=kernel)
        compiler.start()
        cls.addClassCleanup(compiler.stop)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = Path(tmp.name).resolve() / "pack"
        self.pack.mkdir()
        self.shard = self.pack / "model-00001-of-00001.safetensors"
        (self.pack / "config.json").write_bytes(encoded({"quantization": {"bits": 8, "group_size": 64}}))

    def fixture(self, recipe):
        if recipe == "inkling-2-mini":
            name = "model.llm.layers.7.attn.wq_du.weight"
            module = "model.language_model.layers.7.self_attn.q_proj"
        else:
            name = "model.language_model.layers.4.linear_attn.in_proj_qkv.weight"
            module = "model.layers.4.linear_attn.in_proj_qkv"

        # Three groups: positive and negative endpoint ties, then a constant zero.
        raw = (bytes.fromhex("7f430000003fc03f2040") + bytes(118) +
               bytes.fromhex("7fc3000000bfc0bf20c0") + bytes(118 + 128))
        self.files = {
            "MANIFEST.json": encoded({"tensors": {name: {"sha256_merged": digest(raw)}}}),
            sb.INDEX: encoded({"weight_map": {name: "remote.safetensors"}}),
            "remote.safetensors": header({name: {"dtype": "BF16", "shape": [3, 64],
                                                 "data_offsets": [4, 4 + len(raw)]}}) + b"skip" + raw,
        }
        pins = ("org/model", "1" * 40, digest(self.files["MANIFEST.json"]), digest(self.files[sb.INDEX]))
        override = patch.dict(sb.SOURCES, {recipe: pins})
        override.start()
        self.addCleanup(override.stop)
        entries = {
            module + ".weight": {"dtype": "U32", "shape": [3, 16], "data_offsets": [4, 196]},
            module + ".scales": {"dtype": "BF16", "shape": [3, 1], "data_offsets": [196, 202]},
            module + ".biases": {"dtype": "BF16", "shape": [3, 1], "data_offsets": [202, 208]},
        }
        (self.pack / sb.INDEX).write_bytes(encoded({"weight_map": {k: self.shard.name for k in entries}}))
        prefix = header(entries) + b"keep"
        self.shard.write_bytes(prefix + b"?" * 204 + b"tail")
        weights = (bytes.fromhex("00fffffefd") + b"\xff" * 59) * 2 + bytes(64)
        return prefix + weights + bytes.fromhex("80bf803fd7b3 7f437fc30000") + b"tail"

    def fetch(self, repo, rev, name, start, length):
        self.assertEqual((repo, rev), ("org/model", "1" * 40))
        if start is None:
            self.assertEqual(length, 4 * 1024 * 1024)
            return self.files[name]
        self.assertEqual(name, "remote.safetensors")
        return self.files[name][start:start + length]

    def test_exact_pack_bytes(self):
        for recipe in sb.SOURCES:
            with self.subTest(recipe=recipe):
                expected = self.fixture(recipe)
                sb.apply(self.pack, recipe, self.fetch)
                self.assertEqual(self.shard.read_bytes(), expected)

    def test_reject_damage_before_writing(self):
        for name in ("MANIFEST.json", sb.INDEX, "remote.safetensors"):
            with self.subTest(name=name):
                self.fixture("inkling-2-mini")
                before = self.shard.read_bytes()
                self.files[name] = self.files[name][:-1] + b"!"
                self.assertRaises(ValueError, sb.apply, self.pack, "inkling-2-mini", self.fetch)
                self.assertEqual(self.shard.read_bytes(), before)

    def test_reject_bad_ranges_before_writing(self):
        self.fixture("inkling-2-mini")
        before = self.shard.read_bytes()
        remote = self.files["remote.safetensors"]
        for invalid in (remote[:7], (2**63).to_bytes(8, "little"), remote[:-1],
                        remote.replace(b"[4, 388]", b"[4, 389]")):
            self.files["remote.safetensors"] = invalid
            self.assertRaises(ValueError, sb.apply, self.pack, "inkling-2-mini", self.fetch)
            self.assertEqual(self.shard.read_bytes(), before)
        self.files["remote.safetensors"] = remote
        self.shard.write_bytes(before[:-5])
        self.assertRaises(ValueError, sb.apply, self.pack, "inkling-2-mini", self.fetch)
        self.assertEqual(self.shard.read_bytes(), before[:-5])

    def test_reject_shared_or_redirected_shard(self):
        for link in (os.link, os.symlink):
            with self.subTest(link=link):
                self.fixture("qwen4-35b-a3b")
                outside = self.shard.rename(self.pack.parent / link.__name__)
                before = outside.read_bytes()
                link(outside, self.shard)
                self.assertRaises((ValueError, OSError), sb.apply, self.pack, "qwen4-35b-a3b", self.fetch)
                self.assertEqual(outside.read_bytes(), before)
                self.shard.unlink()


if __name__ == "__main__":
    unittest.main()
