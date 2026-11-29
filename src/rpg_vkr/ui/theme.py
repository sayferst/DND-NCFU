"""Lightweight shared fantasy design tokens; no game state or remote assets."""

from string import Template

from PySide6.QtGui import QColor, QFont, QPalette

DARK = {
    "bg": "#101820",
    "panel": "#19252e",
    "field": "#121c25",
    "text": "#e8dfc9",
    "muted": "#b8b1a5",
    "border": "#354750",
    "gold": "#e8be77",
    "hover": "#2a3d47",
}
LIGHT = {
    "bg": "#ede7da",
    "panel": "#f7f2e7",
    "field": "#fffaf0",
    "text": "#252c2e",
    "muted": "#566366",
    "border": "#b7ab94",
    "gold": "#705221",
    "hover": "#e2d5ba",
}


def apply_theme(widget, theme="Системная"):
    colors = LIGHT if theme == "Светлая" else DARK
    palette = QPalette(widget.palette())
    for role, token in (
        (QPalette.ColorRole.Window, "bg"),
        (QPalette.ColorRole.Base, "field"),
        (QPalette.ColorRole.Button, "panel"),
        (QPalette.ColorRole.WindowText, "text"),
        (QPalette.ColorRole.Text, "text"),
        (QPalette.ColorRole.ButtonText, "text"),
        (QPalette.ColorRole.AlternateBase, "panel"),
        (QPalette.ColorRole.ToolTipBase, "panel"),
        (QPalette.ColorRole.ToolTipText, "text"),
        (QPalette.ColorRole.PlaceholderText, "muted"),
    ):
        palette.setColor(role, QColor(colors[token]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(colors["hover"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors["text"]))
    palette.setColor(QPalette.ColorRole.Link, QColor(colors["gold"]))
    palette.setColor(QPalette.ColorRole.LinkVisited, QColor(colors["muted"]))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.PlaceholderText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["muted"]))
    widget.setPalette(palette)
    widget.setFont(QFont("Segoe UI", 11))
    widget.setStyleSheet(
        Template("""
        QWidget { color: $text; background-color: $bg; }
        QMainWindow, QDialog, QScrollArea, QTabWidget::pane { background: $bg; }
        QLabel { background: transparent; }
        QTabWidget::pane { border: none; }
        QTabBar::tab { background: $panel; color: $muted; border:1px solid $border;
            padding: 9px 14px; }
        QTabBar::tab:selected { background:$hover; color:$gold; }
        QTabBar#sectionTabs::tab { background: $panel; color: $text; border: 1px solid $border;
            border-radius: 7px; padding: 10px 14px; margin: 0 5px 0 0; }
        QTabBar#sectionTabs::tab:selected { background: $hover; border-color: $gold; color: $gold; }
        QTabBar#sectionTabs::tab:hover { border-color: $gold; }
        QTabBar#sectionTabs::tab:disabled { color: $muted; }
        QTabBar QToolButton { padding: 0; width: 24px; border-radius: 4px; }
        QGroupBox, QFrame[card="true"] { background: $panel; border: 1px solid $border;
            border-radius: 10px; padding: 14px; margin-top: 10px; }
        QGroupBox::title { color: $gold; subcontrol-origin: margin; left: 16px; padding: 0 6px; }
        QPushButton, QToolButton { background: $panel; border: 1px solid $border;
            border-radius: 8px;
            padding: 9px 16px; color: $text; }
        QPushButton[primary="true"] { background: $gold; color: $bg;
            border-color: $gold; font-weight: 600; }
        QPushButton[primary="true"]:hover { background: $text; border-color: $text; }
        QPushButton[primary="true"]:disabled { background: $panel; color: $muted;
            border-color: $border; }
        QPushButton:hover, QToolButton:hover { background: $hover; border-color: $gold; }
        QPushButton:pressed { background: $field; }
        QPushButton:focus, QLineEdit:focus, QComboBox:focus, QListWidget:focus {
            border: 2px solid $gold; }
        QPushButton:disabled { color: $muted; border-color: $border; }
        QLineEdit, QAbstractSpinBox, QComboBox, QTextEdit, QPlainTextEdit, QTextBrowser,
        QAbstractItemView { background: $field; color:$text; border: 1px solid $border;
            border-radius: 8px; padding: 8px; selection-background-color: $hover;
            selection-color: $text; }
        QLineEdit, QTextEdit, QPlainTextEdit { placeholder-text-color: $muted; }
        QLabel:disabled, QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled,
        QToolButton:disabled {color:$muted;}
        QProgressBar { background:$field; color:$text; border:1px solid $border;
            border-radius:5px; text-align:center; }
        QProgressBar::chunk { background:$hover; }
        QSlider::groove:horizontal { background: $field; border: 1px solid $border;
            height: 6px; border-radius: 3px; }
        QSlider::sub-page:horizontal { background: $gold; border-radius: 3px; }
        QSlider::handle:horizontal { background: $gold; border: 1px solid $text;
            width: 13px; margin: -5px 0; border-radius: 6px; }
        QListWidget::item:selected, QTableWidget::item:selected {
            background: $hover; color: $text; }
        QListWidget#knowledgeCards::item, QListWidget#albumCards::item {
            background: $panel; border: 1px solid $border; border-radius: 8px; padding: 5px; }
        QListWidget#knowledgeCards::item:hover, QListWidget#albumCards::item:hover {
            border-color: $gold; background: $hover; }
        QListWidget#knowledgeCards::item:selected, QListWidget#albumCards::item:selected {
            border: 2px solid $gold; background: $hover; }
        QComboBox { padding-right: 26px; }
        QComboBox QAbstractItemView { background: $panel; color: $text; }
        QHeaderView::section { background: $panel; color: $gold; border: none; padding: 8px; }
        QScrollBar:vertical { background: $bg; width: 12px; margin: 0; }
        QScrollBar::handle:vertical { background: $border; border-radius: 5px;
            min-height: 24px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        QToolTip { color: $text; background: $panel; border: 1px solid $gold;
            padding: 8px; }
        QMenuBar, QMenu { background: $bg; color: $text; }
        QMenu::item:selected { background: $hover; }
        QStatusBar { color: $muted; background: $bg; }
        QStatusBar::item { border: none; }
        QDockWidget::title { background: $panel; color: $gold;
            padding: 12px 14px; text-align: left; }
        QPlainTextEdit#campaignReadout { border: none; border-radius: 0; padding: 14px; }
        QGroupBox#diceCard { border-color: $border; border-radius: 12px; }
        QLabel[secondary="true"] { color: $muted; font-size: 12px; }
        QLabel#sceneHeading { color: $gold; font-family: Georgia; font-size: 25px;
            font-weight: normal; padding: 4px 0; }
        QLineEdit#actionComposer, QPlainTextEdit#actionComposer {
            padding: 12px 14px; border-radius: 10px; }
        QCheckBox { spacing: 9px; padding: 4px; }
        QCheckBox::indicator:unchecked { border: 1px solid $muted; border-radius: 3px;
            background: $field; width: 14px; height: 14px; }
        QSplitter::handle { background: $bg; width: 8px; height: 8px; }
        QLabel[eyebrow="true"] { color: $gold; font-size: 11px; letter-spacing: 2px; }
        QLabel[heading="true"] { color: $gold; font-family: Georgia; font-size: 26px; }
    """).substitute(colors)
    )


def sync_chrome(window, index):
    if window._legacy_controls:
        return
    if (
        hasattr(window, "world_creation_screen")
        and window.screen_stack.currentWidget() is window.world_creation_screen
    ):
        window.menuBar().hide()
        window.statusBar().hide()
        if hasattr(window, "campaign_docks"):
            window.campaign_docks.sync(False)
        return
    menu = window.tabs.tabText(index) == "Главное меню"
    from rpg_vkr.ui.navigation_policy import GAME

    playing = window.tabs.tabText(index) in GAME and bool(window._session.generated_world)
    if hasattr(window, "api_settings_button"):
        account = getattr(window, "account_access", None)
        console = getattr(window, "developer_console", None)
        account_profile = getattr(getattr(window, "release_profile", None), "account_login", False)
        window.api_settings_button.setVisible(
            getattr(window, "_account_name", "") == "admin"
            or bool(console and console.access.authorized and not account_profile)
        )
        if hasattr(window, "notifications"):
            window.notifications.menu.developer_button.setVisible(
                not account_profile or getattr(window, "_account_name", "") == "admin"
            )
        if account is not None:
            window.notifications.menu.developer_button.setVisible(account.is_admin)
    adventure = window.tabs.tabText(index) == "Приключение"
    docked = playing and adventure and window.ai_provider.currentData() == "lmstudio"
    if docked and not hasattr(window, "campaign_docks"):
        from rpg_vkr.ui.campaign_docks import CampaignDocks

        window.campaign_docks = CampaignDocks(window)
    if hasattr(window, "campaign_docks"):
        window.campaign_docks.sync(docked)
    window.journal_legend.setVisible(not docked)
    window.journal_hint.setVisible(not docked)
    compact = window.width() < 900
    for widget in (
        window.scene_title,
        window.mode_label,
        window.resource_label,
        window.navigation_bar,
    ):
        widget.setVisible(
            not menu and (widget is window.navigation_bar or playing and (not compact or adventure))
        )
    window.mode_label.setVisible(playing and not compact)
    if not getattr(window, "_roll_dialog_open", False):
        window.resolution_panel.setVisible(playing and adventure and not compact and not docked)
    window.compact_rolls.setVisible(playing and adventure and (compact or docked))
    window.chronicles_shortcut.setVisible(
        not hasattr(window, "section_tabs") and not menu and not compact
    )
    window.menuBar().setVisible(playing)
    window.statusBar().setVisible(not menu)
    window._content_layout.setContentsMargins(*((0, 0, 0, 0) if menu else (20, 16, 12, 16)))
    window._columns_layout.setContentsMargins(0, 0, 0 if menu else 12, 0)
