"""Thin GUI follows real server signup/time/hero state and keeps no local game database."""

import threading

from PySide6.QtWidgets import QDialog
from test_local_narrator import wait_for

from rpg_vkr.hosted_connection import HostedConnection, HostedProfile
from rpg_vkr.ui.hosted_client import HostedGame
from server.campaign_accounts import CampaignAccounts
from server.hosted_api import HostedAPI, HostedServer
from server.hosted_runtime import HostedRuntime
from server.hosted_store import HostedStore
from server.v2_accounts import AccountServer


def test_thin_client_logs_in_requests_hours_and_creates_hero_on_host(qt_app, tmp_path, monkeypatch):
    monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
    accounts = CampaignAccounts(tmp_path / "owner-private" / "accounts.sqlite3")
    accounts.configure_account("admin", "fixture-admin-password", "ADMIN")
    accounts.configure_account("tester", "p!42", "USER")
    admin = accounts.login("admin", "fixture-admin-password")["token"]
    store = HostedStore(accounts)
    control = AccountServer(accounts, port=0, model_port=0)
    control_thread = threading.Thread(target=control.serve_forever, daemon=True)
    control_thread.start()
    runtime = HostedRuntime(
        store, tmp_path / "owner-private", control.server_port, lambda: "not-loaded"
    )
    public = HostedServer(HostedAPI(store, runtime), port=0)
    public_thread = threading.Thread(target=public.serve_forever, daemon=True)
    public_thread.start()
    client_data = tmp_path / "client-settings-only"
    connection = HostedConnection(
        HostedProfile("owner", endpoint=f"http://127.0.0.1:{public.server_port}/api/v1"),
        client_data,
    )
    window = HostedGame(connection, client_data)
    window.show()
    try:
        window.login.password.setText("p!42")
        window.login.submit.click()
        wait_for(qt_app, lambda: window.profile is not None)
        assert window.profile["name"] == "tester" and window.profile["remaining_ms"] == 0
        assert not window.send.isEnabled()
        assert not window.login.password.text()
        window.open_account()
        window.ask_hours.click()
        wait_for(qt_app, lambda: bool(accounts.admin_overview(admin)["requests"]))
        request = accounts.admin_overview(admin)["requests"][0]
        accounts.resolve_request(admin, request["id"], "approved")
        window.refresh_profile()
        wait_for(qt_app, lambda: window.profile["remaining_ms"] > 0)
        window.go_menu()

        def accept_hero(dialog):
            dialog.name.setText("Лея")
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr("rpg_vkr.ui.hosted_client.HeroForm.exec", accept_hero)
        window.new_hero()
        wait_for(
            qt_app,
            lambda: bool(window.view) and not window.job_id and window.submission is None,
        )
        assert window.view["hero"] == "Лея" and not window.view["generated"]
        assert window.stack.currentWidget() is window.world
        assert len(store.list_sessions(connection.token)["sessions"]) == 1
        assert not hasattr(window, "_session")
        assert not list(client_data.rglob("*.sqlite3"))
        assert not list(client_data.rglob("*.gguf"))
        window.clear_login()
        assert not window.job_id and not window.connection.token and window.view is None
        assert not window.journal.toPlainText()
    finally:
        window.close()
        public.shutdown()
        public.server_close()
        runtime.shutdown()
        control.shutdown()
        control.server_close()
        public_thread.join(timeout=3)
        control_thread.join(timeout=3)
