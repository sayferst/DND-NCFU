"""Summarize complete paired evidence without turning lexical checks into accuracy."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from training.master_corpus import verify


def summarize(dataset, run):
    manifest, parts = verify(dataset)
    training = json.loads((run / "training-manifest.json").read_text(encoding="utf-8"))
    if training["config"]["dataset_sha256"] != manifest["sha256"]:
        raise ValueError("Training used a different dataset")
    weights = run / "adapter_model.safetensors"
    if hashlib.sha256(weights.read_bytes()).hexdigest() != training["adapter_sha256"]:
        raise ValueError("Adapter checksum differs from training evidence")
    rows = [
        json.loads(line)
        for line in (run / "master-paired-generations.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    expected = {(split, row["sample_id"]): row for split in ("test", "ood") for row in parts[split]}
    actual = [(row["split"], row["id"]) for row in rows]
    if len(set(actual)) != len(actual) or set(actual) != set(expected):
        raise ValueError("Missing, repeated or unexpected paired generations")
    scores = {}
    for row in rows:
        if row["dataset_sha256"] != manifest["sha256"]:
            raise ValueError("Generation belongs to a different dataset")
        source = expected[row["split"], row["id"]]
        group = "engine" if source["engine_receipt"]["source"] == "engine_replay" else "authored"
        bucket = scores.setdefault(row["split"] + "/" + group, {})
        for mode in ("base", "adapter"):
            counters = bucket.setdefault(mode, {"examples": 0, "checks": {}})
            counters["examples"] += 1
            for key, passed in row[mode]["checks"].items():
                count = counters["checks"].setdefault(key, Counter())
                count["checked"] += 1
                count["passed"] += passed is True
    return {
        "dataset_sha256": manifest["sha256"],
        "adapter_sha256": training["adapter_sha256"],
        "paired_examples": len(rows),
        "answers": 2 * len(rows),
        "scores": scores,
        "held_out_loss": training["held_out_loss"],
        "limitations": [
            "Automatic checks do not establish literary quality or semantic accuracy.",
            "Parameterized engine cases share templates and are not independent stories.",
            "Previously inspected OOD is diagnostic, not fresh acceptance evidence.",
        ],
        "runtime_replacement_approved": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = summarize(args.dataset, args.run)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
