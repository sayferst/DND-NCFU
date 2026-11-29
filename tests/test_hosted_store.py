"""Server-owned snapshots: exact retries, access isolation and interrupted-job rollback."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from server.campaign_accounts import CampaignAccounts
from server.gateway import Denied
from server.hosted_store import HostedStore


@pytest.fixture
def hosted(tmp_path):
    accounts = CampaignAccounts(tmp_path / "private.sqlite3")
    accounts.provision_admin("admin", "fixture-admin-password")
    accounts.register("player", "fixture-player-password", "fixture-player-password")
    admin = accounts.login("admin", "fixture-admin-password")["token"]
    player = accounts.login("player", "fixture-player-password")["token"]
    return HostedStore(accounts), admin, player


def create(store, token):
    operation = uuid4().hex
    job = store.accept(token, operation, "", "create", {"name": "Лея"}, 0)
    store.start(token, job["job_id"])
    body = {"private_memory": "НЕ ПЕРЕДАВАТЬ КЛИЕНТУ", "rng": "server-only-state"}
    metadata = {
        "hero": "Лея",
        "title": "Тихая гавань",
        "location": "Причал",
        "world_id": uuid4().hex,
        "generated": True,
    }
    assert store.complete(token, job["job_id"], body, {"journal": "У причала тихо."}, metadata) == 1
    return job, operation, metadata, body


def test_exact_retries_do_not_repeat_action_and_private_snapshot_never_becomes_view(hosted):
    store, admin, other = hosted
    job, operation, _, _ = create(store, admin)
    duplicate = store.accept(admin, operation, "", "create", {"name": "Лея"}, 0)
    assert duplicate["job_id"] == job["job_id"] and not duplicate["new"]
    with pytest.raises(Denied, match="operation_conflict"):
        store.accept(admin, operation, "", "create", {"name": "Другая"}, 0)
    status = store.status(admin, job["job_id"])
    assert status["committed_version"] == status["view"]["version"] == 1
    public = json.dumps([status, store.list_sessions(admin)], ensure_ascii=False)
    assert "НЕ ПЕРЕДАВАТЬ" not in public and "server-only-state" not in public
    assert "body" not in status["view"]
    with pytest.raises(Denied, match="session_not_found"):
        store.view(other, job["session_id"])
    with pytest.raises(Denied, match="job_not_found"):
        store.status(other, job["job_id"])


def test_concurrent_duplicate_creation_is_single_job_and_zero_time_cannot_start(hosted):
    store, admin, player = hosted
    with pytest.raises(Denied, match="time_exhausted"):
        store.accept(player, uuid4().hex, "", "create", {}, 0)
    operation = uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: store.accept(admin, operation, "", "create", {}, 0), range(2))
        )
    assert results[0]["job_id"] == results[1]["job_id"]
    assert sorted(result["new"] for result in results) == [False, True]


def test_crash_recovery_discards_candidate_and_checkpoint_is_server_owned(hosted):
    store, admin, _ = hosted
    created, _, _, private = create(store, admin)
    identity = created["session_id"]
    store.save_checkpoint(admin, identity, 1, 1, False)
    with pytest.raises(Denied, match="slot_occupied"):
        store.save_checkpoint(admin, identity, 1, 1, False)
    assert store.checkpoint(admin, identity, 1) == private
    action = store.accept(admin, uuid4().hex, identity, "action", {"text": "Беру амулет"}, 1)
    store.start(admin, action["job_id"])
    store.recover_pending()
    assert store.status(admin, action["job_id"])["error"] == "server_restarted"
    assert store.view(admin, identity)["version"] == 1
    assert json.loads(store.private_session(admin, identity)["body"]) == private
    with pytest.raises(Denied, match="job_not_running"):
        store.complete(admin, action["job_id"], {}, {}, {})


def test_failed_compare_and_swap_cannot_partially_publish_a_candidate(hosted):
    store, admin, _ = hosted
    created, _, metadata, private = create(store, admin)
    identity = created["session_id"]
    action = store.accept(admin, uuid4().hex, identity, "action", {"text": "Иду к воротам"}, 1)
    store.start(admin, action["job_id"])
    with store.accounts.transaction() as db:
        db.execute("UPDATE hosted_session SET version=version+1 WHERE id=?", (identity,))
    with pytest.raises(Denied, match="stale_session"):
        store.complete(admin, action["job_id"], {"bad": True}, {"journal": "Неверно"}, metadata)
    assert json.loads(store.private_session(admin, identity)["body"]) == private
    assert store.view(admin, identity)["journal"] == "У причала тихо."
    assert store.status(admin, action["job_id"])["status"] == "running"


def test_failed_world_closes_game_time_lease(hosted):
    store, admin, player = hosted
    accounts = store.accounts

    request = uuid4().hex
    accounts.request_time(player, 5, request)
    accounts.resolve_request(admin, request, "approved")

    created, _, metadata, _ = create(store, player)

    lease = uuid4().hex
    accounts.start(player, metadata["world_id"], lease)

    job = store.accept(
        player, uuid4().hex, created["session_id"],
        "world", {}, 1, lease=lease
    )
    store.start(player, job["job_id"])
    store.fail(job["job_id"], "game_action_failed")

    assert accounts.profile(player)["active"] is None
    assert store.status(player, job["job_id"])["status"] == "failed"

    balance = accounts.profile(player)["remaining_ms"]
    accounts.heartbeat(player, lease)
    assert accounts.profile(player)["active"] is None
    assert accounts.profile(player)["remaining_ms"] == balance
