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


def world(seed, location, destination, chest, npc, *, owner_rules=0):
    spec = CLASSES["rogue"]
    hero = Character(**dict(zip(ABILITY_NAMES, spec[3], strict=True)))
    session = UnifiedSession.create(
        hero, "rogue", spec[4], seed=seed, catalog_revision=3, owner_rules_policy=owner_rules
    )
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
    from rpg_vkr.narrative.master import campaign_context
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
                "public_context": {
                    "location": s.current_place_name,
                    "scene": build_frame(s).scene,
                },
                "engine_frame": build_frame(s).to_dict(),
                "engine_campaign": campaign_context(s, query=player),
                "engine_receipt": {
                    **outcome,
                    "source": "engine_replay",
                    "public_summary": present_turn(turn).story,
                },
                "player_message": player,
                "assistant_reply": response,
            }


def accessories(policy):
    from rpg_vkr.domain.catalog import Definition, Entity, unresisting_actors
    from rpg_vkr.domain.interactions import Step, WorldPlan
    from rpg_vkr.domain.receipts import receipt
    from rpg_vkr.narrative.context import build_frame
    from rpg_vkr.narrative.master import campaign_context
    from rpg_vkr.narrative.presentation import present_turn
    from rpg_vkr.narrative.story_quality import check_story_quality

    cases = (
        (
            "train",
            "copper-ring",
            "Медные галереи",
            "Кольцо",
            "насечка поперёк ободка",
            "Кольцо переходит к вам. При свете видна знакомая насечка поперёк ободка.",
        ),
        (
            "val",
            "tin-brooch",
            "Фонтанный двор",
            "Брошь",
            "погнутая застёжка",
            "Брошь у вас. Приглядываясь, вы видите, что её застёжка так и осталась погнутой.",
        ),
        (
            "test",
            "wood-pendant",
            "Резной балкон",
            "Подвеска",
            "полоска светлого дерева",
            "Подвеска оказывается у вас. Сквозь потемневший лак на ней видна "
            "полоска светлого дерева.",
        ),
        (
            "ood",
            "glass-buckle",
            "Подземная пристань",
            "Пряжка",
            "скол у стеклянной вставки",
            "Теперь пряжка у вас. У края стеклянной вставки всё тот же неглубокий скол.",
        ),
    )
    for split, group, place, item, detail, answer in cases:
        session = world(0, place, "Проход", "Ларь", "Смотритель", owner_rules=1)
        session.submit_actor_attempt(
            "Отрубаю смотрителю голову", "resident", "attack", True, "Боевой ход", "authored-master"
        )
        definition = Definition(
            "type_accessory",
            item,
            "item",
            ("miscellaneous",),
            {"portable": True, "public_object_type": item.casefold(), "public_appearance": detail},
        )
        entity = Entity("accessory", definition.id, "resident", "resident")
        session.register_catalog(
            "Примета", (definition,), (entity,), "Известная вещь", "authored-master"
        )
        scene = session.interaction_state()
        plan = WorldPlan(
            (Step("take", entity.id), Step("look", entity.id)),
            unresisting=unresisting_actors(session.catalog, scene),
        )
        player = "Заберу и осмотрю украшение смотрителя."
        turn = session.submit_interaction(player, plan, confirmed_plan=True)
        record = receipt(session)
        assert turn.roll is None and all(step["status"] == "completed" for step in record["steps"])
        check_story_quality(answer, build_frame(session), player, campaign={"receipt": record})
        yield {
            "schema_version": policy,
            "sample_id": group,
            "group_id": group,
            "split": split,
            "topic": "take_inspect",
            "length_hint": "Два предложения",
            "approval_status": "authored_reference",
            "public_context": {
                "location": place,
                "scene": build_frame(session).scene,
            },
            "engine_frame": build_frame(session).to_dict(),
            "engine_campaign": campaign_context(session, query=player),
            "engine_receipt": {
                **record,
                "source": "engine_replay",
                "public_summary": present_turn(turn).story,
            },
            "player_message": player,
            "assistant_reply": answer,
        }
