"""Real server-side hero creation and confirmation isolation without calling a model."""

import threading
from uuid import uuid4

import pytest
from test_local_narrator import wait_for

from rpg_vkr.application import Session
from server.campaign_accounts import CampaignAccounts
from server.gateway import Denied
from server.hosted_runtime import HostedRuntime, create_hero
from server.hosted_store import HostedStore
from server.v2_accounts import AccountServer


def hero_payload():
    return {
        "name": "Лея",
        "scores": {
            key: 12
            for key in (
                "strength",
                "dexterity",
                "constitution",
                "intelligence",
                "wisdom",
                "charisma",
            )
        },
        "class_id": "warrior",
        "talent": "resilient",
        "description": "Путешественница",
        "world_brief": "Мир речных городов",
    }


def test_server_hero_factory_owns_seed_and_validates_creation_budget():
    request = hero_payload()
    first, second = create_hero(request), create_hero(request)
    assert first.dice.seed != second.dice.seed
    with pytest.raises(Denied, match="invalid_hero"):
        create_hero(request | {"seed": 1})
    request["scores"]["strength"] = 30
    with pytest.raises(ValueError):
        create_hero(request)


def test_real_runtime_creates_canonical_session_and_confirmation_cannot_cross_accounts(
    qt_app, tmp_path, monkeypatch
):
    monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
    accounts = CampaignAccounts(tmp_path / "private.sqlite3")
    accounts.provision_admin("admin", "fixture-admin-password")
    accounts.register("other", "fixture-other-password", "fixture-other-password")
    admin = accounts.login("admin", "fixture-admin-password")["token"]
    other = accounts.login("other", "fixture-other-password")["token"]
    store = HostedStore(accounts)
    server = AccountServer(accounts, port=0, model_port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    runtime = HostedRuntime(store, tmp_path, server.server_port, lambda: "not-loaded")
    try:
        job = store.accept(admin, uuid4().hex, "", "create", hero_payload(), 0)
        runtime.submitted.emit(job["job_id"], admin)
        wait_for(qt_app, lambda: store.status(admin, job["job_id"])["status"] in {"done", "failed"})
        status = store.status(admin, job["job_id"])
        assert status["status"] == "done", status
        assert status["view"]["hero"] == "Лея" and not status["view"]["generated"]
        assert "dice" not in status["view"] and "rng" not in status["view"]
        saved = store.private_session(admin, job["session_id"])
        import json

        restored = Session.from_dict(json.loads(saved["body"]))
        assert restored.is_unified and restored.character.name == "Лея"
        queued = store.accept(admin, uuid4().hex, job["session_id"], "action", {"text": "Войти"}, 1)
        store.start(admin, queued["job_id"])
        nonce = store.ask_confirmation(queued["job_id"], "Выполнить действие?")
        with pytest.raises(Denied, match="job_not_found"):
            store.answer_confirmation(other, queued["job_id"], nonce, True)
        with pytest.raises(Denied, match="confirmation_changed"):
            store.answer_confirmation(admin, queued["job_id"], uuid4().hex, True)
        store.answer_confirmation(admin, queued["job_id"], nonce, True)
        store.answer_confirmation(admin, queued["job_id"], nonce, True)
        assert store.confirmation_answer(queued["job_id"], nonce) is True
        assert "confirmation" not in store.status(admin, queued["job_id"])
        store.fail(queued["job_id"], "fixture_finished")
    finally:
        runtime.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)



def test_finish_generated_world_uses_seed_title(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from test_adventure import started

    session = started()
    store = Mock()

    monkeypatch.setattr(
        "server.hosted_runtime.public_view", lambda window: {}
    )

    runtime = SimpleNamespace(
        active={
            "id": uuid4().hex,
            "token": "fixture",
            "window": SimpleNamespace(_session=session),
            "job": {"kind": "world", "lease": ""},
            "declined": False,
        },
        store=store,
        dispose=Mock(),
    )

    assert session.generated_world is True

    HostedRuntime.finish(runtime)

    metadata = store.complete.call_args.args[4]
    assert metadata["title"] == session.chronicle.seed.title
    assert metadata["generated"] is True
    runtime.dispose.assert_called_once()
