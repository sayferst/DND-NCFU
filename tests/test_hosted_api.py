"""Public listener supports signup/play but cannot expose the internal model/admin API."""

import http.client
import json
import threading
from uuid import uuid4

from test_local_narrator import wait_for

from server.campaign_accounts import HOUR_MS, CampaignAccounts
from server.hosted_api import HostedAPI, HostedServer
from server.hosted_runtime import HostedRuntime
from server.hosted_store import HostedStore
from server.v2_accounts import AccountServer


def post(port, path, payload, token=""):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        connection.request("POST", path, json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_registration_time_approval_and_hero_job_use_owner_database(qt_app, tmp_path, monkeypatch):
    monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
    accounts = CampaignAccounts(tmp_path / "private.sqlite3")
    accounts.configure_account("admin", "fixture-admin-password", "ADMIN")
    accounts.configure_account("tester", "p!42", "USER")
    store = HostedStore(accounts)
    control = AccountServer(accounts, port=0, model_port=0)
    control_thread = threading.Thread(target=control.serve_forever, daemon=True)
    control_thread.start()
    runtime = HostedRuntime(store, tmp_path, control.server_port, lambda: "not-loaded")
    public = HostedServer(HostedAPI(store, runtime), port=0)
    public_thread = threading.Thread(target=public.serve_forever, daemon=True)
    public_thread.start()
    port = public.server_port
    try:
        code, registered = post(
            port,
            "/api/v1/accounts/register",
            {
                "name": "new-player",
                "password": "fixture-new-password",
                "confirmation": "fixture-new-password",
            },
        )
        assert code == 200 and registered == {"name": "new-player", "role": "USER"}
        code, profile = post(port, "/api/v1/accounts/login", {"name": "tester", "password": "p!42"})
        assert code == 200 and profile["remaining_ms"] == 0
        token = profile["token"]
        admin = accounts.login("admin", "fixture-admin-password")["token"]
        for forbidden in ("grant", "manage", "admin", "model-chat", "resolve-request"):
            assert post(port, "/api/v1/accounts/" + forbidden, {}, admin)[0] == 404
        assert post(port, "/api/v2/accounts/model-chat", {}, admin)[0] == 404
        operation = uuid4().hex
        code, request = post(
            port, "/api/v1/accounts/request-time", {"hours": 5, "operation": operation}, token
        )
        assert code == 200 and request["status"] == "pending"
        accounts.resolve_request(admin, operation, "approved")
        assert accounts.profile(token)["remaining_ms"] == 5 * HOUR_MS
        code, metadata = post(port, "/api/v1/hosted/metadata", {}, token)
        assert code == 200 and metadata["classes"] and metadata["score_budget"] == 24
        from test_hosted_runtime import hero_payload

        payload = {
            "operation": uuid4().hex,
            "session_id": "",
            "kind": "create",
            "payload": hero_payload(),
            "version": 0,
        }
        code, accepted = post(port, "/api/v1/hosted/job", payload, token)
        assert code == 200
        wait_for(
            qt_app, lambda: store.status(token, accepted["job_id"])["status"] in {"done", "failed"}
        )
        code, result = post(
            port, "/api/v1/hosted/job-status", {"job_id": accepted["job_id"]}, token
        )
        assert code == 200 and result["status"] == "done", result
        assert result["view"]["hero"] == "Лея"
        assert not {"body", "_origin", "salt", "verifier", "rng", "seed"}.intersection(
            result["view"]
        )
        code, retry = post(port, "/api/v1/hosted/job", payload, token)
        assert code == 200 and retry["job_id"] == accepted["job_id"] and not retry["new"]
        tampered = payload | {"operation": uuid4().hex, "payload": hero_payload() | {"seed": 1}}
        assert post(port, "/api/v1/hosted/job", tampered, token)[0] == 400
        assert (
            post(port, "/api/v1/hosted/view", {"session_id": accepted["session_id"]}, admin)[0]
            == 404
        )
    finally:
        public.shutdown()
        public.server_close()
        public_thread.join(timeout=3)
        runtime.shutdown()
        control.shutdown()
        control.server_close()
        control_thread.join(timeout=3)
