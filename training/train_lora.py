"""Real optional PEFT training; prerequisites first, never download a model implicitly."""

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from training.tokenize_dataset import bound_cpu_report, encode_dataset, verify_cpu_report


def preflight(config):
    data = Path(config["dataset"])
    base = Path(config["model_path"])
    if not (data / "manifest.json").is_file():
        return "BLOCKED_DATA: no reviewed training dataset"
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    if config.get("dataset_policy") == "source-gm-research-v1":
        return "BLOCKED_DATA: source research corpus requires complete bilingual and meaning review"
    if config.get("dataset_policy") == "gemma-master-v1":
        from training.master_corpus import STATUS, verify

        try:
            verify(data)
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid verified Gemma master corpus"
        expected_status = STATUS
    elif config.get("dataset_policy") == "gemma-engine-pilot-v1":
        from training.gemma_examples import verify

        try:
            verify(data)
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid verified Gemma pilot"
        expected_status = "GEMMA_PILOT_READY"
    elif config.get("dataset_policy") == "fireball-augmented-v1":
        from training.fireball import verify

        try:
            verify(data)
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid FIREBALL augmented corpus"
        expected_status = "READY_FIREBALL_AUGMENTED"
    elif config.get("dataset_policy") == "synthetic-pilot-v1":
        from training.synthetic_corpus import verify

        try:
            verify(data)
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid synthetic pilot"
        expected_status = "PILOT_READY"
    elif config.get("dataset_policy") == "grounded-synthetic-v1":
        from training.grounded_validation import verify

        try:
            verify(data)
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid grounded synthetic corpus"
        expected_status = "READY_SYNTHETIC"
    else:
        expected_status = "READY"
    if manifest.get("status") != expected_status or manifest.get("sha256") != config.get(
        "dataset_sha256"
    ):
        return "BLOCKED_DATA: unapproved or changed dataset"
    if config.get("model_family") == "faun_mistral_nemo":
        hashes = manifest.get("file_sha256", {})
        for split in ("train", "val", "test"):
            path = data / (split + ".jsonl")
            if (
                not path.is_file()
                or hashes.get(split) != hashlib.sha256(path.read_bytes()).hexdigest()
            ):
                return "BLOCKED_DATA: actual split hashes missing or changed"
    if config.get("model_family") == "faun_mistral_nemo":
        from training.tokenize_dataset import load_splits

        try:
            _, splits = load_splits(config)
            cpu = bound_cpu_report(config)
            if cpu is not None and any(
                cpu["splits"][name].get("samples") != len(rows) for name, rows in splits.items()
            ):
                return "BLOCKED_DATA: CPU report sample counts differ"
        except (ValueError, OSError, KeyError, TypeError):
            return "BLOCKED_DATA: invalid samples, holdout separation or CPU report"
    if not config.get("revision") or not config.get("license") or not base.is_dir():
        return "BLOCKED_MODEL: local reviewed base model missing"
    from training.model_profiles import validate_local

    try:
        validate_local(config)
        initial_adapter(config)
    except (ValueError, OSError, KeyError) as error:
        return "BLOCKED_MODEL: " + type(error).__name__
    try:
        import torch

        if config.get("model_family") == "faun_mistral_nemo":
            from training.model_profiles import validate_faun_cuda

            try:
                validate_faun_cuda(torch)
            except ValueError as error:
                return str(error)
        if not torch.cuda.is_available():
            return "BLOCKED_HARDWARE: NVIDIA CUDA required for this QLoRA configuration"
        if config.get("precision", "bf16") == "bf16" and not torch.cuda.is_bf16_supported():
            return "BLOCKED_HARDWARE: configured BF16 is unsupported"
    except ImportError:
        return "BLOCKED_HARDWARE: separate training stack unavailable"
    return "READY"


def run_signature(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def initial_adapter(config):
    path = config.get("initial_adapter")
    if not path:
        return None
    if config.get("model_family") != "gemma4_unified":
        raise ValueError("Initial adapters are supported only by the Gemma profile")
    source = Path(path).resolve()
    if source == Path(config["output"]).resolve():
        raise ValueError("The output must be separate from the initial adapter")
    manifest = json.loads((source / "training-manifest.json").read_text(encoding="utf-8"))
    if manifest["smoke"] or manifest["model_revision"] != config["revision"]:
        raise ValueError("Initial adapter must come from a completed run of the same revision")
    if manifest["config"]["model_sha256"] != config["model_sha256"]:
        raise ValueError("Initial adapter belongs to different base weights")
    if (
        hashlib.sha256((source / "adapter_model.safetensors").read_bytes()).hexdigest()
        != (manifest["adapter_sha256"])
    ):
        raise ValueError("Initial adapter checksum differs")
    return source


def gemma_checkpoint_files(checkpoint):
    names = (
        "adapter_config.json",
        "adapter_model.safetensors",
        "optimizer.pt",
        "scheduler.pt",
        "rng_state.pth",
        "trainer_state.json",
    )
    hashes = {}
    for name in names:
        with (checkpoint / name).open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def validate_resume(config, checkpoint, *, smoke=None):
    output = Path(config["output"]).resolve()
    checkpoint = Path(checkpoint).resolve()
    if checkpoint.parent != output or not re.fullmatch(r"checkpoint-[0-9]+", checkpoint.name):
        raise ValueError("Checkpoint must belong to this run directory")
    provenance = json.loads((output / "run-provenance.json").read_text(encoding="utf-8"))
    state = json.loads((checkpoint / "trainer_state.json").read_text(encoding="utf-8"))
    if provenance.get("config_sha256") != run_signature(config) or state.get("global_step", 0) < 1:
        raise ValueError("Changed run configuration or checkpoint without actual steps")
    if smoke is not None and provenance.get("smoke") is not smoke:
        raise ValueError("Cannot change smoke/full mode when resuming")
    if config.get("model_family") == "gemma4_unified":
        sealed = json.loads((checkpoint / "complete.json").read_text(encoding="utf-8"))
        if sealed != {"step": state["global_step"], "sha256": gemma_checkpoint_files(checkpoint)}:
            raise ValueError("Gemma checkpoint failed its completeness check")
    return str(checkpoint)


def smoke_samples(rows):
    """Exercise the longest real sequence and a typical one without using test data."""
    ordered = sorted(rows, key=lambda row: len(row["input_ids"]))
    if not ordered:
        raise ValueError("Cannot smoke-test an empty split")
    return [ordered[-1]] if len(ordered) == 1 else [ordered[-1], ordered[(len(ordered) - 1) // 2]]


def validate_losses(logs):
    """Fail rather than hide a NaN/Inf training or evaluation loss in a paid run."""
    for key, value in logs.items():
        if "loss" in key and isinstance(value, (int, float)) and not math.isfinite(value):
            raise ValueError(
                "Non-finite loss; stop and inspect the run before spending more GPU time"
            )


def train(config, *, smoke=False, resume=None):
    status = preflight(config)
    if status != "READY":
        raise ValueError(status)
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        DataCollatorForSeq2Seq,
        Trainer,
        TrainingArguments,
    )

    from training.model_profiles import validate_lora_modules

    output = Path(config["output"])
    source_adapter = initial_adapter(config)
    if resume:
        resume = validate_resume(config, resume, smoke=smoke)
    elif output.exists():
        raise ValueError("Choose a new output run directory")
    tokenizer = AutoTokenizer.from_pretrained(
        config["model_path"], local_files_only=True, trust_remote_code=False
    )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    # All splits are validated and encoded before allocating any model weights.
    parts, token_report = encode_dataset(config, tokenizer)
    verify_cpu_report(config, token_report)
    if config.get("model_family") == "faun_mistral_nemo":
        from training.tokenize_dataset import PinnedFaunTokenizer

        _, backend_report = encode_dataset(
            config, PinnedFaunTokenizer(config["model_path"], config)
        )
        if backend_report["splits"] != token_report["splits"]:
            raise ValueError("BLOCKED_DATA: CPU backend and AutoTokenizer disagree")
    encoded = parts["train"]
    validation = parts["val"]
    if smoke:
        encoded = smoke_samples(encoded)
        validation = smoke_samples(validation)
    gemma = config.get("model_family") == "gemma4_unified"
    loader = AutoModelForCausalLM
    load_options = {}
    target_modules = config["target_modules"]
    if gemma:
        from transformers import Gemma4UnifiedForConditionalGeneration

        loader = Gemma4UnifiedForConditionalGeneration
        load_options["dtype"] = torch.bfloat16
        target_modules = (
            r"model\.language_model\.layers\.\d+\.self_attn\.(?:"
            + "|".join(re.escape(name) for name in target_modules)
            + ")"
        )
    model = loader.from_pretrained(
        config["model_path"],
        local_files_only=True,
        trust_remote_code=False,
        quantization_config=BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_use_double_quant=config.get("double_quant", False),
        ),
        device_map={"": 0},
        **load_options,
    )
    validate_lora_modules(model, config)
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=not gemma)
    if gemma:
        model.get_input_embeddings().to(torch.bfloat16)
    if config.get("gradient_checkpointing"):
        model.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False} if gemma else None
        )
        text_config = model.config.get_text_config() if gemma else model.config
        text_config.use_cache = False
    if source_adapter is not None:
        model = PeftModel.from_pretrained(model, source_adapter, is_trainable=True)
    else:
        model = get_peft_model(
            model,
            LoraConfig(
                r=config["lora_r"],
                lora_alpha=config["lora_alpha"],
                lora_dropout=config["lora_dropout"],
                target_modules=target_modules,
                task_type="CAUSAL_LM",
            ),
        )
    checkpoint_steps = 1 if smoke else config.get("save_steps", 25)
    args = TrainingArguments(
        output_dir=str(output),
        max_steps=2 if smoke else config.get("max_steps", -1),
        num_train_epochs=config["epochs"],
        per_device_train_batch_size=config["batch_size"],
        per_device_eval_batch_size=1,
        prediction_loss_only=True,
        logging_nan_inf_filter=False,
        gradient_accumulation_steps=1 if smoke else config["gradient_accumulation"],
        learning_rate=config["learning_rate"],
        optim=config.get("optimizer", "adamw_torch"),
        max_grad_norm=config.get("max_grad_norm", 1.0),
        weight_decay=config.get("weight_decay", 0.0),
        warmup_steps=config.get("warmup_steps", 0),
        lr_scheduler_type=config.get("lr_scheduler_type", "linear"),
        seed=config["seed"],
        bf16=True,
        report_to=[],
        save_strategy="steps",
        save_steps=checkpoint_steps,
        save_total_limit=2 if smoke else config.get("save_total_limit", 2),
        logging_steps=1,
        eval_strategy="steps" if smoke or gemma else "epoch",
        eval_steps=checkpoint_steps if smoke or gemma else None,
        load_best_model_at_end=gemma and not smoke,
        metric_for_best_model="eval_loss" if gemma and not smoke else None,
    )

    from transformers import EarlyStoppingCallback, TrainerCallback

    class FiniteLoss(TrainerCallback):
        def on_step_end(self, args, state, control, **kwargs):
            if gemma and not smoke and state.global_step == state.max_steps:
                control.should_evaluate = True
                control.should_save = True

        def on_log(self, args, state, control, logs=None, **kwargs):
            validate_losses(logs or {})

        def on_evaluate(self, args, state, control, metrics=None, **kwargs):
            validate_losses(metrics or {})

        def on_save(self, args, state, control, **kwargs):
            if gemma:
                checkpoint = output / f"checkpoint-{state.global_step}"
                seal = {"step": state.global_step, "sha256": gemma_checkpoint_files(checkpoint)}
                pending = checkpoint / "complete.json.tmp"
                pending.write_text(json.dumps(seal, indent=2), encoding="utf-8")
                pending.replace(checkpoint / "complete.json")

    callbacks = [FiniteLoss()]
    if gemma and not smoke:
        callbacks.append(
            EarlyStoppingCallback(early_stopping_patience=3, early_stopping_threshold=0.001)
        )
    trainer = Trainer(
        model=model,
        args=args,
        train_dataset=encoded,
        eval_dataset=validation,
        data_collator=DataCollatorForSeq2Seq(tokenizer, padding=True, label_pad_token_id=-100),
        callbacks=callbacks,
    )
    if not resume:
        output.mkdir(parents=True, exist_ok=True)
        (output / "run-provenance.json").write_text(
            json.dumps(
                {"config_sha256": run_signature(config), "training_started": True, "smoke": smoke}
            ),
            encoding="utf-8",
        )
    result = trainer.train(resume_from_checkpoint=resume)
    validate_losses(result.metrics)
    held_out = {}
    if gemma and not smoke and config.get("evaluate_holdout", True):
        for split in ("test", "ood"):
            with model.disable_adapter():
                base = trainer.evaluate(
                    eval_dataset=parts[split], metric_key_prefix=f"{split}_base"
                )
            adapted = trainer.evaluate(
                eval_dataset=parts[split], metric_key_prefix=f"{split}_adapter"
            )
            held_out[split] = {
                "examples": len(parts[split]),
                "base_loss": base[f"{split}_base_loss"],
                "adapter_loss": adapted[f"{split}_adapter_loss"],
            }
    model.save_pretrained(output, safe_serialization=True)
    tokenizer.save_pretrained(output)
    model.load_adapter(output, adapter_name="reload_check", is_trainable=False)
    model.delete_adapter("reload_check")
    adapter = output / "adapter_model.safetensors"
    manifest = {
        "config": config,
        "global_step": trainer.state.global_step,
        "metrics": result.metrics,
        "smoke": smoke,
        "adapter_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
        "approved_for_runtime": False,
        "adapter_reloaded": True,
        "checkpoint_reloaded": bool(resume),
        "resumed_from": resume,
        "model_revision": config["revision"],
        "best_checkpoint": trainer.state.best_model_checkpoint,
        "held_out_loss": held_out,
        "held_out_generation": {},
        "training_examples": len(encoded),
        "validation_examples": len(parts["val"]),
        "test_examples_used_for_training": 0,
        "dataset_policy": config.get("dataset_policy", "gm-sft-v1"),
        "tokenization": token_report,
        "max_vram_allocated_bytes": torch.cuda.max_memory_allocated(0),
        "max_vram_reserved_bytes": torch.cuda.max_memory_reserved(0),
        "hardware": {
            "gpu": torch.cuda.get_device_name(0),
            "vram_bytes": torch.cuda.get_device_properties(0).total_memory,
        },
    }
    report = output / "training-manifest.json"
    report.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if gemma and not smoke and config.get("semantic_eval"):
        if config.get("dataset_policy") == "gemma-master-v1":
            from training.evaluate_master import compare_adapter as compare
        else:
            from training.gemma_compare import compare

        options = (
            {"batch_size": config.get("generation_eval_batch_size", 1)}
            if config.get("dataset_policy") == "gemma-master-v1"
            else {}
        )
        manifest["held_out_generation"] = compare(
            model, tokenizer, Path(config["dataset"]), output, **options
        )
        pending = output / "training-manifest.json.tmp"
        pending.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        pending.replace(report)
    return manifest


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--smoke-test", action="store_true")
    p.add_argument("--resume-from-checkpoint", type=Path)
    a = p.parse_args()
    config = json.loads(a.config.read_text(encoding="utf-8"))
    print(
        json.dumps(
            {"status": preflight(config), "training_started": False}
            if a.dry_run
            else train(config, smoke=a.smoke_test, resume=a.resume_from_checkpoint),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
