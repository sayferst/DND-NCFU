"""Compare held-out master responses on an OpenAI-compatible loopback server."""

import argparse
import hashlib
import json
import re
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from time import perf_counter
from urllib.request import Request, urlopen

from rpg_vkr.narrative.context import NarrativeFrame
from rpg_vkr.narrative.story import validate_story_text
from rpg_vkr.narrative.story_quality import check_story_quality
from training.master_corpus import messages, verify
from training.master_corpus_registration import validate_reply


def canonical_messages(items):
    """Ignore only object key ordering when comparing saved and reconstructed briefs."""
    result = []
    for item in items:
        lines = []
        for line in item["content"].splitlines():
            for offset, char in enumerate(line):
                if char not in "{[":
                    continue
                try:
                    data = json.loads(line[offset:])
                except ValueError:
                    continue
                line = line[:offset] + json.dumps(data, ensure_ascii=False, sort_keys=True)
                break
            lines.append(line)
        result.append({**item, "content": "\n".join(lines)})
    return result


def evaluate_case(row, response):
    choice = response["choices"][0]
    reply = choice["message"]["content"] or ""
    result = {"text": reply, "finish_reason": choice.get("finish_reason"), "checks": {}}
    checks = result["checks"]
    checks["complete"] = result["finish_reason"] == "stop" and bool(reply.strip())
    try:
        if row.get("task") == "catalog_creation":
            _, types, _ = validate_reply(reply, row["public_context"]["current"])
            _, expected, _ = validate_reply(
                row["assistant_reply"], row["public_context"]["current"]
            )
            checks["format"] = True
            checks["category"] = (types[0].kind, types[0].categories) == (
                expected[0].kind,
                expected[0].categories,
            )
            checks["name"] = expected[0].name.casefold() in types[0].name.casefold()
        else:
            validate_story_text(reply, confirmed=True)
            checks["format"] = True
            scene = row["public_context"]
            frame = NarrativeFrame(
                1, "Игрок", scene["location"], scene["scene"], "", "", "", (), "", ()
            )
            if "runtime_frame" in row:
                frame = NarrativeFrame(**row["runtime_frame"])
            check_story_quality(
                reply,
                frame,
                row["player_message"],
                campaign=row.get("runtime_campaign", {"receipt": row["engine_receipt"]}),
            )
            checks["automatic_grounding"] = True
    except (ValueError, KeyError, TypeError) as error:
        checks["automatic_validation"] = False
        result["validation_reason"] = str(error)
    for axis, rule in row.get("diagnostics", {}).items():
        checks[axis] = all(
            re.search(pattern, reply, re.I) for pattern in rule.get("require", ())
        ) and not any(re.search(pattern, reply, re.I) for pattern in rule.get("forbid", ()))
    return result


def compare_adapter(model, tokenizer, dataset, output, *, batch_size=1):
    """Evaluate base and adapter on the same NF4 model, after checkpoint selection."""
    manifest, parts = verify(dataset)
    return compare_pairs(
        model,
        tokenizer,
        {split: parts[split] for split in ("test", "ood")},
        output / "master-paired-generations.jsonl",
        manifest["sha256"],
        batch_size=batch_size,
    )


def compare_pairs(model, tokenizer, parts, output, dataset_sha256, *, batch_size=1):
    import torch

    scores = {split: {name: Counter() for name in ("base", "adapter")} for split in parts}
    model.gradient_checkpointing_disable()
    model.eval()
    torch.cuda.empty_cache()
    tokenizer.padding_side = "left"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    eos = model.generation_config.eos_token_id
    eos_ids = set(eos if isinstance(eos, list) else [eos])
    with output.open("x", encoding="utf-8") as stream:
        for split, results in scores.items():
            for offset in range(0, len(parts[split]), batch_size):
                batch = parts[split][offset : offset + batch_size]
                inputs = tokenizer.apply_chat_template(
                    [messages(row) for row in batch],
                    tokenize=True,
                    add_generation_prompt=True,
                    enable_thinking=False,
                    padding=True,
                    return_dict=True,
                    return_tensors="pt",
                ).to(model.device)
                prompt_length = inputs["input_ids"].shape[1]
                limit = 512 if any(row.get("task") == "catalog_creation" for row in batch) else 320
                samples = [
                    {
                        "id": row["sample_id"],
                        "topic": row["topic"],
                        "split": split,
                        "dataset_sha256": dataset_sha256,
                    }
                    for row in batch
                ]
                for mode in ("base", "adapter"):
                    start = perf_counter()
                    with model.disable_adapter() if mode == "base" else nullcontext():
                        with torch.inference_mode():
                            generated = model.generate(
                                **inputs, max_new_tokens=limit, do_sample=False, use_cache=True
                            )
                    elapsed = round(perf_counter() - start, 2)
                    for row, sample, tail in zip(
                        batch, samples, generated[:, prompt_length:].tolist(), strict=True
                    ):
                        stop = next((i for i, token in enumerate(tail) if token in eos_ids), None)
                        tokens = tail[:stop] if stop is not None else tail
                        reply = tokenizer.decode(tokens, skip_special_tokens=True).strip()
                        measured = evaluate_case(
                            row,
                            {
                                "choices": [
                                    {
                                        "message": {"content": reply},
                                        "finish_reason": "stop" if stop is not None else "length",
                                    }
                                ]
                            },
                        )
                        results[mode].update(
                            key for key, passed in measured["checks"].items() if passed
                        )
                        sample[mode] = {
                            **measured,
                            "tokens": len(tokens),
                            "batch_seconds": elapsed,
                            "batch_size": len(batch),
                        }
                for sample in samples:
                    stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
                stream.flush()
                print("pairs", split, ", ".join(sample["id"] for sample in samples), flush=True)
    return scores


def compare(
    dataset,
    model,
    port,
    output,
    splits,
    *,
    authored_only=False,
    max_tokens=None,
    reasoning=None,
    temperature=0.0,
    seed=42,
    runtime_budget=False,
):
    manifest, parts = verify(dataset)
    with output.open("x", encoding="utf-8") as stream:
        for split in splits:
            for row in parts[split]:
                if authored_only and row["engine_receipt"]["source"] != "authored_fixture":
                    continue
                prompt = messages(row)
                limit = 1150 if row.get("task") == "catalog_creation" else 700
                if runtime_budget and "runtime_frame" in row:
                    from rpg_vkr.narrative.story import story_payload

                    captured = story_payload(
                        NarrativeFrame(**row["runtime_frame"]),
                        model,
                        row["player_message"],
                        campaign=row["runtime_campaign"],
                        confirmed=True,
                    )
                    if canonical_messages(captured["messages"]) != canonical_messages(prompt):
                        raise ValueError("Current runtime prompt differs from the frozen request")
                    limit = captured["options"]["num_predict"]
                payload = {
                    "model": model,
                    "seed": seed,
                    "temperature": temperature,
                    "max_tokens": max_tokens or limit,
                    "messages": prompt,
                    "stream": False,
                }
                if reasoning is not None:
                    payload["reasoning_effort"] = reasoning
                if runtime_budget and row.get("task") == "catalog_creation":
                    from rpg_vkr.narrative.catalog_protocol import creation_schema

                    payload["max_tokens"] = max_tokens or 1300
                    payload["temperature"] = 0.25
                    payload["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "catalog_creation",
                            "schema": creation_schema(row["public_context"]["current"]),
                        },
                    }
                request = Request(
                    f"http://127.0.0.1:{port}/v1/chat/completions",
                    data=json.dumps(payload, ensure_ascii=False).encode(),
                    headers={"Content-Type": "application/json"},
                )
                start = perf_counter()
                with urlopen(request, timeout=150) as remote:
                    response = json.load(remote)
                record = evaluate_case(row, response)
                record.update(
                    id=row["sample_id"],
                    split=split,
                    topic=row["topic"],
                    dataset_sha256=manifest["sha256"],
                    model=model,
                    prompt_sha256=hashlib.sha256(request.data).hexdigest(),
                    seconds=round(perf_counter() - start, 3),
                    usage=response.get("usage"),
                )
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                print(row["sample_id"], record["checks"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=1234)
    parser.add_argument("--authored-only", action="store_true")
    parser.add_argument("--max-tokens", type=int, choices=range(1, 4097), metavar="N")
    parser.add_argument("--reasoning-effort", choices=("none", "low", "medium", "high"))
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--runtime-budget", action="store_true")
    parser.add_argument(
        "--splits", choices=("val", "test", "ood"), nargs="+", default=("test", "ood")
    )
    config = parser.parse_args()
    compare(
        config.dataset,
        config.model,
        config.port,
        config.output,
        config.splits,
        authored_only=config.authored_only,
        max_tokens=config.max_tokens,
        reasoning=config.reasoning_effort,
        temperature=config.temperature,
        seed=config.seed,
        runtime_budget=config.runtime_budget,
    )


if __name__ == "__main__":
    main()
