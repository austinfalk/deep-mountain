#!/usr/bin/env python3
"""Probe image input on a running single-resident bench server, including model switches."""
import argparse
import base64
import json
from pathlib import Path
import struct
import zlib

import soak
from soak import bench


def fixture(left, right):
    """A 256 by 128 RGB PNG with two solid halves and no metadata."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    colors = {"red": b"\xff\x00\x00", "blue": b"\x00\x00\xff"}
    scanline = b"\0" + colors[left] * 128 + colors[right] * 128
    header = struct.pack(">IIBBBBB", 256, 128, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
           chunk(b"IDAT", zlib.compress(scanline * 128)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def probe(model, left, right):
    content = [{"type": "image_url", "image_url": {"url": fixture(left, right)}},
               {"type": "text", "text": "What color is the left half of this image? Reply with one word."}]
    r = soak.stream({"model": model, "messages": [{"role": "user", "content": content}],
                     "temperature": 0, "reasoning_effort": "none", "max_tokens": 32,
                     "stream": True, "stream_options": {"include_usage": True}})
    models = bench.listed()
    loaded = list(bench.loaded(models))
    problems = []
    if r["served"] != model or loaded != [model]:
        problems.append("model")
    if r["finish"] != "stop" or r["calls"] or r["reasoning"]:
        problems.append("format")
    if r["text"].strip().lower().removesuffix(".") != left:
        problems.append("color")
    return dict(served=r["served"], loaded=loaded, context=models.get(model, {}).get("context_length"),
                ttft=r["ttft"], wall=r["wall"], problems=problems)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", required=True, help="listed ID, repeat in request order")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if bench.OUT is None:
        parser.error(bench.NO_REPO)
    if set(args.model) - bench.listed().keys():
        parser.error("every model must be listed on the bench server")
    with args.out.open("x") as out:
        for model in args.model:
            for left, right in (("red", "blue"), ("blue", "red")):
                row = dict(model=model, left=left, right=right)
                try:
                    row.update(probe(model, left, right))
                except Exception as e:
                    print(json.dumps(dict(row, problems=[type(e).__name__])), file=out, flush=True)
                    raise
                print(json.dumps(row), file=out, flush=True)
                if row["problems"]:
                    raise SystemExit("vision check failed: " + ", ".join(row["problems"]))


if __name__ == "__main__":
    main()
