"""Package regressions run against the real narrator boundary without model calls."""

from copy import deepcopy

import pytest
from test_team_encounters import hero, perform

from rpg_vkr.narrative.context import build_frame
from rpg_vkr.narrative.failures import NarrativeConflict, ResponseFormatError
from rpg_vkr.narrative.master import campaign_context
from rpg_vkr.narrative.story import validate_story_text
from rpg_vkr.narrative.story_quality import check_story_quality


@pytest.mark.parametrize(
    "text",
    [
        "Вы получили ответ. Над пристанью повисла мёртвая тишина.",
        "С рассвета ломит спину. У пристани пахнет мокрым деревом.",
    ],
)
def test_metaphors_and_received_answer_do_not_create_rewards_or_death(text):
    session = hero()
    before, rng = deepcopy(session.to_dict()), session.dice.checkpoint()
    validate_story_text(text)
    check_story_quality(
        text, build_frame(session), "осматриваюсь", campaign=campaign_context(session)
    )
    assert session.to_dict() == before and session.dice.checkpoint() == rng


def test_unconfirmed_numeric_reward_remains_rejected():
    with pytest.raises(NarrativeConflict):
        validate_story_text("Вы получили 100 золотых монет и 100 очков опыта.")


def test_exported_reasoning_header_is_rejected_even_with_a_valid_story():
    with pytest.raises(ResponseFormatError, match="Служебная метка"):
        validate_story_text("-\nthought\nВы подбираете бронзовый медальон.", confirmed=True)


def test_confirmed_result_does_not_receive_unrelated_archived_plot_characters(monkeypatch):
    from rpg_vkr.narrative.story import story_context

    monkeypatch.setattr(
        "rpg_vkr.learning.corpus.references",
        lambda _: {"archive_references": [{"title": "Чужой торговец и цепной переходник"}]},
    )
    session = hero()
    frame = build_frame(session)
    confirmed = story_context(frame, "local-test", "Переход ещё не начался?", confirmed=True)
    assert "archive_references" not in confirmed
    draft = story_context(frame, "local-test", "Предложи завязку", confirmed=False)
    assert draft["archive_references"]


def test_inventory_counter_belongs_in_the_panel_unless_a_list_was_requested():
    frame = build_frame(hero())
    with pytest.raises(NarrativeConflict, match="строку инвентаря"):
        check_story_quality("Брошь у вас.\n\nБрошь ×1", frame, "Беру брошь")
    check_story_quality("Брошь ×1", frame, "Покажи список инвентаря")
    check_story_quality("Брошь у вас. У застёжки видна царапина.", frame, "Беру брошь")


@pytest.mark.parametrize("text", ["Брошь ×1.", "Меч ×1; Брошь ×1.", "HP 18/18; MP 0/0", "hp 18/18"])
def test_inline_inventory_and_stat_counters_are_not_story(text):
    with pytest.raises(NarrativeConflict, match="строку инвентаря"):
        check_story_quality(text, build_frame(hero()), "Осматриваю украшение")


def test_modern_item_name_is_not_mistaken_for_a_mana_counter():
    check_story_quality("На столе лежит MP3-плеер.", build_frame(hero()), "Осматриваю стол")


def test_unlock_does_not_block_a_completed_inspection_of_the_same_container():
    steps = [
        {"operation": "unlock", "target": "box", "status": "completed"},
        {"operation": "look", "target": "box", "status": "completed"},
    ]
    frame = build_frame(hero())
    text = "Внутри лежит свиток."
    check_story_quality(text, frame, "Отпираю и осматриваю", campaign={"receipt": {"steps": steps}})
    steps[1]["target"] = "another_box"
    with pytest.raises(NarrativeConflict, match="осмотр содержимого"):
        check_story_quality(
            text, frame, "Отпираю и осматриваю", campaign={"receipt": {"steps": steps}}
        )


def test_confirmed_take_has_a_safe_prose_fallback_without_inventory_dump():
    from rpg_vkr.narrative.story import checked_result_fallback

    steps = [
        {"operation": "take", "target": "brooch", "status": "completed"},
        {"operation": "look", "target": "brooch", "status": "completed"},
    ]
    assert checked_result_fallback({"receipt": {"steps": steps}}) == (
        "Теперь предмет у вас. Вы осматриваете его."
    )


def test_group_receipt_reaches_writer_and_cannot_end_an_active_encounter():
    session = hero()
    perform(session, "encounter", enemies=["first", "second"], allies=["friend"])
    perform(session, "attack", target="first", lethal=0)
    context = campaign_context(session)
    assert context["team_combat"]["active"]
    assert context["resolution"] and context["resolution"][-1]["rolled"]
    assert {a["id"] for a in context["team_combat"]["actors"]} == {"first", "second", "friend"}
    assert "seller" not in {a["id"] for a in context["team_combat"]["actors"]}
    with pytest.raises(NarrativeConflict):
        check_story_quality(
            "Схватка завершена. На пристани стало тихо.",
            build_frame(session),
            "атакую",
            campaign=context,
        )
