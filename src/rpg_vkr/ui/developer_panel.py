"""One authenticated console reusing the original Master and Artist widgets."""

import json
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.build_info import VERSION
from rpg_vkr.ui.developer_access import DeveloperAccess

TECHNICAL = {"Мастер", "Рассказчик", "Художник", "Разработчик"}


def plain(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class DeveloperConsole(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.access = DeveloperAccess(window._saves.directory.parent / "developer-access.json")
        self.pages = QTabWidget()
        self.pages.setUsesScrollButtons(True)
        self.originals = {}
        layout = QVBoxLayout(self)
        layout.addWidget(plain("КОНСОЛЬ РАЗРАБОТЧИКА · локальный доступ к настройкам"))
        layout.addWidget(self.pages, 1)
        # Reparent, do not duplicate controllers or forms.
        for name in ("Мастер", "Художник"):
            for index in range(window.tabs.count()):
                if window.tabs.tabText(index) == name:
                    page = window.tabs.widget(index)
                    window.tabs.removeTab(index)
                    self.originals[name] = page
                    self.pages.addTab(page, "ИИ-" + name.lower())
                    break
        self.connection = QWidget()
        form = QFormLayout(self.connection)
        self.connection_info = plain(
            "Подключение владельца: настройки в «ИИ-мастер» и «ИИ-художник»."
        )
        form.addRow(self.connection_info)
        self.personal_api_button = QPushButton("Перейти на собственные API-ключи")
        self.personal_api_button.clicked.connect(self.use_personal_api)
        form.addRow(self.personal_api_button)
        gateway_check = QPushButton("Проверить игровой шлюз · без генерации")
        gateway_check.clicked.connect(self.check_gateway)
        form.addRow(gateway_check)
        # Remove technical shortcuts from player settings too.
        for button in (window.flash_configure,):
            window.settings_form.removeWidget(button)
            form.addRow(button)
        for button in window.findChildren(QPushButton):
            if button.text().startswith("Открыть Художника:"):
                window.settings_form.removeWidget(button)
                form.addRow(button)
        self.pages.addTab(self.connection, "Подключения")
        self.budget = QWidget()
        budget_layout = QVBoxLayout(self.budget)
        self.budget_info = plain("")
        budget_layout.addWidget(self.budget_info)
        self.open_budget = QPushButton("Бюджет и история изображений")
        self.open_budget.clicked.connect(lambda: window.artist_panel.show_budget())
        budget_layout.addWidget(self.open_budget)
        budget_layout.addStretch()
        self.pages.addTab(self.budget, "Бюджет и ограничения")
        diagnostics = QWidget()
        diag = QVBoxLayout(diagnostics)
        self.report = QTextBrowser()
        diag.addWidget(self.report)
        check = QPushButton("Self-check ресурсов · без сети")
        check.clicked.connect(self.self_check)
        diag.addWidget(check)
        export = QPushButton("Экспорт безопасного отчёта…")
        export.clicked.connect(self.export)
        diag.addWidget(export)
        self.pages.addTab(diagnostics, "Диагностика")
        testing = QWidget()
        testing_layout = QVBoxLayout(testing)
        testing_layout.addWidget(
            plain(
                "Закрытое тестирование: персональный отзывный допуск выдаётся серверной CLI. "
                "Локальный пароль не управляет сервером или общим бюджетом. "
                "Инструкция: docs/TESTER_GATEWAY.md."
            )
        )
        self.testing_info = plain("Профиль владельца. Сервер не проверялся.")
        testing_layout.addWidget(self.testing_info)
        testing_layout.addStretch()
        self.pages.addTab(testing, "Управление тестированием")
        change = QPushButton("Сменить локальный пароль…")
        change.clicked.connect(self.change_password)
        layout.addWidget(change)
        logout = QPushButton("Выйти из режима разработчика")
        logout.clicked.connect(self.logout)
        layout.addWidget(logout)
        self.pages.currentChanged.connect(lambda _: self.refresh())
        self._safe_report = {}

    def enter(self, name="Разработчик"):
        account = getattr(self.window, "account_access", None)
        if account is not None:
            if not account.is_admin:
                self.window.statusBar().showMessage("Раздел доступен администратору.")
                return False
            if not hasattr(self, "v2"):
                from rpg_vkr.ui.v2_developer import V2Developer

                layout = self.layout()
                for index in range(layout.count()):
                    layout.itemAt(index).widget().hide()
                self.v2 = V2Developer(self.window, self.originals["Мастер"])
                layout.addWidget(self.v2, 1)
            if not self.v2.show_section("Модель мастера" if name == "Мастер" else name):
                return False
            self.access.authorized = True
            self.window.tabs.setTabVisible(self.window.tabs.indexOf(self), True)
            self.window.tabs.setCurrentWidget(self)
            return True
        if (
            getattr(getattr(self.window, "release_profile", None), "account_login", False)
            and getattr(self.window, "_account_name", "") != "admin"
        ):
            self.window.statusBar().showMessage(
                "Консоль разработчика доступна учётной записи admin."
            )
            return False
        if (
            getattr(getattr(self.window, "release_profile", None), "account_login", False)
            and getattr(self.window, "_account_name", "") == "admin"
        ) or getattr(getattr(self.window, "release_profile", None), "mode", "") == "owner":
            self.access.authorized = True
        if not self.access.authorized:
            dialog = QDialog(self.window)
            dialog.setWindowTitle("Доступ разработчика")
            layout = QVBoxLayout(dialog)
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setAccessibleName("Пароль разработчика")
            layout.addWidget(field)
            status = plain("")
            layout.addWidget(status)
            buttons = QDialogButtonBox()
            login = buttons.addButton("Войти", QDialogButtonBox.ButtonRole.AcceptRole)
            cancel = buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
            cancel.clicked.connect(dialog.reject)
            layout.addWidget(buttons)

            def verify():
                if self.access.login(field.text()):
                    field.clear()
                    dialog.accept()
                else:
                    field.clear()
                    status.setText(
                        "Подождите 30 секунд."
                        if self.access.clock() < self.access.blocked_until
                        else "Неверный пароль"
                    )

            login.clicked.connect(verify)
            field.returnPressed.connect(verify)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
        if name in self.originals:
            self.pages.setCurrentWidget(self.originals[name])
        self.window.tabs.setTabVisible(self.window.tabs.indexOf(self), True)
        self.window.tabs.setCurrentWidget(self)
        self.refresh()
        return True

    def logout(self):
        self.access.logout()
        self.window.open_section("Главное меню")
        self.window.tabs.setTabVisible(self.window.tabs.indexOf(self), False)

    def use_personal_api(self):
        if not self.access.authorized:
            return
        if getattr(getattr(self.window, "release_profile", None), "account_login", False):
            self.connection_info.setText(
                "Ключи учётных записей настраиваются на хосте через SETUP_ACCOUNTS.bat."
            )
            return
        from rpg_vkr.deployment import ReleaseProfile
        from rpg_vkr.ui.flash_settings import disconnect
        from rpg_vkr.visuals.client import ImagesTransport

        window = self.window
        worker = getattr(window, "tester_connection_worker", None)
        if worker:
            worker.timer.stop()
        window.release_profile = ReleaseProfile()
        window._tester_endpoint = ""
        window._tester_token = ""
        disconnect(window)
        window.visuals.cancel()
        window.visuals.worker.transport = ImagesTransport()
        for page in self.originals.values():
            page.setEnabled(True)
        window.artist_panel.sync_key()
        self.connection_info.setText(
            "Собственные API включены для этого сеанса. Укажите ключ в «ИИ-мастер». "
            "Для отдельного ключа Художника снимите «Использовать ключ Мастера». "
            "Запросы оплачиваются по вашим ключам."
        )
        self.pages.setCurrentWidget(self.originals["Мастер"])

    def check_gateway(self):
        if not self.access.authorized:
            return
        from rpg_vkr.deployment import tester_token
        from rpg_vkr.narrative.routerai import RouterAIClient

        profile = getattr(self.window, "release_profile", None)
        if not profile or not getattr(self.window, "_tester_endpoint", profile.gateway):
            self.connection_info.setText("Игровой шлюз пока не задан в профиле сборки.")
            return
        if not hasattr(self, "gateway_client"):
            self.gateway_client = RouterAIClient(self)
            self.gateway_client.key_ready.connect(
                lambda value: self.connection_info.setText(
                    f"Шлюз ответил, допуск принят. Доступная квота: {value.remaining} ₽."
                )
            )
            self.gateway_client.failed.connect(self.connection_info.setText)
        if not tester_token(self.window):
            self.connection_info.setText("Для проверки нужен допуск тестировщика.")
            return
        self.connection_info.setText("Проверяется HTTPS-шлюз. Генерация не запускается.")
        self.gateway_client._get(
            getattr(self.window, "_tester_endpoint", profile.gateway) + "/key",
            "key",
            tester_token(self.window),
        )

    def refresh(self):
        if not self.access.authorized:
            return
        visual = getattr(self.window, "visuals", None)
        totals = visual.registry.totals() if visual else {}
        self._safe_report = {
            "version": VERSION,
            "sqlite": sqlite3.sqlite_version,
            "campaign_loaded": bool(self.window._session.generated_world),
            "saved_slots": [self.window._saves.path(i).exists() for i in (1, 2, 3)]
            if hasattr(self.window._saves, "path")
            else "см. Сохранения",
            "visual_totals": totals,
            "text_metrics": self.window.narrator_metrics.text(),
        }
        self.budget_info.setText(
            "Текст: "
            + self.window.narrator_metrics.text()
            + "\nИзображения: "
            + json.dumps(totals, ensure_ascii=False)
            + "\nЛокальные лимиты не заменяют серверные квоты тестировщиков."
        )
        self.report.setPlainText(json.dumps(self._safe_report, ensure_ascii=False, indent=2))

    def self_check(self):
        if not self.access.authorized:
            return
        from rpg_vkr.self_check import check_resources

        try:
            result = check_resources()
            # Do not export machine paths or environment details.
            self._safe_report["self_check"] = {k: result[k] for k in ("ok", "resources", "qt_tls")}
        except Exception:
            self._safe_report["self_check"] = {"ok": False}
        self.report.setPlainText(json.dumps(self._safe_report, ensure_ascii=False, indent=2))

    def export(self):
        if not self.access.authorized:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Безопасная диагностика", "diagnostics.json")
        if path:
            try:
                with open(path, "x", encoding="utf-8") as stream:
                    json.dump(self._safe_report, stream, ensure_ascii=False, indent=2)
            except OSError:
                self.report.setPlainText("Не удалось записать отчёт. Выберите новый файл.")

    def change_password(self):
        if not self.access.authorized:
            return
        current, ok = QInputDialog.getText(
            self, "Смена пароля", "Текущий пароль", QLineEdit.EchoMode.Password
        )
        if not ok:
            return
        replacement, ok = QInputDialog.getText(
            self, "Смена пароля", "Новый пароль · 8–128 символов", QLineEdit.EchoMode.Password
        )
        if ok:
            try:
                self.access.change_password(current, replacement)
                self.report.setPlainText(
                    "Пароль изменён. Вход после перезапуска потребует новый пароль."
                )
            except (ValueError, OSError) as error:
                self.report.setPlainText(str(error))


def install_developer(window):
    window.developer_console = DeveloperConsole(window)
    window.tabs.addTab(window.developer_console, "Разработчик")
    window.tabs.setTabVisible(window.tabs.indexOf(window.developer_console), False)
    # Rebuild hidden compatibility picker after original pages have been moved.
    window.navigation.blockSignals(True)
    window.navigation.clear()
    for i in range(window.tabs.count()):
        if window.tabs.tabText(i) != "Разработчик":
            window.navigation.addItem(window.tabs.tabText(i), i)
    window.navigation.blockSignals(False)
