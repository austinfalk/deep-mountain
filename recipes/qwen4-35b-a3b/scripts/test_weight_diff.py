"""Tests for scripts/weight-diff.py on small synthetic checkpoints. Standard library only.

    python3 scripts/test_weight_diff.py"""
import contextlib
import importlib.util
import io
import json
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("weight_diff", Path(__file__).with_name("weight-diff.py"))
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)


def tensor(shape, dtype="BF16", fill=0):
    n = wd.SIZE[dtype]
    for s in shape:
        n *= s
    return dtype, shape, bytes([fill]) * n


def poke(t, *at):
    dtype, shape, data = t
    b = bytearray(data)
    for i in at:
        b[i] ^= 1
    return dtype, shape, bytes(b)


def write(d, tensors, shard="model-00001-of-00001.safetensors"):
    d.mkdir(parents=True)
    header, blob = {}, b""
    for k, (dtype, shape, data) in tensors.items():
        header[k] = {"dtype": dtype, "shape": shape, "data_offsets": [len(blob), len(blob) + len(data)]}
        blob += data
    h = json.dumps(header).encode()
    (d / shard).write_bytes(struct.pack("<Q", len(h)) + h + blob)
    (d / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {k: shard for k in tensors}}))
    return d / shard


L = "model.language_model.layers.{}.o_proj.weight"
RELEASE = {**{L.format(i): tensor([8, 5]) for i in range(4)},
           "lm_head.weight": tensor([300, 4]), "model.visual.blocks.0.w": tensor([2, 2]),
           "model.visual.blocks.1.w": tensor([2, 2]), "model.language_model.layers.1.ple.offsets": tensor([2], "I64"),
           "model.language_model.layers.1.ple.shard_0.weight": tensor([2, 4]),
           "model.language_model.layers.1.ple.shard_1.weight": tensor([2, 4]),
           "mtp.fc.weight": tensor([2, 4]), "mtp.norm.weight": tensor([4])}


class WeightDiff(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.chunk = wd.CHUNK
        self.addCleanup(setattr, wd, "CHUNK", self.chunk)
        wd.CHUNK = 64  # bytes: rows cross chunk edges

    def run_diff(self, release, ckpt):
        a, b = write(self.tmp / "a", release).parent, write(self.tmp / "b", ckpt).parent
        out = io.StringIO()
        sys.argv = ["weight-diff.py", str(a), str(b)]
        with contextlib.redirect_stdout(out):
            wd.main()
        return out.getvalue()

    def test_kinds_rows_and_missing(self):
        ckpt = {k: v for k, v in RELEASE.items() if not k.startswith("mtp.")}
        ckpt[L.format(2)] = poke(RELEASE[L.format(2)], 0, 59, 60, 79)  # rows 0, 5, 6, 7 of 10-byte rows
        ckpt[L.format(3)] = poke(RELEASE[L.format(3)], 79)
        ckpt["lm_head.weight"] = poke(RELEASE["lm_head.weight"], 8 * 7, 8 * 250 + 3)
        ckpt["model.visual.blocks.1.w"] = poke(RELEASE["model.visual.blocks.1.w"], 0)
        for i, at in ((0, 9), (1, 0)):
            k = f"model.language_model.layers.1.ple.shard_{i}.weight"
            ckpt[k] = poke(RELEASE[k], at)
        out = self.run_diff(RELEASE, ckpt)
        self.assertIn("release 12 tensors, checkpoint 10, 10 in both: 6 differ, 0 change layout", out)
        self.assertIn("  model.language_model.layers.N.o_proj.weight: 5 of 16 rows (L2:0, L2:5, L2:6, L2:7, L3:7); "
                      "differs in L2-L3; matches in L0-L1\n", out)
        self.assertIn("  lm_head.weight: 2 of 300 rows (7, 250)\n", out)
        self.assertIn("  model.visual.blocks.N.w: 1 of 2 rows (L1:0); differs in L1; matches in L0\n", out)
        self.assertIn("  model.language_model.layers.N.ple.shard_N.weight: 2 of 4 rows (L1:1, L1:0); differs in L1\n",
                      out)
        self.assertNotIn("ple.offsets", out)
        self.assertIn("tensors the checkpoint lacks: mtp.* (2)\n", out)
        self.assertIn("tensors the release lacks: none\n", out)

    def test_layout_change_and_added_tensor(self):
        ckpt = dict(RELEASE, **{"lm_head.weight": tensor([300, 4], "F32"), "model.extra.weight": tensor([2])})
        out = self.run_diff(RELEASE, ckpt)
        self.assertIn("  layout: lm_head.weight: release BF16 [300, 4], checkpoint F32 [300, 4]", out)
        self.assertIn("tensors the release lacks: model.extra.* (1)", out)

    def test_many_rows_are_counted_not_listed(self):
        ckpt = dict(RELEASE, **{"lm_head.weight": tensor([300, 4], fill=1)})
        self.assertIn("  lm_head.weight: all rows\n", self.run_diff(RELEASE, ckpt))

    def test_a_truncated_shard_is_refused(self):
        shard = write(self.tmp / "t", RELEASE)
        shard.write_bytes(shard.read_bytes()[:-8])
        with self.assertRaises(SystemExit) as e:
            wd.tensors(self.tmp / "t")
        self.assertIn("do not fit", str(e.exception))

    def test_an_index_naming_a_missing_tensor_is_refused(self):
        write(self.tmp / "i", RELEASE)
        p = self.tmp / "i" / "model.safetensors.index.json"
        index = json.loads(p.read_text())
        index["weight_map"]["ghost"] = "model-00001-of-00001.safetensors"
        p.write_text(json.dumps(index))
        with self.assertRaises(SystemExit) as e:
            wd.tensors(self.tmp / "i")
        self.assertIn("no shard holds", str(e.exception))


if __name__ == "__main__":
    unittest.main()
