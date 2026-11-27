"""Developer sandbox for replaying and exporting isolated experiment results."""

import csv
import io
import json
import sqlite3
import threading
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.domain.experiments import SCENARIOS, repeat


class ExperimentPanel(QWidget):
    ready = Signal(object)

    def __init__(self, window, account, campaigns):
        super().__init__()
        self.window, self.account, self.campaigns = window, account, campaigns
        self.result = None
        self.scenarios = QComboBox()
        self.scenarios.setAccessibleName("Сценарий эксперимента")
        for id, name in SCENARIOS.items():
            self.scenarios.addItem(name, id)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName("Результат эксперимента")
        self.run = QPushButton("Проверить повтор")
        self.export = QPushButton("Экспорт JSON или CSV…")
        self.export.setEnabled(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scenarios)
        layout.addWidget(self.output, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.run)
        buttons.addWidget(self.export)
        layout.addLayout(buttons)
        self.run.clicked.connect(self.start)
        self.export.clicked.connect(self.save)
        self.ready.connect(self.finish)

    def start(self):
        if not self.run.isEnabled() or self.account.call("admin") is None:
            return
        identity = self.campaigns.currentData()
        scenario = self.scenarios.currentData()
        repo = self.window._campaign_repository
        before = self.window._session
        snapshot = None if identity else before.to_dict()
        schema = before.schema_version
        token = self.account.client.token
        self.result = None
        self.run.setEnabled(False)
        self.export.setEnabled(False)
        self.output.setPlainText("Восстанавливаем две независимые копии кампании…")

        def work():
            try:
                source, version = snapshot, schema
                if identity:
                    if repo is None:
                        raise ValueError("Архив кампаний недоступен.")
                    saved = repo.load(identity)
                    source, version = saved.to_dict(), saved.schema_version
                report = repeat(source, version, scenario)
                value = {"report": report, "initial_snapshot": source}
            except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, RecursionError) as exc:
                value = str(exc)
            try:
                self.ready.emit((token, value))
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def finish(self, event):
        token, value = event
        self.run.setEnabled(True)
        if token != self.account.client.token or self.account.call("admin") is None:
            self.clear()
            return
        if isinstance(value, dict):
            self.result = value
            self.export.setEnabled(True)
            self.output.setPlainText(json.dumps(value["report"], ensure_ascii=False, indent=2))
        else:
            self.output.setPlainText(value)

    def clear(self):
        self.result = None
        self.output.clear()
        self.export.setEnabled(False)

    def save(self):
        if self.result is None or self.account.call("admin") is None:
            return
        report = self.result["report"]
        name, selected = QFileDialog.getSaveFileName(
            self,
            "Экспорт эксперимента",
            f"dnd-experiment-{report['initial_sha256'][:12]}.json",
            "JSON со снимком кампании (*.json);;CSV с результатами (*.csv)",
        )
        if not name:
            return
        selected_csv = name.lower().endswith(".csv") or selected.startswith("CSV")
        if not Path(name).suffix:
            name += ".csv" if selected_csv else ".json"
        if selected_csv:
            stream = io.StringIO(newline="")
            rows = [
                {
                    "scenario": report["scenario"],
                    "initial_sha256": report["initial_sha256"],
                    **row,
                }
                for row in report["runs"]
            ]
            for row in rows:
                if row["summary"].lstrip().startswith(("=", "+", "-", "@")):
                    row["summary"] = "'" + row["summary"]
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            raw = stream.getvalue().encode("utf-8-sig")
        else:
            raw = json.dumps(self.result, ensure_ascii=False, indent=2).encode()
        file = QSaveFile(name)
        if (
            file.open(QIODevice.OpenModeFlag.WriteOnly)
            and file.write(raw) == len(raw)
            and file.commit()
        ):
            self.window.statusBar().showMessage("Результат эксперимента сохранён.", 6000)
        else:
            self.window.statusBar().showMessage("Не удалось сохранить результат.", 6000)
