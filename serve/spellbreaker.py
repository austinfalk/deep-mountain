"""Apply pinned Spellbreaker edits to an independent, verified scratch pack."""
import ctypes
from contextlib import ExitStack
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

# Repository, commit, SHA-256 of MANIFEST.json and model.safetensors.index.json.
SOURCES = {
    "qwen4-35b-a3b": (
        "benthecarman/Qwen4-35B-A3B-uncensored", "93b439032e12fa54020c76e27670f7589616a408",
        "83fbf4b20f840353f5c3010c90eb0c86427900eb186db20ef4da55b8444124ec",
        "0e83dee470bca51ebfd44394ac57cd7136e3ce497660af7c47c171348242e947"),
    "inkling-2-mini": (
        "benthecarman/Inkling-2-Mini-uncensored", "d6f48718b9ce49ba7f0b5eb0ec0e0a4529681f44",
        "2f6b73466916f167154960a92148c2f5b65b3b59d91d28260f4d6abcb8152f25",
        "c1631065b7b00787993522dddc66a68b3abee869192977fb3dcb796e63bc5838"),
}
INDEX = "model.safetensors.index.json"
LIMIT = 4 * 1024 * 1024


def _module(recipe, name, targets):
    if recipe == "inkling-2-mini":
        match = re.fullmatch(r"model\.llm\.layers\.(\d+)\.attn\.(\w+)\.weight", name)
        projections = {"wq_du": "q_proj", "wk_dv": "k_proj", "wv_dv": "v_proj", "wo_ud": "o_proj"}
        if match and match[2] in projections:
            return f"model.language_model.layers.{match[1]}.self_attn.{projections[match[2]]}"
    elif name.startswith("model.language_model.layers.") and name.endswith(".weight"):
        rest = name.removeprefix("model.language_model.")
        hits = [p + rest for p in ("model.", "language_model.model.", "model.language_model.") if p + rest in targets]
        if len(hits) == 1:
            return hits[0].removesuffix(".weight")
    raise ValueError(f"cannot map Spellbreaker tensor {name}")


def _quantizer(pack):
    with tempfile.TemporaryDirectory(dir=pack) as tmp:
        lib = Path(tmp) / "quantize.so"
        subprocess.run(["/usr/bin/clang", "-shared", "-fPIC", "-O3", "-fno-fast-math", "-ffp-contract=off",
                        "-Wall", "-Wextra", "-Werror", Path(__file__).with_suffix(".c"), "-lm", "-o", lib],
                       check=True, env={"PATH": "/usr/bin:/bin", "TMPDIR": tmp, "HOME": tmp})
        kernel = ctypes.CDLL(str(lib)).quantize
        kernel.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        return kernel


def _header(read):
    raw = read(0, 8)
    size = int.from_bytes(raw, "little")
    if len(raw) != 8 or not 0 < size <= 16 * 1024 * 1024:
        raise ValueError("invalid safetensors header length")
    data = read(8, size)
    if len(data) != size:
        raise ValueError("short safetensors header")
    return 8 + size, json.loads(data)


def _offset(entry, base, limit, dtype, shape, size):
    a, b = entry["data_offsets"]
    if (type(a) is not int or type(b) is not int or not 0 <= a < b <= limit - base
            or b - a != size or entry["dtype"] != dtype or entry["shape"] != shape):
        raise ValueError("incompatible Spellbreaker tensor slot")
    return base + a


def apply(pack, recipe, fetch):
    """Edit only a new, writable scratch copy. The caller verifies final pack pins or discards it."""
    if pack.resolve(strict=True) != pack.absolute():
        raise ValueError("expected a physical scratch directory")
    repo, rev, manifest_pin, index_pin = SOURCES[recipe]
    get = functools.partial(fetch, repo, rev)

    def pinned(name, pin):
        data = get(name, None, LIMIT)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != pin:
            raise ValueError(f"wrong Spellbreaker digest for {name}")
        return json.loads(data)

    tensors = pinned("MANIFEST.json", manifest_pin)["tensors"]
    sources = pinned(INDEX, index_pin)["weight_map"]

    @functools.cache
    def remote(shard):
        return _header(functools.partial(get, shard))

    with ExitStack() as stack:
        root = os.open(pack, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)

        def opened(name, flags):
            info = os.stat(name, dir_fd=root, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"expected independent regular file: {name}")
            fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
            stack.callback(os.close, fd)
            actual = os.fstat(fd)
            if not os.path.samestat(info, actual) or actual.st_nlink != 1:
                raise ValueError(f"replaced pack file: {name}")
            return fd

        @functools.cache
        def local(shard):
            if not re.fullmatch(r"model-\d+-of-\d+\.safetensors", shard):
                raise ValueError("invalid pack shard name")
            fd = opened(shard, os.O_RDWR)
            base, header = _header(lambda start, size: os.pread(fd, size, start))
            return fd, base, header

        def metadata(name):
            data = os.read(opened(name, os.O_RDONLY), LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError(f"oversized pack metadata: {name}")
            return json.loads(data)

        config = metadata("config.json")
        quant = config.get("quantization") or config["quantization_config"]
        targets = metadata(INDEX)["weight_map"]
        kernel = _quantizer(pack)

        def replace(name, expected):
            module = _module(recipe, name, targets)
            q = quant.get(module, quant)
            if not isinstance(q, dict) or (q.get("mode", "affine"), q["bits"], q["group_size"]) != ("affine", 8, 64):
                raise ValueError(f"unsupported quantization for {module}")
            shard = sources[name]
            base, entries = remote(shard)
            entry = entries[name]
            rows, cols = entry["shape"]
            if (type(rows) is not int or type(cols) is not int or rows <= 0 or cols <= 0
                    or cols % 64 or rows * cols > 128 * 1024 * 1024):
                raise ValueError("invalid BF16 tensor shape")
            n = rows * cols
            start = _offset(entry, base, 2**63 - 1, "BF16", [rows, cols], 2 * n)
            slots = []
            for suffix, dtype, width, size in (("weight", "U32", cols // 4, n),
                                               ("scales", "BF16", cols // 64, n // 32),
                                               ("biases", "BF16", cols // 64, n // 32)):
                key = f"{module}.{suffix}"
                fd, origin, header = local(targets[key])
                pos = _offset(header[key], origin, os.fstat(fd).st_size, dtype, [rows, width], size)
                slots.append((fd, pos, ctypes.create_string_buffer(size)))

            data = get(shard, start, 2 * n)
            if len(data) != 2 * n or hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f"wrong Spellbreaker tensor digest for {name}")
            if kernel(data, n // 64, *(buf for _, _, buf in slots)):
                raise ValueError(f"invalid BF16 values in {name}")
            for fd, pos, buf in slots:
                if os.pwrite(fd, buf, pos) != len(buf):
                    raise OSError(f"short write for {module}")

        for name, edit in tensors.items():
            replace(name, edit["sha256_merged"])
