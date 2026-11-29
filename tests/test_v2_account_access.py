"""V2 roles, permissions, billing and the desktop entry points."""

import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from test_adventure import hero, started
from test_local_narrator import wait_for

from rpg_vkr.account_client import AccountClient, AccountError
from rpg_vkr.storage.campaigns import CampaignRepository
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.v2_accounts import CampaignAccess, account_save_root
from rpg_vkr.ui.workspace_tools import HistoryTextEdit
from server.campaign_accounts import HOUR_MS, LEASE_MS, CampaignAccounts
from server.gateway import Denied
from server.v2_accounts import AccountServer

PASSWORD = "test-credential-2026"


class Clock:
    value = 1_000

    def __call__(self):
        return self.value


@pytest.fixture
def service(tmp_path):
    clock = Clock()
    accounts = CampaignAccounts(tmp_path / "v2.sqlite3", clock=clock)
    accounts.provision_admin("owner", PASSWORD)
    accounts.register("Player", PASSWORD, PASSWORD)
    admin = accounts.login("owner", PASSWORD)["token"]
    player = accounts.login(" PLAYER ", PASSWORD)["token"]
    return accounts, clock, admin, player


def test_save_namespace_survives_restart_and_isolates_windows_aliases(service, tmp_path):
    accounts, clock, _, player = service
    first = account_save_root(tmp_path, accounts.profile(player))
    first.mkdir(parents=True)
    accounts.register("player.", PASSWORD, PASSWORD)
    dotted = account_save_root(tmp_path, accounts.login("player.", PASSWORD))
    dotted.mkdir(parents=True)
    assert not first.samefile(dotted)
    restarted = CampaignAccounts(accounts.path, clock=clock)
    assert account_save_root(tmp_path, restarted.profile(player)) == first
    other = CampaignAccounts(tmp_path / "separate.sqlite3", clock=clock)
    other.register("player", PASSWORD, PASSWORD)
    assert account_save_root(tmp_path, other.login("player", PASSWORD)) != first


def test_lease_is_authoritative_and_caps_crash_billing(service):
    accounts, clock, admin, player = service
    assert accounts.profile(player)["remaining_ms"] == 0
    with pytest.raises(Denied, match="time_exhausted"):
        accounts.start(player, "campaign-001", "lease-00001")
    with pytest.raises(Denied, match="admin_required"):
        accounts.grant(player, "player", 100, "grant-00001", "testing")
    accounts.grant(admin, "player", 100, "grant-00001", "testing")
    accounts.grant(admin, "player", 100, "grant-00001", "testing")
    clock.value += 1000  # Menu/draft time is free.
    assert accounts.profile(player)["remaining_ms"] == 100_000
    first = accounts.start(player, "campaign-001", "lease-00001")
    assert accounts.start(player, "campaign-001", "lease-00001") == first
    other = accounts.login("player", PASSWORD)["token"]
    with pytest.raises(Denied, match="campaign_already_open"):
        accounts.start(other, "campaign-001", "lease-00002")
    with pytest.raises(Denied, match="campaign_access_denied"):
        accounts.heartbeat(other, "lease-00001")
    clock.value += 10
    accounts.heartbeat(player, "lease-00001")
    clock.value += 600
    data = accounts.profile(player, history=True)
    assert data["active"] is None
    assert data["remaining_ms"] == 100_000 - 10_000 - LEASE_MS
    assert sum(row["amount"] for row in data["ledger"]) == data["remaining_ms"]
    assert accounts.heartbeat(player, "lease-00001", closing_play=True)["active"] is None


def test_requests_roles_password_and_exhaustion(service):
    accounts, clock, admin, player = service
    assert accounts.request_time(player, 5, "request-001")["status"] == "pending"
    with pytest.raises(Denied, match="admin_required"):
        accounts.resolve_request(player, "request-001", "approved")
    for _ in range(2):
        assert accounts.resolve_request(admin, "request-001", "approved")["status"] == "approved"
    assert accounts.profile(player)["remaining_ms"] == 5 * HOUR_MS
    accounts.grant(admin, "player", -(5 * 3600 - 12), "grant-00002", "testing")
    accounts.start(player, "campaign-001", "lease-00001")
    clock.value += 3
    accounts.confirmed_wait("lease-00001", True)
    clock.value += 7
    accounts.confirmed_wait("lease-00001", False)
    clock.value += 15
    profile = accounts.heartbeat(player, "lease-00001")
    assert profile["remaining_ms"] == 0 and profile["active"] is None
    accounts.manage(admin, "player", "TESTER", False)
    with pytest.raises(Denied, match="session_invalid"):
        accounts.profile(player)
    token = accounts.login("player", PASSWORD)["token"]
    assert accounts.profile(token)["remaining_ms"] is None
    accounts.change_password(token, PASSWORD, "new-password", "new-password")
    with pytest.raises(Denied, match="session_invalid"):
        accounts.profile(token)
    assert accounts.login("player", "new-password")["role"] == "TESTER"
    assert PASSWORD.encode() not in accounts.path.read_bytes()


@contextmanager
def running(accounts):
    with AccountServer(accounts, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield AccountClient(server.server_port)
        finally:
            server.shutdown()
            thread.join(5)


def test_admin_revocation_charges_once_and_retry_preserves_a_new_session(service):
    accounts, clock, admin, player = service
    accounts.grant(admin, "player", 100, "grant-revoke", "testing")
    accounts.start(player, "world-revoked", "lease-revoked")
    clock.value += 2
    with running(accounts) as client:
        client.token = player
        with pytest.raises(AccountError, match="admin_required"):
            client.call("revoke", name="player", operation="revoke-first")
        client.token = admin
        assert (
            client.call("revoke", name="player", operation="revoke-first")["remaining_ms"] == 98000
        )
        with pytest.raises(Denied, match="session_invalid"):
            accounts.profile(player)
        second = accounts.login("player", PASSWORD)["token"]
        accounts.start(second, "world-next", "lease-next")
        retry = client.call("revoke", name="player", operation="revoke-first")
        assert retry["active"]["id"] == "lease-next"
        assert [row["target"] for row in client.call("admin")["events"]] == ["player"]
        with pytest.raises(AccountError, match="account_change_denied"):
            client.call("revoke", name="owner", operation="revoke-owner")


def test_direct_api_and_desktop_gate(service, qt_app, tmp_path, monkeypatch):
    accounts, clock, admin, player = service
    monkeypatch.setattr(
        "server.v2_accounts.ModelRelay.list_models",
        lambda *_: {
            "models": [
                {
                    "type": "llm",
                    "loaded_instances": [
                        {
                            "id": "test-private-model-id",
                            "config": {"context_length": 32768},
                        }
                    ],
                }
            ],
        },
    )
    with running(accounts) as client:
        with pytest.raises(AccountError, match="session_invalid"):
            client.call("admin")
        client.token = player
        with pytest.raises(AccountError, match="admin_required"):
            client.call("admin")
        with pytest.raises(AccountError, match="route_not_found"):
            client.call("pause")
        w = MainWindow(session=hero(), saves=SaveSlots(tmp_path / "saves"), multiline_chat=True)
        w.account_access = access = CampaignAccess(
            w, client, tmp_path / "login.dpapi", client.call("profile")
        )
        from rpg_vkr.ui.creation_dialog import CreationDialog

        monkeypatch.setattr(
            CreationDialog, "exec", lambda *_: pytest.fail("zero time opened draft")
        )
        try:
            access.install()
            assert not w.developer_console.enter()
            status = access.connection_status
            status.check()
            wait_for(qt_app, status.button.isEnabled)
            assert status.text() == "Игровой сервис доступен\nВход подтверждён\nМастер готов"
            assert not w.save_buttons[1].isEnabled()
            w.save_slot(1)
            assert not w._saves.info(1).occupied
            w.new_character()
            assert not access.lease and not accounts.profile(player)["active"]
            accounts.grant(admin, "player", 12, "grant-00003", "testing")
            w._session = started()
            w._refresh_character()
            w.resume_session()
            w.show()
            w.activateWindow()
            qt_app.processEvents()
            assert access.lease and accounts.profile(player)["active"]
            assert w.save_buttons[1].isEnabled()
            lease = access.lease
            w.open_section("Настройки")
            assert w.tabs.tabText(w.tabs.currentIndex()) == "Настройки"
            assert access.lease == lease
            clock.value += 3
            QTest.keyClick(w, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            assert w.tabs.tabText(w.tabs.currentIndex()) == "Приключение"
            assert access.lease == lease
            QTest.keyClick(w, Qt.Key.Key_Escape)
            assert not access.lease
            assert accounts.profile(player)["remaining_ms"] == 9000
            w.focus_journal_search()
            assert w.tabs.tabText(w.tabs.currentIndex()) == "Главное меню"
            w.resume_session()
            clock.value += 9
            access.tick()
            assert not access.lease and accounts.profile(player)["remaining_ms"] == 0
            assert w.tabs.tabText(w.tabs.currentIndex()) == "Главное меню"
        finally:
            w._dirty = False
            w.close()
            qt_app.processEvents()


def test_all_developer_sections_open_for_server_admin(service, qt_app, tmp_path, monkeypatch):
    accounts, _, admin, _ = service
    with running(accounts) as client:
        client.token = admin
        window = MainWindow(session=started(), saves=SaveSlots(tmp_path / "saves"))
        window.account_access = CampaignAccess(
            window, client, tmp_path / "login.dpapi", client.call("profile")
        )
        try:
            window.account_access.install()
            assert window.developer_console.enter()
            center = window.developer_console.v2
            assert len(center.entries) == 17
            for section in center.entries:
                assert center.show_section(section)
                assert center.heading.text() == section
            assert center.show_section("Эксперименты")
            before = window._session.to_dict(), window._session.dice.checkpoint()
            panel = center.experiments
            panel.start()
            wait_for(qt_app, lambda: panel.run.isEnabled())
            assert panel.result["report"]["reproducible"]
            assert panel.result["initial_snapshot"] == before[0]
            assert (window._session.to_dict(), window._session.dice.checkpoint()) == before
            for suffix in ("json", "csv"):
                destination = tmp_path / f"experiment.{suffix}"
                monkeypatch.setattr(
                    "rpg_vkr.ui.v2_experiments.QFileDialog.getSaveFileName",
                    lambda *_, target=destination: (str(target), ""),
                )
                panel.save()
                contents = destination.read_text(encoding="utf-8-sig")
                if suffix == "json":
                    assert json.loads(contents)["report"]["reproducible"]
                else:
                    assert contents.count("look,") == 2
            assert center.show_section("Тестирование")
            center.start_health()
            wait_for(qt_app, lambda: center.health_button.isEnabled())
            assert center.health_result["Кампании SQLite"] == "ok"
            assert center.health_result["Ресурсы приложения"] > 0
            assert center.show_section("Память кампаний")
            backup = tmp_path / "backup.sqlite3"
            monkeypatch.setattr(
                "rpg_vkr.ui.v2_developer.QFileDialog.getSaveFileName",
                lambda *_: (str(backup), ""),
            )
            center.backup_campaigns()
            wait_for(qt_app, center.backup_button.isEnabled)
            assert "Копия SQLite проверена" in center.output.toPlainText()
            campaign = window._campaign_repository.identity(window._session)
            assert CampaignRepository(backup).load(campaign).to_dict() == before[0]
            saved = backup.read_bytes()
            center.backup_campaigns()
            wait_for(qt_app, center.backup_button.isEnabled)
            assert "Копия не создана" in center.output.toPlainText()
            assert backup.read_bytes() == saved
            window.account_access.clear_login()
            assert not window.developer_console.enter()
        finally:
            window._dirty = False
            window.close()
            qt_app.processEvents()


def test_server_uses_fifo_pauses_queued_players_and_rejects_overflow(service, monkeypatch):
    accounts, clock, admin, player = service
    players = {"player": player}
    for name in ("second", "third", "fourth", "fifth"):
        accounts.register(name, PASSWORD, PASSWORD)
        players[name] = accounts.login(name, PASSWORD)["token"]
    for name in players:
        accounts.grant(admin, name, 100, f"grant-{name}", "testing")
    first_started, release = threading.Event(), threading.Event()
    requests = []
    monkeypatch.setattr(
        "server.v2_accounts.HostMetrics.snapshot",
        lambda _: {"cpu_percent": 12.3, "ram": None, "gpus": None},
    )

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            assert self.path == "/api/v1/models"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"models":[{"key":"gemma"}]}')

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(json.loads(body)["model"])
            if len(requests) == 1:
                first_started.set()
                release.wait(5)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices":[]}')

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as upstream,
        AccountServer(accounts, 0, upstream.server_port) as gateway,
        ThreadPoolExecutor(4) as pool,
    ):
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (upstream, gateway)
        ]
        for thread in threads:
            thread.start()

        def send(token, lease, model):
            conn = http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=8)
            try:
                conn.request(
                    "POST",
                    "/api/v2/accounts/model-chat",
                    json.dumps({"model": model, "messages": [], "stream": False}),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + token,
                        "X-DND-Lease": lease,
                    },
                )
                reply = conn.getresponse()
                reply.read()
                return reply.status
            finally:
                conn.close()

        try:
            client = AccountClient(gateway.server_port)
            with pytest.raises(AccountError, match="session_invalid"):
                client.call("model-list")
            client.token = player
            assert client.call("model-list") == {"models": [{"key": "gemma"}]}
            for name, token in players.items():
                accounts.start(token, f"world-{name}", f"lease-{name}")
            first = pool.submit(send, player, "lease-player", "first")
            assert first_started.wait(5)
            queued = []
            for name in ("second", "third", "fourth"):
                lease = f"lease-{name}"
                queued.append(pool.submit(send, players[name], lease, name))
                deadline = time.monotonic() + 3
                waiting = False
                while time.monotonic() < deadline:
                    with accounts.transaction() as db:
                        waiting = db.execute(
                            "SELECT waiting FROM play WHERE id=?", (lease,)
                        ).fetchone()[0]
                    if waiting:
                        break
                    time.sleep(0.01)
                assert waiting
            assert requests == ["first"]
            assert send(players["second"], "lease-player", "forbidden") == 403
            assert send(players["fifth"], "lease-fifth", "overflow") == 503
            with pytest.raises(AccountError, match="admin_required"):
                client.call("monitor")
            client.token = admin
            monitor = client.call("monitor")
            assert monitor["queue"] == {"active": True, "waiting": 3, "capacity": 4}
            assert monitor["host"]["cpu_percent"] == 12.3
            clock.value += 10
            assert accounts.profile(player)["remaining_ms"] == 90_000
            for name in ("second", "third", "fourth"):
                assert accounts.profile(players[name])["remaining_ms"] == 100_000
            release.set()
            assert [future.result(timeout=5) for future in [first, *queued]] == [200] * 4
            assert requests == ["first", "second", "third", "fourth"]
            assert client.call("monitor")["queue"]["waiting"] == 0
        finally:
            release.set()
            for server in (gateway, upstream):
                server.shutdown()
            for thread in threads:
                thread.join(1)


def test_v2_chat_keeps_line_breaks_and_submits_once(qt_app):
    box = HistoryTextEdit()
    seen = []
    box.returnPressed.connect(lambda: seen.append(box.text()))
    box.setText("Иду к мосту.")
    QTest.keyClick(box, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    box.insertPlainText("Останавливаюсь у входа.")
    assert seen == []
    QTest.keyClick(box, Qt.Key.Key_Return)
    assert seen == ["Иду к мосту.\nОстанавливаюсь у входа."]
    box.remember(box.text())
    box.setText("Черновик")
    QTest.keyClick(box, Qt.Key.Key_Up, Qt.KeyboardModifier.ControlModifier)
    assert box.text() == seen[0]
    QTest.keyClick(box, Qt.Key.Key_Down, Qt.KeyboardModifier.ControlModifier)
    assert box.text() == "Черновик"
    box.set_send_mode(True)
    box.setText("Первое действие.")
    QTest.keyClick(box, Qt.Key.Key_Return)
    box.insertPlainText("Второе действие.")
    assert len(seen) == 1
    QTest.keyClick(box, Qt.Key.Key_Enter, Qt.KeyboardModifier.ControlModifier)
    assert seen[-1] == "Первое действие.\nВторое действие."


def test_v2_preferences_apply_cancel_reset_and_restart(qt_app, tmp_path):
    from rpg_vkr.ui.workspace_tools import ReadingPreferences, load_preferences

    saves = SaveSlots(tmp_path / "saves")
    window = MainWindow(saves=saves, multiline_chat=True)
    state = window._session.to_dict()
    try:
        window.action_input.setText("атаковать стражника")
        assert "сделает цель враждебной" in window.action_guidance.text()
        window.action_input.clear()
        window.chat_send_mode.setCurrentIndex(1)
        window.animation_mode.setCurrentIndex(2)
        assert not window.action_input.ctrl_enter
        assert window._reading_preferences.animations == 0
        assert not window._preferences_path.exists()
        window._cancel_reading()
        assert window.chat_send_mode.currentIndex() == window.animation_mode.currentIndex() == 0
        window.chat_send_mode.setCurrentIndex(1)
        window.fullscreen_preference.setChecked(True)
        window.autoscroll_preference.setChecked(False)
        window.background_preference.setChecked(False)
        window._save_reading()
        assert window.action_input.ctrl_enter
        assert window.fullscreen_action.isChecked()
        assert not window.world_creation_screen.background_art
        assert window._session.to_dict() == state
    finally:
        window.close()
    restarted = MainWindow(saves=saves, multiline_chat=True)
    try:
        assert restarted.action_input.ctrl_enter
        assert restarted.fullscreen_action.isChecked()
        assert not restarted.world_creation_screen.background_art
        assert not restarted._reading_preferences.journal_autoscroll
        restarted._leave_fullscreen()
        assert not restarted.fullscreen_action.isChecked()
        restarted._reset_reading()
        assert restarted.action_input.ctrl_enter
        restarted._save_reading()
        assert not restarted.action_input.ctrl_enter
        assert load_preferences(restarted._preferences_path) == (ReadingPreferences(), "")
    finally:
        restarted.close()
        qt_app.processEvents()


def test_v2_campaign_browser_archives_without_touching_snapshot(
    service, qt_app, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QInputDialog

    from rpg_vkr.ui.main_menu import continue_adventure

    accounts, _, _, player = service
    window = MainWindow(saves=SaveSlots(tmp_path / "saves"), multiline_chat=True)
    world = started()
    repo = window._campaign_repository
    repo.sync(world)
    campaign = repo.identity(world)
    with running(accounts) as client:
        client.token = player
        window.account_access = access = CampaignAccess(
            window, client, tmp_path / "login.dpapi", client.call("profile")
        )
        try:
            access.install()
            window.open_section("Сохранения")
            browser = window.campaign_browser
            assert browser.choice.currentData() == campaign
            assert world.current_place_name in browser.details.text()
            assert "Ходов 0" in browser.details.text()
            monkeypatch.setattr(
                QInputDialog, "getText", lambda *args, **kw: ("Поход на север", True)
            )
            browser.rename_button.click()
            browser.search.setText("ПОХОД НА СЕВЕР")
            assert browser.choice.currentData() == campaign
            window.recover_campaign.click()
            assert not access.lease and accounts.profile(player)["remaining_ms"] == 0
            browser.archive_button.click()
            assert browser.choice.count() == 0
            assert repo.browse(generated_only=True, limit=1) == []
            with pytest.raises(ValueError, match="из архива"):
                repo.load(campaign, allow_archived=False)
            assert repo.load(campaign).to_dict() == world.to_dict()
            browser.archived.setChecked(True)
            assert browser.choice.currentData() == campaign
            assert not window.recover_campaign.isEnabled()
            browser.archive_button.click()
            assert not repo.is_archived(campaign)
            browser.search.setText("Несуществующая кампания")
            chosen = []
            monkeypatch.setattr(
                "rpg_vkr.ui.adventure_panel.recover", lambda _, key: chosen.append(key)
            )
            window.open_section("Главное меню")
            continue_adventure(window)
            assert chosen == [campaign]
            assert repo.browse()[0].title == "Поход на север"
        finally:
            window.close()
            qt_app.processEvents()


def test_operator_initial_password_is_server_only_and_public_registration_stays_strict(tmp_path):
    accounts = CampaignAccounts(tmp_path / "accounts.sqlite3")
    accounts.configure_account("tester", "p!42", "USER")
    token = accounts.login("tester", "p!42")["token"]
    assert accounts.profile(token)["remaining_ms"] == 0
    with pytest.raises(Denied, match="invalid_password"):
        accounts.register("new-player", "p!42", "p!42")
    with accounts.transaction() as db:
        row = dict(db.execute("SELECT * FROM account WHERE name='tester'").fetchone())
        assert "password" not in row
        assert row["verifier"] != "p!42" and len(row["verifier"]) == 64
        assert "p!42" not in "\n".join(db.iterdump())
    accounts.change_password(token, "p!42", PASSWORD, PASSWORD)
    assert accounts.login("tester", PASSWORD)["name"] == "tester"


def test_operator_configuration_is_idempotent_and_password_reset_preserves_credit(service):
    accounts, _, admin, player = service
    accounts.grant(admin, "player", 3600, "provision-grant-001", "fixture")
    assert accounts.configure_account("player", PASSWORD, "USER")["changed"] is False
    assert accounts.profile(player)["remaining_ms"] == HOUR_MS
    assert accounts.configure_account("player", "p!42", "USER")["changed"] is True
    with pytest.raises(Denied, match="session_invalid"):
        accounts.profile(player)
    replacement = accounts.login("player", "p!42")["token"]
    assert accounts.profile(replacement)["remaining_ms"] == HOUR_MS
    from server.v2_accounts import routes

    assert "configure-account" not in routes(accounts)
