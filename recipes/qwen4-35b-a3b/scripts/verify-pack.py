#!/usr/bin/env python3
"""Check a converted pack against another, tensor by tensor, without loading either.

    verify-pack.py upstream PACK [--sample-gb N]   against upstream's pack on the Hub (scripts/pins.sh):
                                                   every tensor's name, dtype and shape, the small files,
                                                   and the bytes of a sample of tensors, by range requests

Standard library only. Reads only safetensors headers and the bytes it compares.
A Hugging Face token in ~/.cache/huggingface/token is sent as a header when present, to the Hub only (never on to
the host a download redirects to), and never printed. Exits non-zero on any mismatch.
"""
import argparse
import hashlib
import http.client
import json
import re
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TOKEN = Path("~/.cache/huggingface/token").expanduser()
SMALL = ("config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja",
         "generation_config.json", "preprocessor_config.json", "video_preprocessor_config.json")


def pins():
    """UPSTREAM_PACK_REPO and UPSTREAM_PACK_REVISION from scripts/pins.sh."""
    text = (Path(__file__).resolve().parent / "pins.sh").read_text()
    return tuple(re.search(rf"^{k}=(\S+)", text, re.M)[1] for k in ("UPSTREAM_PACK_REPO", "UPSTREAM_PACK_REVISION"))


def get(url, start=None, end=None, tries=4):
    token = TOKEN.read_text().strip() if TOKEN.exists() else ""
    for n in range(tries):
        req = urllib.request.Request(url)  # a new one each try: urllib counts redirects on the Request
        if token:  # unredirected: the Hub's redirect goes to a CDN host
            req.add_unredirected_header("Authorization", "Bearer " + token)
        if start is not None:
            req.add_header("Range", f"bytes={start}-{end - 1}")
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                if start is not None and r.status != 206:  # a server that ignored Range would send the whole shard
                    sys.exit(f"{url}: asked for a range, got HTTP {r.status}")
                data = r.read()
            break
        # A dropped, reset, cut-off or timed-out transfer, a 5xx and a 429 are worth another try; another 4xx is not.
        except (urllib.error.URLError, ConnectionError, socket.timeout, ssl.SSLError, http.client.HTTPException) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code != 429 or n == tries - 1:
                sys.exit(f"{url}: {e}")
            wait = 5 * 2 ** n
            if isinstance(e, urllib.error.HTTPError) and (e.headers.get("Retry-After") or "").isdigit():
                wait = max(wait, min(int(e.headers["Retry-After"]), 300))  # a 429 or 503 that says how long
            time.sleep(wait)
    if start is not None and len(data) != end - start:
        sys.exit(f"{url}: asked for {end - start} bytes, got {len(data)}")
    return data


class Remote:
    def __init__(self, repo, rev):
        self.base = f"https://huggingface.co/{repo}/resolve/{rev}/"

    def file(self, name):
        return get(self.base + name)

    def header(self, name):
        n = struct.unpack("<Q", get(self.base + name, 0, 8))[0]
        return json.loads(get(self.base + name, 8, 8 + n)), 8 + n

    def tensor(self, name, info, data_start):
        a, b = info["data_offsets"]
        return get(self.base + name, data_start + a, data_start + b)


class Local:
    def __init__(self, folder):
        self.dir = Path(folder)

    def file(self, name):
        return (self.dir / name).read_bytes()

    def header(self, name):
        with open(self.dir / name, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            return json.loads(f.read(n)), 8 + n

    def tensor(self, name, info, data_start):
        a, b = info["data_offsets"]
        with open(self.dir / name, "rb") as f:
            f.seek(data_start + a)
            return f.read(b - a)


def tensors(src):
    """Every tensor: name -> (file, header entry, the file's data start)."""
    index = json.loads(src.file("model.safetensors.index.json"))
    out = {}
    for name in sorted(set(index["weight_map"].values())):
        header, start = src.header(name)
        header.pop("__metadata__", None)
        for k, info in header.items():
            out[k] = (name, info, start)
    missing = set(index["weight_map"]) ^ set(out)
    if missing:
        sys.exit(f"the index and the shards disagree on {len(missing)} tensors, such as {sorted(missing)[:3]}")
    return out


def compare_layout(a, b, label):
    bad = 0
    for k in sorted(set(a) | set(b)):
        if k not in a or k not in b:
            print(f"  only in {'theirs' if k not in a else 'ours'}: {k}")
            bad += 1
            continue
        (_, x, _), (_, y, _) = a[k], b[k]
        if (x["dtype"], x["shape"]) != (y["dtype"], y["shape"]):
            print(f"  {k}: ours {x['dtype']} {x['shape']}, {label} {y['dtype']} {y['shape']}")
            bad += 1
    print(f"layout: {len(a)} tensors ours, {len(b)} {label}, {bad} differ")
    return bad


def same_bytes(ours, theirs, a, b, keys):
    bad = 0
    for k in keys:
        x = hashlib.sha256(ours.tensor(*a[k])).hexdigest()
        y = hashlib.sha256(theirs.tensor(*b[k])).hexdigest()
        if x != y:
            print(f"  bytes differ: {k}")
            bad += 1
    return bad


# What sample() always reads, each group of which must name a tensor: full-attention layers (3, 39), Gated DeltaNet
# layers (0, 1), the PLE layer (1) with the first of its n-gram tables, the MTP head, the embedding, the LM head,
# and a slice of the vision tower: 330 tensors, 7.1 GB of upstream's.
ALWAYS = {"layers 0, 1, 3 and 39": r"model\.layers\.(0|1|3|39)\.(?!ple\.ple_embedding\.ngram_embedding\.)",
          "the first n-gram table": r"model\.layers\.\d+\.ple\.ple_embedding\.ngram_embedding\.0\.",
          "the MTP head": r"mtp\.", "the embedding": r"model\.embed_tokens\.", "the LM head": r"lm_head\.",
          "the vision tower's first block, patch and merger":
              r"model\.vision_tower\.(blocks\.0\.|patch_embed\.|pos_embed\.|merger\.)"}


def sample(t, budget):
    """Every tensor ALWAYS names, then the smallest of the rest within `budget` more bytes. Exits when a group
    names no tensor, so a renamed layout cannot shrink the sample unseen."""
    size = {k: v[1]["data_offsets"][1] - v[1]["data_offsets"][0] for k, v in t.items()}
    first = []
    for what, pat in ALWAYS.items():
        got = [k for k in t if re.match(pat, k)]
        if not got:
            sys.exit(f"no tensor of {what} ({pat}): the layout is not the one this sample was written for")
        first += [k for k in got if k not in first]
    keys, used, extra = list(first), sum(size[k] for k in first), 0
    for k in sorted((k for k in t if k not in first), key=lambda k: size[k]):
        if extra + size[k] > budget:
            break
        keys.append(k)
        extra += size[k]
    return keys, used + extra


def upstream(args):
    ours, theirs = Local(args.pack), Remote(*pins())
    a, b = tensors(ours), tensors(theirs)
    bad = compare_layout(a, b, "upstream's")
    for name in SMALL:
        x, y = ours.file(name), theirs.file(name)
        if name == "config.json":
            x, y = json.loads(x), json.loads(y)
        if x != y:
            print(f"  {name} differs")
            bad += 1
    keys, used = sample({k: v for k, v in a.items() if k in b}, args.sample_gb * 1e9)
    print(f"bytes: {len(keys)} of {len(a)} tensors, {used / 1e9:.2f} GB, by range requests", flush=True)
    bad += same_bytes(ours, theirs, a, b, keys)
    print("PASS: matches upstream's pack" if not bad else f"FAIL: {bad} differences")
    return bad


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("upstream")
    p.add_argument("pack")
    p.add_argument("--sample-gb", type=float, default=2.0, help="GB to read beyond what is always read (7.1 GB)")
    args = ap.parse_args()
    sys.exit(1 if {"upstream": upstream}[args.cmd](args) else 0)


if __name__ == "__main__":
    main()
