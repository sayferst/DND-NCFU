"""Desktop account login and authoritative campaign lease lifecycle."""

import re
import threading
from uuid import uuid4

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
)

from rpg_vkr.account_client import AccountClient, AccountError
from rpg_vkr.model_runtime import RuntimeFailure
from rpg_vkr.model_runtime.lmstudio import loaded_models
from rpg_vkr.storage.connection import load_secret, save_secret, windows_credentials_available

MESSAGES = {
    "time_exhausted": "Игровое время закончилось. Можно подать запрос в личном кабинете.",
    "campaign_already_open": "У аккаунта уже открыта кампания.",
    "campaign_access_denied": "Игровая сессия недоступна.",
    "session_invalid": "Срок входа истёк или доступ отозван. Войдите снова.",
    "service_unavailable": "Сервер аккаунтов недоступен.",
    "login_failed": "Проверьте логин и пароль.",
    "login_throttled": "После нескольких ошибок вход временно ограничен. Подождите минуту.",
    "login_taken": "Этот логин уже используется.",
    "invalid_login": "Логин должен содержать от 3 до 32 латинских букв, цифр или знаков ._-.",
    "invalid_password": "Пароль должен содержать от 8 до 128 символов.",
    "password_mismatch": "Пароли не совпадают.",
    "request_pending": "Уже есть запрос на рассмотрении.",
    "admin_required": "Действие доступно администратору.",
    "invalid_prompt": "Дополнения должны содержать текст размером до 8 КБ в UTF-8.",
    "prompt_revision_not_found": "Редакция инструкций не найдена.",
    "prompt_preview_failed": "Модель не завершила пробный ответ.",
    "model_unavailable": "Мастер LM Studio недоступен.",
    "model_queue_full": "Очередь мастера заполнена.",
    "model_queue_timeout": "Истекло время ожидания очереди мастера.",
}


def error_text(error):
    return MESSAGES.get(str(error), "Операция отклонена сервером.")


def balance_text(value):
    if value is None:
        return "∞"
    hours, remainder = divmod((value + 999) // 1000, 3600)
    minute, second = divmod(remainder, 60)
    return f"{hours:02}:{minute:02}:{second:02}"


class ConnectionStatus(QLabel):
    checked = Signal(str)

    def __init__(self, account):
        super().__init__()
        self.account = account
        self.setWordWrap(True)
        self.button = QPushButton("Проверить подключение")
        self.button.clicked.connect(self.check)
        self.checked.connect(self.show_status)

    def check(self):
        client = AccountClient(self.account.client.port)
        client.token = self.account.client.token
        self.button.setEnabled(False)
        self.setText("Проверяем игровой сервис и мастера…")

        def work():
            try:
                profile = client.call("profile")
            except AccountError as error:
                text = error_text(error)
            else:
                game = (
                    "Игровая сессия открыта" if profile.get("active") else "Игровой сервис доступен"
                )
                try:
                    models = loaded_models(client.call("model-list"))
                except (AccountError, RuntimeFailure):
                    model = "Мастер недоступен"
                else:
                    model = "Мастер готов" if models else "Модель мастера не загружена"
                text = f"{game}\nВход подтверждён\n{model}"
            try:
                self.checked.emit(text)
            except RuntimeError:
                pass  # The settings window can close while this request is pending.

        threading.Thread(target=work, daemon=True).start()

    def show_status(self, text):
        self.setText(text)
        self.button.setEnabled(True)


class Login(QDialog):
    result = Signal(object, bool)

    def __init__(self, client, path):
        super().__init__()
        self.client, self.path = client, path
        self.profile = None
        self.setWindowTitle("DND-NCFU · Вход")
        self.setMinimumWidth(420)
        layout = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setMaxLength(32)
        self.password = QLineEdit()
        self.repeat = QLineEdit()
        for entry in (self.password, self.repeat):
            entry.setEchoMode(QLineEdit.EchoMode.Password)
            entry.setMaxLength(128)
        layout.addRow("Логин", self.name)
        layout.addRow("Пароль", self.password)
        layout.addRow("Повтор пароля при регистрации", self.repeat)
        reveal = QCheckBox("Показать пароль")
        reveal.toggled.connect(self.reveal)
        layout.addRow(reveal)
        self.remember = QCheckBox("Запомнить аккаунт на этом ПК")
        self.remember.setEnabled(windows_credentials_available())
        layout.addRow(self.remember)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addRow(self.status)
        self.enter = QPushButton("Войти")
        self.register = QPushButton("Зарегистрироваться")
        layout.addRow(self.enter, self.register)
        self.enter.clicked.connect(lambda: self.submit(False))
        self.register.clicked.connect(lambda: self.submit(True))
        self.password.returnPressed.connect(lambda: self.submit(False))
        self.result.connect(self.apply_result)
        self.busy = False

    def reveal(self, shown):
        mode = QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
        for entry in (self.password, self.repeat):
            entry.setEchoMode(mode)

    def submit(self, registering):
        if self.busy:
            return
        self.busy = True
        self.enter.setEnabled(False)
        self.register.setEnabled(False)
        name, password, repeat = self.name.text(), self.password.text(), self.repeat.text()
        remember = self.remember.isChecked()
        self.password.clear()
        self.repeat.clear()
        self.status.setText("Проверяем учётную запись…")

        def work():
            try:
                if registering:
                    self.client.call("register", name=name, password=password, confirmation=repeat)
                value = self.client.call("login", name=name, password=password)
            except AccountError as error:
                value = error
            try:
                self.result.emit(value, remember)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def apply_result(self, value, remember):
        self.enter.setEnabled(True)
        self.register.setEnabled(True)
        self.busy = False
        if not self.isVisible():
            return
        if isinstance(value, AccountError):
            self.status.setText(error_text(value))
            return
        token = value.get("token", "")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,80}", token):
            self.status.setText("Сервер вернул неверный ответ.")
            return
        self.client.token = token
        try:
            if remember:
                save_secret(self.path, token)
            else:
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError):
            QMessageBox.warning(self, "Вход выполнен", "Не удалось изменить сохранённый вход.")
        self.profile = value
        self.accept()


def account_save_root(data, profile):
    name = profile.get("name", "")
    installation = profile.get("installation", "")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_.-]{3,32}", name):
        raise AccountError("invalid_response")
    if not isinstance(installation, str) or not re.fullmatch(r"[0-9a-f]{32}", installation):
        raise AccountError("invalid_response")
    # Encoding retains trailing periods and cannot produce a reserved Windows name.
    return data / "v2-accounts" / installation / name.encode("ascii").hex()


def launch(port, data):
    from rpg_vkr.storage.slots import SaveSlots
    from rpg_vkr.ui.main_window import MainWindow

    client = AccountClient(port)
    path = data / f"v2-account-{port}.dpapi"
    client.token = load_secret(path)
    profile = None
    if client.token:
        try:
            profile = client.call("profile")
        except AccountError:
            client.token = ""
    if profile is None:
        dialog = Login(client, path)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        profile = dialog.profile
    root = account_save_root(data, profile)
    window = MainWindow(saves=SaveSlots(root / "saves"), multiline_chat=True)
    window.account_access = CampaignAccess(window, client, path, profile)
    window.account_access.install()
    return window


class CampaignAccess:
    def __init__(self, window, client, credential, profile):
        self.window, self.client, self.credential = window, client, credential
        self.profile = profile
        self.lease = self.campaign = ""
        self.timer = QTimer(window)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self.tick)
        self.status = QLabel()
        self.play_status = QLabel()

    def install(self):
        from rpg_vkr.ui.narrator_panel import find_models

        w = self.window
        w.ai_provider.setCurrentIndex(w.ai_provider.findData("lmstudio"))
        for index in reversed(range(w.ai_provider.count())):
            if w.ai_provider.itemData(index) != "lmstudio":
                w.ai_provider.removeItem(index)
        w.enable_local_narrator.setChecked(True)
        w.flash_enabled.setEnabled(False)
        w.ollama.lmstudio_relay = lambda: (self.client.port, self.client.token, self.lease)
        w.developer_console.access.authorized = self.is_admin
        menu = w.notifications.menu
        menu.developer_button.setVisible(self.is_admin)
        button = QPushButton("Мой аккаунт")
        button.clicked.connect(self.show_account)
        menu.add_menu_action(button)
        self.status.setWordWrap(True)
        menu.notice_layout.addWidget(self.status)
        w.statusBar().addPermanentWidget(self.play_status)
        self.connection_status = ConnectionStatus(self)
        w.settings_form.addRow(self.connection_status.button, self.connection_status)
        self.update(self.profile)
        w._refresh_slots()
        QTimer.singleShot(
            0, w, lambda: find_models(w) if not getattr(w, "_closing", False) else None
        )

    @property
    def is_admin(self):
        return self.profile.get("role") == "ADMIN"

    def update(self, profile):
        previous = self.profile.get("remaining_ms")
        self.profile = profile
        remaining = balance_text(profile["remaining_ms"])
        self.status.setText(f"{profile['name']} · {profile['role']} · {remaining}")
        self.play_status.setText(f"Игровое время · {remaining}")
        current = profile["remaining_ms"]
        if (previous == 0) != (current == 0):
            self.window._refresh_slots()
        if self.lease and type(previous) is int and type(current) is int and current > 0:
            threshold = next((m for m in (1, 5, 15) if previous > m * 60_000 >= current), None)
            if threshold:
                self.window.statusBar().showMessage(
                    f"Осталось не более {threshold} мин игрового времени.", 8000
                )

    def call(self, action, **values):
        try:
            return self.client.call(action, **values)
        except AccountError as error:
            self.window.statusBar().showMessage(error_text(error), 8000)
            return None

    def can_draft(self):
        profile = self.call("profile")
        if profile is None:
            return False
        self.update(profile)
        if profile["remaining_ms"] == 0:
            self.window.statusBar().showMessage(MESSAGES["time_exhausted"], 8000)
            return False
        return True

    def start(self, session):
        campaign = session.campaign.world_id
        if self.lease:
            if self.campaign == campaign:
                return self.check()
            self.leave()
        operation = uuid4().hex
        profile = self.call("start", campaign=campaign, operation=operation)
        if profile is None:
            return False
        self.lease, self.campaign = operation, campaign
        self.update(profile)
        self.timer.start()
        return True

    def check(self):
        if not self.lease:
            return False
        profile = self.call("heartbeat", lease=self.lease)
        if profile is not None:
            self.update(profile)
            if (profile["active"] or {}).get("id") == self.lease:
                return True
        return False

    def tick(self):
        if self.lease and not self.check():
            self.leave()
            self.window.open_section("Главное меню")
            self.window.statusBar().showMessage("Игровая сессия закрыта. Проверьте время и связь.")

    def leave(self):
        if not self.lease:
            return
        from rpg_vkr.ui.narrator_panel import cancel_narration

        lease, self.lease, self.campaign = self.lease, "", ""
        self.timer.stop()
        cancel_narration(self.window)
        self.window._persist_campaign()
        profile = self.call("finish", lease=lease)
        if profile is not None:
            self.update(profile)

    def logout(self):
        self.leave()
        if self.call("logout") is not None:
            self.clear_login()
            self.window.close()

    def clear_login(self):
        self.client.token = ""
        self.window.developer_console.access.authorized = False
        try:
            self.credential.unlink(missing_ok=True)
        except OSError:
            self.window.statusBar().showMessage("Не удалось удалить локальный файл входа.")

    def show_account(self):
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Мой аккаунт")
        form = QFormLayout(dialog)
        info = QLabel()
        history = QPlainTextEdit()
        history.setReadOnly(True)
        form.addRow(info)
        form.addRow("История", history)
        hours = QComboBox()
        for amount in (5, 10, 20):
            hours.addItem(f"{amount} ч", amount)
        request, cancel = QPushButton("Запросить время"), QPushButton("Отозвать запрос")
        form.addRow(request, hours)
        form.addRow(cancel)
        buttons = QPushButton("Изменить пароль"), QPushButton("Выйти из аккаунта")
        form.addRow(*buttons)
        pending = None

        def refresh():
            nonlocal pending
            value = self.call("history")
            if value is None:
                info.setText("Не удалось загрузить данные аккаунта.")
                request.setEnabled(False)
                cancel.setEnabled(False)
                return
            self.update(value)
            info.setText(self.status.text())
            pending = next((r for r in value["requests"] if r["status"] == "pending"), None)
            request.setEnabled(pending is None and value["role"] == "USER")
            cancel.setEnabled(pending is not None)
            history.setPlainText(
                "\n".join(
                    [f"{r['hours']} ч · {r['status']}" for r in value["requests"]]
                    + [f"{r['amount'] / 1000:+g} с · {r['reason']}" for r in value["ledger"]]
                )
            )

        def send():
            self.call("request-time", hours=hours.currentData(), operation=uuid4().hex)
            refresh()

        def withdraw():
            if pending:
                self.call("resolve-request", operation=pending["id"], decision="cancelled")
                refresh()

        def password():
            fields = []
            for label in ("Текущий пароль", "Новый пароль", "Повторите новый пароль"):
                value, ok = QInputDialog.getText(
                    dialog, dialog.windowTitle(), label, QLineEdit.EchoMode.Password
                )
                if not ok:
                    return
                fields.append(value)
            if self.call("password", old=fields[0], new=fields[1], confirmation=fields[2]):
                self.clear_login()
                dialog.accept()
                self.window.close()

        request.clicked.connect(send)
        cancel.clicked.connect(withdraw)
        buttons[0].clicked.connect(password)
        buttons[1].clicked.connect(lambda: (dialog.accept(), self.logout()))
        refresh()
        dialog.exec()


def active(window):
    account = getattr(window, "account_access", None)
    return account is None or account.check()
