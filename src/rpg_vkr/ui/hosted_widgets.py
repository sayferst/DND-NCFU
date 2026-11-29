"""Thin-client presentation widgets; no database, dice or Session object."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.resources import resource_path
from rpg_vkr.storage.connection import windows_credentials_available


def label(text="", *, heading=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if heading:
        widget.setProperty("heading", True)
    return widget


class Backdrop(QWidget):
    def __init__(self):
        super().__init__()
        self.art = QPixmap(str(resource_path("rpg_vkr/ui/assets/kingdom-v2.png")))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#101820"))
        if not self.art.isNull():
            image = self.art.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(
                (self.width() - image.width()) // 2, (self.height() - image.height()) // 2, image
            )
        shade = QLinearGradient(0, 0, 0, self.height())
        shade.setColorAt(0, QColor(4, 12, 20, 70))
        shade.setColorAt(1, QColor(4, 12, 20, 210))
        painter.fillRect(self.rect(), shade)


class LoginPage(Backdrop):
    submitted = Signal(str, str, str, bool, bool)

    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch()
        title = label("DND-NCFU", heading=True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setFont(QFont("Georgia", 36))
        outer.addWidget(title)
        card = QFrame()
        card.setObjectName("loginCard")
        card.setMaximumWidth(480)
        card.setMinimumWidth(340)
        card.setStyleSheet(
            "QFrame#loginCard { background:rgba(10,22,31,235); "
            "border:1px solid #70654f; border-radius:14px; }"
        )
        form = QFormLayout(card)
        form.setContentsMargins(24, 24, 24, 24)
        form.setVerticalSpacing(14)
        self.mode = QComboBox()
        self.mode.addItems(["Войти в игру", "Создать аккаунт"])
        form.addRow(self.mode)
        self.name = QLineEdit("tester")
        self.name.setMaxLength(32)
        self.name.setPlaceholderText("Латинские буквы, цифры, . _ -")
        self.password = QLineEdit()
        self.repeat = QLineEdit()
        for field in (self.password, self.repeat):
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setMaxLength(128)
        form.addRow("Логин", self.name)
        form.addRow("Пароль", self.password)
        self.repeat_label = label("Повтор пароля")
        form.addRow(self.repeat_label, self.repeat)
        self.remember = QCheckBox("Запомнить вход на этом ПК")
        self.remember.setEnabled(windows_credentials_available())
        form.addRow(self.remember)
        self.status = label("Мир и мастер работают на сервере владельца.")
        form.addRow(self.status)
        self.submit = QPushButton("Войти")
        self.submit.setProperty("primary", True)
        form.addRow(self.submit)
        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch()
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.submit.clicked.connect(self.send)
        self.password.returnPressed.connect(self.send)
        self.repeat.returnPressed.connect(self.send)
        self.change_mode()

    def change_mode(self):
        registering = self.mode.currentIndex() == 1
        self.repeat.setVisible(registering)
        self.repeat_label.setVisible(registering)
        self.submit.setText("Зарегистрироваться" if registering else "Войти")
        self.status.setText(
            "Новый пароль — от восьми символов. После регистрации запросите игровые часы."
            if registering
            else "Введите логин и пароль своего серверного аккаунта."
        )

    def busy(self, value):
        for widget in (self.mode, self.name, self.password, self.repeat, self.submit):
            widget.setEnabled(not value)

    def send(self):
        if not self.submit.isEnabled():
            return
        name, password, confirmation = (
            self.name.text().strip(),
            self.password.text(),
            self.repeat.text(),
        )
        registering = self.mode.currentIndex() == 1
        if not name or not password or (registering and password != confirmation):
            self.status.setText("Проверьте логин и совпадение паролей.")
            return
        self.password.clear()
        self.repeat.clear()
        self.busy(True)
        self.status.setText("Соединяемся с сервером…")
        self.submitted.emit(name, password, confirmation, registering, self.remember.isChecked())


class HeroForm(QDialog):
    def __init__(self, metadata, parent=None):
        super().__init__(parent)
        self.metadata = metadata
        self.setWindowTitle("Ваша новая легенда")
        self.resize(640, 740)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(12)
        self.name = QLineEdit("Путник")
        self.name.setMaxLength(metadata["name_limit"])
        self.classes = QComboBox()
        for item in metadata["classes"]:
            self.classes.addItem(item["name"], item["id"])
        self.talent = QComboBox()
        self.talent_info = label()
        form.addRow("Имя героя", self.name)
        form.addRow("Класс", self.classes)
        self.scores = {}
        for key, name in metadata["abilities"].items():
            spin = QSpinBox()
            spin.setRange(metadata["score_min"], metadata["score_max"])
            spin.setValue(12)
            self.scores[key] = spin
            form.addRow(name, spin)
            spin.valueChanged.connect(self.update_budget)
        self.budget = label()
        form.addRow(self.budget)
        form.addRow("Первый талант", self.talent)
        form.addRow(self.talent_info)
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Внешность, характер и прошлое героя")
        self.description.setMaximumHeight(110)
        self.world = QPlainTextEdit()
        self.world.setPlaceholderText("Каким вы хотите увидеть мир и тон приключения?")
        self.world.setMaximumHeight(130)
        form.addRow("История героя", self.description)
        form.addRow("Пожелания к миру", self.world)
        self.limits = label()
        form.addRow(self.limits)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Создать героя на сервере")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)
        self.classes.currentIndexChanged.connect(self.change_class)
        self.talent.currentIndexChanged.connect(self.update_budget)
        self.name.textChanged.connect(self.update_budget)
        self.description.textChanged.connect(self.update_budget)
        self.world.textChanged.connect(self.update_budget)
        self.change_class()

    def change_class(self):
        self.talent.clear()
        for item in self.metadata["classes"][self.classes.currentIndex()]["talents"]:
            self.talent.addItem(item["name"], item["id"])
        self.update_budget()

    def update_budget(self):
        if not hasattr(self, "buttons"):
            return
        used = sum(spin.value() - self.metadata["score_min"] for spin in self.scores.values())
        remaining = self.metadata["score_budget"] - used
        self.budget.setText(
            f"Осталось очков: {remaining}. Распределите все {self.metadata['score_budget']}."
        )
        description, world = len(self.description.toPlainText()), len(self.world.toPlainText())
        self.limits.setText(
            f"История: {description}/{self.metadata['description_limit']} · "
            f"Мир: {world}/{self.metadata['world_brief_limit']}"
        )
        choices = self.metadata["classes"][self.classes.currentIndex()]["talents"]
        selected = self.talent.currentIndex()
        self.talent_info.setText(
            choices[selected]["description"] if 0 <= selected < len(choices) else ""
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            bool(self.name.text().strip())
            and remaining == 0
            and description <= self.metadata["description_limit"]
            and world <= self.metadata["world_brief_limit"]
            and self.talent.currentIndex() >= 0
        )

    def payload(self):
        return {
            "name": self.name.text().strip(),
            "class_id": self.classes.currentData(),
            "talent": self.talent.currentData(),
            "scores": {key: spin.value() for key, spin in self.scores.items()},
            "description": self.description.toPlainText(),
            "world_brief": self.world.toPlainText(),
        }
