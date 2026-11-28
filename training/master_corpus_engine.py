"""Run the new master examples through small, deterministic game worlds."""

from rpg_vkr.domain.adventure import build_world
from rpg_vkr.domain.character import ABILITY_NAMES, Character
from rpg_vkr.domain.unified import CLASSES
from rpg_vkr.unified_session import UnifiedSession

SCENARIOS = (
    ("train", "orchard", "Сад", "Сарай садовника", "Тисовая шкатулка", "Садовник"),
    ("val", "workshop", "Переулок", "Лепная мастерская", "Медный ящик", "Лепщик"),
    ("test", "watermill", "Пристань", "Водяная мельница", "Сосновый ларь", "Мельник"),
    ("ood", "steppe", "Застава", "Колодец", "Старинный кофр", "Сторож"),
)


def world(seed, location, destination, chest, npc):
    spec = CLASSES["rogue"]
    hero = Character(**dict(zip(ABILITY_NAMES, spec[3], strict=True)))
    session = UnifiedSession.create(hero, "rogue", spec[4], seed=seed, catalog_revision=3)
    opening = f"Здесь стоят {chest.lower()} и {npc.lower()}. Рядом виден проход."
    seed_world = build_world(
        {
            "title": location,
            "opening": opening,
            "private_plot": "Соседнее место пока не обследовано.",
            "hooks": ["Осмотреться"],
            "start": "origin",
            "places": [
                {"id": "origin", "name": location, "parent": "", "description": opening},
                {
                    "id": "destination",
                    "name": destination,
                    "parent": "origin",
                    "description": f"{destination}. Других людей не видно.",
                },
            ],
            "definitions": [
                {
                    "id": "type_chest",
                    "name": chest,
                    "kind": "item",
                    "categories": ["miscellaneous"],
                    "properties": {"container": True},
                },
                {
                    "id": "type_actor",
                    "name": npc,
                    "kind": "actor",
                    "categories": ["npcs"],
                    "properties": {"class": "resident", "hp_max": 5},
                },
            ],
            "entities": [
                {
                    "id": "chest",
                    "definition_id": "type_chest",
                    "parent_id": "origin",
                    "state": {"locked": True, "open": False},
                },
                {
                    "id": "resident",
                    "definition_id": "type_actor",
                    "parent_id": "origin",
                    "state": {"hp": 5},
                },
            ],
        },
        session,
        "authored-master-corpus",
    )
    session.start_world(seed_world)
    return session


def examples(policy):
    from rpg_vkr.domain.receipts import receipt
    from rpg_vkr.narrative.context import build_frame
    from rpg_vkr.narrative.presentation import present_turn
    from rpg_vkr.narrative.story_quality import check_story_quality

    for split, group, location, destination, chest, npc in SCENARIOS:
        ending = "а" if group == "orchard" else ""
        cases = (
            (
                12,
                "unlock",
                {"target": "chest"},
                f"Пробую открыть замок. Цель — {chest.lower()}.",
                f"Замок тихо щёлкает. {chest} открыт{ending}; "
                "что лежит внутри, ещё предстоит посмотреть.",
            ),
            (
                31,
                "unlock",
                {"target": "chest"},
                f"Пробую открыть замок. Цель — {chest.lower()}.",
                f"Механизм звякает, но крышка не отходит. {chest} остаётся заперт{ending}.",
            ),
            (
                12,
                "sneak",
                {"destination": "destination"},
                f"Пробираюсь незаметно. Цель — {destination.lower()}.",
                f"Вы оставляете проход за спиной. Теперь перед вами {destination.lower()}, "
                "и других людей здесь не видно.",
            ),
            (
                12,
                "follow",
                {"target": "resident"},
                f"Наблюдаю из укрытия. Меня интересует {npc.lower()}.",
                f"{npc} пока никуда не идёт. Он не поворачивается туда, откуда вы смотрите.",
            ),
        )
        for i, (seed, command, args, player, response) in enumerate(cases, 1):
            s = world(seed, location, destination, chest, npc)
            before = build_frame(s).scene
            turn = s.perform_gameplay(command, args, f"example-{i}", action=player)
            outcome = receipt(s)
            if not outcome["committed"] or len(outcome["dice"]) != 1:
                raise ValueError("Expected one committed engine roll")
            if outcome["steps"][0]["status"] != ("failed" if seed == 31 else "completed"):
                raise ValueError("Author target no longer matches the engine outcome")
            check_story_quality(response, build_frame(s), player, campaign={"receipt": outcome})
            yield {
                "schema_version": policy,
                "sample_id": f"engine-{group}-{i}",
                "group_id": "engine-" + group,
                "split": split,
                "topic": command,
                "length_hint": "До трёх предложений, по исходу действия",
                "approval_status": "authored_reference",
                "public_context": {"location": location, "scene": before},
                "engine_receipt": {
                    **outcome,
                    "source": "engine_replay",
                    "public_summary": present_turn(turn).story,
                },
                "player_message": player,
                "assistant_reply": response,
            }
