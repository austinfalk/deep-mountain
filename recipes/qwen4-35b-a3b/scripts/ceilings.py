"""Decode, prefill and KV ceilings of a Qwen4 MoE MLX pack on this Mac, from the pack's own tensor sizes.

    python3 -I scripts/ceilings.py PACK_DIR
    python3 -I scripts/ceilings.py OWNER/NAME@REVISION     # reads the headers on the Hub with range requests

Reads only safetensors headers and config.json: no MLX, no GPU. THEORY.md explains each term. The bandwidth,
working set and compute peak are this Mac's (see THEORY.md); pass --bw GB/s or --tflops to try others."""
import argparse
import json
import re
import struct
import urllib.request
from pathlib import Path

TOKEN = Path("~/.cache/huggingface/token").expanduser()


def hub(repo, rev, path, rng=None):
    h = {"User-Agent": "ceilings"}
    if TOKEN.is_file() and TOKEN.read_text().strip():
        h["Authorization"] = "Bearer " + TOKEN.read_text().split()[0]
    if rng:
        h["Range"] = "bytes=%d-%d" % rng
    return urllib.request.urlopen(urllib.request.Request(f"https://huggingface.co/{repo}/resolve/{rev}/{path}", headers=h), timeout=120).read()


def headers(src):
    """{tensor: nbytes} over every *.safetensors of the pack, and its config.json."""
    out = {}
    if "@" in src and not Path(src).exists():
        repo, rev = src.split("@")
        cfg = json.loads(hub(repo, rev, "config.json"))
        files = sorted(set(json.loads(hub(repo, rev, "model.safetensors.index.json"))["weight_map"].values()))
        for f in files:
            n = struct.unpack("<Q", hub(repo, rev, f, (0, 7)))[0]
            h = json.loads(hub(repo, rev, f, (8, 7 + n)))
            out.update({k: v["data_offsets"][1] - v["data_offsets"][0] for k, v in h.items() if k != "__metadata__"})
        return cfg, out
    d = Path(src).expanduser()
    cfg = json.loads((d / "config.json").read_text())
    for f in sorted(d.glob("*.safetensors")):
        with open(f, "rb") as fh:
            n = struct.unpack("<Q", fh.read(8))[0]
            h = json.loads(fh.read(n))
        out.update({k: v["data_offsets"][1] - v["data_offsets"][0] for k, v in h.items() if k != "__metadata__"})
    return cfg, out


GROUPS = [  # first match wins
    ("n-gram table", r"ngram_embedding"),
    ("vision tower", r"vision_tower|\.visual\.|^visual\."),
    ("MTP head", r"(^|\.)mtp\."),
    ("routed experts", r"switch_mlp|mlp\.experts\."),
    ("LM head", r"lm_head"),
    ("token embedding", r"embed_tokens"),
    ("shared expert", r"shared_expert\.|shared_expert_gate"),
    ("router", r"mlp\.gate\."),
    ("hyper-connections", r"hyper_connection"),
    ("Gated DeltaNet", r"linear_attn"),
    ("sparse attention", r"self_attn"),
    ("PLE projections", r"\.ple\."),
    ("norms and the rest", r"."),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pack")
    ap.add_argument("--bw", type=float, default=365.0, help="read bandwidth, GB/s (measured on this Mac)")
    ap.add_argument("--tflops", type=float, default=10.6, help="FP16 peak, TFLOPS (M1 Max spec; not yet measured)")
    ap.add_argument("--working-set", type=float, default=55.66, help="Metal working set, GB (measured on this Mac)")
    a = ap.parse_args()
    cfg, t = headers(a.pack)
    c = cfg.get("text_config", cfg)
    E, k, L = c["num_experts"], c["num_experts_per_tok"], c["num_hidden_layers"]
    full = sum(1 for x in c["layer_types"] if x == "full_attention")
    lin = L - full
    g = {name: 0 for name, _ in GROUPS}
    for name, nb in t.items():
        g[next(n for n, p in GROUPS if re.search(p, name))] += nb
    GB = 1e9
    print(f"{a.pack}: {sum(t.values()) / GB:.2f} GB in {len(t)} tensors")
    for n, _ in GROUPS:
        print(f"  {n:20s} {g[n] / GB:8.3f} GB")

    # Bytes one decode step reads, short context, one stream.
    state = lin * c["linear_num_value_heads"] * c["linear_value_head_dim"] * c["linear_key_head_dim"] * 4  # f32 GDN state
    rows = {
        "routed experts, top-%d of %d" % (k, E): g["routed experts"] * k / E,
        "Gated DeltaNet projections": g["Gated DeltaNet"],
        "LM head": g["LM head"],
        "hyper-connections": g["hyper-connections"],
        "sparse attention projections": g["sparse attention"],
        "shared expert": g["shared expert"],
        "router": g["router"],
        "PLE projections, norms, rest": g["PLE projections"] + g["norms and the rest"],
        "GDN state, f32, read and written": 2 * state,
    }
    step = sum(rows.values())
    print(f"\nDecode, one stream, short context (GB a step, at {a.bw:.0f} GB/s):")
    for n, v in rows.items():
        print(f"  {n:36s} {v / GB:7.3f}")
    print(f"  {'total':36s} {step / GB:7.3f}  -> {step / a.bw / GB * 1e3:.2f} ms, {a.bw * GB / step:.0f} tok/s")

    kv_tok = full * 2 * c["num_key_value_heads"] * c["head_dim"]  # elements a token adds
    idx_tok = full * c["indexer_head_dim"] * 2 / c["indexer_compress_ratio"]  # bf16 pooled indexer keys, bytes
    budget = c["indexer_budget"]
    print("\nDecode against context (selected keys + pooled indexer keys; KV bf16 / 8-bit):")
    for ctx in (2048, 32768, 131072, 262144, 1048576):
        sel = min(ctx, budget)
        for name, eb in (("bf16", 2.0), ("8-bit", 1.0625)):
            extra = full * sel * 2 * c["num_key_value_heads"] * c["head_dim"] * eb + (idx_tok * ctx if ctx > budget else 0)
            print(f"  {ctx:>8d} tokens {name:5s} +{extra / GB:6.3f} GB -> {a.bw * GB / (step + extra):5.1f} tok/s")

    dense = step - rows["routed experts, top-%d of %d" % (k, E)]
    mtp = {n: v for n, v in t.items() if re.search(r"(^|\.)mtp\.", n)}
    mtp_exp = sum(v for n, v in mtp.items() if re.search(r"switch_mlp|experts", n))
    draft = (sum(mtp.values()) - mtp_exp) + mtp_exp * k / E + g["LM head"]
    print(f"\nSpeculative decoding (expert union assumes independent routing, an upper bound):")
    print(f"  one MTP draft reads {draft / GB:.3f} GB, {g['LM head'] / GB:.3f} of it the LM head" if mtp else "  no MTP head in this pack")
    for depth in (1, 2, 3):
        union = g["routed experts"] * (1 - (1 - k / E) ** (depth + 1))
        verify = dense + union
        for acc in ((0.44, 0.68, 0.80) if mtp else ()):
            a_len = sum(acc ** i for i in range(depth + 1))  # a draft is kept only after the one before it
            for head, hb in (("full head", draft), ("32K head", draft - g["LM head"] * (1 - 32768 / c["vocab_size"]))):
                print(f"  MTP depth {depth}, accept {acc:.2f}, {head:9s}: {(verify + depth * hb) / a_len / GB:5.2f} GB/token -> "
                      f"{a.bw * GB * a_len / (verify + depth * hb):5.1f} tok/s")
    for depth, a_len in ((4, 3.5), (8, 7.0), (8, 4.0)):
        verify = dense + g["routed experts"] * (1 - (1 - k / E) ** (depth + 1))
        print(f"  n-gram draft of {depth}, {a_len} tokens a round: {verify / a_len / GB:5.2f} GB/token -> {a.bw * GB * a_len / verify:5.1f} tok/s")
    for n in (2, 4):
        union = g["routed experts"] * (1 - (1 - k / E) ** n)
        agg = dense + (n - 1) * 2 * state + union
        print(f"  {n} streams, no drafting: {agg / n / GB:5.2f} GB/token -> {a.bw * GB * n / agg:5.1f} tok/s in all")

    act = 0
    for name, nb in t.items():
        if re.search(r"ngram_embedding|vision_tower|\.visual\.|(^|\.)mtp\.|lm_head|embed_tokens", name) or not name.endswith(".weight"):
            continue
        scale = t.get(name[: -len(".weight")] + ".scales")
        params = nb * 8 / int(cfg.get("quantization", {}).get("bits", 16)) if scale else nb / 2
        act += params * (k / E if re.search(r"switch_mlp|mlp\.experts\.", name) else 1)
    print(f"\nPrefill: {act / 1e9:.2f}B active linear parameters a token")
    for ctx in (3072, 32768, 131072, 1048576):
        sel = min(ctx / 2, budget)
        attn = full * 4 * c["num_attention_heads"] * c["head_dim"] * sel + full * 2 * c["indexer_n_heads"] * c["indexer_head_dim"] * ctx / 2 / c["indexer_compress_ratio"]
        gdn = lin * 6 * c["linear_num_value_heads"] * c["linear_value_head_dim"] * c["linear_key_head_dim"]
        f = 2 * act + attn + gdn
        print(f"  {ctx:>8d} tokens: {f / 1e9:5.2f} GFLOP a token -> {0.5 * a.tflops * 1e12 / f:6.0f} tok/s at half of {a.tflops} TFLOPS")

    resident = sum(t.values()) - g["n-gram table"]
    print(f"\nMemory: {resident / GB:.2f} GB resident (all but the n-gram table, which is memory-mapped),"
          f" {a.working_set - resident / GB:.2f} GB of a {a.working_set} GB working set left")
    for name, eb in (("bf16", 2.0), ("8-bit", 1.0625), ("4-bit", 0.5625)):
        per = kv_tok * eb + idx_tok
        print(f"  KV {name:5s}: {per:7.0f} B a token, {per * 1048576 / GB:5.2f} GB at 1M tokens")


if __name__ == "__main__":
    main()
