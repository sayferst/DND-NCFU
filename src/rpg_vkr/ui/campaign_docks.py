"""Adjustable, read-only campaign panels for the local master."""

import base64
import json

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtWidgets import QDockWidget, QPlainTextEdit

from rpg_vkr.narrative.context import build_frame
from rpg_vkr.ui.workspace_tools import atomic_text


class CampaignDocks:
    def __init__(self, window):
        self.window = window
        self.path = window._saves.directory.parent / "campaign-layout.json"
        self.active = False
        self.state = QByteArray()
        self.panels = []
        self.menu = window.menuBar().addMenu("Панели")
        self.menu.menuAction().setVisible(False)
        for name, title in (("campaignHero", "Герой"), ("campaignScene", "Сцена")):
            dock = QDockWidget(title, window)
            dock.setObjectName(name)
            dock.setAllowedAreas(
                Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
            )
            view = QPlainTextEdit()
            view.setObjectName("campaignReadout")
            view.document().setDocumentMargin(10)
            view.setReadOnly(True)
            view.setAccessibleName(title)
            view.setMinimumWidth(120)
            dock.setWidget(view)
            self.menu.addAction(dock.toggleViewAction())
            self.panels.append(dock)
        self.menu.addSeparator()
        self.lock = self.menu.addAction("Зафиксировать панели")
        self.lock.setCheckable(True)
        self.lock.toggled.connect(self.set_locked)
        self.menu.addAction("Сбросить расположение", self.reset)
        self.reset()
        for dock in self.panels:
            dock.hide()
        self.load()

    def set_locked(self, locked):
        features = QDockWidget.DockWidgetFeature.DockWidgetClosable
        if not locked:
            features |= QDockWidget.DockWidgetFeature.DockWidgetMovable
        for dock in self.panels:
            dock.setFeatures(features)

    def reset(self):
        for dock, area in zip(
            self.panels,
            (Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea),
            strict=True,
        ):
            self.window.addDockWidget(area, dock)
            dock.setVisible(self.window.width() >= 900)
        self.window.resizeDocks(self.panels, [240, 260], Qt.Orientation.Horizontal)
        self.lock.setChecked(False)
        self.set_locked(False)

    def sync(self, active):
        if self.active == active:
            return
        self.active = active
        self.menu.menuAction().setVisible(active)
        if active:
            if self.state.isEmpty() or not self.window.restoreState(self.state, 1):
                self.reset()
            self.refresh()
        else:
            self.state = self.window.saveState(1)
            for dock in self.panels:
                dock.hide()

    def refresh(self):
        if not self.active:
            return
        w = self.window
        frame = build_frame(w._session)
        hero = "\n\n".join(
            (
                w.resource_label.text(),
                w.progress_label.text(),
                "\n".join(label.text() for label in w.ability_labels.values()),
                w.inventory_label.text(),
            )
        )
        scene = "\n\n".join(
            part
            for part in (
                frame.location,
                frame.scene,
                "\n".join(frame.visible_actors),
                w.exploration_status.text(),
                w.quest_label.text(),
            )
            if part
        )
        for dock, text in zip(self.panels, (hero, scene), strict=True):
            if dock.widget().toPlainText() != text:
                dock.widget().setPlainText(text)

    def load(self):
        try:
            if self.path.stat().st_size > 16384:
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or type(data.get("locked")) is not bool:
                return
            self.state = QByteArray(base64.b64decode(data["state"], validate=True))
            self.lock.setChecked(data["locked"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def save(self):
        state = self.window.saveState(1) if self.active else self.state
        if state.isEmpty():
            return
        try:
            atomic_text(
                self.path,
                json.dumps(
                    {
                        "state": base64.b64encode(bytes(state)).decode("ascii"),
                        "locked": self.lock.isChecked(),
                    }
                ),
            )
        except OSError:
            self.window.statusBar().showMessage("Расположение панелей не сохранено.")
