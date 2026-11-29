from types import SimpleNamespace

import pytest

from rpg_vkr.domain.adventure import build_world
from rpg_vkr.domain.aimed_attacks import zone_outcome
from rpg_vkr.domain.catalog import Definition, Entity, unresisting_actors
from rpg_vkr.domain.catalog_engine import Engine
from rpg_vkr.domain.character import ABILITY_NAMES, Character
from rpg_vkr.domain.interactions import Step, WorldPlan, covert_intention
from rpg_vkr.domain.receipts import receipt
from rpg_vkr.domain.unified import CLASSES
from rpg_vkr.narrative.actions import explicit_attack
from rpg_vkr.narrative.catalog_protocol import (
    canonical_creation,
    creation_messages,
    creation_schema,
    explicit_creation,
    previously_described_accessory,
    requested_creation_name,
    resolve_action_reference,
    validate_creation,
)
from rpg_vkr.narrative.context import build_frame
from rpg_vkr.narrative.master import campaign_context
from rpg_vkr.narrative.presentation import present_turn
from rpg_vkr.narrative.story import (
    checked_result_fallback,
    recovered_accessory_result,
    validate_story_text,
)
from rpg_vkr.narrative.story_quality import check_story_quality
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.narrator_panel import local_known_reply, resolve_explicit_turn
from rpg_vkr.unified_session import UnifiedSession, context


def courtyard(seed, *, owner_rules=0):
    profile = CLASSES["rogue"]
    character = Character(**dict(zip(ABILITY_NAMES, profile[3], strict=True)))
    session = UnifiedSession.create(
        character,
        "rogue",
        profile[4],
        seed=seed,
        catalog_revision=3,
        free_action_policy=owner_rules,
        owner_rules_policy=owner_rules,
    )
    session.start_world(
        build_world(
            {
                "title": "Двор мастерской",
                "opening": "Рядом замок сундука и проход во двор. Мастер у ворот.",
                "private_plot": "Мастер ждёт смены.",
                "hooks": ["Осмотреть двор"],
                "start": "street",
                "places": [
                    {"id": "street", "name": "Улица", "parent": "", "description": "Улица."},
                    {
                        "id": "yard",
                        "name": "Двор",
                        "parent": "street",
                        "description": "Пустой двор.",
                    },
                ],
                "definitions": [
                    {
                        "id": "type_chest",
                        "name": "Старый сундук",
                        "kind": "item",
                        "categories": ["miscellaneous"],
                        "properties": {"container": True},
                    },
                    {
                        "id": "type_scribe",
                        "name": "Писарь",
                        "kind": "actor",
                        "categories": ["npcs"],
                        "properties": {"class": "resident", "hp_max": 5},
                    },
                    {
                        "id": "type_tube",
                        "name": "Кожаный тубус",
                        "kind": "item",
                        "categories": ["miscellaneous"],
                        "properties": {"portable": True},
                    },
                ],
                "entities": [
                    {
                        "id": "chest",
                        "definition_id": "type_chest",
                        "parent_id": "street",
                        "state": {"locked": True, "open": False},
                    },
                    {
                        "id": "scribe",
                        "definition_id": "type_scribe",
                        "parent_id": "street",
                        "state": {"hp": 5},
                    },
                    {
                        "id": "tube",
                        "definition_id": "type_tube",
                        "parent_id": "scribe",
                        "owner_id": "scribe",
                    },
                ],
            },
            session,
            "covert-regression",
        )
    )
    return session


@pytest.mark.parametrize(("seed", "succeeded"), [(12, True), (31, False)])
def test_lock_state_uses_roll_and_survives_reload(tmp_path, seed, succeeded):
    session = courtyard(seed)
    action = {"target": "chest"}
    turn = session.perform_gameplay("unlock", action, "attempt")
    assert len(turn.gameplay["result"]["rolls"]) == 1
    state = next(e.state for e in session.catalog.entities if e.id == "chest")
    assert state == {"open": succeeded, "locked": not succeeded}
    assert receipt(session)["steps"][0]["status"] == ("completed" if succeeded else "failed")
    assert "d20(" not in present_turn(turn).story
    assert "d20(" in present_turn(turn).details
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    resumed = slots.load(1)
    assert resumed.to_dict() == session.to_dict()
    before = resumed.dice.checkpoint()
    resumed.perform_gameplay("unlock", action, "attempt")
    assert resumed.dice.checkpoint() == before


def test_follow_uses_known_position_and_cannot_invent_movement():
    session = courtyard(12)
    turn = session.perform_gameplay("follow", {"target": "scribe"}, "hold")
    assert len(turn.gameplay["result"]["rolls"]) == 1
    assert session.current_place_id == "street"
    assert "остаётся на месте" in present_turn(turn).story
    session.perform_gameplay("travel", {"destination": "yard"}, "leave")
    before = session.to_dict(), session.dice.checkpoint()
    with pytest.raises(ValueError, match="цель не видна"):
        session.perform_gameplay("follow", {"target": "scribe"}, "unseen")
    assert (session.to_dict(), session.dice.checkpoint()) == before


@pytest.mark.parametrize(("seed", "place"), [(12, "yard"), (31, "street")])
def test_sneak_moves_only_after_success(seed, place):
    session = courtyard(seed)
    session.perform_gameplay("sneak", {"destination": "yard"}, "hidden")
    assert session.current_place_id == place
    assert len(receipt(session)["dice"]) == 1


def test_reference_resolution_binds_targets_and_ignores_conditional_commands():
    session = courtyard(12)
    state = session.interaction_state().context()
    state["conversation_memory"] = [{"id": "scribe", "name": "Писарь"}]
    attempt = "Взламываю замок старого сундука. Внутрь пока не заглядываю."
    assert covert_intention(attempt) == "unlock"
    assert resolve_action_reference(state, "unlock", attempt) == {
        "command": "unlock",
        "args": {"target": "chest"},
    }
    assert resolve_action_reference(state, "follow", "Слежу за писарем.")["args"] == {
        "target": "scribe",
    }
    assert resolve_action_reference(state, "unlock", "Пытаюсь открыть замок.") is None
    assert not covert_intention("Если взломаю замок сундука, загляну внутрь.")
    assert not covert_intention("Я не взламываю замок сундука.")


def test_narration_keeps_rolls_contents_and_player_speech_separate():
    session = courtyard(12)
    session.perform_gameplay("unlock", {"target": "chest"}, "open")
    step = receipt(session)
    validate_story_text("Замок поддаётся с тихим щелчком.", confirmed=True)
    with pytest.raises(ValueError, match="панели кубика"):
        validate_story_text(
            "Под крышкой тихо. На кубике выпало 14, итог 17 против СЛ 12.", confirmed=True
        )
    with pytest.raises(ValueError, match="содержимого контейнера"):
        check_story_quality(
            "Замок поддаётся. Внутри сундук пуст.",
            build_frame(session),
            "Взламываю замок старого сундука.",
            campaign={"receipt": step},
        )
    with pytest.raises(ValueError, match="реплику за игрока"):
        check_story_quality(
            "— Я князь! — ваш голос звучит уверенно.",
            build_frame(session),
            "Называю своё имя.",
        )


def test_confirmed_end_of_hero_story_is_saved_without_a_roll(tmp_path):
    session = courtyard(12, owner_rules=1)
    before = session.dice.checkpoint()
    session.perform_gameplay("end_hero_story", {}, "ending")
    assert session.world.hp == 0
    assert session.gameplay["owner_life"]["hero"]["dead"]
    assert receipt(session)["steps"] == [
        {"operation": "end_hero_story", "target": "hero", "status": "completed"}
    ]
    assert session.dice.checkpoint() == before
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    assert slots.load(1).to_dict() == session.to_dict()


def test_theft_narrator_binds_to_interaction_instead_of_world_tick():
    session = courtyard(12, owner_rules=1)
    text = "Пытаюсь украсть тубус у писаря."
    session.submit_interaction(text, WorldPlan((Step("take", "tube"),)), confirmed_plan=True)
    assert session.turns[-1].interaction
    assert session.turns[-1].gameplay["command"] == "advance"
    context = campaign_context(session, query=text)
    assert context["receipt"]["steps"] == [
        {"operation": "take", "target": "tube", "status": "completed"}
    ]
    assert "тубус" in build_frame(session).confirmed_result
    assert context["interaction_witnesses"] == ["Писарь"]
    with pytest.raises(ValueError, match="свидетелей"):
        check_story_quality(
            "Вы забираете тубус, и никто не заметил пропажи.",
            build_frame(session),
            text,
            campaign=context,
        )


def test_route_answer_uses_registered_neighbors():
    session = courtyard(12)
    assert local_known_reply(session, "Куда я могу пройти отсюда?").endswith("«Двор».")
    session.perform_gameplay("travel", {"destination": "yard"}, "leave")
    assert local_known_reply(session, "Куда можно пройти отсюда?").endswith("«Улица».")


def test_declared_attack_and_threat_are_distinct(monkeypatch):
    session = courtyard(12, owner_rules=1)
    sent = []
    monkeypatch.setattr(
        "rpg_vkr.ui.narrator_panel.accept_world_plan", lambda _, result: sent.append(result)
    )
    window = SimpleNamespace(_session=session)
    assert not explicit_attack("Если продолжишь, я отрублю тебе голову. Ты уяснил?")
    assert not explicit_attack("Я не атакую его.")
    action = "Хорошо, тогда умри! действие: поднимаю меч и отрубаю ему голову"
    assert resolve_explicit_turn(window, action)
    assert sent[-1][6]["target_id"] == "scribe" and sent[-1][6]["lethal"] is True
    session.submit_actor_attempt(action, "scribe", "attack", True, "Атака", "test")
    assert session.turns[-1].gameplay["command"] == "attack"
    assert session.turns[-1].gameplay["result"]["rolls"]
    assert "d20(" not in present_turn(session.turns[-1]).story


@pytest.mark.parametrize(
    "text, ops",
    [
        ("Забираю амулет", ["take"]),
        ("Заберу и осмотрю подробно этот амулет", ["take", "look"]),
        ("Беру амулет и осмотрю его", ["take", "look"]),
    ],
)
def test_previously_described_amulet_can_be_bound_to_owned_item(monkeypatch, text, ops):
    class Evidence:
        narrations = (SimpleNamespace(text="Писарь поправил амулет на груди."),)

        def __getattr__(self, name):
            return getattr(self.session, name)

    session = Evidence()
    session.session = courtyard(12, owner_rules=1)
    definition, entity = previously_described_accessory(session, "этот амулет")
    assert entity.owner_id == "scribe" and entity.parent_id == "scribe"
    assert not definition.effects
    sent = []
    monkeypatch.setattr(
        "rpg_vkr.ui.narrator_panel.accept_world_plan", lambda _, result: sent.append(result)
    )
    assert resolve_explicit_turn(SimpleNamespace(_session=session), text)
    plan, top_level_check, definitions, entities = sent[0][:4]
    assert top_level_check == "none" and [step.op for step in plan.steps] == ops
    session.register_catalog("Описанный амулет", definitions, entities, "Сверка сцены", "test")
    assert not previously_described_accessory(session, "амулет")
    turn = session.submit_interaction(text, plan, confirmed_plan=True)
    assert turn.roll and turn.check.succeeded
    assert (
        session.interaction_state().root_holder(
            next(t for t in session.interaction_state().things if t.id == entity.id)
        )
        == "hero"
    )


@pytest.mark.parametrize(("seed", "holder"), [(0, "scribe"), (1, "hero")])
def test_grab_in_combat_checks_possession_and_replays(tmp_path, seed, holder):
    session = courtyard(seed, owner_rules=1)
    session.perform_gameplay("encounter", {"enemies": ["scribe"], "allies": []}, "start")
    turn = session.perform_gameplay("grab", {"target": "tube", "examine": True}, "grab")
    assert turn.gameplay["result"]["rolls"]
    assert next(t.holder for t in session.interaction_state().things if t.id == "tube") == holder
    statuses = [step["status"] for step in receipt(session)["steps"]]
    assert statuses == (["completed"] * 2 if holder == "hero" else ["failed", "not_executed"])
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    assert slots.load(1).to_dict() == session.to_dict()


def test_fallback_preserves_failed_take_and_incomplete_inspection():
    context = {
        "receipt": {
            "steps": [
                {"operation": "take", "status": "failed"},
                {"operation": "look", "status": "not_executed"},
            ]
        }
    }
    assert checked_result_fallback(context) == (
        "Предмет остаётся у прежнего держателя. Осмотреть его не удалось."
    )
    assert "остаётся на ногах" in checked_result_fallback(
        {"resolution": [{"hit": True, "death": False, "defeated": False}]}
    )
    with pytest.raises(ValueError, match="потерю сознания"):
        check_story_quality(
            "Удар достаточно силён, чтобы лишить Писаря сознания.",
            build_frame(courtyard(12)),
            "Атакую писаря.",
            campaign={"resolution": [{"hit": True, "rolled": True, "defeated": False}]},
        )


def test_exposed_npc_aimed_attack_with_two_is_fatal_and_replays(tmp_path):
    session = courtyard(0, owner_rules=1)
    turn = session.submit_actor_attempt(
        "Отрубаю писарю голову", "scribe", "attack", True, "Атака", "test"
    )
    assert turn.gameplay["args"]["aim"] == "neck-v1"
    outcomes = turn.gameplay["result"]
    assert [r["total"] for r in outcomes["rolls"] if r["reason"] == "Атака"] == [2]
    assert receipt(session)["steps"] == [
        {"operation": "attack", "target": "scribe", "status": "completed", "aim_outcome": "fatal"}
    ]
    scribe = next(entity for entity in session.catalog.entities if entity.id == "scribe")
    assert scribe.state["life"] == "dead"
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    assert slots.load(1).to_dict() == session.to_dict()


def test_saved_attack_without_aim_version_replays_with_old_rules(tmp_path):
    session = courtyard(0, owner_rules=1)
    session._replaying = True
    turn = session.submit_actor_attempt(
        "Отрубаю писарю голову", "scribe", "attack", True, "Атака", "test"
    )
    assert "aim" not in turn.gameplay["args"]
    assert not turn.gameplay["result"]["attacks"][0]["hit"]
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    loaded = slots.load(1)
    assert loaded.to_dict() == session.to_dict()
    assert not loaded._replaying


def test_accessory_on_defeated_owner_is_taken_and_examined_without_roll(tmp_path):
    session = courtyard(0, owner_rules=1)
    session.submit_actor_attempt("Срубаю писарю голову", "scribe", "attack", True, "Атака", "test")
    definition = Definition("story_type_amulet", "Амулет", "item", ("miscellaneous",), {})
    entity = Entity("story_item_amulet", definition.id, "scribe", "scribe")
    session.register_catalog("Амулет", (definition,), (entity,), "Предмет из сцены", "test")
    actors = unresisting_actors(session.catalog, session.interaction_state())
    assert actors == ("scribe",)
    plan = WorldPlan((Step("take", entity.id), Step("look", entity.id)), unresisting=actors)
    before = session.dice.checkpoint()
    turn = session.submit_interaction("Заберу и осмотрю амулет", plan, confirmed_plan=True)
    assert turn.roll is None and session.dice.checkpoint() == before
    assert [step["status"] for step in receipt(session)["steps"]] == ["completed", "completed"]
    assert recovered_accessory_result({"receipt": receipt(session)}).startswith("Теперь украшение")
    assert next(t for t in session.interaction_state().things if t.id == entity.id).holder == "hero"
    slots = SaveSlots(tmp_path)
    slots.save(1, session)
    assert slots.load(1).to_dict() == session.to_dict()


def test_aimed_attack_uses_equipped_protection_magic_and_reaction():
    session = courtyard(0, owner_rules=1)
    engine = Engine(session.gameplay, context(session), session.dice, {})
    engine.definitions["helmet_type"] = Definition(
        "helmet_type", "Защитный шлем", "item", ("armour",), {"protects_neck": True}
    )
    engine.actors["helmet"] = Entity(
        "helmet", "helmet_type", "scribe", "scribe", state={"condition": 10, "equipped": False}
    )
    assert zone_outcome(engine, "scribe", 2, 8, 10) == "on_target"
    engine.actors["helmet"].state["equipped"] = True
    assert zone_outcome(engine, "scribe", 20, 26, 10) == "armour"
    engine.actors["helmet"].state["condition"] = 0
    engine.state["battle"] = {"round": 3}
    assert zone_outcome(engine, "scribe", 2, 8, 10) == "evaded"
    assert zone_outcome(engine, "scribe", 8, 12, 10) == "off_target"
    engine.status("scribe", "shield", 4, 2)
    assert zone_outcome(engine, "scribe", 2, 8, 10) == "warded"
    engine.status("scribe", "reflect", 4, 2)
    assert zone_outcome(engine, "scribe", 2, 8, 10) == "reflected"
    assert zone_outcome(engine, "scribe", 20, 26, 10) == "on_target"


def test_explicit_catalog_creation_requires_a_visible_complete_instance():
    assert explicit_creation("Пусть это будет отдельное животное в этой сцене.")
    assert not explicit_creation("Не добавь ничего в сцену, я только осматриваюсь.")
    state = {"current": "street", "actors_here": ["scribe"], "private_plot": "тайна"}
    prompt = creation_messages(state, "Введи выдру в сцену.")
    assert "тайна" not in prompt[1]["content"]
    assert creation_schema("street")["required"] == [
        "steps",
        "places",
        "queries",
        "check",
        "catalog",
    ]
    otter = Definition(
        "otter_type",
        "Выдра",
        "actor",
        ("creatures",),
        {"appearance": "Мокрая шерсть", "goals": ["Ищет рыбу"], "hp_max": 4},
    )
    entity = Entity("otter", otter.id, "street", state={"hp": 4})
    additions = {"reason": "Выдра вынырнула под мостом"}
    validate_creation(additions, (otter,), (entity,), "street")
    definitions, entities = canonical_creation((otter,), (entity,))
    assert definitions[0].properties["intelligence"] == 3
    assert definitions[0].properties["weapon"] == "unarmed"
    assert definitions[0].properties["dexterity"] == 10
    assert entities[0].state["hp"] == 4
    _, renamed = canonical_creation(
        (otter,), (Entity(otter.id, otter.id, "street", state={"hp": 4}),)
    )
    assert renamed[0].id == "otter_type_instance"
    assert renamed[0].definition_id == otter.id
    with pytest.raises(ValueError, match="в текущем месте"):
        validate_creation(additions, (otter,), (entity,), "yard")
    valve = Definition(
        "valve_type",
        "Клапан",
        "item",
        ("miscellaneous",),
        {"public_object_type": "заслонка", "public_appearance": "медная"},
    )
    with pytest.raises(ValueError, match="состояния персонажа"):
        validate_creation(
            additions, (valve,), (Entity("valve", valve.id, "street", state={"hp": 4}),), "street"
        )


def test_city_roster_and_unavailable_quote_use_registered_entities():
    session = courtyard(0, owner_rules=1)
    before = session.to_dict()
    reply = local_known_reply(session, "Кто из здешних жителей рядом, чем они заняты и чего хотят?")
    assert "«Писарь»" in reply and "планы" in reply
    assert "нет торговца" in local_known_reply(
        session, "Можно ли прямо сейчас купить местный товар и сколько он стоит? Только спрашиваю."
    )
    assert "нет торговца" in local_known_reply(
        session, "Раз здесь столько переплётчиков, у ворот точно можно купить бумагу?"
    )
    assert not local_known_reply(session, "Бумага в продаже? Если да, куплю.")
    assert session.to_dict() == before


def test_aimed_hit_cannot_move_gear_in_prose_only():
    with pytest.raises(ValueError, match="положение экипировки"):
        check_story_quality(
            "Дозорный погибает. Его копьё с глухим стуком падает на камни.",
            build_frame(courtyard(0, owner_rules=1)),
            "Наношу смертельный удар.",
            campaign={
                "resolution": [
                    {"aim_outcome": "fatal", "death": True, "hit": True, "defeated": True}
                ]
            },
        )


@pytest.mark.parametrize(
    ("player_text", "expected"),
    [
        ("Создай NPC по имени Нора, смотрительницу гавани.", "Нора"),
        ("Создай кошку по имени Элла-Мэй.", "Элла-Мэй"),
        ("Добавь человека по имени «Ганс Христиан».", "Ганс Христиан"),
        ("Добавь человека по имени Ганс Христиан.", ""),
        ("Добавь смотрительницу гавани.", ""),
    ],
)
def test_creation_binds_only_an_unambiguous_explicit_name(player_text, expected):
    assert requested_creation_name(player_text) == expected


def test_creation_schema_and_validator_preserve_the_player_given_name():
    request = "Создай NPC по имени Нора, смотрительницу гавани."
    schema = creation_schema("street", text=request)
    variants = schema["properties"]["catalog"]["anyOf"]
    for variant in variants:
        name = variant["properties"]["definitions"]["items"]["properties"]["name"]
        assert name == {"enum": ["Нора"]}
        definition_schema = variant["properties"]["definitions"]["items"]["properties"]
        if definition_schema["kind"] == {"enum": ["actor"]}:
            properties = definition_schema["properties"]
            assert set(ABILITY_NAMES) <= set(properties["required"])
    definition = Definition(
        "watcher",
        "Смотрительница",
        "actor",
        ("npcs",),
        {
            "appearance": "Синий плащ",
            "occupation": "Смотрительница",
            "goals": ["Найти лодку"],
            "hp_max": 8,
        },
    )
    with pytest.raises(ValueError, match="явно заданное игроком"):
        validate_creation(
            {"reason": "Появление"},
            (definition,),
            (Entity("nora", "watcher", "street", state={"hp": 8}),),
            "street",
            text=request,
        )


@pytest.mark.parametrize(
    ("text", "target"),
    [
        ("Писарь, что ты от меня хочешь?", "scribe"),
        ("Писарь, почему ты здесь?", "scribe"),
        ("Писарь, помнишь нашу беседу?", "scribe"),
        ("Писарь, что ты знаешь? Затем беру амулет.", ""),
        ("Писарь, как дела, я беру амулет?", ""),
        ("Писарь, дай мне амулет.", ""),
        ("Мастер, что я вижу?", ""),
        ("Неизвестный, что ты знаешь?", ""),
    ],
)
def test_direct_npc_questions_do_not_request_a_world_change(text, target):
    from rpg_vkr.narrative.routing import direct_npc_question

    session = courtyard(0, owner_rules=1)
    before, rng = session.to_dict(), session.dice.checkpoint()
    assert direct_npc_question(session, text) == target
    assert session.to_dict() == before and session.dice.checkpoint() == rng


def test_world_plan_grammar_keeps_actions_separate_from_a_general_check(qt_app, monkeypatch):
    from rpg_vkr.narrative.ollama import OllamaClient

    session = courtyard(0, owner_rules=1)
    client = OllamaClient()
    client.models = ("fixture",)
    client.use_lmstudio()
    calls = []
    monkeypatch.setattr(client, "_start", lambda path, kind, body: calls.append(body))
    client.plan_world(build_frame(session), "fixture", "Осматриваю площадь", {})
    schema = calls[0]["response_format"]["json_schema"]["schema"]
    check, actions = schema["anyOf"]
    assert check["properties"]["steps"]["maxItems"] == 0
    assert actions["properties"]["steps"]["minItems"] == 1
    assert actions["properties"]["check"] == {"enum": ["none"]}
    assert check["properties"]["queries"]["items"]["type"] == "string"
    assert check["properties"]["queries"]["maxItems"] == 5
    assert check["properties"]["places"]["maxItems"] == 0
    assert check["properties"]["split_route"]["type"] == "object"
    assert not actions["additionalProperties"]
    client.use_local()
    client.plan_world(build_frame(session), "fixture", "Осматриваю площадь", {})
    assert "response_format" not in calls[-1]
