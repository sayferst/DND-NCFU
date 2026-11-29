"""Capture production writer messages for training and a newly held-out test set."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from rpg_vkr.narrative.context import NarrativeFrame
from rpg_vkr.narrative.story import story_payload
from training.master_corpus import POLICY, STATUS, pack, validate, verify
from training.master_revision import PLACES, holdouts


def capture(row):
    if row.get("task") == "catalog_creation":
        return row
    scene = row["public_context"]
    outcome = row["engine_receipt"]
    summary = outcome.get("public_summary", outcome["summary"])
    frame = NarrativeFrame(
        1, "Герой", scene["location"], scene["scene"], "здоров", "", "", (), summary, ()
    )
    if "engine_frame" in row:
        frame = NarrativeFrame(**row["engine_frame"])
    campaign = {"receipt": outcome} if outcome.get("committed") else {}
    if "engine_campaign" in row:
        campaign = row["engine_campaign"]
    payload = story_payload(
        frame, "gemma-4-12b-it-qat", row["player_message"], campaign=campaign, confirmed=True
    )
    row["runtime_messages"] = payload["messages"]
    row["prompt_revision"] = hashlib.sha256(payload["messages"][0]["content"].encode()).hexdigest()
    row["runtime_frame"] = frame.to_dict()
    row["runtime_campaign"] = campaign
    return row


def fresh_stories(source=None):
    source = source or Path(__file__).with_name("reliable_holdouts.jsonl")
    for line in source.read_text(encoding="utf-8").splitlines():
        key, topic, scene, player, summary, answer, required, forbidden = json.loads(line)
        yield {
            "schema_version": POLICY,
            "sample_id": "reliable-" + key,
            "group_id": "reliable-" + key,
            "split": "test",
            "topic": topic,
            "length_hint": "Два-три предложения",
            "approval_status": "authored_reference",
            "public_context": {"location": "Текущая сцена", "scene": scene},
            "engine_receipt": {"source": "authored_fixture", "summary": summary},
            "player_message": player,
            "assistant_reply": answer,
            "diagnostics": {"scenario": {"require": required, "forbid": forbidden}},
        }


def build(source, output):
    old_manifest, old = verify(source)
    parts = {key: deepcopy(old[key]) for key in ("train", "val", "ood")}
    # These cases have been inspected and retired from the new holdout.
    selected = [row for row in old["test"] if row["sample_id"].startswith("broad-")][:16]
    for row in selected:
        row = deepcopy(row)
        row["split"] = "train"
        row["retired_test_origin"] = old_manifest["sha256"]
        parts["train"].append(row)
    generated = list(
        holdouts(tuple("Новый район «" + place + "»" for place in PLACES), label_offset=501)
    )
    for row in generated:
        row["sample_id"] = "reliable-" + row["sample_id"]
        row["group_id"] = "reliable-" + row["group_id"]
    parts["test"] = [*fresh_stories(), *generated]
    old_ids = {row["group_id"] for rows in old.values() for row in rows}
    old_inputs = {row["player_message"].casefold() for rows in old.values() for row in rows}
    assert not old_ids & {row["group_id"] for row in parts["test"]}
    assert not old_inputs & {row["player_message"].casefold() for row in parts["test"]}
    for key, rows in parts.items():
        parts[key] = [capture(row) for row in rows]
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
        "source_sha256": old_manifest["sha256"],
        "retired_holdout_examples": len(selected),
        "provenance": "production story_payload snapshots, authored facts and real engine receipts",
        "test_scope": "16 new broad scenes, 96 parameterized lock and stealth cases",
        "owner_approved_examples": 0,
        "independent_human_reviews": 0,
        "training_started": False,
    }
    (output / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    verify(output)
    return manifest


def deployment(source, output):
    from training.master_corpus_engine import accessories, examples

    origin, old = verify(source)
    corrected = {row["sample_id"]: row for row in (*examples(POLICY), *accessories(POLICY))}
    parts = {
        key: [capture(deepcopy(corrected.get(row["sample_id"], row))) for row in old[key]]
        for key in ("train", "val", "ood")
    }
    broad = list(fresh_stories(Path(__file__).with_name("deployment_holdouts.jsonl")))
    engine = list(
        holdouts(tuple("Проверочный округ «" + p + "»" for p in PLACES), label_offset=901)
    )
    for row in (*broad, *engine):
        row["sample_id"] = "deployment-" + row["sample_id"]
        row["group_id"] = "deployment-" + row["group_id"]
    parts["test"] = [capture(row) for row in (*broad, *engine)]
    assert not {row["player_message"] for row in parts["test"]} & {
        row["player_message"] for rows in old.values() for row in rows
    }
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
        "source_sha256": origin["sha256"],
        "purpose": "Fresh serving acceptance after calibration on val only; never train",
        "test_scope": "20 new authored scenes and 96 parameterized engine cases",
        "independent_human_reviews": 0,
    }
    (output / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    return verify(output)[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--deployment", action="store_true")
    args = parser.parse_args()
    print(pack((deployment if args.deployment else build)(args.source, args.output)))


if __name__ == "__main__":
    main()
