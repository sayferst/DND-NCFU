"""Owner panel reads server requests; refreshing cannot approve a different player."""

import threading
from uuid import uuid4

from test_local_narrator import wait_for

from rpg_vkr.account_client import AccountClient
from rpg_vkr.console import OwnerConsole
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.v2_accounts import CampaignAccess
from server.campaign_accounts import HOUR_MS, CampaignAccounts
from server.v2_accounts import AccountServer


def test_owner_console_approves_on_server_and_preserves_unsaved_prompt(
    qt_app, tmp_path, monkeypatch
):
    monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
    accounts = CampaignAccounts(tmp_path / "accounts.sqlite3")
    accounts.provision_admin("admin", "fixture-owner-password")
    accounts.register("tester", "fixture-player-password", "fixture-player-password")
    accounts.register("another", "fixture-player-password", "fixture-player-password")
    admin = accounts.login("admin", "fixture-owner-password")
    tester = accounts.login("tester", "fixture-player-password")["token"]
    another = accounts.login("another", "fixture-player-password")["token"]
    first, second = uuid4().hex, uuid4().hex
    accounts.request_time(tester, 5, first)
    accounts.request_time(another, 10, second)
    server = AccountServer(accounts, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = AccountClient(server.server_port)
    client.token = admin["token"]
    controller = MainWindow(saves=SaveSlots(tmp_path / "saves"), multiline_chat=True)
    controller.account_access = CampaignAccess(controller, client, tmp_path / "token.dpapi", admin)
    controller.account_access.install()
    console = OwnerConsole(controller)
    console.show()
    try:
        wait_for(qt_app, lambda: not console._polling and len(console.rows) == 2)
        console.developer.prompt_studio.body.setPlainText("Несохранённый текст владельца")
        selected = next(i for i, row in enumerate(console.rows) if row["id"] == first)
        console.table.setCurrentCell(selected, 0)
        accounts.resolve_request(admin["token"], first, "approved")
        console.poll()
        wait_for(qt_app, lambda: not console._polling and len(console.rows) == 1)
        assert console.table.currentRow() == -1
        assert not console.approve.isEnabled()
        assert console.developer.prompt_studio.body.toPlainText() == "Несохранённый текст владельца"
        console.table.setCurrentCell(0, 0)
        console.approve.click()
        wait_for(
            qt_app, lambda: not console._polling and not console._deciding and not console.rows
        )
        assert accounts.profile(tester)["remaining_ms"] == 5 * HOUR_MS
        assert accounts.profile(another)["remaining_ms"] == 10 * HOUR_MS
        accounts.resolve_request(admin["token"], second, "approved")
        assert accounts.profile(another)["remaining_ms"] == 10 * HOUR_MS
    finally:
        console.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
