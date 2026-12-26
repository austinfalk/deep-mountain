#!/usr/bin/env python3
"""Convert Qwen's Qwen4-35B-A3B release into the 8-bit MLX pack mlx-serve loads. scripts/convert.sh runs it,
under the GPU lock, in the pinned environment.

    python -I scripts/convert.py SRC DST

The trunk and the vision tower go through mlx-lm's Qwen4 port the way `mlx_lm.convert -q --q-bits 8
--q-group-size 64` does: every weight 8-bit affine in groups of 64 but the routers, the vision tower BF16.
mlx-lm skips the MTP head, so it is converted here into `model-mtp.safetensors`, as upstream's
ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit lays it out: 8-bit, its norms folded to `1 + w` like the trunk's, and the
router, the shared expert's gate and the hyper-connection injects in BF16. The head is quantized on the CPU and
the trunk on the GPU, as upstream's were: MLX rounds a half to even on the CPU and away from zero on the GPU, and
upstream's head bytes match the first, its trunk bytes the second. The tokenizer is the release's
`tokenizer-compat/`. scripts/verify-pack.py compares the result with upstream's pack.

The pack is written to DST.partial and moved to DST when complete, with `.converted` naming its recipe.
"""
import argparse
import json
import runpy
import shutil
import sys
from pathlib import Path


def require_login():
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "bench" / "login_owner.py"))


BITS, GROUP = 8, 64
MTP_FILE = "model-mtp.safetensors"
# Norms stored as w for a 1 + w scale: mlx-lm's checkpoint._FOLD_ONE, and the MTP head's two input norms.
FOLD = ("q_layernorm.weight", "k_layernorm.weight", "q_norm.weight", "k_norm.weight", "hc_norm.weight",
        "norm_key.weight", "norm_query.weight", "norm_conv.weight",
        "pre_fc_norm_embedding.weight", "pre_fc_norm_hidden.weight")
# MTP weights kept in BF16 although 8 bits could hold them.
MTP_DENSE = ("mlp.gate.weight", "mlp.shared_expert_gate.weight", "block_inject_weight.weight")
TOKENIZER = ("tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja")
# Preprocessor fields that name the release's remote code, which mlx-serve never runs.
REMOTE = ("processor_class", "auto_map")


# --- the MTP head ------------------------------------------------------------------------------------------

def mtp_head(src):
    """The release's `mtp.*` tensors in the layout and widths of upstream's model-mtp.safetensors, built on the CPU,
    whose rounding upstream's head bytes follow."""
    import mlx.core as mx
    with mx.stream(mx.cpu):
        head = _mtp_head(src)
        mx.eval(head)
    return head


def _mtp_head(src):
    import mlx.core as mx
    index = json.loads((src / "model.safetensors.index.json").read_text())["weight_map"]
    files = {}
    out = {}
    for k in sorted(index):
        if not k.startswith("mtp."):
            continue
        f = index[k]
        if f not in files:
            files[f] = mx.load(str(src / f))
        v = files[f][k]
        if k.endswith("mlp.experts.gate_up_proj"):
            base, mid = k[: -len("experts.gate_up_proj")], v.shape[-2] // 2
            out[base + "switch_mlp.gate_proj.weight"] = v[..., :mid, :]
            out[base + "switch_mlp.up_proj.weight"] = v[..., mid:, :]
        elif k.endswith("mlp.experts.down_proj"):
            out[k[: -len("experts.down_proj")] + "switch_mlp.down_proj.weight"] = v
        elif k.endswith(FOLD):
            out[k] = 1.0 + v
        else:
            out[k] = v
    if not out:
        sys.exit(f"no mtp.* tensors in {src}")
    head = {}
    for k, v in out.items():
        if v.ndim >= 2 and v.shape[-1] % GROUP == 0 and not k.endswith(MTP_DENSE):
            q, s, b = mx.quantize(v, group_size=GROUP, bits=BITS)
            stem = k[: -len("weight")]
            head[stem + "weight"], head[stem + "scales"], head[stem + "biases"] = q, s, b
        else:
            head[k] = v
    return head


# --- the pack ----------------------------------------------------------------------------------------------

def convert(src, dst, recipe):
    require_login()
    import mlx.core as mx
    from mlx.utils import tree_map_with_path
    from mlx_lm.utils import get_total_parameters, load_model, quantize_model, save_config, save_model

    tmp = dst.with_name(dst.name + ".partial")
    if tmp.exists():
        require_login()
        shutil.rmtree(tmp)
    require_login()
    model, config = load_model(src, lazy=True, strict=True)
    # mlx_lm.convert casts to the release's dtype first: a no-op on this BF16 release, kept for parity.
    dtype = getattr(mx, config["text_config"]["dtype"])
    cast = getattr(model, "cast_predicate", lambda _: True)
    model.update(tree_map_with_path(
        lambda k, v: v.astype(dtype) if cast(k) and mx.issubdtype(v.dtype, mx.floating) else v, model.parameters()))
    model, config = quantize_model(model, config, GROUP, BITS, mode="affine")
    params = get_total_parameters(model)
    print(f"writing the trunk to {tmp}", flush=True)
    require_login()
    save_model(tmp, model, donate_model=True)
    save_config(config, config_path=tmp / "config.json", keep_vision_config="vision_tower" in model.model)
    del model

    print("writing the MTP head", flush=True)
    head = mtp_head(src)
    mx.save_safetensors(str(tmp / MTP_FILE), head, metadata={"format": "mlx"})
    index_path = tmp / "model.safetensors.index.json"
    index = json.loads(index_path.read_text())
    index["metadata"]["total_size"] += sum(v.nbytes for v in head.values())
    index["weight_map"].update({k: MTP_FILE for k in head})
    index["weight_map"] = dict(sorted(index["weight_map"].items()))
    index_path.write_text(json.dumps(index, indent=4))

    for name in TOKENIZER:
        shutil.copyfile(src / "tokenizer-compat" / name, tmp / name)
    for name in ("generation_config.json", "LICENSE"):
        shutil.copyfile(src / name, tmp / name)
    for name in ("preprocessor_config.json", "video_preprocessor_config.json"):
        p = {k: v for k, v in json.loads((src / name).read_text()).items() if k not in REMOTE}
        (tmp / name).write_text(json.dumps(p, indent=4) + "\n")

    (tmp / ".converted").write_text(json.dumps(recipe, indent=1) + "\n")
    require_login()
    if dst.exists():
        shutil.rmtree(dst)
    tmp.rename(dst)
    print(f"done: {dst}, {params / 1e9:.2f}B parameters in the trunk and vision tower, {len(head)} MTP tensors", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path, help="the release, as downloaded")
    ap.add_argument("dst", type=Path, help="the pack to write")
    ap.add_argument("--recipe", default="{}", help="JSON the caller adds to .converted")
    args = ap.parse_args()
    convert(args.src, args.dst, json.loads(args.recipe))


if __name__ == "__main__":
    main()
