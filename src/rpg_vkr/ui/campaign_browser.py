"""Account-local campaign metadata and reversible archiving."""

import sqlite3
from datetime import datetime

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
)

from rpg_vkr.domain.gameplay import STARTING_MINUTE
from rpg_vkr.domain.world_v5 import calendar


class CampaignBrowser:
    def __init__(self, window):
        self.window = window
        self.choice = window.campaign_choice
        self.choice.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.choice.setMinimumContentsLength(22)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Найти кампанию, героя или место")
        self.search.setAccessibleName("Поиск кампаний")
        self.search.setMaxLength(160)
        self.search.setClearButtonEnabled(True)
        self.archived = QCheckBox("Архив")
        filters = QHBoxLayout()
        filters.addWidget(self.search, 1)
        filters.addWidget(self.archived)
        window.saves_layout.insertLayout(0, filters)
        self.details = QLabel()
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        window.saves_layout.insertWidget(2, self.details)
        actions = QHBoxLayout()
        self.rename_button = QPushButton("Переименовать")
        self.rename_button.clicked.connect(self.rename)
        self.archive_button = QPushButton("В архив")
        self.archive_button.clicked.connect(self.archive)
        actions.addWidget(self.rename_button)
        actions.addWidget(self.archive_button)
        actions.addStretch(1)
        window.saves_layout.insertLayout(3, actions)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        window.saves_layout.insertWidget(4, self.status)
        self.rows = {}
        self.choice.currentIndexChanged.connect(self.show_selected)
        self.search.textChanged.connect(self.refresh)
        self.archived.toggled.connect(self.refresh)
        window.tabs.currentChanged.connect(self.sync)
        self.show_selected()

    def sync(self, index):
        if self.window.tabs.tabText(index) == "Сохранения":
            self.refresh()

    def refresh(self):
        repo = self.window._campaign_repository
        rows = []
        try:
            if repo is None:
                raise ValueError("Хранилище недоступно.")
            rows = repo.browse(self.search.text(), archived=self.archived.isChecked())
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(str(exc))
        else:
            self.status.clear()
        self.rows = {row.id: row for row in rows}
        selected = self.choice.currentData()
        with QSignalBlocker(self.choice):
            self.choice.clear()
            for row in rows:
                self.choice.addItem(f"{row.hero} · {row.title}", row.id)
            self.choice.setCurrentIndex(max(0, self.choice.findData(selected)))
        self.show_selected()

    def show_selected(self):
        row = self.rows.get(self.choice.currentData())
        archived = self.archived.isChecked()
        self.window.recover_campaign.setEnabled(row is not None and not archived)
        self.rename_button.setEnabled(row is not None)
        self.archive_button.setEnabled(row is not None)
        self.archive_button.setText("Восстановить" if archived else "В архив")
        if row is None:
            self.details.setText(
                "Кампании не найдены."
                if self.search.text()
                else ("Архив пуст." if archived else "Сохранённых кампаний пока нет.")
            )
            return
        date = datetime.fromisoformat(row.updated_at).astimezone().strftime("%d.%m.%Y %H:%M")
        lines = ["Архив" if archived else "Кампания" if row.generated else "Черновик", date]
        if row.turns is not None:
            lines.append(f"Ходов {row.turns}")
        if row.place:
            lines.append(row.place)
        if row.world_minute is not None:
            clock = calendar(row.world_minute)
            lines.append(
                f"Год {clock['year']}, месяц {clock['month']}, день {clock['day']}, "
                f"{clock['hour']:02}:{clock['minute']:02}"
            )
            minutes = max(0, row.world_minute - STARTING_MINUTE)
            lines.append(f"Игровая длительность {minutes // 60} ч {minutes % 60} мин")
        self.details.setText(" · ".join(lines))

    def rename(self):
        row = self.rows.get(self.choice.currentData())
        if row is None:
            return
        title, accepted = QInputDialog.getText(
            self.window, "Переименовать кампанию", "Название", text=row.title
        )
        if accepted:
            try:
                self.window._campaign_repository.rename_campaign(row.id, title)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.status.setText(str(exc))
            else:
                self.refresh()

    def archive(self):
        campaign = self.choice.currentData()
        if campaign not in self.rows:
            return
        try:
            self.window._campaign_repository.archive_campaign(
                campaign, not self.archived.isChecked()
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(str(exc))
        else:
            self.refresh()
