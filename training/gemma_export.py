"""Merge a local PEFT adapter one tensor at a time into an exact Gemma BF16 base."""

import argparse
import hashlib
import json
import shutil
import struct
from pathlib import Path

from training.model_profiles import validate_local


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def merge(run, output):
    import torch
    from safetensors import safe_open

    results = json.loads((run / "training-manifest.json").read_text(encoding="utf-8"))
    config = results["config"]
    if config.get("model_family") != "gemma4_unified" or results["smoke"]:
        raise ValueError("Only a completed Gemma training run can be merged")
    validate_local(config)
    base = Path(config["model_path"])
    weights = base / "model.safetensors"
    adapter = run / "adapter_model.safetensors"
    if sha256(weights) != config["model_sha256"] or sha256(adapter) != results["adapter_sha256"]:
        raise ValueError("Pinned weights or adapter changed")
    peft = json.loads((run / "adapter_config.json").read_text(encoding="utf-8"))
    if (
        peft["peft_type"] != "LORA"
        or peft.get("use_dora")
        or peft.get("use_rslora")
        or peft.get("rank_pattern")
        or peft.get("alpha_pattern")
        or peft.get("modules_to_save")
    ):
        raise ValueError("Unsupported LoRA scaling or adapter variant")
    scale = peft["lora_alpha"] / peft["r"]
    with weights.open("rb") as stream:
        size = struct.unpack("<Q", stream.read(8))[0]
        if not 0 < size < 16 * 1024**2:
            raise ValueError("Invalid base tensor header")
        header = json.loads(stream.read(size))
    output.mkdir(parents=True, exist_ok=False)
    target = output / "model.safetensors"
    partial = output / "model.safetensors.partial"
    tensors = []
    with (
        safe_open(weights, framework="pt", device="cpu") as frozen,
        safe_open(adapter, framework="pt", device="cpu") as lora,
    ):
        suffix_a, suffix_b = ".lora_A.weight", ".lora_B.weight"
        keys = set(lora.keys())
        layers = sorted(k.removesuffix(suffix_a) for k in keys if k.endswith(suffix_a))
        if not layers or keys != {
            layer + suffix for layer in layers for suffix in (suffix_a, suffix_b)
        }:
            raise ValueError("Adapter tensors do not form complete pairs")
        shutil.copyfile(weights, partial)
        with partial.open("r+b") as stream, torch.inference_mode():
            for layer in layers:
                key = layer.removeprefix("base_model.model.") + ".weight"
                info = header[key]
                if info["dtype"] != "BF16" or not key.startswith("model.language_model.layers."):
                    raise ValueError(f"Unexpected merge target {key}")
                original = frozen.get_tensor(key)
                a = lora.get_tensor(layer + suffix_a).float()
                b = lora.get_tensor(layer + suffix_b).float()
                if (b.shape[0], a.shape[1]) != tuple(info["shape"]) or (
                    a.shape[0] != b.shape[1] or a.shape[0] != peft["r"]
                ):
                    raise ValueError(f"Invalid LoRA dimensions for {key}")
                values = original.float().addmm_(b, a, alpha=scale).to(torch.bfloat16).contiguous()
                first, last = info["data_offsets"]
                raw = memoryview(values.view(torch.uint8).numpy()).cast("B")
                if raw.nbytes != last - first:
                    raise ValueError(f"Invalid merge size for {key}")
                stream.seek(8 + size + first)
                stream.write(raw)
                tensors.append(key)
    partial.replace(target)
    with safe_open(target, framework="pt", device="cpu") as merged:
        if set(merged.keys()) != set(header) - {"__metadata__"}:
            raise ValueError("Merged tensor index differs from the base")
    for name in (
        "config.json",
        "generation_config.json",
        "processor_config.json",
        "chat_template.jinja",
        "tokenizer.json",
        "tokenizer_config.json",
    ):
        shutil.copyfile(base / name, output / name)
    report = {
        "revision": results["model_revision"],
        "base_sha256": config["model_sha256"],
        "adapter_sha256": results["adapter_sha256"],
        "merged_sha256": sha256(target),
        "layers": len(tensors),
        "approved_for_runtime": results["approved_for_runtime"],
    }
    (output / "merge-manifest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(merge(args.run, args.output), indent=2))


if __name__ == "__main__":
    main()
