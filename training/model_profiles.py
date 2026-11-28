"""Model-specific chat and architecture checks without network or weight loading."""

import hashlib
import json
from pathlib import Path


def validate_faun_cuda(torch):
    """Check logical CUDA device0, rather than another card in nvidia-smi."""
    if not torch.cuda.is_available():
        raise ValueError("BLOCKED_HARDWARE: NVIDIA CUDA unavailable")
    if torch.cuda.get_device_properties(0).total_memory < 16 * 1024**3:
        raise ValueError("BLOCKED_HARDWARE: selected CUDA device needs at least16GiB VRAM")
    if not torch.cuda.is_bf16_supported():
        raise ValueError("BLOCKED_HARDWARE: selected CUDA device does not support BF16")


def template_arguments(config):
    # Keep legacy Qwen behavior; Faun's ChatML template has no thinking control.
    return {} if config.get("model_family") == "faun_mistral_nemo" else {"enable_thinking": False}


def validate_local(config):
    if config.get("model_family") == "gemma4_unified":
        root = Path(config["model_path"])
        data = json.loads((root / "config.json").read_text(encoding="utf-8"))
        source = json.loads((root / "source-manifest.json").read_text(encoding="utf-8-sig"))
        weights = next(
            (item for item in source["files"] if item["file"] == "model.safetensors"), {}
        )
        if (
            data.get("model_type") != "gemma4_unified"
            or data.get("architectures") != ["Gemma4UnifiedForConditionalGeneration"]
            or source["revision"] != config["revision"]
            or weights.get("sha256") != config.get("model_sha256")
            or (root / "model.safetensors").stat().st_size != weights.get("bytes")
        ):
            raise ValueError("Gemma architecture or pinned weight manifest differs")
        return
    if config.get("model_family") != "faun_mistral_nemo":
        return
    root = Path(config["model_path"])
    data = json.loads((root / "config.json").read_text(encoding="utf-8"))
    if (
        data.get("model_type") != "mistral"
        or data.get("hidden_size") != 5120
        or data.get("num_hidden_layers") != 40
        or data.get("vocab_size") != 131074
    ):
        raise ValueError("BLOCKED_MODEL: Faun architecture differs from pinned metadata")
    template = root / "chat_template.jinja"
    if (
        not template.is_file()
        or hashlib.sha256(template.read_bytes()).hexdigest() != config["chat_template_sha256"]
    ):
        raise ValueError("BLOCKED_MODEL: Faun chat template missing or changed")
    if not (root / "model.safetensors.index.json").is_file():
        raise ValueError("BLOCKED_MODEL: original Safetensors required, GGUF cannot be trained")
    index = json.loads((root / "model.safetensors.index.json").read_text(encoding="utf-8"))
    mapping = index.get("weight_map")
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("BLOCKED_MODEL: empty Safetensors weight index")
    for name in mapping.values():
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or not name.endswith(".safetensors")
            or not (root / name).is_file()
            or (root / name).stat().st_size < 8
        ):
            raise ValueError("BLOCKED_MODEL: missing or invalid Safetensors shard")


def validate_lora_modules(model, config):
    requested = set(config["target_modules"])
    found = {name.rsplit(".", 1)[-1] for name, _ in model.named_modules()}
    if not requested <= found:
        raise ValueError("BLOCKED_MODEL: requested LoRA layers are missing")
