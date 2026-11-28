"""Build the hand-written Gemma master corpus without loading model weights."""

import argparse
import hashlib
import json
from pathlib import Path

from rpg_vkr.narrative.story import validate_story_text
from rpg_vkr.narrative.story_prompt import STORY_CONTRACT

POLICY = "gemma-master-v1"
STATUS = "GEMMA_MASTER_DATA_READY"
PARTS = ("train", "val", "test", "ood")
SOURCE = Path(__file__).with_name("master_corpus_cases.jsonl")
WORLD_SOURCE = Path(__file__).with_name("master_corpus_world_cases.jsonl")


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def messages(row):
    scene = row["public_context"]
    if row.get("task") == "catalog_creation":
        if "runtime_messages" in row:
            return row["runtime_messages"]
        from rpg_vkr.narrative.catalog_protocol import creation_messages

        return creation_messages(scene, row["player_message"])
    outcome = row["engine_receipt"]
    return [
        {"role": "system", "content": STORY_CONTRACT + "\nРасскажи один законченный фрагмент."},
        {
            "role": "user",
            "content": "\n".join(
                (
                    "Место: " + scene["location"],
                    "Видимые обстоятельства: " + scene["scene"],
                    "Игрок написал: " + json.dumps(row["player_message"], ensure_ascii=False),
                    "Известный исход: " + outcome.get("public_summary", outcome["summary"]),
                    "Подробность: " + row["length_hint"],
                )
            ),
        },
    ]


def validate(splits):
    ids, groups, targets = set(), {}, set()
    for split, rows in splits.items():
        if not rows:
            raise ValueError(f"Empty split: {split}")
        for row in rows:
            key = row["sample_id"]
            normalized = " ".join(row["assistant_reply"].casefold().split())
            outcome = row["engine_receipt"]
            source = outcome["source"]
            if (
                row["split"] != split
                or row["schema_version"] != POLICY
                or row["approval_status"] != "authored_reference"
                or key in ids
                or groups.setdefault(row["group_id"], split) != split
                or normalized in targets
                or source not in {"authored_fixture", "engine_replay"}
                or source == "engine_replay"
                and (outcome["committed"] is not True or not outcome["public_summary"])
            ):
                raise ValueError(f"Invalid split or provenance: {key}")
            if row.get("task") == "catalog_creation":
                from training.master_corpus_registration import validate_reply

                validate_reply(row["assistant_reply"], row["public_context"]["current"])
            else:
                validate_story_text(row["assistant_reply"], confirmed=True)
            if any(not message["content"] for message in messages(row)):
                raise ValueError(f"Missing prompt: {key}")
            ids.add(key)
            targets.add(normalized)


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    hashes, counts, rows = {}, {}, {}
    for part in PARTS:
        raw = (root / f"{part}.jsonl").read_bytes()
        hashes[part] = sha256(raw)
        rows[part] = [json.loads(line) for line in raw.splitlines()]
        counts[part] = len(rows[part])
    if (
        manifest["status"] != STATUS
        or manifest["dataset_policy"] != POLICY
        or hashes != manifest["file_sha256"]
        or counts != manifest["counts"]
        or sha256(pack(hashes).encode()) != manifest["sha256"]
    ):
        raise ValueError("Master corpus manifest differs from actual split files")
    validate(rows)
    return manifest, rows


def build(root):
    from training.master_corpus_engine import accessories, examples
    from training.master_corpus_registration import examples as registration_examples

    root.mkdir(parents=True, exist_ok=False)
    splits = {name: [] for name in PARTS}
    for line in [
        *SOURCE.read_text(encoding="utf-8").splitlines(),
        *WORLD_SOURCE.read_text(encoding="utf-8").splitlines(),
    ]:
        split, group, case, topic, length, place, scene, player, outcome, answer = json.loads(line)
        splits[split].append(
            {
                "schema_version": POLICY,
                "sample_id": group + "-" + case,
                "group_id": group,
                "split": split,
                "topic": topic,
                "length_hint": length,
                "approval_status": "authored_reference",
                "public_context": {"location": place, "scene": scene},
                "player_message": player,
                "engine_receipt": {"source": "authored_fixture", "summary": outcome},
                "assistant_reply": answer,
            }
        )
    for row in (*examples(POLICY), *registration_examples(POLICY), *accessories(POLICY)):
        splits[row["split"]].append(row)
    prompt_revision = sha256(STORY_CONTRACT.encode())
    for rows in splits.values():
        for row in rows:
            if row.get("task") == "catalog_creation":
                row["runtime_messages"] = messages(row)
            row["prompt_revision"] = sha256(messages(row)[0]["content"].encode())
            row["rules_profile"] = (
                "unified-catalog-revision-3"
                if row["engine_receipt"]["source"] == "engine_replay"
                else "authored-scene"
            )
    validate(splits)
    hashes = {}
    for split, rows in splits.items():
        raw = "".join(pack(row) + "\n" for row in rows).encode()
        (root / f"{split}.jsonl").write_bytes(raw)
        hashes[split] = sha256(raw)
    manifest = {
        "status": STATUS,
        "dataset_policy": POLICY,
        "counts": {name: len(rows) for name, rows in splits.items()},
        "file_sha256": hashes,
        "sha256": sha256(pack(hashes).encode()),
        "provenance": "original authored Russian references; fictional scenarios",
        "owner_approved_examples": 0,
        "prompt_revision": prompt_revision,
        "engine_replay_examples": sum(
            row["engine_receipt"]["source"] == "engine_replay"
            for rows in splits.values()
            for row in rows
        ),
        "catalog_creation_examples": {
            split: sum(row.get("task") == "catalog_creation" for row in rows)
            for split, rows in splits.items()
        },
    }
    (root / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    return verify(root)[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    print(pack(verify(args.output)[0] if args.verify else build(args.output)))


if __name__ == "__main__":
    main()
