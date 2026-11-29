"""Prepare a corrected retry without fitting weights or exposing its fresh tests."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from training.master_corpus import POLICY, STATUS, pack, validate, verify
from training.master_revision import PLACES, holdouts
from training.reliable_master import capture


def build(original, corrected, revision, output, reports):
    origin, initial = verify(original)
    fixed, clean = verify(corrected)
    _, previous = verify(revision)
    train = [*deepcopy(clean["train"]), *deepcopy(clean["val"])]
    train += deepcopy(initial["test"][:16])
    for row in train:
        row["split"] = "train"
        row["retired_source_sha256"] = origin["sha256"]
    old_broad = [r for r in previous["test"] if r["sample_id"].startswith("broad-")][16:]
    catalog_val = [r for r in clean["ood"] if r.get("task") == "catalog_creation"]
    if len(old_broad) != 16 or len(catalog_val) != 4:
        raise ValueError("Expected the pinned V8 broad scenes and four catalog validation cases")
    validation = deepcopy(old_broad + catalog_val)
    for row in validation:
        row["split"] = "val"
    ood = deepcopy([r for r in clean["ood"] if r.get("task") != "catalog_creation"])
    extra = list(
        holdouts(tuple("Дополнительный сектор «" + p + "»" for p in PLACES[:12]), label_offset=1201)
    )
    for row in extra:
        row["sample_id"] = "retry-extra-" + row["sample_id"]
        row["group_id"] = "retry-extra-" + row["group_id"]
    parts = {"train": train, "val": validation, "test": deepcopy(clean["test"]) + extra, "ood": ood}
    for split, rows in parts.items():
        parts[split] = [capture(row) for row in rows]
    negative_sources = {
        "initial": reports / "full-v9-responses-source.jsonl",
        "full": reports / "ncfu-gemma-master-v9-val-v3.jsonl",
        "scaled": reports / "ncfu-gemma-master-v9-s035-val-v3.jsonl",
    }
    negatives = {}
    for name, path in negative_sources.items():
        if path.exists():
            negatives[name] = {
                row["id"]: row
                for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())
            }
    reasons = {
        "reliable-hazel-loan": ("initial", "No answer about temporary ownership"),
        "reliable-lime-signet": ("initial", "Invented workshop name"),
        "reliable-ash-minute": ("initial", "Invented movement and speaker"),
        "balcony-a": ("full", "Changed the confirmed set of listeners"),
        "pottery-accord-a": ("full", "Invented exact quantities in an offer"),
        "engine-workshop-1": ("full", "Invented opening and inspected contents after unlock only"),
        "tin-brooch": ("scaled", "Leaked inventory and HP MP ST counters into narration"),
    }
    for row in parts["train"]:
        if row["sample_id"] not in reasons:
            continue
        name, reason = reasons[row["sample_id"]]
        evidence = negatives.get(name, {}).get(row["sample_id"])
        if not evidence:
            raise ValueError("Missing actual failed response: " + row["sample_id"])
        row["rejected_reply"] = (
            evidence["adapter"]["text"] if name == "initial" else evidence["text"]
        )
        row["correction_reason"] = reason
        row["review_scope"] = "Codex nonblind correction; no independent human review"
    validate(parts)
    assert len(parts["test"]) > len(parts["train"])
    output.mkdir(parents=True, exist_ok=False)
    hashes = {}
    for split, rows in parts.items():
        raw = "".join(pack(row) + "\n" for row in rows).encode()
        (output / f"{split}.jsonl").write_bytes(raw)
        hashes[split] = hashlib.sha256(raw).hexdigest()
    manifest = {
        "status": STATUS,
        "dataset_policy": POLICY,
        "counts": {key: len(rows) for key, rows in parts.items()},
        "file_sha256": hashes,
        "sha256": hashlib.sha256(pack(hashes).encode()).hexdigest(),
        "initial_source_sha256": origin["sha256"],
        "corrected_source_sha256": fixed["sha256"],
        "retired_test_examples": 16,
        "retired_validation_examples": 20,
        "test_scope": "20 still-unseen authored scenes and 144 parameterized engine cases",
        "independent_human_reviews": 0,
        "training_started": False,
        "review": "Prepared corrected data, not evidence of improved model weights",
    }
    (output / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    return verify(output)[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("original", "corrected", "revision", "output", "reports"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(pack(build(args.original, args.corrected, args.revision, args.output, args.reports)))


if __name__ == "__main__":
    main()
