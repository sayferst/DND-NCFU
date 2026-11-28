"""Compare held-out master responses on an OpenAI-compatible loopback server."""

import argparse
import hashlib
import json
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
            check_story_quality(
                reply, frame, row["player_message"], campaign={"receipt": row["engine_receipt"]}
            )
            checks["automatic_grounding"] = True
    except (ValueError, KeyError, TypeError) as error:
        checks["automatic_validation"] = False
        result["validation_reason"] = str(error)
    return result


def compare_adapter(model, tokenizer, dataset, output):
    """Evaluate base and adapter on the same NF4 model, after checkpoint selection."""
    import torch

    manifest, parts = verify(dataset)
    scores = {split: {name: Counter() for name in ("base", "adapter")} for split in ("test", "ood")}
    model.gradient_checkpointing_disable()
    model.eval()
    torch.cuda.empty_cache()
    with (output / "master-paired-generations.jsonl").open("x", encoding="utf-8") as stream:
        for split, results in scores.items():
            for row in parts[split]:
                inputs = tokenizer.apply_chat_template(
                    messages(row),
                    tokenize=True,
                    add_generation_prompt=True,
                    enable_thinking=False,
                    return_dict=True,
                    return_tensors="pt",
                ).to(model.device)
                prompt_length = inputs["input_ids"].shape[1]
                limit = 512 if row.get("task") == "catalog_creation" else 320
                sample = {
                    "id": row["sample_id"],
                    "topic": row["topic"],
                    "split": split,
                    "dataset_sha256": manifest["sha256"],
                }
                for mode in ("base", "adapter"):
                    start = perf_counter()
                    with model.disable_adapter() if mode == "base" else nullcontext():
                        with torch.inference_mode():
                            generated = model.generate(
                                **inputs, max_new_tokens=limit, do_sample=False, use_cache=True
                            )
                    tokens = generated[0, prompt_length:]
                    reply = tokenizer.decode(tokens, skip_special_tokens=True).strip()
                    measured = evaluate_case(
                        row,
                        {
                            "choices": [
                                {
                                    "message": {"content": reply},
                                    "finish_reason": "length" if len(tokens) == limit else "stop",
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
                        "seconds": round(perf_counter() - start, 2),
                    }
                stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
                stream.flush()
                print("pair", split, row["sample_id"], flush=True)
    return scores


def compare(dataset, model, port, output, splits):
    manifest, parts = verify(dataset)
    with output.open("x", encoding="utf-8") as stream:
        for split in splits:
            for row in parts[split]:
                prompt = messages(row)
                payload = {
                    "model": model,
                    "seed": 42,
                    "temperature": 0,
                    "max_tokens": 1150 if row.get("task") == "catalog_creation" else 700,
                    "messages": prompt,
                    "stream": False,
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
    parser.add_argument(
        "--splits", choices=("val", "test", "ood"), nargs="+", default=("test", "ood")
    )
    config = parser.parse_args()
    compare(config.dataset, config.model, config.port, config.output, config.splits)


if __name__ == "__main__":
    main()
