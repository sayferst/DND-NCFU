"""Navigation scopes: game pages require a world; standalone pages return through menu."""

GAME = {"Приключение", "Герой", "Инвентарь", "Дневник", "Карта", "Энциклопедия мира"}
STANDALONE = {"Настройки", "Сохранения", "Фотоальбом"}
TECHNICAL = {"Мастер", "Рассказчик", "Художник", "Разработчик"}


def chat_only(window):
    provider = getattr(window, "ai_provider", None)
    return provider is not None and provider.currentData() == "lmstudio"


def allowed(window, target):
    if window._legacy_controls:
        return True
    if target in {"Фотоальбом", "Художник"} and window.ai_provider.currentData() == "lmstudio":
        return False
    context = getattr(window, "_navigation_context", "Главное меню")
    account = getattr(window, "account_access", None)
    playing_v2 = bool(account and account.lease and window._session.generated_world)
    if target in GAME:
        return (
            bool(window._session.generated_world)
            and (account is None or bool(account.lease))
            and (
                context in GAME
                or context == "Главное меню"
                or (context == "Настройки" and playing_v2)
                or getattr(window, "_entering_adventure", False)
            )
        )
    if target == "Главное меню" or target == context:
        return True
    if target in STANDALONE:
        return context == "Главное меню" or (
            target == "Настройки" and context in GAME and playing_v2
        )
    if target in TECHNICAL:
        return context in {"Главное меню", "Настройки", "Разработчик"}
    return False


def visible_sections(window):
    current = window.tabs.tabText(window.tabs.currentIndex())
    account = getattr(window, "account_access", None)
    if (
        account
        and account.lease
        and window._session.generated_world
        and (current in GAME or current == "Настройки")
    ):
        return GAME | {"Настройки", "Главное меню"}
    if current in GAME and window._session.generated_world:
        return GAME | {"Главное меню"}
    return {current, "Главное меню"}
