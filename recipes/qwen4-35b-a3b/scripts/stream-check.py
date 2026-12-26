#!/usr/bin/env python3
"""Check on the GPU that kldref's streamed collector (../../bench/mlxlm_collect.py --stream, settings
reference_stream) writes the bytes the whole model writes, on the release (settings reference) cut to its first
LAYERS layers: small enough for the whole model to load. deep-mountain's bench/test_mlxlm_collect.py checks the same
on a tiny random Qwen4 on the CPU.

    PYTHON -I scripts/stream-check.py [--layers 8]      PYTHON: settings python.mlxlm

The cut keeps the release's config but for the layer count and an n-gram vocabulary base of 100,000 (the PLE
tables 0.4 GB, not 38 GiB). It is built once in ~/.mlx-serve/reference/qwen4-stream-check (about 16 GB at 8
layers; delete that folder to remove it and both JSONs). Both collectors then read two corpus texts cut at 12,000
characters, past the indexer's 2,048-token budget, so its block picks run too; each prints its peak memory. It is a
GPU job: it takes the GPU lock (~/.mlx-serve/window.lock) as the harness's jobs do, refuses while another holds it,
and frees it on any exit.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOCK = Path("~/.mlx-serve/window.lock").expanduser()
MARK = "stream-check.py"
DST = Path("~/.mlx-serve/reference/qwen4-stream-check").expanduser()
TEXTS = ["--chars", "12000", "docs/reference.md", "CHANGELOG.md"]
FILES = ("tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja",
         "generation_config.json")
NGRAM_CONSTANTS = ("layer_multipliers", "ngram_heads_vocab_sizes", "ngram_heads_offsets")


def require_login():
    runpy.run_path(str(REPO.parents[1] / "bench" / "login_owner.py"))


def made(src, n):
    """What a cut is of, recorded in it: the release (its folder and config) and the layer count, and this script's
    bytes, which hold how it cuts."""
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    return {"src": str(src), "src_config_sha256": sha(src / "config.json"), "layers": n, "script_sha256": sha(Path(__file__))}


@contextlib.contextmanager
def gpu_lock():
    """Holds LOCK with this script's marker (its pid, then the repo), as deep-mountain's refusal-judge.py does; frees
    only a lock it took, on any exit. A TERM or HUP exits through it, killing a collector that runs."""
    require_login()
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        LOCK.mkdir()
    except FileExistsError:
        sys.exit(f"another GPU job holds {LOCK}: run this between windows")
    mark = LOCK / MARK
    old = {sg: signal.signal(sg, lambda n, f: sys.exit(128 + n)) for sg in (signal.SIGTERM, signal.SIGHUP)}
    try:
        mark.write_text(f"{os.getpid()}\n{REPO}\n")
        require_login()
        yield
    finally:
        for sg in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # finish: an interrupted release would leave a bare lock
            signal.signal(sg, signal.SIG_IGN)
        with contextlib.suppress(OSError):
            if mark.read_text().split("\n")[0] == str(os.getpid()):
                mark.unlink()
        with contextlib.suppress(OSError):
            LOCK.rmdir()
        for sg, h in old.items():
            signal.signal(sg, h)
        signal.signal(signal.SIGINT, signal.default_int_handler)


def cut(src, dst, n):
    """The release at src, cut to its first n layers, as an MLX checkpoint in dst, with made() in cut.json."""
    from mlx_lm.utils import _get_classes, load_config, load_model, save_config, save_model
    text = load_config(src)["text_config"]
    text.update(num_hidden_layers=n, layer_types=text["layer_types"][:n], ngram_vocab_size_base=100_000,
                ple_layer_ids=[i for i in text["ple_layer_ids"] if i <= n])

    def keep(k):  # the n-gram constants are rebuilt from the cut config, so the release's would not match
        layer = re.search(r"\.layers\.(\d+)\.", k)
        return (layer is None or int(layer[1]) < n) and k.rsplit(".", 1)[-1] not in NGRAM_CONSTANTS

    def classes(config):
        base, args = _get_classes(config)
        return type("Cut", (base,), {"sanitize": lambda self, w: base.sanitize(self, {
            k: v for k, v in w.items() if keep(k)})}), args
    require_login()
    model, config = load_model(src, lazy=True, model_config={"text_config": text}, get_model_classes=classes)
    tmp = dst.with_name(dst.name + ".partial")
    require_login()
    shutil.rmtree(tmp, ignore_errors=True)
    save_model(tmp, model, donate_model=True)
    save_config(config, config_path=tmp / "config.json", keep_vision_config="vision_tower" in model.model)
    for name in FILES:
        shutil.copyfile(src / name, tmp / name)
    (tmp / "cut.json").write_text(json.dumps(made(src, n)))
    require_login()
    tmp.rename(dst)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--layers", type=int, default=8)
    a = ap.parse_args()
    if a.layers < 4:
        sys.exit("--layers must be 4 or more: the model needs its first attention layer, the 4th")
    require_login()
    src = Path(json.loads((REPO / "bench" / "settings.json").read_text())["reference"]).expanduser()
    where = subprocess.run(["python3", str(REPO.parents[1] / "bench" / "bench.py"), "where"], cwd=REPO,
                           capture_output=True, text=True, check=True)
    root = Path(where.stdout.strip()) / "corpus" / "kld"
    with gpu_lock():
        check(src, root, a.layers)


def check(src, root, layers):
    """Cut the release unless the cut in DST is of it, then run both collectors on the cut and compare their bytes."""
    built = DST / "cut.json"
    if not built.exists() or json.loads(built.read_text()) != made(src, layers):
        require_login()
        shutil.rmtree(DST, ignore_errors=True)
        t = time.time()
        cut(src, DST, layers)
        print(f"cut {src.name} to {layers} layers in {DST}: {time.time() - t:.0f} s", flush=True)
    out = {}
    for mode in ("whole", "streamed"):
        out[mode] = DST / f"{mode}.json"
        t = time.time()
        require_login()
        subprocess.run([sys.executable, "-I", str(REPO.parents[1] / "bench" / "mlxlm_collect.py"),
                        *(["--stream"] if mode == "streamed" else []), "--root", str(root), str(DST),
                        str(out[mode]), *TEXTS], check=True)
        print(f"{mode}: {time.time() - t:.0f} s", flush=True)
    whole, streamed = (json.loads(out[m].read_text()) for m in ("whole", "streamed"))
    n = sum(len(d["tokens"]) for d in whole["docs"])
    if out["whole"].read_bytes() == out["streamed"].read_bytes():
        print(f"SAME: the streamed JSON is byte for byte the whole model's, {n} positions")
        return
    moved = [abs(x - y) for d, e in zip(whole["docs"], streamed["docs"])
             for x, y in zip(d["logprob"][1:], e["logprob"][1:])]
    tops = sum(x != y for d, e in zip(whole["docs"], streamed["docs"]) for x, y in zip(d["top"], e["top"]))
    sys.exit(f"DIFFERENT: {tops} of {n} positions' top-20 differ; the text token's logprob moves by up to "
             f"{max(moved, default=0):.3g}, {sum(m > 0 for m in moved)} positions in all")


if __name__ == "__main__":
    main()
