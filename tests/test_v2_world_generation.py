"""V2 generation resumes from durable, validated components."""

from copy import deepcopy

import pytest
from test_adventure import hero, world_value
from test_local_narrator import wait_for
from test_v2_account_access import PASSWORD, running

from rpg_vkr.domain.genesis import compile_geography, profile, validate_stage
from rpg_vkr.narrative.master import local_economy
from rpg_vkr.narrative.ollama import OllamaClient
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.adventure_panel import accept_world, begin_world
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.narrator_panel import cancel_narration
from rpg_vkr.ui.v2_accounts import CampaignAccess
from server.campaign_accounts import CampaignAccounts


def route(id, origin, destination):
    return {
        "id": id,
        "origin": origin,
        "destination": destination,
        "distance_m": 900,
        "bidirectional": True,
    }


def components():
    world = world_value()
    return {
        2: {"title": world["title"], "laws": ["Магия редка."], "history": ["Союз распался."]},
        3: {
            "places": [
                {"id": "land", "name": "Берег", "parent": "", "description": "Дюны."},
                {"id": "hill", "name": "Холм", "parent": "land", "description": "Склоны."},
            ],
            "routes": [route("ridge", "land", "hill")],
        },
        4: {
            "factions": [
                {"id": "guild", "name": "Гильдия", "territory": "land", "goal": "Собрать флот."},
                {"id": "court", "name": "Совет", "territory": "hill", "goal": "Открыть путь."},
            ],
            "relations": [{"source": "guild", "target": "court", "kind": "rivalry"}],
        },
        5: {
            "economy": [
                dict(
                    territory=place,
                    inhabitants="Рыбаки",
                    livelihood="Ловля",
                    resources=["Рыба"],
                )
                for place in ("land", "hill")
            ]
        },
        6: {
            "conflicts": [
                {
                    "id": "passage",
                    "factions": ["guild", "court"],
                    "territory": "land",
                    "cause": "Спор о переправе.",
                    "developments": ["Переговоры", "Закрытие причала"],
                }
            ],
            "private_plot": world["private_plot"],
            "hooks": world["hooks"],
        },
        7: {
            "territory": "land",
            "start": world["start"],
            "places": world["places"],
            "routes": [route("shore", "pier", "path")],
        },
        8: {key: world[key] for key in ("opening", "definitions", "entities")},
    }


def test_generated_out_of_range_route_is_unknown_without_losing_its_link():
    geography = {
        "center": {"name": "Перевал", "description": "На ветру."},
        "neighbors": [
            {
                "name": "Долина",
                "description": "Под склоном.",
                "distance_m": 0,
                "bidirectional": True,
            }
        ],
    }
    compiled = compile_geography(3, geography, [])
    validate_stage(3, compiled, [])
    assert compiled["routes"][0]["distance_m"] is None
    assert compiled["routes"][0]["destination"] == "region_1"


def test_v2_resume_after_interruption_preserves_world_and_dice(qt_app, tmp_path, monkeypatch):
    accounts = CampaignAccounts(tmp_path / "accounts.sqlite3")
    accounts.provision_admin("owner", PASSWORD)
    accounts.register("player", PASSWORD, PASSWORD)
    admin = accounts.login("owner", PASSWORD)["token"]
    player = accounts.login("player", PASSWORD)["token"]
    accounts.grant(admin, "player", 180, "test-genesis-grant", "testing")
    draft = hero()
    original_dice = draft.dice.checkpoint()
    responses = components()
    responses[8] = {
        "opening": world_value()["opening"],
        "resident": {
            "name": "Рен",
            "appearance": "Плащ с медной пряжкой",
            "goal": "Сохранить переправу",
            "occupation": "Перевозчик",
            "workplace": "path",
            "neck_helmet": "Шлем с высоким воротом",
        },
        "objects": [{"name": "Фонарь", "description": "Медный", "purpose": "Освещение"}],
    }
    calls = []
    monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
    monkeypatch.setattr(
        "rpg_vkr.ui.cloud_gate.QMessageBox.information",
        lambda *args: pytest.fail(args[-1]),
    )

    with running(accounts) as client:
        client.token = player
        window = MainWindow(session=draft, saves=SaveSlots(tmp_path / "saves"))
        window.account_access = access = CampaignAccess(
            window, client, tmp_path / "unused.dpapi", client.call("profile")
        )
        access.install()
        window.ai_chat.setChecked(True)
        window.local_model.clear()
        window.local_model.addItem("gemma")
        window.ollama.lmstudio_contexts = {"gemma": 32768}
        repository = window._campaign_repository
        campaign_id = repository.identity(draft)
        repository.sync(draft)

        def collect(model, step, previous, error=""):
            assert model == "gemma" and len(previous) == step - 1
            window.ollama.response_model = model
            calls.append((step, error))

        monkeypatch.setattr(window.ollama, "generate_world_stage", collect)
        try:
            begin_world(window)
            assert calls == [(2, "")]
            assert window.world_creation_screen.progress.value() == 1
            accept_world(window, responses[2])
            wait_for(qt_app, lambda: calls[-1][0] == 3)
            broken = deepcopy(responses[3])
            broken["places"][0]["parent"] = "hill"
            accept_world(window, broken)
            assert calls[-1][0] == 3 and calls[-1][1]
            assert repository.generation_stages(draft) == [profile(draft), responses[2]]
            accept_world(window, responses[3])
            wait_for(qt_app, lambda: calls[-1][0] == 4)
            cancel_narration(window)
            assert not access.lease and not accounts.profile(player)["active"]
            window._session = repository.load(campaign_id)
            begin_world(window)
            assert calls[-1] == (4, "")
            assert window.world_creation_screen.progress.value() == 3
            for step in range(4, 9):
                assert calls[-1] == (step, "")
                accept_world(window, responses[step])
                wait_for(
                    qt_app,
                    lambda accepted=step: (
                        window._session.generated_world or calls[-1][0] > accepted
                    ),
                )

            assert [step for step, _ in calls] == [2, 3, 3, 4, 4, 5, 6, 7, 8]
            loaded = repository.load(campaign_id)
            assert loaded.generated_world and loaded.dice.checkpoint() == original_dice
            assert loaded.chronicle.seed.canon["stages"][4] == responses[6]
            assert loaded.interactive_world.spatial.routes[0].id == "shore"
            assert any(t.name == "Фонарь" for t in loaded.interactive_world.things)
            assert any(t.name == "Шлем с высоким воротом" for t in loaded.interactive_world.things)
            resident = next(e for e in loaded.catalog.entities if e.id == "local_resident_1")
            helmet = next(
                e for e in loaded.catalog.entities if e.id == resident.state["neck_guard"]
            )
            assert helmet.owner_id == resident.id == helmet.parent_id
            assert local_economy(loaded) == responses[5]["economy"][0]
            assert loaded.interactive_world.spatial.timed_travel is True
            assert "world_canon" in repository.recall(loaded, "", private=True)
            assert "world_canon" not in repository.recall(loaded, "")
            assert "янтарная птица" not in window.journal.toPlainText()
            assert repository.generation_stages(loaded) == []
        finally:
            access.leave()
            window._dirty = False
            window.close()
            qt_app.processEvents()


def test_stage_transport_does_not_share_the_three_request_game_turn_budget(qt_app, monkeypatch):
    client = OllamaClient(qt_app)
    client.use_lmstudio()
    client.lmstudio_contexts = {"gemma": 32768}
    client.lmstudio_reasoning_off = {"gemma"}
    sent = []
    monkeypatch.setattr(client, "_send_http", lambda *request, **_: sent.append(request))
    stages = [profile(hero())]
    responses = components()
    client.begin_turn()
    for step in range(2, 9):
        client.generate_world_stage("gemma", step, stages)
        stages.append(responses[step])
    assert client.request_count == len(sent) == 7
    assert all(request[2]["reasoning_effort"] == "none" for request in sent)
    assert [request[2]["max_tokens"] for request in sent] == [4096] * 6 + [8192]
    assert [request[2]["response_format"]["json_schema"]["name"] for request in sent] == [
        f"world_stage_{step}" for step in range(2, 9)
    ]
    assert client.last_failure is None

    sent.clear()
    client.begin_turn()
    for _ in range(4):
        client._start(
            "/api/chat",
            "world_seed",
            {"model": "gemma", "messages": [{"role": "user", "content": "world"}]},
        )
    assert client.request_count == len(sent) == 3
    assert all("reasoning_effort" not in request[2] for request in sent)
    assert client.last_failure["code"] == "request_budget"
