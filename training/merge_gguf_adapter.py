"""Merge a converted GGUF LoRA into a new unquantized GGUF using bounded RAM.

Requires the gguf-py package shipped with the exact llama.cpp converter.
Source weights are read-only. Runtime quantization and acceptance are separate.
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def merge(base, adapter, output, *, scale=1.0):
    import gguf
    import numpy as np

    if not np.isfinite(scale) or not 0 < scale <= 2:
        raise ValueError("Adapter scale must be finite and between zero and two")
    partial = output.with_suffix(".partial.gguf")
    report_path = output.with_suffix(".manifest.json")
    if output.exists() or partial.exists() or report_path.exists():
        raise ValueError("Export destination already exists")
    source, delta = gguf.GGUFReader(base), gguf.GGUFReader(adapter)
    if (
        source.fields["general.architecture"].contents()
        != delta.fields["general.architecture"].contents()
    ):
        raise ValueError("Different GGUF architectures")
    if delta.fields["adapter.type"].contents() != "lora":
        raise ValueError("Expected LoRA adapter")
    alpha = float(delta.fields["adapter.lora.alpha"].contents())
    tensors = {t.name: t for t in source.tensors}
    factors = {t.name: t for t in delta.tensors}
    names = [name.removesuffix(".lora_a") for name in factors if name.endswith(".lora_a")]
    expected = {name + suffix for name in names for suffix in (".lora_a", ".lora_b")}
    if not names or set(factors) != expected or not np.isfinite(alpha):
        raise ValueError("Incomplete or invalid LoRA factors")
    for name in names:
        target, a, b = tensors[name], factors[name + ".lora_a"], factors[name + ".lora_b"]
        if target.tensor_type not in (
            gguf.GGMLQuantizationType.F32,
            gguf.GGMLQuantizationType.F16,
            gguf.GGMLQuantizationType.BF16,
        ):
            raise ValueError("Merge into original unquantized base before quantization")
        if len(a.shape) != 2 or len(b.shape) != 2 or a.shape[1] != b.shape[0]:
            raise ValueError("Invalid LoRA rank")
        if tuple(target.shape) != (a.shape[0], b.shape[1]):
            raise ValueError("LoRA and base dimensions differ")
    base_sha, adapter_sha = digest(base), digest(adapter)
    with base.open("rb") as src, partial.open("xb") as dst:
        shutil.copyfileobj(src, dst, length=16 * 1024 * 1024)
    merged = gguf.GGUFReader(partial, "r+")
    targets = {t.name: t for t in merged.tensors}
    for index, name in enumerate(names, 1):
        target = targets[name]
        a, b = (factors[name + suffix] for suffix in (".lora_a", ".lora_b"))
        left = gguf.quants.dequantize(a.data, a.tensor_type)
        right = gguf.quants.dequantize(b.data, b.tensor_type)
        original = gguf.quants.dequantize(target.data, target.tensor_type)
        updated = original + (right @ left) * (scale * alpha / left.shape[0])
        if not np.isfinite(updated).all():
            raise ValueError("Nonfinite merged tensor")
        encoded = gguf.quants.quantize(updated, target.tensor_type)
        target.data[:] = encoded
        if not np.array_equal(target.data, encoded):
            raise ValueError("Merged tensor readback differs")
        print(f"merged {index}/{len(names)} {name}", flush=True)
    merged.data.flush()
    merged.data._mmap.close()
    if digest(base) != base_sha:
        raise ValueError("Source base changed during export")
    partial.rename(output)
    report = {
        "base_sha256": base_sha,
        "adapter_sha256": adapter_sha,
        "output_sha256": digest(output),
        "merged_tensors": len(names),
        "adapter_scale": scale,
        "source_preserved": True,
        "approved_for_runtime": False,
    }
    with report_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args()
    print(json.dumps(merge(args.base, args.adapter, args.output, scale=args.scale)))


if __name__ == "__main__":
    main()
