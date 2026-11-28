import pytest

from rpg_vkr.domain.adventure import build_world
from rpg_vkr.domain.character import ABILITY_NAMES, Character
from rpg_vkr.domain.interactions import Step, WorldPlan, covert_intention
from rpg_vkr.domain.receipts import receipt
from rpg_vkr.domain.unified import CLASSES
from rpg_vkr.narrative.catalog_protocol import resolve_action_reference
from rpg_vkr.narrative.context import build_frame
from rpg_vkr.narrative.master import campaign_context
from rpg_vkr.narrative.presentation import present_turn
from rpg_vkr.narrative.story import validate_story_text
from rpg_vkr.narrative.story_quality import check_story_quality
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.narrator_panel import local_known_reply
from rpg_vkr.unified_session import UnifiedSession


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
