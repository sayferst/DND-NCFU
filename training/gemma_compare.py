"""Held-out generation checks against projected engine facts, after model selection."""

import json
import re
from collections import Counter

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
        place = row["public_context"]["location"].split()[0].casefold()[:5]
        if place not in text:
            return "wrong_or_missing_place"
        duration = re.match(r"Жду здесь (\d+) минут", player)
        if duration and duration[1] not in re.findall(r"\b\d+\b", text):
            return "wrong_or_missing_duration"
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
