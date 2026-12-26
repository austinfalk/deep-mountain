"""Compare an edited checkpoint of the release with the release, tensor by tensor, byte by byte.

    python3 -I scripts/weight-diff.py RELEASE CHECKPOINT

Both are directories of safetensors shards with a model.safetensors.index.json. Prints each kind of tensor (its
key with the layer, block or shard number taken out) that differs, the layers it differs and matches in, and how many
rows it changes, a row being the last dimension; when a kind changes at most ROWS_LISTED rows, their indices
too. Then the release's tensors the checkpoint lacks, and any it adds. Kinds not printed match the release byte
for byte. Reads headers and bytes only: nothing is loaded as a model, and no code from the checkpoint runs."""
import json
import math
import re
import struct
import sys
from collections import defaultdict
from pathlib import Path

SIZE = {"BOOL": 1, "U8": 1, "I8": 1, "F8_E4M3": 1, "F8_E5M2": 1, "I16": 2, "U16": 2, "F16": 2, "BF16": 2, "I32": 4,
        "U32": 4, "F32": 4, "I64": 8, "U64": 8, "F64": 8}
CHUNK = 1 << 26
LAYER = re.compile(r"\.(layers|blocks)\.(\d+)\.")
# The n-gram table's pieces within one layer: shard_N in the release, a bare N once mlx-lm has converted it.
SHARD = re.compile(r"\.(shard_|ngram_embedding\.)\d+\.")
ROWS_LISTED = 64


def tensors(d):
    """Every tensor of the checkpoint in D: key -> (shard, offset, length, dtype, shape, row bytes), checked against
    its index and its shard's size."""
    index = json.loads((d / "model.safetensors.index.json").read_text())["weight_map"]
    out = {}
    for f in sorted(set(index.values())):
        size = (d / f).stat().st_size
        with open(d / f, "rb") as fh:
            n = struct.unpack("<Q", fh.read(8))[0]
            header = json.loads(fh.read(n))
        header.pop("__metadata__", None)
        for k, v in header.items():
            if index.get(k) != f:
                sys.exit(f"{d / f} holds {k}, which its index puts in {index.get(k)}")
            start, end = v["data_offsets"]
            if end - start != math.prod(v["shape"]) * SIZE[v["dtype"]] or 8 + n + end > size:
                sys.exit(f"{d / f}: {k}'s bytes {start}-{end} do not fit its {v['dtype']} {v['shape']} or the file")
            row = (v["shape"][-1] if v["shape"] else 1) * SIZE[v["dtype"]] or 1
            out[k] = (d / f, 8 + n + start, end - start, v["dtype"], v["shape"], row)
    if missing := sorted(set(index) - set(out)):
        sys.exit(f"{d}: the index lists {len(missing)} tensors no shard holds, such as {missing[0]}")
    return out


def rows_changed(a, b):
    """The indices of tensor A's rows that differ from B's (the first ROWS_LISTED + 1) and how many differ, or None
    if their bytes match. Same layout assumed."""
    (fa_path, oa, length, _, _, row), (fb_path, ob, *_) = a, b
    listed, changed, same = [], 0, True
    step = max(row, CHUNK // row * row)
    with open(fa_path, "rb") as fa, open(fb_path, "rb") as fb:
        fa.seek(oa)
        fb.seek(ob)
        for at in range(0, length, step):
            x, y = fa.read(min(step, length - at)), fb.read(min(step, length - at))
            if x != y:
                same = False
                vx, vy = memoryview(x), memoryview(y)
                for i in range(0, len(x), row):
                    if vx[i:i + row] != vy[i:i + row]:
                        changed += 1
                        if len(listed) <= ROWS_LISTED:
                            listed.append((at + i) // row)
    return None if same else (listed, changed)


def spans(layers):
    """[0, 1, 2, 5] -> 'L0-L2, L5'."""
    out, layers = [], sorted(set(layers))
    for i, n in enumerate(layers):
        if i and n == layers[i - 1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"L{a}" if a == b else f"L{a}-L{b}" for a, b in out)


def group(key):
    """The part of a key that names its module: `mtp`, `lm_head`, `model.language_model`, `model.visual`."""
    parts = key.split(".")
    return ".".join(parts[:2]) if parts[0] == "model" and len(parts) > 2 else parts[0]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    release, ckpt = tensors(Path(sys.argv[1])), tensors(Path(sys.argv[2]))
    kinds = defaultdict(lambda: {"differ": [], "match": [], "rows": 0, "of": 0, "listed": []})
    layout = []
    for k in sorted(release.keys() & ckpt.keys()):
        a, b = release[k], ckpt[k]
        if a[3:5] != b[3:5]:
            layout.append(f"{k}: release {a[3]} {a[4]}, checkpoint {b[3]} {b[4]}")
            continue
        m = LAYER.search(k)
        kind = kinds[SHARD.sub(lambda m: f".{m[1]}N.", LAYER.sub(lambda m: f".{m[1]}.N.", k))]
        d = rows_changed(a, b)
        kind["differ" if d else "match"].append(int(m[2]) if m else -1)
        if d:
            kind["rows"] += d[1]
            kind["of"] += a[2] // a[5]
            kind["listed"] += [f"L{m[2]}:{r}" if m else str(r) for r in d[0]]
    differ = {k: v for k, v in kinds.items() if v["differ"]}
    count = sum(len(v["differ"]) for v in differ.values())
    print(f"release {len(release)} tensors, checkpoint {len(ckpt)}, {len(release.keys() & ckpt.keys())} in both: "
          f"{count} differ, {len(layout)} change layout, the rest match byte for byte")
    for k, v in sorted(differ.items()):
        rows = "all rows" if v["rows"] == v["of"] else f"{v['rows']} of {v['of']} rows"
        if v["rows"] <= ROWS_LISTED:
            rows += f" ({', '.join(v['listed'])})"
        if v["differ"] != [-1]:
            rows += f"; differs in {spans(v['differ'])}"
            rows += f"; matches in {spans(v['match'])}" if v["match"] else ""
        print(f"  {k}: {rows}")
    for line in layout:
        print(f"  layout: {line}")
    for label, keys in (("the checkpoint lacks", release.keys() - ckpt.keys()),
                        ("the release lacks", ckpt.keys() - release.keys())):
        groups = defaultdict(int)
        for k in keys:
            groups[group(k)] += 1
        print(f"tensors {label}: " + (", ".join(f"{g}.* ({n})" for g, n in sorted(groups.items())) or "none"))


if __name__ == "__main__":
    main()
