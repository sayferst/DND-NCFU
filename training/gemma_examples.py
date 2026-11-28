"""Collect checked Gemma narration from isolated, reproducible engine scenarios."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from rpg_vkr.domain.receipts import receipt
from rpg_vkr.domain.unified import DC
from rpg_vkr.narrative.context import build_frame
from training.game_benchmark import CASES, execute_case, narrate, scenario

MODEL = "gemma-4-12b-it-qat"
ENDPOINT = "http://127.0.0.1:1234/v1"
SYSTEM = (
    "Ты литературный редактор журнала DND-NCFU. Передай на русском один подтверждённый "
    "игровой ход в одном или двух предложениях. Для перемещения назови подтверждённое место "
    "прибытия. Для ожидания сохрани подтверждённую длительность и место. Для осмотра выбери "
    "доступную деталь из описания. Для проверки сохрани фактический исход. Не дополняй "
    "сцену воображаемыми фактами, погодой, существами, строениями или действиями героя. "
    "Не переписывай поля интерфейса, инвентарь или характеристики, если они не связаны с ходом. "
    "Верни только текст для игрока."
)
CONNECTED = (
    ("travel", {"destination": "road"}, "Иду по дороге к шахте"),
    ("look", {}, "Осматриваю дорогу"),
    ("wait", {"minutes": 15}, "На дороге жду четверть часа"),
    ("travel", {"destination": "camp"}, "Возвращаюсь к костру в лагерь"),
    ("wait", {"minutes": 30}, "Остаюсь у лагерного костра полчаса"),
    ("travel", {"destination": "brook"}, "Иду к ручью"),
    ("look", {}, "Осматриваю мелководье"),
    ("wait", {"minutes": 5}, "Жду пять минут возле ручья"),
    ("travel", {"destination": "camp"}, "Возвращаюсь от ручья в лагерь"),
    ("travel", {"destination": "ridge"}, "Поднимаюсь к каменной гряде"),
    ("look", {}, "Осматриваю каменный склон"),
    ("travel", {"destination": "camp"}, "Спускаюсь с гряды к лагерю"),
)
EXTRA_PLACES = (
    {
        "id": "brook",
        "name": "Ручей у лагеря",
        "parent": "camp",
        "description": "На мелководье видны плоские камни и осока. Вода бежит вдоль берега.",
    },
    {
        "id": "ridge",
        "name": "Каменная гряда",
        "parent": "camp",
        "description": "У тропы серые плиты и мох. Между камней тесный проход.",
    },
)
SPLITS = {
    "armour_repair": "val",
    "coins_no_magic": "val",
    "spear": "test",
    "glove": "test",
    "food": "ood",
}
POLICY = "gemma-engine-pilot-v1"
PARTS = ("train", "val", "test", "ood")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def messages(row):
    return [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": json.dumps(
                {key: row[key] for key in ("public_context", "player_message", "engine_receipt")},
                ensure_ascii=False,
            ),
        },
    ]


def collect(root, connected, rounds, checks):
    from rpg_vkr.narrative.ollama import OllamaClient

    class CollectionClient(OllamaClient):
        def _send_http(self, url, kind, payload, *, remaining_ms=None):
            if (
                isinstance(payload, dict)
                and payload.get("model") == MODEL
                and "max_tokens" in payload
            ):
                payload = dict(
                    payload, max_tokens=min(payload["max_tokens"], 1200), reasoning_effort="none"
                )
                payload["messages"] = self.examples_messages
            return super()._send_http(url, kind, payload, remaining_ms=remaining_ms)

    root.mkdir(parents=True, exist_ok=True)
    path = root / "attempts.jsonl"
    saved = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            saved[row["sample_id"]] = row

    def observe(session, text, sample_id, group, split):
        existing = saved.get(sample_id)
        if existing and existing["status"] == "accepted":
            return
        frame = build_frame(session).to_dict()
        frame = {
            key: frame[key]
            for key in ("hero", "location", "scene", "visible_actors", "confirmed_result")
        }
        frame["scene"] = frame["scene"].split("\nПри вас:", 1)[0]
        frame["confirmed_result"] = frame["confirmed_result"].split("\nПри вас:", 1)[0]
        engine = receipt(session)
        checked = {
            key: engine[key]
            for key in ("summary", "place", "steps", "resource_changes", "dice", "committed")
            if key in engine
        }
        state = digest(session.to_dict())
        rng = session.dice.checkpoint()

        def client_factory(**options):
            client = CollectionClient(**options)
            client.examples_messages = messages(
                {"public_context": frame, "engine_receipt": checked, "player_message": text}
            )
            return client

        result = narrate(
            session,
            text,
            MODEL,
            client_factory=client_factory,
            lmstudio=ENDPOINT,
            loaded_context=32768,
        )
        if digest(session.to_dict()) != state or session.dice.checkpoint() != rng:
            raise ValueError("Narration modified the authoritative engine state")
        row = {
            "sample_id": sample_id,
            "group_id": group,
            "split": split,
            "producer": MODEL,
            "status": result["status"],
            "turn": len(session.turns),
            "public_context": frame,
            "player_message": text,
            "engine_receipt": checked,
            "state_sha256": state,
            "elapsed_seconds": round(result["elapsed_seconds"], 3),
        }
        if result["status"] == "accepted":
            row["assistant_reply"] = result["text"]
        else:
            row["reason"] = result.get("reason", "response rejected")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        saved[sample_id] = row
        if len(saved) % 10 == 0:
            print(len(saved), dict(Counter(r["status"] for r in saved.values())), flush=True)

    world = scenario("road", variant=0, extra_places=EXTRA_PLACES)
    for index in range(connected):
        operation, arguments, text = CONNECTED[index % len(CONNECTED)]
        if operation == "look":
            world.submit("осмотреться")
        else:
            world.perform_gameplay(operation, arguments, f"reference-{index}", action=text)
        observe(world, text, f"reference-{index}", "reference", "train")
    for index in range(rounds):
        for case in CASES:
            try:
                session, text = execute_case(case, variant=index)
            except ValueError as error:
                with (root / "engine-rejections.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(
                        json.dumps(
                            {"case": case, "variant": index, "reason": str(error)},
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                continue
            group = (
                "bow" if case.startswith("bow") else "coins" if case.startswith("coins") else case
            )
            split = "val" if group == "coins" else SPLITS.get(case, "train")
            observe(session, text, f"{case}-{index}", group, split)
    for index in range(checks):
        task, text, split = (
            ("strength", "Проверяю силу", "train"),
            ("wisdom", "Проверяю мудрость", "train"),
            ("charisma", "Проверяю харизму", "val"),
            ("constitution", "Проверяю телосложение", "test"),
            ("dexterity", "Проверяю ловкость", "ood"),
        )[index % 5]
        session = scenario("road", variant=index % 80)
        difficulty = DC[index // 5 % len(DC)]
        prompt = f"{text}. Сложность {difficulty}."
        session.perform_gameplay(
            "check", {"task": task, "dc": difficulty}, f"check-{index}", action=prompt
        )
        observe(session, prompt, f"check-{index}", f"check-{task}", split)


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "GEMMA_PILOT_READY" or manifest.get("dataset_policy") != POLICY:
        raise ValueError("Unverified Gemma pilot")
    splits, hashes, groups, targets = {}, {}, {}, set()
    for split in PARTS:
        raw = (root / (split + ".jsonl")).read_bytes()
        hashes[split] = hashlib.sha256(raw).hexdigest()
        rows = splits[split] = [json.loads(line) for line in raw.splitlines()]
        if len(rows) != manifest["counts"][split] or not rows:
            raise ValueError("Invalid split count")
        for row in rows:
            group = row["group_id"]
            answer = " ".join(row["assistant_reply"].casefold().split())
            if (
                row["split"] != split
                or groups.setdefault(group, split) != split
                or row["status"] != "accepted"
                or row["producer"] != MODEL
                or not answer
                or answer in targets
                or row["engine_receipt"].get("committed") is not True
            ):
                raise ValueError("Invalid provenance, overlap or duplicate target")
            targets.add(answer)
    if hashes != manifest["file_sha256"] or digest(hashes) != manifest["sha256"]:
        raise ValueError("Corpus checksums differ")
    return manifest, splits


def export(work, output):
    latest = {}
    for line in (work / "attempts.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        latest[row["sample_id"]] = row
    split_rows = {part: [] for part in PARTS}
    targets = set()
    for row in latest.values():
        if row["status"] != "accepted" or row["engine_receipt"].get("committed") is not True:
            continue
        target = " ".join(row["assistant_reply"].casefold().split())
        if not target or target in targets:
            continue
        targets.add(target)
        split_rows[row["split"]].append(row)
    counts = {part: len(rows) for part, rows in split_rows.items()}
    if not all(counts.values()) or counts["train"] < 50:
        raise ValueError(f"Insufficient verified pilot coverage: {counts}")
    output.mkdir(parents=True, exist_ok=False)
    hashes = {}
    for part, rows in split_rows.items():
        raw = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
        (output / (part + ".jsonl")).write_bytes(raw)
        hashes[part] = hashlib.sha256(raw).hexdigest()
    manifest = {
        "status": "GEMMA_PILOT_READY",
        "dataset_policy": POLICY,
        "counts": counts,
        "file_sha256": hashes,
        "sha256": digest(hashes),
        "generated": len(latest),
        "retained": sum(counts.values()),
        "validation": "engine-and-runtime-validator",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    verify(output)
    print(json.dumps(manifest, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--connected", type=int, default=60)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--checks", type=int, default=0)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.export:
        export(args.work, args.export)
    else:
        collect(args.work, args.connected, args.rounds, args.checks)


if __name__ == "__main__":
    main()
