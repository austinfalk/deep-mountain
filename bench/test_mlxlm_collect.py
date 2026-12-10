#!/usr/bin/env python3
"""Tests for mlxlm_collect.py: with --stream, a layer at a time, it writes the bytes the whole model writes. The model
is a tiny random Qwen4 (mlx-lm's qwen4_exp, Qwen/Qwen4-35B-A3B's text config with every size cut: deltanet and
attention layers, the n-gram PLE, the indexer picking key blocks), run on the CPU. It needs a python with mlx-lm's
Qwen4 port, settings' python.mlxlm, and it runs only when asked, with DM_METAL_TESTS=1 or --gate: mlx is the GPU's
library, and check.sh, which runs every test, must not load it beside a scored window. Otherwise, and under any other
python, CI's included, it skips. kldref runs it with --gate before it streams: there a skip fails, as a failure does.

  DM_METAL_TESTS=1 PYTHON bench/test_mlxlm_collect.py
  PYTHON bench/test_mlxlm_collect.py --gate

With KLD_TOKENIZER (a folder holding a tokenizer.json, such as the release's tokenizer-compat/) and KLD_CORPUS
(corpus/kld in the results home) set, it also runs the corpus's short and long cuts through that tokenizer, at
kldref's chunk of 1024.
"""
import contextlib, io, json, math, os, random, runpy, shutil, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
METAL = os.environ.get("DM_METAL_TESTS") == "1" or sys.argv[1:] == ["--gate"]
try:
    if not METAL:
        raise ImportError("DM_METAL_TESTS is not 1")
    import mlx.core as mx
    from mlx.utils import tree_flatten, tree_map
    from mlx_lm.models.qwen4_exp import Model, ModelArgs
except ImportError:
    mx = None

# Qwen/Qwen4-35B-A3B's text_config with every size cut: three deltanet layers, the second with the n-gram PLE, then
# an attention layer; 8 experts; an indexer budget of 32 tokens, so that it picks key blocks in short texts.
TEXT = {"hidden_size": 64, "num_hidden_layers": 4, "layer_types": ["linear_attention"] * 3 + ["full_attention"],
        "num_attention_heads": 4, "num_key_value_heads": 2, "head_dim": 32, "rms_norm_eps": 1e-06,
        "rope_parameters": {"mrope_interleaved": True, "mrope_section": [11, 11, 10], "partial_rotary_factor": 0.25,
                            "rope_theta": 10000000, "rope_type": "default"},
        "num_experts": 8, "num_experts_per_tok": 2, "moe_intermediate_size": 32, "shared_expert_intermediate_size": 32,
        "linear_num_key_heads": 2, "linear_num_value_heads": 4, "linear_key_head_dim": 16, "linear_value_head_dim": 16,
        "linear_conv_kernel_dim": 4, "hc_count": 4, "hc_lowrank": 8, "indexer_n_heads": 2, "indexer_kv_heads": 1,
        "indexer_head_dim": 16, "indexer_budget": 32, "indexer_compress_ratio": 4, "ngram_size": 3, "heads_per_ngram": 2,
        "ngram_vocab_size_base": 1000, "ple_embed_dim": 32, "ple_layer_ids": [2], "ple_conv_kernel_size": 4,
        "hidden_act": "silu", "output_gate_type": "sigmoid", "tie_word_embeddings": False}
CHUNK = 16
# Byte counts, one token a byte: a last chunk of one token, a text the indexer picks blocks in, one under its budget.
TEXTS = {"docs/a.md": 10 * CHUNK + 1, "src/b.zig": 300, "c.txt": 20}
WORDS = "the cache keeps each layer's keys and values while a chunk of text runs through every expert".split()
REAL = os.environ.get("KLD_TOKENIZER") and os.environ.get("KLD_CORPUS")


def tiny_qwen4(dst, vocab, eos):
    """A random Qwen4 of TEXT's sizes in dst, in float32: MLX's CPU runs the experts' gather_mm in nothing else
    (scripts/stream-check.py in the Qwen4 repo checks BF16 on the GPU). Every weight is moved off its init (norms off
    1, A_log off 0), so each layer moves the logits."""
    config = {"model_type": "qwen4_moe", "text_config": {**TEXT, "vocab_size": vocab, "eos_token_id": eos}}
    mx.random.seed(0)
    model = Model(ModelArgs.from_dict(config))
    weights = tree_map(lambda p: p + 0.1 * mx.random.normal(p.shape), model.parameters())
    mx.save_safetensors(str(dst / "model.safetensors"), dict(tree_flatten(weights)))
    (dst / "config.json").write_text(json.dumps(config))


def byte_tokenizer(dst):
    """A tokenizer of one token a byte in dst: its vocabulary size and an id for the n-gram's end of text."""
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers
    alphabet = sorted(pre_tokenizers.ByteLevel.alphabet())
    tk = Tokenizer(models.BPE(vocab={c: i for i, c in enumerate(alphabet)}, merges=[]))
    tk.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False)
    tk.decoder = decoders.ByteLevel()
    tk.save(str(dst / "tokenizer.json"))
    (dst / "tokenizer_config.json").write_text(json.dumps({"tokenizer_class": "TokenizersBackend"}))
    return len(alphabet), 0


def collect(root, model, out, *args, script=HERE / "mlxlm_collect.py"):
    """mlxlm_collect.py's JSON, run in this process (on the CPU, the default device here)."""
    argv, sys.argv = sys.argv, ["mlxlm_collect.py", "--root", str(root), str(model), str(out), *args]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = argv
    return Path(out).read_bytes()


@unittest.skipIf(mx is None, "needs DM_METAL_TESTS=1 and a python with mlx-lm's Qwen4 port (settings python.mlxlm)")
class Stream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mx.set_default_device(mx.cpu)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def same(self, root, model, *args):
        """Both collectors' JSON for args, once they are byte for byte the same."""
        whole = collect(root, model, self.d / "whole.json", *args)
        streamed = collect(root, model, self.d / "streamed.json", "--stream", *args)
        if whole != streamed:
            a, b = json.loads(whole), json.loads(streamed)
            diff = [(d["file"], i) for d, e in zip(a["docs"], b["docs"]) for i, (x, y) in
                    enumerate(zip(d["top"], e["top"])) if x != y]
            self.fail(f"--stream differs at {len(diff)} positions, the first {diff[:3]}")
        return json.loads(whole)

    def byte_model(self):
        """The tiny model with a byte tokenizer, and TEXTS of its words: (model, root)."""
        model, root = self.d / "byte", self.d / "texts"
        if not model.exists():
            model.mkdir()
            tiny_qwen4(model, *byte_tokenizer(model))
            r = random.Random(0)
            for name, n in TEXTS.items():
                words = "".join(r.choice(WORDS) + r.choice((" ", " ", ", ", ".\n")) for _ in range(n))
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(words[:n])
        return model, root

    def test_stream_writes_the_whole_models_bytes(self):
        model, root = self.byte_model()
        got = self.same(root, model, "--chunk", str(CHUNK), *TEXTS)
        # Not a vacuous match: every position of every text, and logits that move with the text.
        self.assertEqual([len(d["tokens"]) for d in got["docs"]], list(TEXTS.values()))
        for d in got["docs"]:
            self.assertEqual((len(d["top"]), len(d["logprob"])), (len(d["tokens"]),) * 2)
            self.assertTrue(all(math.isfinite(v) for v in d["logprob"][1:]))
        firsts = {max(t, key=t.get) for d in got["docs"] for t in d["top"][1:]}
        self.assertGreater(len(firsts), 5, firsts)
        # What kldref records beside the reference: the mlx-lm that ran and, streamed, the source it was checked on.
        collect(root, model, self.d / "p.json", "--stream", "--chunk", str(CHUNK), "--prov", str(self.d / "prov.json"),
                *TEXTS)
        prov = json.loads((self.d / "prov.json").read_text())
        self.assertEqual((prov["stream"], len(prov["forward"])), (True, 64))
        self.assertTrue(prov["mlx"] and prov["mlx_lm"], prov)

    def test_stream_refuses_other_source(self):
        """--stream runs only on the mlx-lm source the checks passed on (FORWARD): another forward is refused."""
        model, root = self.byte_model()
        src = (HERE / "mlxlm_collect.py").read_text()
        forward = next(x for x in src.splitlines() if x.startswith("FORWARD = "))
        other = self.d / "mlxlm_collect.py"
        other.write_text(src.replace(forward, 'FORWARD = "0" * 64'))
        with self.assertRaises(SystemExit) as e:
            collect(root, model, self.d / "x.json", "--stream", "--chunk", str(CHUNK), *TEXTS, script=other)
        self.assertIn("is not the one the stream was checked on", str(e.exception))
        self.assertFalse((self.d / "x.json").exists())

    @unittest.skipUnless(REAL, "set KLD_TOKENIZER and KLD_CORPUS to run the corpus too")
    def test_the_corpus_short_and_long(self):
        from tokenizers import Tokenizer
        model = self.d / "real"
        shutil.copytree(os.environ["KLD_TOKENIZER"], model)
        tk = Tokenizer.from_file(str(model / "tokenizer.json"))
        vocab = -(-tk.get_vocab_size(with_added_tokens=True) // 64) * 64
        eos = tk.token_to_id("<|endoftext|>")
        self.assertIsNotNone(eos, "the tokenizer has no <|endoftext|>")
        tiny_qwen4(model, vocab, eos)
        root = Path(os.environ["KLD_CORPUS"])
        short = self.same(root, model)
        long = self.same(root, model, "--chars", "100000", "docs/reference.md", "app/CLAUDE.md")
        print(f"\nthe corpus: {sum(len(d['tokens']) for d in short['docs'])} short positions in "
              f"{len(short['docs'])} texts, {sum(len(d['tokens']) for d in long['docs'])} long in "
              f"{len(long['docs'])}, the same bytes", file=sys.stderr)


GATE = ("test_stream_writes_the_whole_models_bytes", "test_stream_refuses_other_source")

if __name__ == "__main__":
    if sys.argv[1:] == ["--gate"]:  # kldref's, before it streams: both checks run here, and pass
        r = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(Stream(t) for t in GATE))
        if r.skipped:
            print(f"--gate: skipped ({r.skipped[0][1]}): run it with settings python.mlxlm", file=sys.stderr)
        sys.exit(0 if r.wasSuccessful() and not r.skipped and r.testsRun == len(GATE) else 1)
    unittest.main(verbosity=1)
