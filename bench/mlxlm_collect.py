"""Upstream tests/inkling2_kld.py `collect`, run in-process by mlx-lm (ml-explore/mlx-lm#2086) instead of over HTTP: the same corpus,
cut the same way, and the same JSON (token strings, top-K {token: logprob}, the text token's logprob).
Run by `bench.py kldref`, with settings python.mlxlm, the corpus at --root (corpus/kld in the results folder):
   PYTHON -I deep-mountain/bench/mlxlm_collect.py --root CORPUS_KLD MODEL_DIR OUT [--chars N] [--stream] [--prov FILE]
                                                  [files...]
--prov writes what ran (MLX, mlx-lm and its commit, --stream) to FILE, after OUT.
--stream (settings reference_stream) is for weights larger than memory: it runs the model a layer at a time, each layer's
weights read once for every chunk of every text, and writes the same JSON. It runs Qwen4 (mlx-lm's qwen4_exp) only, and
only the forward it was checked against (FORWARD)."""
import argparse, hashlib, importlib, json, runpy, sys
from pathlib import Path
import mlx.core as mx
import numpy as np
from mlx_lm import load

CORPUS = ["docs/reference.md", "src/plugins/inkling2/kernels.zig", "CHANGELOG.md", "tests/convert_inkling2.py",
          "app/CLAUDE.md", "README.md", "src/host/chat/AGENTS.md", "docs/recipes/add-a-model.md"]
ap = argparse.ArgumentParser()
ap.add_argument("model"); ap.add_argument("out")
ap.add_argument("--root", required=True)
ap.add_argument("--chars", type=int, default=6000); ap.add_argument("--top", type=int, default=20)
ap.add_argument("--chunk", type=int, default=1024)
ap.add_argument("--stream", action="store_true")
ap.add_argument("files", nargs="*")
ap.add_argument("--prov")
# What streamed() restates of mlx-lm, and so must not change under it: the Qwen4 forward's masks, positions, caches and
# layer loop, and the n-gram lookups cut_tables records. Their sha256 is FORWARD, the source both checks wrote the same
# bytes on: bench/test_mlxlm_collect.py on the CPU and the Qwen4 repo's scripts/stream-check.py on the GPU. --stream
# refuses any other: for a new mlx-lm, set FORWARD to the sha256 it prints, then keep it only when both checks pass.
SOURCE = ("mlx_lm.models.qwen4_exp.model", "mlx_lm.models.qwen4_exp.layers", "mlx_lm.models.qwen4_exp.config",
          "mlx_lm.models.qwen4_exp.checkpoint", "mlx_lm.models.cache", "mlx_lm.layers.attention",
          "mlx_lm.layers.recurrent")
FORWARD = "ae3a1a588629fd0e66137b53c2a7d473b00441a933f29980f57d87c42f09a269"


def forward():
    """The sha256 of SOURCE as this python imports it: a line of each module's name and its file's sha256."""
    files = ((m, Path(importlib.import_module(m).__file__).read_bytes()) for m in SOURCE)
    return hashlib.sha256("".join(f"{m} {hashlib.sha256(b).hexdigest()}\n" for m, b in files).encode()).hexdigest()


def provenance(stream):
    """What ran: MLX, and mlx-lm's version, source and commit (pip's direct_url.json), and with --stream the forward."""
    from importlib.metadata import distribution
    d = distribution("mlx-lm")
    url = json.loads(d.read_text("direct_url.json") or "{}")
    return {"mlx": mx.__version__, "mlx_lm": d.version, "mlx_lm_url": url.get("url"),
            "mlx_lm_commit": url.get("vcs_info", {}).get("commit_id"), "stream": stream,
            "forward": forward() if stream else None}


def whole(model, texts, size):
    """Per text, its chunks' (start, logits) from the whole model, the text's cache carried from chunk to chunk."""
    def chunks(ids):
        cache = model.make_cache()
        for lo in range(0, len(ids), size):
            yield lo, model(mx.array(ids[lo: lo + size])[None], cache=cache)[0]
    return [chunks(ids) for ids in texts]


class Seen:
    """Stands in for an n-gram table while the lookups are recorded."""
    def __init__(self, table):
        self.table, self.ids = table, []

    def __call__(self, x):
        self.ids.append(x)
        return mx.zeros((*x.shape, self.table.weight.shape[1]), self.table.weight.dtype)


class Rows:
    """An n-gram table cut to the rows recorded (ids, sorted). A lookup of any other row is an error."""
    def __init__(self, ids, rows):
        self.ids, self.rows = ids, rows

    def __call__(self, x):
        want = np.array(x)
        at = np.searchsorted(self.ids, want)
        if not np.array_equal(self.ids[np.minimum(at, self.ids.size - 1)], want):
            raise RuntimeError("an n-gram row the record missed")
        return self.rows[mx.array(at)]


def cut_tables(ngram, xs, caches):
    """An n-gram embedding's tables (38 GiB in Qwen4's layer 1) cut to the rows the texts read, read one table at a
    time. The rows hang on the ids alone: they are recorded through the embedding itself, on fresh caches of its layer
    (one a text)."""
    tables = ngram.ngram_embedding
    if any("scales" in t for t in tables):
        sys.exit("--stream cuts float n-gram tables, and this reference's are quantized")
    seen = [Seen(t) for t in tables]
    tables[:] = seen
    for doc_x, cache in zip(xs, caches):
        for x in doc_x:
            ngram(x, cache)
            mx.eval([s.ids[-1] for s in seen])
    for k, s in enumerate(seen):
        ids = np.unique(np.concatenate([np.array(x).ravel() for x in s.ids]))
        tables[k] = Rows(ids, s.table.weight[mx.array(ids)])
        mx.eval(tables[k].rows)
        s.table = None
        mx.clear_cache()


def streamed(model, texts, size):
    """Per text, its chunks' (start, logits) from Model.__call__ and Qwen4ExpModel.__call__ (mlx_lm/models/qwen4_exp/
    model.py) with the loops turned inside out: each layer runs every chunk of every text, on the text's cache of that
    layer, then goes, so one layer's weights are in memory at a time. For text, the masks __call__ builds hang on the
    chunk's length alone (causal, none for one token; none for the deltanet and the PLE) and there are no positions."""
    inner = model.model
    kw = lambda x: {"mask": "causal" if x.shape[1] > 1 else None, "conv_mask": None, "positions": None}
    xs = [[mx.array(ids[lo: lo + size])[None] for lo in range(0, len(ids), size)] for ids in texts]
    hs = [[mx.tile(inner.embed_tokens(x), (1, 1, inner.hc)) for x in doc_x] for doc_x in xs]
    mx.eval(hs)
    for i, layer in enumerate(inner.layers):
        if layer.ple is not None:
            cut_tables(layer.ple.ple_embedding, xs, [model.make_cache()[i] for _ in texts])
    caches = [model.make_cache() for _ in texts]
    for i in range(len(inner.layers)):
        for doc_x, doc_h, cache in zip(xs, hs, caches):
            for k, x in enumerate(doc_x):
                doc_h[k] = inner.layers[i](doc_h[k], cache=cache[i], ids=x, **kw(x))
                mx.eval(doc_h[k])
            cache[i] = None
        inner.layers[i] = None
        mx.clear_cache()
        print(f"layer {i + 1} of {len(inner.layers)}", flush=True)

    def head(h):
        out = inner.hyper_connection_mixer(h)
        return inner.embed_tokens.as_linear(out) if model.args.text.tie_word_embeddings else model.lm_head(out)
    return [((k * size, head(h)[0]) for k, h in enumerate(doc_h)) for doc_h in hs]


a = ap.parse_args()
if mx.default_device().type != mx.cpu:  # the CPU equivalence fixture imports this script in-process
    runpy.run_path(str(Path(__file__).resolve().with_name("login_owner.py")))
model, tok = load(a.model, lazy=a.stream)
if a.stream and type(model).__module__ != "mlx_lm.models.qwen4_exp.model":
    sys.exit(f"--stream runs mlx-lm's qwen4_exp only, not {type(model).__module__}")
if a.stream and forward() != FORWARD:
    sys.exit(f"--stream: this mlx-lm's Qwen4 source (sha256 {forward()}) is not the one the stream was checked on "
             f"({FORWARD}). Set FORWARD in {__file__} to it only once bench/test_mlxlm_collect.py, with this python, and "
             "the Qwen4 repo's scripts/stream-check.py both write the same bytes on it")
names = a.files or CORPUS
texts = [tok.encode((Path(a.root) / name).read_text(encoding="utf-8", errors="replace")[: a.chars],
                    add_special_tokens=False) for name in names]
docs = []
for name, ids, chunks in zip(names, texts, (streamed if a.stream else whole)(model, texts, a.chunk)):
    tops, lps = [{}], [None]
    for lo, lg in chunks:
        lg = lg.astype(mx.float32)
        lp = lg - mx.logsumexp(lg, axis=-1, keepdims=True)
        idx = mx.argpartition(-lp, a.top - 1, axis=-1)[:, : a.top]
        val = mx.take_along_axis(lp, idx, axis=-1)
        nxt = mx.array(ids[lo + 1: lo + 1 + lg.shape[0]], dtype=mx.int32)  # empty after a last chunk of one token
        own = mx.take_along_axis(lp[: nxt.shape[0]], nxt[:, None], axis=-1)[:, 0]
        mx.eval(idx, val, own)
        for r, (ii, vv) in enumerate(zip(idx.tolist(), val.tolist())):
            if lo + r + 1 < len(ids):
                tops.append({tok.decode([i]): v for i, v in zip(ii, vv)})
        lps += own.tolist()
    toks = [tok.decode([i]) for i in ids]
    docs.append({"file": name, "tokens": toks, "top": tops[: len(ids)], "logprob": lps[: len(ids)]})
    print(f"{name}: {len(ids)} positions", flush=True)
Path(a.out).write_text(json.dumps({"top": a.top, "docs": docs}))
if a.prov:
    Path(a.prov).write_text(json.dumps(provenance(a.stream)))
print(f"peak memory {mx.get_peak_memory() / 2**30:.1f} GiB", flush=True)
