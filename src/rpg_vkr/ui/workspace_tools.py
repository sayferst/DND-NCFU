"""Local reading preferences and plain-text exports, independent of game saves."""

import json
import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit


@dataclass(frozen=True)
class ReadingPreferences:
    font_size: int = 13
    theme: str = "Системная"
    bold_text: bool = False
    animations: int = 0
    journal_theme: str = "Тёмное фэнтези"
    journal_colors: dict = field(default_factory=dict)
    ctrl_enter: bool = False
    journal_autoscroll: bool = True
    fullscreen: bool = False
    background_art: bool = True

    def __post_init__(self) -> None:
        from rpg_vkr.ui.journal_colors import journal_palette

        journal_palette(self.journal_theme, self.journal_colors)
        if type(self.animations) is not int or self.animations not in (0, 1, 2):
            raise ValueError("Неизвестный режим анимаций.")
        if type(self.font_size) is not int or not 9 <= self.font_size <= 20:
            raise ValueError("Размер шрифта должен быть от 9 до 20.")
        if type(self.bold_text) is not bool:
            raise ValueError("Жирность текста должна быть булевым значением.")
        if any(
            type(value) is not bool
            for value in (
                self.ctrl_enter,
                self.journal_autoscroll,
                self.fullscreen,
                self.background_art,
            )
        ):
            raise ValueError("Неизвестное значение настроек интерфейса.")
        if self.theme not in ("Системная", "Светлая", "Тёмная"):
            raise ValueError("Неизвестная тема.")


def atomic_text(path: Path, text: str) -> None:
    """Replace only after successful write; keep an existing destination on failure."""
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # Cleanup must not hide the original write failure.


def load_preferences(path: Path) -> tuple[ReadingPreferences, str]:
    try:
        if path.stat().st_size > 4096:
            raise ValueError("Файл настроек слишком большой.")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data).difference(
            {"ctrl_enter", "journal_autoscroll", "fullscreen", "background_art"}
        ) not in (
            {"font_size", "theme"},
            {"font_size", "theme", "bold_text"},
            {"font_size", "theme", "bold_text", "animations"},
            {"font_size", "theme", "bold_text", "animations", "journal_theme", "journal_colors"},
        ):
            raise ValueError("Неверный формат настроек.")
        preferences = ReadingPreferences(**data)
        if "bold_text" not in data:
            preferences = replace(
                preferences, font_size=min(20, preferences.font_size + 2), bold_text=True
            )
        return preferences, ""
    except FileNotFoundError:
        return ReadingPreferences(), ""
    except (OSError, ValueError, TypeError):
        return ReadingPreferences(), "Настройки чтения недоступны: применены стандартные."


def save_preferences(path: Path, preferences: ReadingPreferences) -> None:
    atomic_text(path, json.dumps(asdict(preferences), ensure_ascii=False, indent=2) + "\n")


class ActionHistory:
    def set_history(self, actions: list[str]) -> None:
        self._history = actions[-100:]
        self._position = len(self._history)
        self._draft = ""

    def remember(self, action: str) -> None:
        self.set_history([*self._history, action])

    def browse(self, key):
        if self._position == len(self._history):
            self._draft = self.text()
        direction = -1 if key == Qt.Key.Key_Up else 1
        self._position = max(0, min(len(self._history), self._position + direction))
        self.setText(
            self._draft if self._position == len(self._history) else self._history[self._position]
        )


class HistoryLineEdit(QLineEdit, ActionHistory):
    """Up/Down browse at most 100 submitted actions and restore the current draft."""

    def __init__(self) -> None:
        super().__init__()
        self.set_history([])

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and not event.modifiers():
            self.browse(event.key())
            return
        super().keyPressEvent(event)


class HistoryTextEdit(QPlainTextEdit, ActionHistory):
    returnPressed = Signal()

    def __init__(self):
        super().__init__()
        self.maximum_length = 500
        self.set_history([])
        self.setMaximumHeight(100)
        self.setMinimumHeight(55)
        self.set_send_mode(False)
        self.textChanged.connect(self.limit)

    def set_send_mode(self, ctrl_enter: bool) -> None:
        self.ctrl_enter = ctrl_enter
        keys = (
            "Ctrl+Enter — отправить · Enter — новая строка"
            if ctrl_enter
            else ("Enter — отправить · Shift+Enter — новая строка")
        )
        self.setToolTip(f"{keys} · Ctrl+↑/↓ — история")

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text[: self.maximum_length])
        self.moveCursor(QTextCursor.MoveOperation.End)

    def setMaxLength(self, value):
        self.maximum_length = value
        self.limit()

    def limit(self):
        text = self.toPlainText()
        if len(text) > self.maximum_length:
            self.setText(text)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            send_modifier = (
                Qt.KeyboardModifier.ControlModifier
                if self.ctrl_enter
                else (Qt.KeyboardModifier.NoModifier)
            )
            if modifiers == send_modifier:
                self.returnPressed.emit()
                return
        if (
            event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            self.browse(event.key())
            return
        super().keyPressEvent(event)
