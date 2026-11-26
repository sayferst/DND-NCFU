"""Interactive play requires a deliberately configured cloud storyteller."""

import os

from PySide6.QtWidgets import QMessageBox

NOTICE = (
    "Игровой мастер пока недоступен. Проверьте интернет или обратитесь к владельцу игры. "
    "Ваш герой и сохранения остаются на компьютере."
)


def cloud_ready(window):
    if window.ai_provider.currentData() == "lmstudio":
        return False
    if getattr(getattr(window, "release_profile", None), "mode", "") == "tester":
        from rpg_vkr.deployment import tester_token

        return bool(
            getattr(window, "_tester_endpoint", window.release_profile.gateway)
            and tester_token(window)
        )
    return (
        window.ai_provider.currentData() != "local"
        and window.enable_local_narrator.isChecked()
        and window.ai_chat.isChecked()
        and window.cloud_allowed.isChecked()
        and bool(window.cloud_model.text().strip())
        and bool(
            window.cloud_key.text().strip()
            or os.environ.get(
                "RPG_VKR_ROUTERAI_API_KEY"
                if window.ai_provider.currentData() == "routerai"
                else "RPG_VKR_LLM_API_KEY",
                "",
            )
        )
        and not getattr(window, "_flash_pending", False)
    )


def local_ready(window):
    if getattr(getattr(window, "release_profile", None), "mode", "") == "tester":
        return False
    if window.ai_provider.currentData() == "lmstudio":
        return (
            window.enable_local_narrator.isChecked()
            and window.ai_chat.isChecked()
            and window.local_model.currentText() in window.ollama.lmstudio_contexts
        )
    return (
        (window._session.gameplay or {}).get("free_action_policy") == 1
        and window.ai_provider.currentData() == "local"
        and window.enable_local_narrator.isChecked()
        and window.ai_chat.isChecked()
        and window.local_model.currentText() in window.ollama.models
    )


def require_cloud(window):
    local = window.ai_provider.currentData() == "lmstudio"
    if (not local and (window._legacy_controls or cloud_ready(window))) or local_ready(window):
        return True
    message = (
        "Запустите сервер LM Studio, загрузите модель и обновите список моделей в настройках."
        if local
        else NOTICE
    )
    window.narrator_status.setText(message)
    window.statusBar().showMessage(message)
    QMessageBox.information(window, "Мастер недоступен", message)
    return False


def require_world(window):
    """A connected writer cannot turn an unfinished hero into the legacy episode."""
    if window._legacy_controls or window._session.generated_world:
        return True
    from rpg_vkr.ui.adventure_panel import world_start_message

    message = world_start_message(window)
    window.narrator_status.setText(message)
    window.statusBar().showMessage(message)
    return False
