"""Role-checked developer navigation and live operational views."""

import json
import os
import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.account_client import AccountClient
from rpg_vkr.build_info import VERSION
from rpg_vkr.ui.v2_accounts import balance_text
from rpg_vkr.ui.v2_experiments import ExperimentPanel
from rpg_vkr.ui.v2_prompts import PromptStudio

GROUPS = {
    "Работа игры": (
        "Обзор",
        "Модель мастера",
        "Агенты",
        "Генерация мира",
        "Пространственный граф",
        "NPC",
        "События и конфликты",
    ),
    "Данные и исследования": (
        "SQL-библиотека",
        "Память кампаний",
        "Механики и кубики",
        "Промпты",
        "Эксперименты",
        "Тестирование",
    ),
    "Управление": ("Аккаунты", "Игровое время", "Мониторинг", "Журналы"),
}
CAMPAIGN = {
    "Генерация мира",
    "Пространственный граф",
    "NPC",
    "События и конфликты",
    "Память кампаний",
    "Агенты",
    "Журналы",
    "Эксперименты",
}


class V2Developer(QWidget):
    health_ready = Signal(object)

    def __init__(self, window, models):
        super().__init__(window)
        self.window, self.account = window, window.account_access
        self.health_result = None
        self.monitor_result = None
        self.nav = QTreeWidget()
        self.nav.setHeaderHidden(True)
        self.nav.setMaximumWidth(260)
        self.nav.setAccessibleName("Разделы Developer Center")
        self.entries = {}
        for group, names in GROUPS.items():
            parent = QTreeWidgetItem(self.nav, [group])
            parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for name in names:
                self.entries[name] = QTreeWidgetItem(parent, [name])
            parent.setExpanded(True)
        self.campaigns = QComboBox()
        self.campaigns.setAccessibleName("Кампания для диагностики")
        self.heading = QLabel()
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.output)
        self.pages.addWidget(models)
        self.prompt_studio = PromptStudio(window, self.account)
        self.pages.addWidget(self.prompt_studio)
        self.experiments = ExperimentPanel(window, self.account, self.campaigns)
        self.pages.addWidget(self.experiments)
        self.refresh_button = QPushButton("Обновить")
        self.manage_button = QPushButton("Роль или доступ…")
        self.grant_button = QPushButton("Изменить баланс…")
        self.request_button = QPushButton("Рассмотреть запрос…")
        self.dice_button = QPushButton("Пробный бросок…")
        self.health_button = QPushButton("Проверить среду")
        self.library_button = QPushButton("Открыть карточки…")
        self.backup_button = QPushButton("Копия SQLite…")
        content = QVBoxLayout()
        content.addWidget(self.heading)
        content.addWidget(self.campaigns)
        content.addWidget(self.pages, 1)
        row = QHBoxLayout()
        for button in (
            self.refresh_button,
            self.manage_button,
            self.grant_button,
            self.request_button,
            self.dice_button,
            self.health_button,
            self.library_button,
            self.backup_button,
        ):
            row.addWidget(button)
        content.addLayout(row)
        layout = QHBoxLayout(self)
        layout.addWidget(self.nav)
        layout.addLayout(content, 1)
        self.nav.currentItemChanged.connect(lambda *_: self.refresh())
        self.campaigns.activated.connect(lambda _: self.refresh())
        self.refresh_button.clicked.connect(self.refresh)
        self.manage_button.clicked.connect(self.manage)
        self.grant_button.clicked.connect(self.grant)
        self.request_button.clicked.connect(self.resolve)
        self.dice_button.clicked.connect(self.roll)
        self.health_button.clicked.connect(self.start_health)
        self.health_ready.connect(self.finish_health)
        self.library_button.clicked.connect(self.browse_library)
        self.backup_button.clicked.connect(self.backup_campaigns)

    def show_section(self, name):
        selected = self.campaigns.currentData()
        self.campaigns.clear()
        self.campaigns.addItem("Текущая кампания", "")
        if self.window._campaign_repository:
            for identity, hero, title, _ in self.window._campaign_repository.list_campaigns():
                self.campaigns.addItem(f"{hero} · {title}", identity)
        self.campaigns.setCurrentIndex(max(0, self.campaigns.findData(selected)))
        self.nav.setCurrentItem(self.entries.get(name, self.entries["Обзор"]))
        return self.refresh()

    def refresh(self):
        overview = self.account.call("admin")
        self.overview = overview
        if overview is None:
            self.output.clear()
            self.prompt_studio.body.clear()
            self.prompt_studio.output.clear()
            self.experiments.clear()
            self.health_result = None
            self.monitor_result = None
            self.pages.setCurrentIndex(0)
            self.window.developer_console.access.authorized = False
            return False
        item = self.nav.currentItem()
        name = item.text(0) if item else "Обзор"
        self.heading.setText(name)
        self.campaigns.setVisible(name in CAMPAIGN)
        self.manage_button.setVisible(name == "Аккаунты")
        self.grant_button.setVisible(name == "Игровое время")
        self.request_button.setVisible(name == "Игровое время")
        self.dice_button.setVisible(name == "Механики и кубики")
        self.health_button.setVisible(name in {"Тестирование", "Мониторинг"})
        self.health_button.setText(
            "Снять показатели" if name == "Мониторинг" else "Проверить среду"
        )
        self.library_button.setVisible(name == "SQL-библиотека")
        self.backup_button.setVisible(name == "Память кампаний")
        if name == "Промпты":
            self.pages.setCurrentWidget(self.prompt_studio)
            return self.prompt_studio.refresh()
        if name == "Эксперименты":
            self.pages.setCurrentWidget(self.experiments)
            return True
        self.pages.setCurrentIndex(1 if name == "Модель мастера" else 0)
        if name == "Модель мастера":
            return True
        try:
            value = self.details(name, overview)
        except (ValueError, OSError, sqlite3.Error):
            value = "Данные раздела недоступны."
        self.output.setPlainText(
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        )
        return True

    def details(self, name, overview):
        w = self.window
        repo = w._campaign_repository
        if name == "Аккаунты":
            return overview["accounts"]
        if name == "Игровое время":
            return {
                "Балансы": {
                    item["name"]: balance_text(item["balance"] if item["role"] == "USER" else None)
                    for item in overview["accounts"]
                },
                "Ожидающие запросы": overview["requests"],
            }
        if name == "Обзор":
            return {
                "Версия": VERSION,
                "SQLite": sqlite3.sqlite_version,
                "Загруженные модели": w.ollama.lmstudio_contexts,
                "Кампании аккаунта": len(repo.list_campaigns()) if repo else "Недоступно",
                "Аккаунты": len(overview["accounts"]),
            }
        if name == "Мониторинг":
            return {
                "Модель занята": w.ollama.busy,
                "Контексты": w.ollama.lmstudio_contexts,
                "Последние вызовы": w.ollama.events[-20:],
                "Замер сервера": self.monitor_result,
            }
        if name == "SQL-библиотека":
            configured = os.environ.get("RPG_VKR_WORLD_LIBRARY")
            if not configured:
                return "Путь к библиотеке ENGINE9 не задан."
            uri = Path(configured).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                return {
                    "Шаблоны": db.execute("SELECT count(*) FROM wl_templates").fetchone()[0],
                    "Версии": db.execute("SELECT count(*) FROM wl_versions").fetchone()[0],
                    "Проверка SQLite": db.execute("PRAGMA quick_check").fetchone()[0],
                }
        if name == "Механики и кубики":
            return {
                "Схема текущих правил": w._session.schema_version,
                "Кубики": ["d4", "d6", "d8", "d10", "d12", "d20", "d100"],
            }
        if name == "Тестирование":
            return self.health_result or {"Проверка": "Готова к запуску"}
        identity = self.campaigns.currentData()
        session = repo.load(identity) if identity and repo else w._session
        scene = session.interaction_state()
        if name == "Генерация мира":
            from rpg_vkr.domain.genesis import STAGES

            seed = session.chronicle.seed if session.chronicle else None
            draft = session.progress.enabled and not session.turns and not seed
            saved = len(repo.generation_stages(session)) if repo and draft else 0
            completed = len(STAGES) if seed and seed.canon else saved
            return {
                "Мир создан": bool(seed),
                "Источник": seed.source if seed else None,
                "Пожелания": session.campaign.world_brief,
                "Подтверждённые места": len(scene.places) if seed else 0,
                "Подтверждённые этапы": list(STAGES[:completed]),
                "Следующий этап": STAGES[completed] if draft and completed < len(STAGES) else None,
                "Редакция канона": seed.canon["revision"] if seed and seed.canon else None,
            }
        if name == "Пространственный граф":
            geography = repo.geography(repo.identity(session)) if repo else None
            if geography is not None:
                return geography
            return {
                "Положение": scene.current,
                "Территории": [asdict(p) for p in scene.places],
                "Посещения": sorted(session.visited_places),
                "Маршруты": scene.to_dict().get("spatial", {}).get("routes", []),
            }
        if name == "NPC":
            gameplay = session.gameplay or {}
            living = gameplay.get("living_world") or {}
            residents = living.get("residents", {})
            people = living.get("society", {}).get("people", {})
            entities = {e.id: e for e in session.catalog.entities} if session.catalog else {}
            definitions = {d.id: d for d in session.catalog.definitions} if session.catalog else {}
            result = []
            for actor in scene.actor_refs:
                entity = entities.get(actor.id)
                spec = definitions.get(entity.definition_id) if entity else None
                facts = (entity.state or {}) if entity else {}
                result.append(
                    {
                        **asdict(actor),
                        "Состояние": facts.get("life"),
                        "Цели": spec.properties.get("goals", []) if spec else [],
                        "Расписание": {
                            key: val
                            for key, val in residents.get(actor.id, {}).items()
                            if key in {"home", "work"}
                        },
                        "Маршрут": people.get(actor.id, {}).get("route"),
                        "Отношения": facts.get("relations", {}),
                    }
                )
            return result
        if name == "Память кампаний":
            return {
                "Записанные факты": [asdict(n) for n in session.chronicle.memories]
                if session.chronicle
                else [],
                "Контекст отправленных запросов": repo.model_context_traces(session)
                if repo
                else [],
            }
        if name == "События и конфликты":
            living = (session.gameplay or {}).get("living_world") or {}
            seed = session.chronicle.seed if session.chronicle else None
            return {
                "Бой": session.combat.to_dict(),
                "Ходы": len(session.turns),
                "Строительство": living.get("construction", {}),
                "Подтверждённые события": living.get("society", {}).get("ledger", [])[-20:],
                "Запланированные конфликты": seed.canon["stages"][4]["conflicts"]
                if seed and seed.canon
                else [],
            }
        return {
            "Кампания": session.campaign.world_id,
            "Полученные ответы": repo.model_stats(session) if repo else [],
            "Последние действия": [t.action for t in session.turns[-20:]],
            "Действия администраторов": overview["events"],
        }

    def choose_user(self):
        users = [item["name"] for item in self.overview["accounts"] if item["role"] != "ADMIN"]
        if not users:
            return None
        name, ok = QInputDialog.getItem(self, "Аккаунт", "Пользователь", users, editable=False)
        return name if ok else None

    def manage(self):
        if not self.refresh():
            return
        name = self.choose_user()
        if name is None:
            return
        options = ("USER", "TESTER", "Блокировать", "Разблокировать", "Завершить сеансы")
        action, ok = QInputDialog.getItem(self, "Доступ", name, options, editable=False)
        if ok:
            if action == "Завершить сеансы":
                if self.window._confirm(f"Завершить все открытые сеансы аккаунта «{name}»?"):
                    self.account.call("revoke", name=name, operation=uuid4().hex)
                    self.refresh()
                return
            current = next(row for row in self.overview["accounts"] if row["name"] == name)
            role = action if action in options[:2] else current["role"]
            blocked = action == "Блокировать" or (
                action in options[:2] and bool(current["blocked"])
            )
            self.account.call("manage", name=name, role=role, blocked=blocked)
            self.refresh()

    def grant(self):
        if not self.refresh():
            return
        name = self.choose_user()
        if name is None:
            return
        amount, ok = QInputDialog.getInt(self, "Игровое время", "Минуты", 60, -525600, 525600)
        if ok and amount:
            reason, ok = QInputDialog.getText(self, "Игровое время", "Причина изменения")
            if ok:
                self.account.call(
                    "grant", name=name, seconds=amount * 60, operation=uuid4().hex, reason=reason
                )
                self.refresh()

    def resolve(self):
        if not self.refresh():
            return
        requests = {f"{r['account']} · {r['hours']} ч": r["id"] for r in self.overview["requests"]}
        if not requests:
            return
        row, ok = QInputDialog.getItem(
            self, "Запросы времени", "Запрос", list(requests), editable=False
        )
        if not ok:
            return
        decision, ok = QInputDialog.getItem(
            self, "Запросы времени", row, ["Одобрить", "Отклонить"], editable=False
        )
        if ok:
            self.account.call(
                "resolve-request",
                operation=requests[row],
                decision="approved" if decision == "Одобрить" else "rejected",
            )
            self.refresh()

    def roll(self):
        from rpg_vkr.domain.dice import DiceRoller

        if not self.refresh():
            return
        expression, ok = QInputDialog.getText(self, "Пробный бросок", "Выражение", text="2d6+3")
        if ok:
            try:
                result = asdict(DiceRoller().roll(expression))
                self.output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            except ValueError as error:
                self.output.setPlainText(str(error))

    def start_health(self):
        if not self.health_button.isEnabled() or self.account.call("admin") is None:
            return
        item = self.nav.currentItem()
        section = item.text(0) if item else "Тестирование"
        self.health_button.setEnabled(False)
        self.output.setPlainText(
            "Снимаем показатели с сервера…"
            if section == "Мониторинг"
            else "Проверяем ресурсы, базы SQLite и подключение модели…"
        )
        source = self.account.client
        client = AccountClient(source.port)
        client.token = source.token
        repository = self.window._campaign_repository
        library = os.environ.get("RPG_VKR_WORLD_LIBRARY")

        def work():
            from rpg_vkr.model_runtime.lmstudio import loaded_models
            from rpg_vkr.self_check import check_resources

            result = {}
            if section == "Мониторинг":
                try:
                    result = client.call("monitor")
                except ValueError as error:
                    result = {"Ошибка": str(error)}
                try:
                    self.health_ready.emit((client.token, section, result))
                except RuntimeError:
                    pass
                return
            try:
                report = check_resources(loopback=True)
                result["Ресурсы приложения"] = len(report["resources"])
                result["Каталог правил"] = report["game_catalog"]
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
                result["Ресурсы приложения"] = str(error)
            for label, path in (
                ("Кампании SQLite", repository.path if repository else None),
                ("Библиотека ENGINE9", library),
            ):
                if not path:
                    result[label] = "Файл не подключён"
                    continue
                try:
                    uri = Path(path).resolve().as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(uri, uri=True)) as db:
                        result[label] = db.execute("PRAGMA quick_check").fetchone()[0]
                except (ValueError, OSError, sqlite3.Error) as error:
                    result[label] = str(error)
            try:
                result["Загруженные модели"] = loaded_models(client.call("model-list"))
            except ValueError as error:
                result["Загруженные модели"] = str(error)
            try:
                self.health_ready.emit((client.token, section, result))
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def finish_health(self, value):
        token, section, result = value
        if section == "Память кампаний":
            self.backup_button.setEnabled(True)
            if (
                token == self.account.client.token
                and self.account.call("admin") is not None
                and self.nav.currentItem() is self.entries[section]
            ):
                self.output.setPlainText(result)
            return
        self.health_button.setEnabled(True)
        if token != self.account.client.token or self.account.call("admin") is None:
            return
        if section == "Мониторинг":
            self.monitor_result = result
        else:
            self.health_result = result
        selected = self.nav.currentItem()
        if selected and selected.text(0) == section:
            self.output.setPlainText(
                json.dumps(self.details(section, self.overview), ensure_ascii=False, indent=2)
            )

    def backup_campaigns(self):
        repository = self.window._campaign_repository
        if (
            not repository
            or not self.backup_button.isEnabled()
            or self.account.call("admin") is None
        ):
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Копия базы кампаний", "campaigns-backup.sqlite3", "SQLite (*.sqlite3)"
        )
        if not path:
            return
        token = self.account.client.token
        self.backup_button.setEnabled(False)
        self.output.setPlainText("Копируем и проверяем базу кампаний…")

        def work():
            try:
                repository.backup(path)
            except (OSError, ValueError, sqlite3.Error) as error:
                result = "Копия не создана. " + str(error)
            else:
                result = f"Копия SQLite проверена и сохранена.\n{path}"
            try:
                self.health_ready.emit((token, "Память кампаний", result))
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def browse_library(self):
        from rpg_vkr.world_library.store import Library
        from rpg_vkr.world_library.ui import LibraryWindow

        if self.account.call("admin") is None:
            return
        configured = os.environ.get("RPG_VKR_WORLD_LIBRARY")
        if not configured:
            self.output.setPlainText("Путь к библиотеке ENGINE9 не задан.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Шаблоны ENGINE9")
        dialog.resize(980, 640)
        layout = QVBoxLayout(dialog)
        try:
            uri = Path(configured).resolve().as_uri() + "?mode=ro"
            with closing(Library(sqlite3.connect(uri, uri=True))) as library:
                layout.addWidget(LibraryWindow(library, read_only=True, parent=dialog))
                dialog.exec()
        except (ValueError, OSError, sqlite3.Error) as error:
            self.output.setPlainText(str(error))
