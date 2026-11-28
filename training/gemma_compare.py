"""Held-out generation checks against projected engine facts, after model selection."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from training.gemma_examples import independent_issue, messages, verify

NEGATIVE = re.compile(r"неудач|провал|не (?:удал|справ|смог|прой|прош)", re.IGNORECASE)
POSITIVE = re.compile(r"успех|удал|справ|прош|пройд", re.IGNORECASE)


def grade(row, answer):
    if not answer.strip():
        return "empty"
    if issue := independent_issue(dict(row, assistant_reply=answer)):
        return issue
    text = answer.casefold()
    player = row["player_message"]
    group = row["group_id"]
    if group.startswith("region-"):
        if player.startswith("Смотрю"):
            detail = player.partition("здесь ")[2].strip(".").split()[-1]
            return "pass" if detail[:5].casefold() in text else "missing_observation"
        return "pass"
    if group.startswith("check-"):
        confirmed = row["public_context"]["confirmed_result"]
        if NEGATIVE.search(confirmed):
            return "pass" if NEGATIVE.search(text) else "wrong_or_missing_check_outcome"
        if POSITIVE.search(confirmed):
            return (
                "pass"
                if POSITIVE.search(text) and not NEGATIVE.search(text)
                else ("wrong_or_missing_check_outcome")
            )
    return "manual_review"


def compare(model, tokenizer, dataset, output):
    import torch

    _, splits = verify(dataset)
    counts = {split: {mode: Counter() for mode in ("base", "adapter")} for split in ("test", "ood")}

    def respond(row):
        inputs = tokenizer.apply_chat_template(
            messages(row),
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=False,
            return_dict=True,
            return_tensors="pt",
        ).to(model.device)
        initial = inputs["input_ids"].shape[1]
        with torch.inference_mode():
            result = model.generate(**inputs, max_new_tokens=96, do_sample=False, use_cache=True)
        return tokenizer.decode(result[0, initial:], skip_special_tokens=True).strip()

    model.eval()
    with (output / "held-out-generations.jsonl").open("x", encoding="utf-8") as stream:
        for split in ("test", "ood"):
            for row in splits[split]:
                with model.disable_adapter():
                    base = respond(row)
                adapted = respond(row)
                grades = {"base": grade(row, base), "adapter": grade(row, adapted)}
                for mode, verdict in grades.items():
                    counts[split][mode][verdict] += 1
                entry = {
                    "split": split,
                    "sample_id": row["sample_id"],
                    "base": base,
                    "adapter": adapted,
                    "verdicts": grades,
                }
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                stream.flush()
    return counts


def runtime(dataset, model, output, limit):
    from rpg_vkr.model_runtime import LMStudioClient, ModelConfig, RuntimeFailure
    from rpg_vkr.model_runtime.lmstudio import build_payload, loaded_model_details, parse_completion

    _, splits = verify(dataset)
    client = LMStudioClient(ModelConfig(model=model, timeout=120))
    details = loaded_model_details(client._request("/api/v1/models"))
    if model not in details:
        raise ValueError("The selected LM Studio model must already be loaded")
    verdicts = {split: Counter() for split in ("test", "ood")}
    with output.open("x", encoding="utf-8") as stream:
        for split in verdicts:
            population = sorted(splits[split], key=lambda r: r["group_id"] + r["sample_id"])
            stride = max(1, len(population) // limit)
            for row in population[::stride][:limit]:
                payload = build_payload(
                    client.config, messages(row), max_tokens=384, temperature=0.0
                )
                if details[model].reasoning_off:
                    payload["reasoning_effort"] = "none"
                try:
                    result = parse_completion(client._request("/v1/chat/completions", payload))
                    answer = result.content or ""
                    verdict = grade(row, answer)
                except RuntimeFailure as error:
                    answer, verdict = "", error.code
                verdicts[split][verdict] += 1
                record = {
                    "split": split,
                    "model": model,
                    "sample_id": row["sample_id"],
                    "verdict": verdict,
                    "answer": answer,
                }
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
    return verdicts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=12)
    args = parser.parse_args()
    if not 1 <= args.limit <= 200:
        parser.error("--limit must be between 1 and 200")
    print(
        json.dumps(runtime(args.dataset, args.model, args.output, args.limit), ensure_ascii=False)
    )


if __name__ == "__main__":
    main()
