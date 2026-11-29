"""Prepare reviewed corrections and fresh engine holdouts without training weights."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from training.master_corpus import POLICY, STATUS, messages, pack, validate, verify
from training.master_corpus_engine import world

PLACES = (
    "Базальтовая почта",
    "Грибная пристань",
    "Ивовый госпиталь",
    "Медовый тракт",
    "Костяная верфь",
    "Меловая переправа",
    "Ртутная библиотека",
    "Ржаная кузня",
    "Смоляная башня",
    "Крапивная баня",
    "Мраморная теплица",
    "Песчаная часовня",
    "Жемчужный карьер",
    "Кедровая плотина",
    "Пробковая мануфактура",
    "Слюдяная площадь",
    "Ситцевая крепость",
    "Фарфоровая станция",
    "Тростниковая лечебница",
    "Пеньковый рынок",
    "Клюквенная обитель",
    "Свинцовый мост",
    "Янтарная котельная",
    "Лиловая таможня",
)


def corrections():
    source = Path(__file__).with_name("master_corrections.jsonl")
    for line in source.read_text(encoding="utf-8").splitlines():
        key, topic, scene, player, outcome, good, bad, reason = json.loads(line)
        yield {
            "schema_version": POLICY,
            "sample_id": "revision-" + key,
            "group_id": "revision-" + key,
            "split": "train",
            "topic": topic,
            "length_hint": "Законченное описание текущего результата, без повторов",
            "approval_status": "authored_reference",
            "public_context": {"location": "Текущая сцена", "scene": scene},
            "player_message": player,
            "engine_receipt": {"source": "authored_fixture", "summary": outcome},
            "assistant_reply": good,
            "rejected_reply": bad,
            "correction_reason": reason,
            "review_scope": "authored target, diagnostic annotation; no independent human rating",
        }


def holdouts(places=PLACES, *, label_offset=101):
    from rpg_vkr.domain.receipts import receipt
    from rpg_vkr.narrative.context import build_frame
    from rpg_vkr.narrative.master import campaign_context
    from rpg_vkr.narrative.presentation import present_turn

    for index, place in enumerate(places):
        for case, (seed, operation, args) in enumerate(
            (
                (12, "unlock", {"target": "chest"}),
                (31, "unlock", {"target": "chest"}),
                (12, "sneak", {"destination": "destination"}),
                (31, "sneak", {"destination": "destination"}),
            )
        ):
            number = index + label_offset
            box, exit_name = f"Футляр с клеймом {number}", f"Проход за {place.lower()}"
            session = world(seed, place, exit_name, box, "Дежурный")
            player = (
                f"Проверяю замок футляра с клеймом {number}, пытаюсь открыть."
                if operation == "unlock"
                else f"Стараюсь пройти незамеченным в {exit_name.lower()}."
            )
            turn = session.perform_gameplay(operation, args, f"holdout-{case}", action=player)
            record = receipt(session)
            success = record["steps"][0]["status"] == "completed"
            assert success == (seed == 12)
            if operation == "unlock":
                answer = (
                    f"Замок футляра с клеймом {number} открылся. Крышку ещё не поднимали."
                    if success
                    else f"Футляр с клеймом {number} остаётся запертым."
                )
            else:
                answer = (
                    f"Вы незаметно проходите дальше. Теперь вокруг вас {exit_name.lower()}."
                    if success
                    else f"Шум выдаёт вашу попытку. Вы по-прежнему здесь: {place}."
                )
            yield {
                "schema_version": POLICY,
                "sample_id": f"fresh-{index:02}-{case}",
                "group_id": f"fresh-{index:02}",
                "split": "test",
                "topic": operation,
                "length_hint": "Два-три предложения, никаких формул кубика",
                "approval_status": "authored_reference",
                "public_context": {
                    "location": session.current_place_name,
                    "scene": build_frame(session).scene,
                },
                "engine_frame": build_frame(session).to_dict(),
                "engine_campaign": campaign_context(session, query=player),
                "player_message": player,
                "engine_receipt": {
                    **record,
                    "source": "engine_replay",
                    "public_summary": present_turn(turn).story,
                },
                "assistant_reply": answer,
                "expectation": {
                    "operation": operation,
                    "succeeded": success,
                    "place": session.current_place_name,
                },
            }


def broad_holdouts():
    source = Path(__file__).with_name("master_revision_holdouts.jsonl")
    for line in source.read_text(encoding="utf-8").splitlines():
        key, topic, scene, player, outcome, answer, required, forbidden = json.loads(line)
        yield {
            "schema_version": POLICY,
            "sample_id": "broad-" + key,
            "group_id": "broad-" + key,
            "split": "test",
            "topic": topic,
            "approval_status": "authored_reference",
            "length_hint": "Два-три предложения",
            "public_context": {"location": "Текущая сцена", "scene": scene},
            "player_message": player,
            "assistant_reply": answer,
            "engine_receipt": {"source": "authored_fixture", "summary": outcome},
            "diagnostics": {"scenario": {"require": required, "forbid": forbidden}},
            "review_scope": "authored scenario; automatic rubric needs semantic review",
        }


def build(source, target):
    old_manifest, parts = verify(source)
    old = [row for rows in parts.values() for row in rows]
    parts["train"] += list(corrections())
    fresh = [*broad_holdouts(), *holdouts()]
    # Prior test cases stay available as diagnostics outside the locked new holdout.
    previous_test = parts["test"]
    parts["test"] = fresh
    old_groups = {row["group_id"] for row in old}
    old_inputs = {row["player_message"].casefold() for row in old}
    assert not {row["group_id"] for row in fresh} & old_groups
    assert not {row["player_message"].casefold() for row in fresh} & old_inputs
    train_inputs = {row["player_message"].casefold() for row in parts["train"]}
    assert not {row["player_message"].casefold() for row in fresh} & train_inputs
    for row in parts["train"]:
        row["prompt_revision"] = hashlib.sha256(messages(row)[0]["content"].encode()).hexdigest()
    validate(parts)
    assert len(parts["test"]) > len(parts["train"])
    target.mkdir(parents=True, exist_ok=False)
    hashes = {}
    for split, rows in parts.items():
        raw = "".join(pack(row) + "\n" for row in rows).encode()
        (target / f"{split}.jsonl").write_bytes(raw)
        hashes[split] = hashlib.sha256(raw).hexdigest()
    (target / "previous-test-diagnostics.jsonl").write_text(
        "".join(pack(row) + "\n" for row in previous_test), encoding="utf-8"
    )
    manifest = {
        "status": STATUS,
        "dataset_policy": POLICY,
        "sha256": hashlib.sha256(pack(hashes).encode()).hexdigest(),
        "file_sha256": hashes,
        "counts": {split: len(rows) for split, rows in parts.items()},
        "source_dataset_sha256": old_manifest["sha256"],
        "owner_approved_examples": 0,
        "topics": {
            split: dict(Counter(row["topic"] for row in rows)) for split, rows in parts.items()
        },
        "test_families": len({row["group_id"] for row in fresh}),
        "test_design": (
            "32 authored broad scenarios plus 24 parameterized worlds with four outcomes each"
        ),
        "test_scope": "broad narrative diagnostics and lock/stealth engine integration",
        "rejected_replies_are_training_targets": False,
        "training_started": False,
        "authored_reference_examples": 32,
        "engine_holdout_examples": 96,
        "independent_human_reviewed_examples": 0,
    }
    (target / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    verify(target)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(pack(build(args.source, args.output)))


if __name__ == "__main__":
    main()
