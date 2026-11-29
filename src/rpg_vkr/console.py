"""Owner-only desktop console, sharing the existing model and prompt control panels."""

import argparse
import json
import os
import threading
from pathlib import Path

from PySide6.QtCore import QDateTime, QLockFile, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.account_client import AccountClient, AccountError
from rpg_vkr.resources import data_directory, resource_path
from rpg_vkr.ui.theme import apply_theme


def owner_settings():
    root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DND-NCFU"
    path = root / "owner-server.json"
    try:
        if path.stat().st_size > 4096:
            raise ValueError("Owner configuration is too large")
        result = json.loads(path.read_text(encoding="utf-8"))
        directory = Path(result["data_dir"])
        if not directory.is_absolute():
            raise ValueError("Owner data directory must be absolute")
        return directory
    except FileNotFoundError:
        return data_directory()


class OwnerConsole(QMainWindow):
    refreshed = Signal(object)
    decided = Signal(object)

    def __init__(self, controller, *, owned_server=None):
        super().__init__()
        self.controller, self.owned_server = controller, owned_server
        self.public_server = self.game_runtime = None
        self.tunnel = None
        self._polling = self._deciding = self._closing = False
        self.rows = []
        self.setWindowTitle("consoleDND · Панель владельца")
        self.resize(1360, 900)
        self.setMinimumSize(860, 640)
        apply_theme(self, controller._reading_preferences.theme)
        controller.statusBar().messageChanged.connect(self.statusBar().showMessage)
        if not controller.account_access.is_admin:
            raise PermissionError("Панель доступна только администратору сервера.")
        if not controller.developer_console.enter("Обзор"):
            raise AccountError("service_unavailable")
        self.developer = controller.developer_console.v2
        self.pages = QTabWidget()
        self.setCentralWidget(self.pages)
        self.pages.addTab(self.developer, "Управление игрой и моделью")
        requests = QWidget()
        layout = QVBoxLayout(requests)
        self.summary = QLabel("Загружаем заявки с сервера…")
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Игрок", "Запрошено часов", "Отправлено"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        from PySide6.QtWidgets import QHBoxLayout

        row = QHBoxLayout()
        self.approve, self.reject = QPushButton("Одобрить часы"), QPushButton("Отклонить")
        self.approve.setProperty("primary", True)
        refresh = QPushButton("Обновить")
        for button in (self.approve, self.reject, refresh):
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(QLabel("Время начисляет сервер. Повторное одобрение не удваивает баланс."))
        self.pages.addTab(requests, "Заявки на часы")
        self.approve.clicked.connect(lambda: self.decide("approved"))
        self.reject.clicked.connect(lambda: self.decide("rejected"))
        refresh.clicked.connect(self.poll)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.refreshed.connect(self.show_overview)
        self.decided.connect(self.finish_decision)
        self.timer = QTimer(self)
        self.timer.setInterval(10_000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.selection_changed()
        self.poll()

    def client(self):
        result = AccountClient(self.controller.account_access.client.port)
        result.token = self.controller.account_access.client.token
        return result

    def poll(self):
        if self._polling or self._closing:
            return
        self._polling = True
        client = self.client()

        def work():
            try:
                result = client.call("admin")
            except AccountError as error:
                result = {"error": str(error)}
            try:
                self.refreshed.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def show_overview(self, result):
        self._polling = False
        if self._closing:
            return
        if "error" in result:
            self.summary.setText("Не удалось загрузить заявки. Проверьте сервер и вход.")
            return
        previous = self.table.currentRow()
        selected = self.rows[previous]["id"] if 0 <= previous < len(self.rows) else None
        self.table.clearSelection()
        self.rows = result["requests"]
        self.table.setRowCount(len(self.rows))
        for index, request in enumerate(self.rows):
            values = (
                request["account"],
                str(request["hours"]),
                QDateTime.fromMSecsSinceEpoch(request["at"]).toString("dd.MM.yyyy HH:mm"),
            )
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(value))
        restored = next((i for i, row in enumerate(self.rows) if row["id"] == selected), -1)
        self.table.setCurrentCell(restored, 0 if restored >= 0 else -1)
        self.summary.setText(
            f"Пользователей: {len(result['accounts'])} · Ожидают: {len(self.rows)}"
        )
        self.pages.setTabText(1, f"Заявки на часы · {len(self.rows)}")
        self.selection_changed()

    def selection_changed(self):
        enabled = 0 <= self.table.currentRow() < len(self.rows) and not self._deciding
        self.approve.setEnabled(enabled)
        self.reject.setEnabled(enabled)

    def decide(self, decision):
        index = self.table.currentRow()
        if self._deciding or not 0 <= index < len(self.rows):
            return
        request = self.rows[index]
        self._deciding = True
        self.selection_changed()
        client = self.client()

        def work():
            try:
                result = client.call("resolve-request", operation=request["id"], decision=decision)
            except AccountError as error:
                result = {"error": str(error)}
            try:
                self.decided.emit(result)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def finish_decision(self, result):
        self._deciding = False
        if self._closing:
            return
        self.statusBar().showMessage(
            "Не удалось обработать заявку. Обновите список."
            if "error" in result
            else "Сервер обработал заявку.",
            6000,
        )
        self.selection_changed()
        self.poll()

    def closeEvent(self, event):
        self._closing = True
        if self.tunnel:
            self.tunnel.stop()
        self.timer.stop()
        if self.public_server:
            self.public_server.shutdown()
            self.public_server.server_close()
        if self.game_runtime:
            self.game_runtime.shutdown()
        self.controller.close()
        if self.owned_server:
            self.owned_server.shutdown()
            self.owned_server.server_close()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--model-port", type=int, default=1234)
    parser.add_argument("--game-port", type=int, default=8787)
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("consoleDND")
    app.setWindowIcon(QIcon(str(resource_path("rpg_vkr/ui/assets/DND-NCFU.ico"))))
    apply_theme(app, "Тёмная")
    if args.smoke_test:
        from rpg_vkr.console_probe import smoke_test
        from rpg_vkr.self_check import write_report

        write_report(args.report, smoke_test(app))
        return 0
    from server.campaign_accounts import CampaignAccounts
    from server.v2_accounts import AccountServer

    data = args.data_dir or owner_settings()
    data.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data / "consoleDND.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None, "consoleDND", "Панель владельца уже запущена.")
        return 0
    app._owner_console_lock = lock
    accounts = CampaignAccounts(data / "access-v2.sqlite3")
    with accounts.transaction() as db:
        has_admin = db.execute("SELECT 1 FROM account WHERE role='ADMIN'").fetchone()
    if not has_admin:
        QMessageBox.information(
            None,
            "Начальная настройка сервера",
            "На этом сервере ещё нет администратора. Создайте его локальной командой "
            "configure-account перед первым входом. Пароли не поставляются в приложении.",
        )
        return 1
    owned = None
    try:
        owned = AccountServer(accounts, args.port, args.model_port)
    except OSError:
        # An already running local service may be used after normal authentication.
        pass
    else:
        threading.Thread(target=owned.serve_forever, daemon=True).start()
    from rpg_vkr.ui.v2_accounts import launch

    app.setQuitOnLastWindowClosed(False)
    try:
        controller = launch(args.port, data)
    finally:
        app.setQuitOnLastWindowClosed(True)
    if controller is None:
        if owned:
            owned.shutdown()
            owned.server_close()
        return 0
    if not controller.account_access.is_admin:
        QMessageBox.warning(None, "Панель владельца", "Войдите в учётную запись администратора.")
        controller.close()
        if owned:
            owned.shutdown()
            owned.server_close()
        return 1
    if controller.account_access.profile.get("installation") != accounts.installation:
        QMessageBox.warning(
            None, "Панель владельца", "Порт занят сервером с другой базой аккаунтов."
        )
        controller.close()
        if owned:
            owned.shutdown()
            owned.server_close()
        return 1
    console = OwnerConsole(controller, owned_server=owned)
    from server.hosted_api import HostedAPI, HostedServer
    from server.hosted_identity import HostIdentity
    from server.hosted_runtime import HostedRuntime
    from server.hosted_store import HostedStore
    from server.hosted_tunnel import HostedTunnel

    store = HostedStore(accounts)
    runtime = HostedRuntime(
        store, data, args.port, lambda: controller.local_model.currentText(), console
    )
    try:
        identity = HostIdentity(data, accounts.installation)
        public = HostedServer(HostedAPI(store, runtime, identity=identity), port=args.game_port)
    except OSError:
        # Another instance may already own the listener. Never recover its live jobs.
        runtime.timer.stop()
        console.statusBar().showMessage("Игровой порт уже занят. Проверьте работающую консоль.")
    else:
        store.recover_pending()
        console.public_server, console.game_runtime = public, runtime
        threading.Thread(target=public.serve_forever, daemon=True).start()
        console.statusBar().showMessage(
            f"Игровой сервер запущен · локальный порт {public.server_port}"
        )
        network = QWidget()
        network_layout = QVBoxLayout(network)
        network_status = QLabel("Локальная игра доступна. Для тестеров включите внешний доступ.")
        network_status.setWordWrap(True)
        network_layout.addWidget(network_status)
        reconnect = QPushButton("Подключить заново")
        network_layout.addWidget(reconnect)
        network_layout.addStretch()
        console.pages.addTab(network, "Подключение тестеров")
        tunnel = HostedTunnel(identity, data, public.server_port, console)
        console.tunnel = tunnel
        tunnel.changed.connect(
            lambda text, url: network_status.setText(text + ("\n" + url if url else ""))
        )
        reconnect.clicked.connect(tunnel.start)
        QTimer.singleShot(1500, tunnel.start)
    console.show()
    app._owner_console = console
    return app.exec()
