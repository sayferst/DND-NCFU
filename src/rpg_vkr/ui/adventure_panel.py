"""Notebook editing, durable recall and asynchronous world creation."""

import json
import sqlite3

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from rpg_vkr.domain.adventure import build_world, offline_world


def install_adventure_panel(window):
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.addWidget(
        QLabel(
            "Личные записи героя. Это ваши сведения и предположения; они не "
            "меняют мир сами по себе."
        )
    )
    window.diary_search = QLineEdit()
    window.diary_search.setPlaceholderText("Найти по имени, месту, траве или товару")
    layout.addWidget(window.diary_search)
    window.diary_list = QListWidget()
    layout.addWidget(window.diary_list, 1)
    window.diary_title = QLineEdit()
    window.diary_title.setPlaceholderText("Заголовок заметки")
    window.diary_place = QLineEdit()
    window.diary_place.setPlaceholderText("Место или источник сведений")
    window.diary_text = QPlainTextEdit()
    window.diary_text.setPlaceholderText(
        "Где растут травы, цена в городе, имя, сведения от информатора…"
    )
    window.diary_pin = QCheckBox("Важное: держать в памяти мастера")
    for widget in (window.diary_title, window.diary_place, window.diary_text, window.diary_pin):
        layout.addWidget(widget)
    row = QHBoxLayout()
    for name, title, callback in (
        ("diary_new", "Новая заметка", lambda: new_note(window)),
        ("diary_save", "Сохранить заметку", lambda: save_note(window)),
        ("diary_delete", "Удалить заметку", lambda: delete_note(window)),
    ):
        button = QPushButton(title)
        button.clicked.connect(callback)
        setattr(window, name, button)
        row.addWidget(button)
    layout.addLayout(row)
    window.diary_status = QLabel()
    window.diary_status.setWordWrap(True)
    layout.addWidget(window.diary_status)
    archive_row = QHBoxLayout()
    window.campaign_choice = QComboBox()
    window.recover_campaign = QPushButton("Открыть рабочую кампанию из базы")
    window.recover_campaign.clicked.connect(lambda: recover(window))
    archive_row.addWidget(window.campaign_choice, 1)
    archive_row.addWidget(window.recover_campaign)
    if window._legacy_controls:
        layout.addLayout(archive_row)
    else:
        window.saves_layout.insertLayout(0, archive_row)
    if window._v2_settings:
        from rpg_vkr.ui.campaign_browser import CampaignBrowser

        window.campaign_browser = CampaignBrowser(window)
    window.generate_world_button = QPushButton("Создать мир мастером для нового героя")
    window.generate_world_button.clicked.connect(lambda: begin_world(window))
    layout.addWidget(window.generate_world_button)
    window.world_generation_status = QLabel()
    window.world_generation_status.setWordWrap(True)
    layout.addWidget(window.world_generation_status)
    window.memory_query = QLineEdit()
    window.memory_query.setPlaceholderText("Поиск в памяти кампании")
    window.memory_find = QPushButton("Вспомнить")
    window.memory_find.clicked.connect(lambda: find_memory(window))
    window.memory_query.returnPressed.connect(lambda: find_memory(window))
    layout.addWidget(window.memory_query)
    layout.addWidget(window.memory_find)
    window.memory_results = QPlainTextEdit()
    window.memory_results.setReadOnly(True)
    window.memory_results.setMaximumHeight(160)
    layout.addWidget(window.memory_results)
    window._diary_id = None
    window._diary_session = None
    window._diary_records = []
    window._diary_draft = False
    window._filling_diary = False

    def changed():
        if not window._filling_diary:
            window._diary_draft = True

    window.diary_title.textChanged.connect(changed)
    window.diary_place.textChanged.connect(changed)
    window.diary_text.textChanged.connect(changed)
    window.diary_pin.toggled.connect(changed)
    window.diary_search.textChanged.connect(lambda _: refresh_diary(window))
    window.diary_list.currentRowChanged.connect(lambda row: select_note(window, row))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    page.setMinimumHeight(820)
    scroll.setWidget(page)
    window.tabs.addTab(scroll, "Дневник")
    window.ollama.world_seed_ready.connect(lambda value: accept_world(window, value))


def refresh_diary(window):
    if not hasattr(window, "diary_list"):
        return
    if window._diary_session is not window._session:
        window._diary_session = window._session
        new_note(window, force=True)
    selected = window._diary_id
    query = window.diary_search.text().strip().casefold()
    entries = window._session.chronicle.entries if window._session.chronicle else ()
    window._diary_records = [
        e for e in entries if query in (e.title + " " + e.text + " " + e.place).casefold()
    ]
    window.diary_list.blockSignals(True)
    window.diary_list.clear()
    for entry in window._diary_records:
        window.diary_list.addItem(
            ("★ " if entry.pinned else "") + entry.title + " · " + entry.place
        )
    index = next((i for i, e in enumerate(window._diary_records) if e.id == selected), -1)
    window.diary_list.setCurrentRow(index)
    window.diary_list.blockSignals(False)
    window.generate_world_button.setEnabled(
        window._session.progress.enabled
        and not window._session.turns
        and not window._session.generated_world
        and not getattr(window, "_generating_session", None)
    )
    error = getattr(window, "_archive_error", "")
    window.diary_status.setText(error or "Рабочая память: " + str(window._campaign_repository.path))


def discard_draft(window):
    return not window._diary_draft or window._confirm(
        "Отбросить несохранённые изменения заметки? Они будут потеряны."
    )


def new_note(window, *, force=False):
    if not force and not discard_draft(window):
        return
    window._filling_diary = True
    window._diary_id = None
    window.diary_title.clear()
    window.diary_text.clear()
    window.diary_place.setText(window._session.current_place_name)
    window.diary_pin.setChecked(False)
    window.diary_delete.setEnabled(False)
    window._filling_diary = False
    window._diary_draft = False


def select_note(window, row):
    if not 0 <= row < len(window._diary_records):
        return
    if not discard_draft(window):
        return
    window._filling_diary = True
    entry = window._diary_records[row]
    window._diary_id = entry.id
    window.diary_title.setText(entry.title)
    window.diary_text.setPlainText(entry.text)
    window.diary_place.setText(entry.place)
    window.diary_pin.setChecked(entry.pinned)
    window.diary_delete.setEnabled(True)
    window._filling_diary = False
    window._diary_draft = False


def save_note(window):
    try:
        window._session.write_diary(
            window.diary_title.text().strip(),
            window.diary_text.toPlainText(),
            id=window._diary_id,
            pinned=window.diary_pin.isChecked(),
            place=window.diary_place.text(),
        )
    except ValueError as error:
        window.diary_status.setText("Заметка не сохранена: " + str(error))
        return
    window._diary_id = window._session.chronicle.diary[-1].id
    window._diary_draft = False
    window._dirty = True
    window._persist_campaign()
    refresh_diary(window)
    window.diary_delete.setEnabled(True)


def delete_note(window):
    if not window._diary_id or not window._confirm("Удалить эту заметку из дневника?"):
        return
    old = next(e for e in window._session.chronicle.entries if e.id == window._diary_id)
    window._session.write_diary(
        old.title, old.text, id=old.id, pinned=old.pinned, delete=True, place=old.place
    )
    window._dirty = True
    new_note(window, force=True)
    window._persist_campaign()
    refresh_diary(window)


def find_memory(window):
    if not window._campaign_repository:
        window.memory_results.setPlainText(window._archive_error)
        return
    try:
        value = window._campaign_repository.recall(window._session, window.memory_query.text())
        window.memory_results.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as error:
        window.memory_results.setPlainText("Память недоступна: " + str(error))


def recover(window, campaign=None):
    account = getattr(window, "account_access", None)
    if account is not None and not account.can_draft():
        return
    id = campaign or window.campaign_choice.currentData()
    if not id or not window._campaign_repository:
        return
    if (window._dirty or window._diary_draft) and not window._confirm(
        "Открыть рабочую копию из базы вместо текущей сессии?"
    ):
        return
    try:
        from rpg_vkr.ui.save_loading import read_with_progress

        options = {"allow_archived": False} if account is not None else {}
        session = read_with_progress(window, window._campaign_repository, id, **options)
    except (OSError, ValueError, sqlite3.Error) as error:
        window.diary_status.setText("Кампания не открыта: " + str(error))
        if hasattr(window, "campaign_browser"):
            window.open_section("Сохранения")
            window.campaign_browser.status.setText(str(error))
        return
    if account is not None and session.generated_world and not account.start(session):
        return
    window._generating_session = None
    window.ollama.cancel()
    window._session = session
    window._dirty = True
    window._current_slot = None
    window.action_input.setEnabled(True)
    window.action_input.clear()
    window._refresh_character()
    window._render_journal()
    window._rebuild_history()
    window.resume_session()


def retry_world(window):
    from rpg_vkr.application import Session
    from rpg_vkr.ui.cloud_gate import require_cloud

    session = window._session
    account = getattr(window, "account_access", None)
    if account is not None and not account.can_draft():
        return
    if window._generating_session is session:
        return
    if session.turns and session.progress.enabled and not session.generated_world:
        if not require_cloud(window):
            return
        if not window._confirm(
            "В этой сессии мир не был создан. Сохранить её рабочую копию и начать новый мир "
            "с исходной анкетой этого героя? Описание и пожелания к миру сохранятся. "
            "Прежняя история останется в базе; ячейки сохранений не перезаписываются."
        ):
            return
        try:
            if window._campaign_repository is None:
                raise ValueError("Рабочая база недоступна; сначала сохраните прежнюю сессию.")
            window._campaign_repository.sync(session)
        except (ValueError, OSError, sqlite3.Error) as error:
            window.world_start_status.setText("Новая кампания не начата: " + str(error))
            return
        if getattr(session, "is_unified", False):
            from rpg_vkr.unified_session import UnifiedSession

            identity = session.gameplay["identity"]
            window._session = UnifiedSession.create(
                session.character,
                identity["class_id"],
                identity["talent"],
                description=session.campaign.raw_player_description,
                world_brief=session.campaign.world_brief,
                content_revision=2,
                catalog_revision=session.gameplay.get("catalog_revision", 1),
                free_action_policy=session.gameplay.get("free_action_policy", 0),
                owner_rules_policy=session.gameplay.get("owner_rules_policy", 0),
            )
        else:
            window._session = Session.create_hero(
                session.progress.initial,
                session.progress.class_id,
                description=session.campaign.raw_player_description,
                world_brief=session.campaign.world_brief,
            )
        window._current_slot = None
        window._dirty = True
        window._refresh_character()
        window._rebuild_history()
        window._refresh_slots()
    begin_world(window)


def begin_world(window):
    from rpg_vkr.domain.genesis import profile
    from rpg_vkr.ui.cloud_gate import require_cloud
    from rpg_vkr.ui.narrator_panel import cancel_narration, prepare_model

    if window._generating_session is window._session:
        return
    session = window._session
    if not session.progress.enabled or session.turns or session.generated_world:
        window.world_generation_status.setText("Создайте нового героя, чтобы начать новый мир.")
        return
    local = window.ai_provider.currentData() == "lmstudio"
    account = getattr(window, "account_access", None)
    repository = window._campaign_repository
    stages = None
    seed = None
    if local and repository:
        try:
            seed = repository.generation_seed(session)
            if seed is None and account is not None:
                stages = repository.generation_stages(session)
                if not stages:
                    result = profile(session)
                    repository.checkpoint_stage(session, 1, result)
                    stages = [result]
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
            window.world_generation_status.setText(str(error))
            return
    if seed is None and (stages is None or len(stages) < 8) and not require_cloud(window):
        return
    cancel_narration(window)
    if account is not None and not account.start(session):
        return
    window._generating_session = session
    window._world_generation_error = None
    window._world_seed_attempts = 0
    window._world_stages = stages
    window.ollama.begin_turn()
    window._telemetry_session = session
    window._model_base_turn = 0
    window.action_input.setEnabled(False)
    window.send_button.setEnabled(False)
    refresh_world_start(window)
    if seed is not None:
        finish_world(window, seed, "Кампания восстановлена из проверенной контрольной точки.")
        return
    if stages is not None and len(stages) == 8:
        commit_staged_world(window)
        return
    if window.enable_local_narrator.isChecked() and prepare_model(window):
        request_world(window)
    else:
        if not window._legacy_controls:
            generation_failed(
                window, "Облачное подключение не настроено. Повторите после настройки."
            )
            return
        finish_world(
            window,
            offline_world(session),
            (
                "Создан автономный случайный старт. Для ИИ-генерации включите "
                "мастера перед созданием следующего героя."
            ),
        )


def request_world(window, error=""):
    from rpg_vkr.domain.genesis import STAGES
    from rpg_vkr.narrative.context import build_frame

    session = window._session
    window._world_seed_attempts += 1
    stages = getattr(window, "_world_stages", None)
    if stages is not None:
        step = len(stages) + 1
        screen = window.world_creation_screen
        screen.progress.setRange(0, len(STAGES))
        screen.progress.setValue(step - 1)
        screen.stage.setText(f"Этап {step} из {len(STAGES)} · {STAGES[step - 1]}")
        window.world_generation_status.setText(screen.stage.text())
        try:
            window.ollama.generate_world_stage(
                window.local_model.currentText(), step, stages, error
            )
        except (OSError, ValueError) as failure:
            generation_failed(window, str(failure), retry=False)
        return
    window.world_generation_status.setText("Мастер создаёт район и сюжетные зацепки…")
    if hasattr(window, "world_creation_screen"):
        window.world_creation_screen.stage.setText(
            "Мастер уточняет детали мира…"
            if error
            else "Мастер создаёт мир по вашей анкете. Это может занять несколько минут."
        )
    from rpg_vkr.narrative.gameplay_prompt import equipment_rules

    try:
        window.ollama.generate_world(
            build_frame(session),
            window.local_model.currentText(),
            {
                "hero": session.character.name,
                "class": session.gameplay["identity"]["class_id"]
                if getattr(session, "is_unified", False)
                else session.progress.class_id,
                "hero_description": session.campaign.raw_player_description,
                "world_brief": session.campaign.world_brief,
                "variation": session.campaign.world_id,
                **(
                    {
                        "gameplay_revision": 4
                        if session.schema_version >= 27
                        else 3
                        if session.schema_version >= 26
                        else 2,
                        "equipment_rules": equipment_rules(),
                    }
                    if session.schema_version >= 25
                    else {}
                ),
            },
            error,
        )
    except (ValueError, OSError) as failure:
        generation_failed(window, str(failure))
    window._render_journal()


def accept_world(window, value):
    if getattr(window, "_generating_session", None) is not window._session:
        return
    if getattr(window, "_world_stages", None) is not None:
        accept_world_stage(window, value)
        return
    if hasattr(window, "world_creation_screen"):
        window.world_creation_screen.stage.setText("Проверяем созданный мир и его жителей…")
    try:
        seed = build_world(
            value,
            window._session,
            window.ollama.response_model or window.local_model.currentText(),
            spatial=window.ai_provider.currentData() == "lmstudio",
        )
    except (ValueError, TypeError, KeyError) as error:
        if window._world_seed_attempts < 2:
            request_world(window, str(error))
        else:
            generation_failed(window, "Модель дважды нарушила формат: " + str(error))
        return
    if window.ai_provider.currentData() == "lmstudio" and window._campaign_repository:
        try:
            window._campaign_repository.checkpoint_seed(window._session, seed)
        except (OSError, ValueError, sqlite3.Error) as error:
            generation_failed(window, "Контрольная точка не записана: " + str(error))
            return
    finish_world(
        window, seed, "Мир создан мастером. Сюжетный замысел сохранён отдельно от знаний героя."
    )


def accept_world_stage(window, value):
    from PySide6.QtCore import QTimer

    from rpg_vkr.domain.genesis import STAGE_ATTEMPTS, compile_geography
    from rpg_vkr.ui.v2_accounts import active

    session = window._session
    stages = window._world_stages
    step = len(stages) + 1
    if not active(window):
        generation_failed(window, "Доступ к игровой сессии истёк.", retry=False)
        return
    if step == 8:
        value = {
            "model": window.ollama.response_model or window.local_model.currentText(),
            "scene": value,
        }
    try:
        if step in (3, 7) and "center" in value:
            value = compile_geography(step, value, stages)
        window._campaign_repository.checkpoint_stage(session, step, value)
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        if window._world_seed_attempts < STAGE_ATTEMPTS:
            request_world(window, str(error))
        else:
            generation_failed(window, f"Этап {step} не прошёл проверку.", retry=False)
        return
    except (OSError, sqlite3.Error):
        generation_failed(window, f"Не удалось записать этап {step}.", retry=False)
        return
    stages.append(value)
    window._world_seed_attempts = 0

    def advance():
        if window._generating_session is session and window._world_stages is stages:
            if step == 8:
                commit_staged_world(window)
            else:
                request_world(window)

    QTimer.singleShot(0, window, advance)


def commit_staged_world(window):
    from rpg_vkr.domain.genesis import STAGES, assemble_seed

    stages = window._world_stages
    if len(stages) != 8:
        raise ValueError("Не все этапы мира завершены.")
    screen = window.world_creation_screen
    screen.progress.setRange(0, len(STAGES))
    screen.progress.setValue(len(stages))
    screen.stage.setText(f"Этап 9 из {len(STAGES)} · {STAGES[-1]}")
    try:
        seed = assemble_seed(window._session, stages[:-1], stages[-1])
    except (ValueError, TypeError, KeyError):
        generation_failed(window, "Не удалось проверить итоговый снимок игры.", retry=False)
        return
    finish_world(window, seed, "Кампания создана. Все девять этапов завершены.")


def finish_world(window, seed, status):
    if getattr(window, "_generating_session", None) is not window._session:
        return
    from rpg_vkr.ui.v2_accounts import active

    if not active(window):
        generation_failed(window, "Доступ к игровой сессии истёк.")
        return
    repository = window._campaign_repository
    persisted = repository is not None and window.ai_provider.currentData() == "lmstudio"
    draft = window._session.to_dict() if persisted else None
    version = window._session.schema_version
    try:
        window._session.start_world(seed)
        if persisted:
            repository.sync(window._session)
    except (OSError, ValueError, sqlite3.Error) as error:
        if draft is not None:
            from rpg_vkr.application import Session

            window._generating_session = window._session = Session.from_dict(draft, version=version)
        generation_failed(window, "Не удалось подтвердить создание мира: " + str(error))
        return
    window._generating_session = None
    window.action_input.setEnabled(True)
    window.send_button.setEnabled(bool(window.action_input.text().strip()))
    window._dirty = True
    window.world_generation_status.setText(status)
    window.narrator_status.setText(status)
    window._refresh_character()
    window._render_journal()
    if not window._legacy_controls:
        from PySide6.QtCore import QTimer

        session = window._session
        window.world_creation_screen.complete()

        def open_story():
            if window._session is session and window.world_creation_screen.state == "success":
                window.resume_session()

        # A short success transition after real completion, never simulated API progress.
        QTimer.singleShot(700, window, open_story)
    else:
        window.resume_session()


def generation_failed(window, message, *, retry=True):
    if getattr(window, "_generating_session", None) is window._session:
        if not window._legacy_controls:
            from rpg_vkr.domain.genesis import STAGE_ATTEMPTS

            failure = window.ollama.last_failure or {}
            stages = getattr(window, "_world_stages", None)
            codes = {"invalid_format", "token_limit"} if stages is not None else {"invalid_format"}
            if (
                retry
                and failure.get("stage") == "world_seed"
                and failure.get("code") in codes
                and window._world_seed_attempts < STAGE_ATTEMPTS
            ):
                request_world(window, message)
                return
            if stages is not None and retry:
                message = f"Мастер не завершил этап {len(stages) + 1}. Готовые этапы сохранены."
            window._generating_session = None
            if hasattr(window, "account_access"):
                window.account_access.leave()
            window._world_generation_error = (window._session, message)
            window.action_input.setEnabled(True)
            window.send_button.setEnabled(bool(window.action_input.text().strip()))
            window.world_generation_status.setText("Мир не создан: " + message)
            window.narrator_status.setText("Мир не создан: " + message)
            window._refresh_character()
            window._render_journal()
            window.show_world_creation()
            return
        finish_world(
            window,
            offline_world(window._session),
            "ИИ-генерация не завершилась: "
            + message
            + " Создан автономный старт; описание героя сохранено.",
        )


def world_start_message(window):
    session = window._session
    if window._generating_session is session:
        return "Создаётся ваш мир. Дождитесь завершения; сообщение пока не отправлено."
    failure = getattr(window, "_world_generation_error", None)
    if failure and failure[0] is session:
        return "Мир не создан: " + failure[1] + " Повторите создание нового мира."
    if session.turns:
        return (
            "В этой сессии нет созданного мастером мира. История сохранена; "
            "создайте новый мир с этим героем или откройте готовую кампанию."
        )
    if not session.progress.enabled:
        return "Создайте героя через «Новую легенду»: мастер создаст для него мир."
    from rpg_vkr.ui.cloud_gate import cloud_ready, local_ready

    return (
        "Герой создан. Нажмите «Создать новый мир» на экране новой легенды."
        if hasattr(window, "ollama") and (cloud_ready(window) or local_ready(window))
        else "Герой сохранён. Настройте подключение мастера и повторите создание мира."
    )


def refresh_world_start(window):
    if not hasattr(window, "world_creation_screen"):
        return
    session = window._session
    screen = window.world_creation_screen
    draft = not session.generated_world
    if draft:
        if window._generating_session is session:
            screen.begin(session)
            window.show_world_creation()
        else:
            failure = getattr(window, "_world_generation_error", None)
            screen.prepare(
                session, world_start_message(window) if failure and failure[0] is session else ""
            )
    if hasattr(window, "scene_image_button"):
        window.scene_image_button.setEnabled(not draft)
        window.scene_image_button.setToolTip(
            "Изобразить текущую сцену" if not draft else "Сначала завершите создание мира."
        )
