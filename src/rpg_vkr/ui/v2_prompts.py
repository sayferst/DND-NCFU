"""Versioned prompt additions and an isolated LM Studio style preview."""

import threading
from difflib import unified_diff

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.account_client import AccountClient, AccountError
from rpg_vkr.narrative.instructions import load_instructions
from rpg_vkr.ui.v2_accounts import error_text


class PromptStudio(QWidget):
    preview_ready = Signal(object)

    def __init__(self, window, account):
        super().__init__()
        self.window, self.account = window, account
        self.active = ""
        self.previewing = False
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.revisions = QComboBox()
        self.revisions.setAccessibleName("Редакции инструкций мастера")
        self.body = QPlainTextEdit()
        self.body.setAccessibleName("Дополнения к инструкциям мастера")
        self.body.setPlaceholderText("Введите дополнения к стилю и канону мира.")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName("Сравнение редакций или результат пробы")
        base = QPushButton("Базовый текст")
        save = QPushButton("Сохранить редакцию")
        diff = QPushButton("Сравнить")
        self.preview = QPushButton("Проба модели")
        activate = QPushButton("Активировать")
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.revisions)
        layout.addWidget(self.body, 1)
        row = QHBoxLayout()
        for button in (base, save, diff):
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(self.output, 1)
        row = QHBoxLayout()
        for button in (self.preview, activate):
            row.addWidget(button)
        layout.addLayout(row)
        self.revisions.currentIndexChanged.connect(self.load_selected)
        base.clicked.connect(self.show_base)
        save.clicked.connect(self.save)
        diff.clicked.connect(self.compare)
        activate.clicked.connect(self.activate)
        self.preview.clicked.connect(self.test_model)
        self.preview_ready.connect(self.finish_preview)

    def refresh(self, *, selected=None):
        data = self.account.call("prompt-history")
        if data is None:
            self.body.clear()
            self.output.clear()
            return False
        selection = self.revisions.currentData() if selected is None else selected
        self.active = data["active"]
        self.status.setText(
            f"Активная редакция · {self.active[:12]}" if self.active else "Базовые инструкции"
        )
        self.revisions.blockSignals(True)
        try:
            self.revisions.clear()
            self.revisions.addItem("Базовые инструкции", "")
            for row in data["revisions"]:
                revision = row["revision"]
                suffix = " · активна" if revision == self.active else ""
                self.revisions.addItem(f"{revision[:12]} · {row['author']}{suffix}", revision)
            if self.active and self.revisions.findData(self.active) < 0:
                self.revisions.addItem(f"{self.active[:12]} · активна", self.active)
            index = self.revisions.findData(selection)
            self.revisions.setCurrentIndex(
                index if index >= 0 else self.revisions.findData(self.active)
            )
        finally:
            self.revisions.blockSignals(False)
        self.load_selected()
        return True

    def revision_body(self, revision):
        if not revision:
            return ""
        data = self.account.call("prompt-revision", revision=revision)
        return data["body"] if data is not None else None

    def load_selected(self, *_):
        value = self.revision_body(self.revisions.currentData())
        self.body.setPlainText(value or "")
        self.body.document().setModified(False)

    def show_base(self):
        try:
            self.output.setPlainText(load_instructions())
        except ValueError as error:
            self.output.setPlainText(str(error))

    def save(self):
        result = self.account.call("prompt-save", body=self.body.toPlainText())
        if result:
            self.refresh(selected=result["revision"])
            self.output.setPlainText("Редакция сохранена и доступна для пробы.")

    def compare(self):
        before = self.revision_body(self.active)
        if before is None:
            return
        diff = unified_diff(
            before.splitlines(),
            self.body.toPlainText().splitlines(),
            fromfile="Активные дополнения",
            tofile="Дополнения в редакторе",
            lineterm="",
        )
        self.output.setPlainText("\n".join(diff) or "Различий нет.")

    def activate(self):
        if self.body.document().isModified():
            self.output.setPlainText("Сохраните изменения как редакцию.")
            return
        revision = self.revisions.currentData() or ""
        label = revision[:12] if revision else "базовые инструкции"
        if self.window._confirm(f"Активировать {label} для последующих запросов к мастеру?"):
            result = self.account.call("prompt-activate", revision=revision)
            if result is not None:
                self.refresh(selected=revision)
                self.output.setPlainText("Настройка применена к последующим запросам.")

    def test_model(self):
        if self.previewing:
            return
        revision = self.revisions.currentData()
        if not revision or self.body.document().isModified():
            self.output.setPlainText("Выберите сохранённую редакцию.")
            return
        model = self.window.local_model.currentText()
        if model not in self.window.ollama.lmstudio_contexts:
            self.output.setPlainText("В разделе модели нет выбранного загруженного мастера.")
            return
        source = self.account.client
        client = AccountClient(source.port)
        client.token = source.token
        reasoning_off = model in self.window.ollama.lmstudio_reasoning_off
        self.previewing = True
        self.preview.setEnabled(False)
        self.output.setPlainText("Ожидаем изолированную пробу модели…")

        def work():
            try:
                result = client.call(
                    "prompt-preview",
                    timeout=180,
                    revision=revision,
                    model=model,
                    reasoning_off=reasoning_off,
                )
            except AccountError as error:
                result = error_text(error)
            try:
                self.preview_ready.emit((result, client.token))
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def finish_preview(self, value):
        result, used_token = value
        self.previewing = False
        self.preview.setEnabled(True)
        if used_token != self.account.client.token:
            return
        if isinstance(result, dict):
            self.output.setPlainText(
                f"{result['model']} · редакция {result['revision'][:12]}\n\n{result['text']}"
            )
        else:
            self.output.setPlainText(result)
