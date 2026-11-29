"""Network game window. It displays public views; all game operations run on the owner."""

import hashlib
import threading
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.hosted_connection import HostedError
from rpg_vkr.storage.connection import load_secret, save_secret
from rpg_vkr.ui.hosted_widgets import Backdrop, HeroForm, LoginPage, label
from rpg_vkr.ui.journal_colors import journal_palette
from rpg_vkr.ui.music import MusicControls
from rpg_vkr.ui.role_journal import RoleJournal
from rpg_vkr.ui.theme import apply_theme
from rpg_vkr.ui.workspace_tools import HistoryTextEdit, load_preferences, save_preferences
from rpg_vkr.ui.world_creation_screen import WorldCreationScreen

ERRORS = {
    "host_unavailable": (
        "Сервер недоступен. Проверьте интернет или дождитесь запуска сервера владельцем."
    ),
    "host_identity_failed": (
        "Не удалось подтвердить подлинность сервера. Данные входа не отправлены."
    ),
    "login_failed": "Неверный логин или пароль.",
    "login_throttled": "Слишком много попыток. Подождите минуту.",
    "too_many_requests": "Слишком частые запросы. Подождите немного.",
    "login_taken": "Этот логин уже занят.",
    "invalid_login": "Логин: 3–32 латинские буквы, цифры, . _ -",
    "invalid_password": "Для нового аккаунта нужен пароль от восьми символов.",
    "password_mismatch": "Пароли не совпадают.",
    "session_invalid": "Войдите в аккаунт заново.",
    "time_exhausted": "Игровое время закончилось. Запросите часы у владельца в разделе «Аккаунт».",
    "request_pending": "Заявка на часы уже ожидает решения владельца.",
    "campaign_already_open": "У аккаунта уже открыта другая игра. Завершите её перед продолжением.",
    "action_pending": "Мастер ещё обрабатывает предыдущий ход.",
    "host_queue_full": "Сервер занят. Попробуйте немного позже.",
    "model_unavailable": "Модель мастера не готова. Владелец должен запустить её на сервере.",
    "world_generation_failed": (
        "Мир пока не удалось завершить. Ваш герой сохранён; можно повторить создание."
    ),
    "server_restarted": "Сервер перезапустился. Незавершённый ход не применён; повторите попытку.",
    "host_stopped": "Владелец остановил сервер. Незавершённый ход не применён.",
    "action_cancelled": "Действие отменено.",
    "stale_session": "Состояние игры изменилось. Откройте её заново.",
    "slot_empty": "В этой ячейке пока нет сохранения.",
    "slot_occupied": "В ячейке уже есть сохранение.",
    "campaign_access_denied": "Игровой сеанс завершён. Откройте приключение заново.",
    "action_not_executed": "Мастер не завершил этот ход. Ввод сохранён; можно повторить попытку.",
    "game_action_unavailable": "Действие пока не удалось выполнить. Ввод сохранён.",
    "invalid_hero": "Проверьте имя, класс и распределение характеристик героя.",
}


def error_text(code):
    return ERRORS.get(str(code), "Не удалось выполнить запрос. Попробуйте ещё раз.")


class Requests(QObject):
    finished = Signal(int, object, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.serial = 0
        self.callbacks = {}
        self.finished.connect(self.deliver)

    def run(self, work, callback):
        self.serial += 1
        identity = self.serial
        self.callbacks[identity] = callback

        def execute():
            try:
                value, error = work(), ""
            except Exception as exc:
                value, error = None, str(exc)
            try:
                self.finished.emit(identity, value, error)
            except RuntimeError:
                pass

        threading.Thread(target=execute, daemon=True).start()

    def deliver(self, identity, value, error):
        callback = self.callbacks.pop(identity, None)
        if callback:
            callback(value, error)


class HostedGame(QMainWindow):
    def __init__(self, connection, directory):
        super().__init__()
        self.connection, self.directory = connection, directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.requests = Requests(self)
        self.generation = 0
        self.profile = self.view = None
        self.metadata = None
        self.lease = self.job_id = ""
        self.submission = None
        self.job_kind = ""
        self.polling = self.profile_busy = self.heartbeat_busy = False
        self.confirm_nonce = ""
        self.confirm_box = None
        self.confirm_response = None
        self.closing = False
        self.navigating = False
        self.slots = []
        self.preferences, _ = load_preferences(directory / "reading.json")
        key = connection.profile.public_key or connection.profile.endpoint
        self.token_file = directory / (
            "login-" + hashlib.sha256(key.encode()).hexdigest()[:16] + ".dpapi"
        )
        self.setWindowTitle("DND-NCFU · Ваша история")
        self.resize(1440, 900)
        self.setMinimumSize(720, 620)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.login = LoginPage()
        self.login.submitted.connect(self.authenticate)
        self.stack.addWidget(self.login)
        self.build_menu()
        self.build_game()
        self.build_account()
        self.build_settings()
        self.world = WorldCreationScreen()
        self.world.start_requested.connect(lambda: self.submit_job("world", {}))
        self.world.cancel_requested.connect(self.cancel_job)
        self.world.menu_requested.connect(self.go_menu)
        self.stack.addWidget(self.world)
        self.apply_reading()
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(1000)
        self.poll_timer.timeout.connect(self.poll_job)
        self.poll_timer.start()
        self.profile_timer = QTimer(self)
        self.profile_timer.setInterval(10_000)
        self.profile_timer.timeout.connect(self.refresh_profile)
        self.profile_timer.start()
        self.heartbeat_timer = QTimer(self)
        self.heartbeat_timer.setInterval(5000)
        self.heartbeat_timer.timeout.connect(self.heartbeat)
        self.heartbeat_timer.start()
        self.connection.token = load_secret(self.token_file)
        if self.connection.token:
            self.login.status.setText("Проверяем сохранённый вход…")
            self.refresh_profile(initial=True)
        else:
            self.stack.setCurrentWidget(self.login)
        self.update_controls()

    def call(self, route, callback, **payload):
        generation, token = self.generation, self.connection.token

        def finish(value, error):
            if not self.closing and self.generation == generation:
                callback(value, error)

        self.requests.run(lambda: self.connection.call(route, _token=token, **payload), finish)

    def notice(self, text):
        self.statusBar().showMessage(text, 12_000)
        self.connection_note.setText(text)

    def authenticate(self, name, password, confirmation, registering, remember):
        self.clear_login()
        generation = self.generation

        def work():
            if registering:
                self.connection.call(
                    "accounts/register",
                    _token="",
                    name=name,
                    password=password,
                    confirmation=confirmation,
                )
            return self.connection.call("accounts/login", _token="", name=name, password=password)

        def finish(value, error):
            if self.closing or generation != self.generation:
                return
            self.login.busy(False)
            if error:
                self.login.status.setText(error_text(error))
                return
            self.connection.token = value["token"]
            try:
                if remember:
                    save_secret(self.token_file, value["token"])
                else:
                    self.token_file.unlink(missing_ok=True)
            except OSError:
                self.notice("Вход выполнен, но запомнить его не удалось.")
            self.apply_profile(value)
            self.go_menu()
            self.resume_pending()

        self.requests.run(work, finish)

    def build_menu(self):
        self.menu = Backdrop()
        layout = QVBoxLayout(self.menu)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addStretch(2)
        title = label("DND-NCFU", heading=True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            "font-family:Georgia; font-size:46px; color:#edd6a7; letter-spacing:5px;"
        )
        layout.addWidget(title)
        caption = label("ХРОНИКИ ЗАБЫТЫХ КОРОЛЕВСТВ")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(caption)
        card = QGroupBox()
        card.setMaximumWidth(420)
        card.setMinimumWidth(320)
        buttons = QVBoxLayout(card)
        buttons.setSpacing(12)
        self.menu_buttons = []
        for title, callback in (
            ("Продолжить приключение", self.continue_game),
            ("Новая легенда", self.new_hero),
            ("Мой аккаунт и часы", self.open_account),
            ("Настройки", self.open_settings),
            ("Выйти из аккаунта", self.logout),
            ("Покинуть игру", self.close),
        ):
            button = QPushButton(title)
            button.setMinimumHeight(42)
            button.clicked.connect(callback)
            if title == "Новая легенда":
                button.setProperty("primary", True)
            buttons.addWidget(button)
            self.menu_buttons.append(button)
        layout.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        self.menu_profile = label()
        self.menu_profile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.menu_profile)
        self.connection_note = label("Для игры сервер владельца должен быть запущен.")
        self.connection_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.connection_note)
        layout.addStretch(3)
        self.stack.addWidget(self.menu)

    def build_game(self):
        self.game = QWidget()
        outer = QVBoxLayout(self.game)
        header = QHBoxLayout()
        self.scene_title = label("Ваша история", heading=True)
        header.addWidget(self.scene_title, 1)
        menu = QPushButton("Меню")
        menu.clicked.connect(self.go_menu)
        header.addWidget(menu)
        outer.addLayout(header)
        self.game_status = label()
        outer.addWidget(self.game_status)
        self.game_tabs = QTabWidget()
        outer.addWidget(self.game_tabs, 1)
        adventure = QWidget()
        row = QHBoxLayout(adventure)
        column = QVBoxLayout()
        self.journal = RoleJournal()
        self.journal.setReadOnly(True)
        column.addWidget(self.journal, 1)
        self.job_status = label()
        self.job_status.setProperty("secondary", True)
        column.addWidget(self.job_status)
        column.addWidget(label("Ваше действие"))
        input_row = QHBoxLayout()
        self.action_input = HistoryTextEdit()
        self.action_input.setObjectName("actionComposer")
        self.action_input.setPlaceholderText("Опишите действие героя или обратитесь к мастеру")
        self.action_input.returnPressed.connect(self.send_action)
        input_row.addWidget(self.action_input, 1)
        self.send = QPushButton("Отправить")
        self.send.setProperty("primary", True)
        self.send.setMinimumHeight(48)
        self.send.clicked.connect(self.send_action)
        input_row.addWidget(self.send)
        column.addLayout(input_row)
        tools = QHBoxLayout()
        dice = QPushButton("Кубики и результат")
        dice.clicked.connect(self.show_dice)
        self.retry = QPushButton("Повторить описание")
        self.retry.clicked.connect(lambda: self.submit_job("narrate", {}))
        tools.addWidget(dice)
        tools.addWidget(self.retry)
        column.addLayout(tools)
        row.addLayout(column, 1)
        self.dice_card = QGroupBox("Кубик и результат")
        self.dice_card.setObjectName("diceCard")
        self.dice_card.setMaximumWidth(320)
        self.dice_card.setMinimumWidth(220)
        dice_layout = QVBoxLayout(self.dice_card)
        self.dice_summary = label("Бросков пока нет.")
        dice_layout.addWidget(self.dice_summary)
        self.dice_detail = QPlainTextEdit()
        self.dice_detail.setReadOnly(True)
        dice_layout.addWidget(self.dice_detail, 1)
        row.addWidget(self.dice_card)
        self.game_tabs.addTab(adventure, "Приключение")
        self.hero_info, self.inventory_info, self.scene_info = (QPlainTextEdit() for _ in range(3))
        for title, widget in (
            ("Герой", self.hero_info),
            ("Инвентарь", self.inventory_info),
            ("Мир", self.scene_info),
        ):
            widget.setReadOnly(True)
            self.game_tabs.addTab(widget, title)
        saves = QWidget()
        saves_layout = QVBoxLayout(saves)
        saves_layout.addWidget(
            label(
                "Ходы сохраняются на сервере автоматически. "
                "Здесь можно оставить три контрольные точки."
            )
        )
        self.save_buttons, self.load_buttons, self.slot_labels = [], [], []
        for slot in (1, 2, 3):
            box = QGroupBox(f"Ячейка {slot}")
            layout = QHBoxLayout(box)
            caption = label("Пока пусто")
            save, load = QPushButton("Сохранить"), QPushButton("Загрузить")
            save.clicked.connect(lambda _checked=False, number=slot: self.save_slot(number))
            load.clicked.connect(lambda _checked=False, number=slot: self.restore_slot(number))
            layout.addWidget(caption, 1)
            layout.addWidget(save)
            layout.addWidget(load)
            self.slot_labels.append(caption)
            self.save_buttons.append(save)
            self.load_buttons.append(load)
            saves_layout.addWidget(box)
        saves_layout.addStretch()
        self.game_tabs.addTab(saves, "Сохранения")
        self.game_tabs.currentChanged.connect(lambda _index: self.refresh_slots())
        self.stack.addWidget(self.game)

    def build_account(self):
        self.account_page = QWidget()
        form = QFormLayout(self.account_page)
        form.setContentsMargins(32, 24, 32, 24)
        form.addRow(label("Ваш аккаунт", heading=True))
        self.account_status = label()
        form.addRow(self.account_status)
        self.hours = QComboBox()
        for amount in (5, 10, 20):
            self.hours.addItem(f"{amount} часов", amount)
        form.addRow("Запросить у владельца", self.hours)
        self.ask_hours = QPushButton("Отправить заявку")
        self.ask_hours.clicked.connect(self.request_hours)
        self.withdraw_hours = QPushButton("Отозвать заявку")
        self.withdraw_hours.clicked.connect(self.cancel_hours)
        form.addRow(self.ask_hours, self.withdraw_hours)
        self.account_history = QPlainTextEdit()
        self.account_history.setReadOnly(True)
        form.addRow(self.account_history)
        refresh = QPushButton("Обновить данные аккаунта")
        refresh.clicked.connect(self.refresh_history)
        form.addRow(refresh)
        back = QPushButton("Вернуться в меню")
        back.clicked.connect(self.go_menu)
        form.addRow(back)
        self.pending_time = None
        self.stack.addWidget(self.account_page)

    def build_settings(self):
        self.settings_page = QScrollArea()
        self.settings_page.setWidgetResizable(True)
        content = QWidget()
        content.setMaximumWidth(900)
        form = QFormLayout(content)
        form.setContentsMargins(32, 24, 32, 24)
        form.setVerticalSpacing(16)
        form.addRow(label("Удобный ритм приключения", heading=True))
        self.font_size = QSpinBox()
        self.font_size.setRange(9, 20)
        self.font_size.setValue(self.preferences.font_size)
        form.addRow("Размер текста", self.font_size)
        self.theme = QComboBox()
        self.theme.addItems(["Тёмная", "Светлая"])
        self.theme.setCurrentText("Светлая" if self.preferences.theme == "Светлая" else "Тёмная")
        form.addRow("Оформление", self.theme)
        self.ctrl_enter = QCheckBox("Отправлять сообщение через Ctrl+Enter")
        self.ctrl_enter.setChecked(self.preferences.ctrl_enter)
        form.addRow(self.ctrl_enter)
        self.music = MusicControls(self.directory / "music.json", content)
        form.addRow(self.music)
        back = QPushButton("Вернуться в меню")
        back.clicked.connect(self.go_menu)
        form.addRow(back)
        self.settings_page.setWidget(content)
        self.settings_page.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.stack.addWidget(self.settings_page)
        self.font_size.valueChanged.connect(self.change_reading)
        self.theme.currentTextChanged.connect(self.change_reading)
        self.ctrl_enter.toggled.connect(self.change_reading)

    def apply_reading(self):
        apply_theme(self, self.preferences.theme)
        font = QFont("Segoe UI", self.preferences.font_size)
        font.setBold(self.preferences.bold_text)
        for widget in (
            self.journal,
            self.hero_info,
            self.inventory_info,
            self.scene_info,
            self.dice_detail,
        ):
            widget.setFont(font)
        preset = "Древний пергамент" if self.preferences.theme == "Светлая" else "Тёмное фэнтези"
        self.journal.set_journal_palette(journal_palette(preset))
        self.action_input.set_send_mode(self.preferences.ctrl_enter)
        if hasattr(self, "world"):
            self.world.background_art = self.preferences.background_art

    def change_reading(self):
        self.preferences = replace(
            self.preferences,
            font_size=self.font_size.value(),
            theme=self.theme.currentText(),
            ctrl_enter=self.ctrl_enter.isChecked(),
        )
        self.apply_reading()
        try:
            save_preferences(self.directory / "reading.json", self.preferences)
        except OSError:
            self.notice("Настройки чтения не удалось сохранить.")

    def apply_profile(self, profile, *, track_lease=True):
        self.profile = profile
        remaining = profile["remaining_ms"]
        balance = (
            "без ограничения времени"
            if remaining is None
            else f"{max(0, remaining) // 3_600_000} ч {max(0, remaining) // 60_000 % 60} мин"
        )
        text = profile["name"] + " · " + balance
        self.menu_profile.setText(text)
        self.game_status.setText(text)
        self.account_status.setText(text)
        if track_lease:
            self.lease = (profile.get("active") or {}).get("id", "")
        self.update_controls()

    def refresh_profile(self, initial=False):
        if self.profile_busy or not self.connection.token:
            return
        self.profile_busy = True

        def finish(value, error):
            self.profile_busy = False
            if error:
                if initial or error == "session_invalid":
                    self.clear_login()
                    self.login.status.setText(error_text(error))
                else:
                    self.notice(error_text(error))
                return
            self.apply_profile(value)
            if initial:
                self.go_menu()
                self.resume_pending()
            if self.stack.currentWidget() is self.account_page:
                self.refresh_history()

        self.call("accounts/profile", finish)

    def resume_pending(self):
        def finish(value, error):
            if not error and value.get("job"):
                self.job_id = value["job"]["id"]
                self.job_kind = value["job"]["kind"]
                self.update_controls()
                self.poll_job()

        self.call("hosted/pending", finish)

    def go_menu(self):
        if self.job_id or self.submission:
            self.notice("Сначала дождитесь завершения хода или отмените его.")
            return
        if self.lease:
            lease, self.lease = self.lease, ""
            self.call(
                "accounts/finish",
                lambda _v, error: self.notice(error_text(error)) if error else None,
                lease=lease,
            )
        self.stack.setCurrentWidget(self.menu if self.profile else self.login)

    def open_account(self):
        self.stack.setCurrentWidget(self.account_page)
        self.refresh_history()

    def open_settings(self):
        self.stack.setCurrentWidget(self.settings_page)

    def refresh_history(self):
        def finish(value, error):
            if error:
                self.notice(error_text(error))
                return
            self.apply_profile(value, track_lease=False)
            self.pending_time = next(
                (item for item in value["requests"] if item["status"] == "pending"), None
            )
            self.ask_hours.setEnabled(value["role"] == "USER" and self.pending_time is None)
            self.withdraw_hours.setEnabled(self.pending_time is not None)
            statuses = {
                "pending": "ожидает решения",
                "approved": "одобрено",
                "rejected": "отклонено",
                "cancelled": "отозвано",
            }
            self.account_history.setPlainText(
                "\n".join(
                    f"{item['hours']} ч — {statuses.get(item['status'], item['status'])}"
                    for item in value["requests"]
                )
                or "Заявок пока нет."
            )

        self.call("accounts/history", finish)

    def request_hours(self):
        self.call(
            "accounts/request-time",
            lambda _v, error: self.notice(error_text(error)) if error else self.refresh_history(),
            hours=self.hours.currentData(),
            operation=uuid4().hex,
        )

    def cancel_hours(self):
        if self.pending_time:
            self.call(
                "accounts/cancel-time",
                lambda _v, error: self.notice(error_text(error))
                if error
                else self.refresh_history(),
                operation=self.pending_time["id"],
            )

    def new_hero(self):
        if self.navigating or self.job_id or self.submission:
            return
        if not self.profile or self.profile["remaining_ms"] == 0:
            self.open_account()
            self.notice(error_text("time_exhausted"))
            return
        self.navigating = True
        self.update_controls()

        def finish(value, error):
            self.navigating = False
            self.update_controls()
            if error:
                self.notice(error_text(error))
                return
            self.metadata = value
            dialog = HeroForm(value, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.submit_job("create", dialog.payload())

        self.call("hosted/metadata", finish)

    def continue_game(self):
        if self.navigating or self.job_id or self.submission:
            return
        self.navigating = True
        self.update_controls()

        def finish(value, error):
            if error:
                self.navigating = False
                self.update_controls()
                self.notice(error_text(error))
                return
            rows = value["sessions"]
            if not rows:
                self.navigating = False
                self.update_controls()
                self.new_hero()
                return
            choices = [f"{row['hero']} · {row['title']} · {row['location']}" for row in rows]
            if len(rows) == 1:
                index = 0
            else:
                selected, ok = QInputDialog.getItem(
                    self, "Продолжить", "Ваши приключения на сервере", choices, 0, False
                )
                if not ok:
                    self.navigating = False
                    self.update_controls()
                    return
                index = choices.index(selected)
            identity = rows[index]["id"]
            if rows[index]["generated"]:
                self.call("hosted/open", self.opened, session_id=identity)
            else:
                self.navigating = False
                self.update_controls()
                self.call(
                    "hosted/view",
                    lambda row, error: self.notice(error_text(error))
                    if error
                    else self.show_view(row),
                    session_id=identity,
                )

        self.call("hosted/sessions", finish)

    def opened(self, value, error):
        self.navigating = False
        self.update_controls()
        if error:
            self.notice(error_text(error))
            if error == "time_exhausted":
                self.open_account()
            return
        self.apply_profile(value["profile"])
        self.show_view(value["view"])

    def show_view(self, value):
        if (
            self.view
            and self.view["session_id"] == value["session_id"]
            and self.view["version"] > value["version"]
        ):
            return
        self.view = value
        self.scene_title.setText(value["location"])
        self.journal.clear()
        self.journal.highlighter.hostile_ids = {"_hostile"}
        for message in value["journal"]:
            actor = (
                "_hostile"
                if message["actor_style"] == "hostile"
                else "_speaker"
                if message["actor_style"]
                else None
            )
            self.journal.append_message(
                message["role"], "", message["text"], actor_id=actor, speech_only=message["speech"]
            )
        self.journal.ensureCursorVisible()
        self.hero_info.setPlainText(
            "\n\n".join(
                (
                    value["hero_summary"],
                    value["progress"],
                    "\n".join(value["abilities"]),
                    value["description"],
                )
            )
        )
        self.inventory_info.setPlainText(value["inventory"])
        self.scene_info.setPlainText(value["scene"] + "\n\n" + value["quest"])
        self.dice_summary.setText(value["dice_summary"])
        self.dice_detail.setPlainText(value["dice_detail"])
        self.retry.setVisible(value["can_retry_narration"])
        if value["generated"]:
            self.stack.setCurrentWidget(self.game)
            self.refresh_slots()
        else:
            hero = SimpleNamespace(
                character=SimpleNamespace(name=value["hero"]),
                progress=SimpleNamespace(enabled=True),
            )
            self.world.prepare(hero)
            self.stack.setCurrentWidget(self.world)
        self.update_controls()

    def send_action(self):
        text = self.action_input.text().strip()
        if text and self.send.isEnabled():
            self.submit_job("action", {"text": text})

    def submit_job(self, kind, payload):
        if self.job_id or self.submission:
            return
        self.submission = {
            "operation": uuid4().hex,
            "session_id": "" if kind == "create" else self.view["session_id"],
            "kind": kind,
            "payload": payload,
            "version": 0 if kind == "create" else self.view["version"],
        }
        self.job_kind = kind
        if kind in {"create", "world"}:
            name = payload.get("name") if kind == "create" else self.view["hero"]
            self.world.begin(SimpleNamespace(character=SimpleNamespace(name=name)))
            self.world.cancel_button.setEnabled(False)
            self.stack.setCurrentWidget(self.world)
        self.update_controls()
        self.send_submission()

    def send_submission(self):
        submission = self.submission
        if submission is None or self.closing:
            return

        def finish(value, error):
            if self.submission is not submission:
                return
            if error == "host_unavailable":
                self.notice(error_text(error))
                QTimer.singleShot(2000, self, self.send_submission)
                return
            if error:
                self.submission = None
                self.notice(error_text(error))
                self.failed_world(error)
                self.update_controls()
                return
            self.apply_profile(value["profile"])
            self.job_id = value["job_id"]
            self.submission = None
            self.world.cancel_button.setEnabled(True)
            if self.job_kind == "action":
                self.action_input.remember(submission["payload"]["text"])
                self.action_input.clear()
            self.poll_job()

        self.call("hosted/job", finish, **submission)

    def poll_job(self):
        if not self.job_id or self.polling:
            return
        self.polling = True
        identity = self.job_id

        def finish(value, error):
            self.polling = False
            if identity != self.job_id:
                return
            if error:
                if error == "session_invalid":
                    self.clear_login()
                    self.login.status.setText(error_text(error))
                    return
                self.notice(error_text(error))
                return
            self.apply_profile(value["profile"])
            text = value["progress"] or (
                "Ожидаем очередь мастера…"
                if value["status"] == "queued"
                else "Мастер обрабатывает ход…"
            )
            self.job_status.setText(text)
            self.world.stage.setText(text)
            if value.get("confirmation"):
                self.confirm(value["confirmation"])
                return
            if value["status"] == "done":
                self.job_id = ""
                if self.confirm_box:
                    self.confirm_box.done(QMessageBox.StandardButton.No)
                self.job_status.clear()
                self.world.complete()
                self.show_view(value["view"])
            elif value["status"] == "failed":
                self.job_id = ""
                if self.confirm_box:
                    self.confirm_box.done(QMessageBox.StandardButton.No)
                self.action_input.setText(value.get("original_text", ""))
                self.notice(error_text(value["error"]))
                self.failed_world(value["error"])
            self.update_controls()

        self.call("hosted/job-status", finish, job_id=identity)

    def confirm(self, confirmation):
        nonce = confirmation["nonce"]
        if self.confirm_nonce == nonce:
            return
        self.confirm_nonce = nonce
        identity = self.job_id
        box = QMessageBox(self)
        self.confirm_box = box
        box.setWindowTitle("Подтвердить действие")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(confirmation["question"])
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        answer = box.exec() == QMessageBox.StandardButton.Yes
        self.confirm_box = None
        if self.job_id == identity:
            self.confirm_response = {"job_id": identity, "nonce": nonce, "answer": answer}
            self.send_confirmation()

    def send_confirmation(self):
        pending = self.confirm_response
        if pending is None or pending["job_id"] != self.job_id:
            return

        def finish(_value, error):
            if pending is not self.confirm_response:
                return
            if error == "host_unavailable":
                QTimer.singleShot(1500, self, self.send_confirmation)
            elif error:
                self.notice(error_text(error))
                self.confirm_response = None
            else:
                self.confirm_response = None

        self.call("hosted/confirm", finish, **pending)

    def failed_world(self, error):
        if self.job_kind == "create":
            self.stack.setCurrentWidget(self.menu)
        elif self.job_kind == "world":
            hero = SimpleNamespace(
                character=SimpleNamespace(name=self.view["hero"] if self.view else "Новый герой"),
                progress=SimpleNamespace(enabled=bool(self.view)),
            )
            self.world.prepare(hero, error_text(error))
        if self.job_kind in {"create", "world"} and self.lease:
            lease, self.lease = self.lease, ""
            self.call(
                "accounts/finish",
                lambda _value, failure: self.notice(error_text(failure)) if failure else None,
                lease=lease,
            )

    def cancel_job(self):
        if self.job_id:
            self.call(
                "hosted/cancel",
                lambda _v, error: self.notice(error_text(error)) if error else self.poll_job(),
                job_id=self.job_id,
            )

    def heartbeat(self):
        if not self.lease or self.heartbeat_busy:
            return
        self.heartbeat_busy = True

        def finish(value, error):
            self.heartbeat_busy = False
            if error:
                self.notice(error_text(error))
            else:
                self.apply_profile(value, track_lease=False)

        self.call("accounts/heartbeat", finish, lease=self.lease)

    def update_controls(self):
        busy = bool(self.submission or self.job_id)
        for button in self.menu_buttons:
            button.setEnabled(not busy and not self.navigating)
        allowed = bool(
            self.view
            and self.view["can_act"]
            and self.profile
            and self.profile["remaining_ms"] != 0
        )
        self.send.setEnabled(allowed and not busy)
        self.action_input.setEnabled(allowed and not busy)
        self.retry.setEnabled(not busy)
        for button in (*self.save_buttons, *self.load_buttons):
            button.setEnabled(bool(self.view) and not busy)

    def refresh_slots(self):
        if not self.view or self.job_id or self.submission:
            return

        def finish(value, error):
            if error:
                return
            self.slots = value["slots"]
            for index, caption in enumerate(self.slot_labels, 1):
                caption.setText(
                    "Сохранено на сервере"
                    if any(slot["slot"] == index for slot in self.slots)
                    else "Пока пусто"
                )

        self.call("hosted/slots", finish, session_id=self.view["session_id"])

    def save_slot(self, slot):
        if not self.view:
            return
        overwrite = any(item["slot"] == slot for item in self.slots)
        if (
            overwrite
            and QMessageBox.question(self, "Сохранение", "Заменить сохранение в этой ячейке?")
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.call(
            "hosted/save",
            lambda _v, error: self.notice(error_text(error)) if error else self.refresh_slots(),
            session_id=self.view["session_id"],
            slot=slot,
            version=self.view["version"],
            overwrite=overwrite,
        )

    def restore_slot(self, slot):
        if (
            self.view
            and QMessageBox.question(
                self,
                "Загрузка",
                "Вернуться к этой контрольной точке? Текущий прогресс будет заменён.",
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.submit_job("restore", {"slot": slot})

    def show_dice(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Кубик и результат")
        dialog.resize(540, 520)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText((self.view or {}).get("dice_detail", "Бросков пока нет."))
        layout.addWidget(text)
        close = QPushButton("Закрыть")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def logout(self):
        self.call(
            "accounts/logout",
            lambda _v, error: self.notice(error_text(error)) if error else self.clear_login(),
        )

    def clear_login(self):
        self.generation += 1
        self.connection.token = ""
        self.profile = self.view = None
        self.lease = self.job_id = ""
        self.submission = None
        self.profile_busy = self.heartbeat_busy = self.polling = False
        self.metadata = None
        self.job_kind = ""
        self.navigating = False
        self.confirm_nonce = ""
        self.confirm_response = None
        if self.confirm_box:
            self.confirm_box.done(QMessageBox.StandardButton.No)
        self.journal.clear()
        for widget in (self.hero_info, self.inventory_info, self.scene_info, self.dice_detail):
            widget.clear()
        try:
            self.token_file.unlink(missing_ok=True)
        except OSError:
            pass
        self.stack.setCurrentWidget(self.login)
        self.update_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "dice_card"):
            self.dice_card.setVisible(self.width() >= 1050)

    def closeEvent(self, event):
        self.closing = True
        self.generation += 1
        for timer in (self.poll_timer, self.profile_timer, self.heartbeat_timer):
            timer.stop()
        self.music.shutdown()
        if self.lease and self.connection.endpoint:
            try:
                self.connection.exchange(
                    self.connection.endpoint, "accounts/finish", {"lease": self.lease}, timeout=1
                )
            except HostedError:
                pass
        event.accept()
