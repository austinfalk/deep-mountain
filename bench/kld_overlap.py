"""Compare legacy reference and control captures with a byte-preserving candidate.

Report only the common, unambiguous top-K subset. Perplexity uses every
scored prompt token. This diagnostic never assigns a release verdict.
"""
import argparse
import json
import math
from pathlib import Path
import re
import runpy
import statistics


FRAGMENT = re.compile(r"bytes:(?:\\x[0-9a-fA-F]{2})+")


def token_bytes(text):
    if not FRAGMENT.fullmatch(text):
        return text.encode("utf-8")
    raw = bytes.fromhex(text[6:].replace("\\x", ""))
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    raise ValueError("ambiguous byte label")


def compare(reference, control, candidate, corpus, chars, kl, chunk=None):
    """Use the harness's upstream KL function and aligned, frozen corpus slices."""
    captures = [json.loads(Path(p).read_text()) for p in (reference, control, candidate)]
    if chunk is not None:
        captures.append(json.loads(Path(chunk).read_text()))
    if len({c["top"] for c in captures}) != 1:
        raise ValueError("different top-K settings")
    scores = {name: [] for name in ("control", "candidate", "movement")}
    if chunk is not None:
        scores["chunk"] = []
    losses = [[] for _ in captures]
    seen = set()
    for docs in zip(*(c["docs"] for c in captures), strict=True):
        name = docs[0]["file"]
        path = (Path(corpus) / name).resolve()
        if (name in seen or any(d["file"] != name for d in docs)
                or not path.is_relative_to(Path(corpus).resolve())):
            raise ValueError("different, duplicate or invalid document")
        seen.add(name)
        tokens = docs[2]["tokens"]
        parts = [token_bytes(t) for t in tokens]
        source = path.read_text(encoding="utf-8", errors="replace")[:chars]
        if "\ufffd" in source or b"".join(parts) != source.encode("utf-8"):
            raise ValueError(f"{name}: candidate does not reconstruct clean source text")
        legacy = [p.decode("utf-8", errors="replace") for p in parts]
        for d in docs:
            if d["tokens"] not in (tokens, legacy):
                raise ValueError(f"{name}: token boundaries or labels differ")
            if len(d["top"]) != len(tokens) or len(d["logprob"]) != len(tokens):
                raise ValueError(f"{name}: incomplete capture")
        for i in range(1, len(tokens)):
            for loss, d in zip(losses, docs):
                value = d["logprob"][i]
                if not math.isfinite(value) or value > 0:
                    raise ValueError(f"{name}: invalid log probability")
                loss.append(-value)
            tops = [d["top"][i] for d in docs]
            if any(not top or any(not math.isfinite(v) or v > 0 for v in top.values()) for top in tops):
                raise ValueError(f"{name}: missing or invalid predictions")
            if any("\ufffd" in t or FRAGMENT.fullmatch(t) for top in tops for t in top):
                continue
            ref, old, new = tops[:3]
            pairs = [("control", ref, old), ("candidate", ref, new), ("movement", old, new)]
            if chunk is not None:
                pairs.append(("chunk", old, tops[3]))
            for key, a, b in pairs:
                scores[key].append((kl(a, b), max(a, key=a.get) == max(b, key=b.get)))
    n = len(scores["candidate"])
    if not n:
        raise ValueError("no comparable positions")
    result = {"positions": n, "total": len(losses[0]), "excluded": len(losses[0]) - n,
              "ppl": [math.exp(statistics.fmean(loss)) for loss in losses]}
    for key, pairs in scores.items():
        result[key] = {"mean": statistics.fmean(k for k, _ in pairs),
                       "top1": statistics.fmean(hit for _, hit in pairs)}
    return result


def main():
    import bench

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("control", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--chunk", type=Path, help="optional control-engine capture at a different prefill chunk")
    parser.add_argument("--chars", type=int, required=True, choices=(6000, 100000))
    args = parser.parse_args()
    if not bench.KLD_PY or not bench.KLD_PY.is_file():
        parser.error("run from a model repo with a staged engine checkout")
    upstream = runpy.run_path(str(bench.KLD_PY))
    try:
        report = compare(args.reference, args.control, args.candidate, args.corpus, args.chars, upstream["kl"], args.chunk)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
