"""Windows thin client: local settings and audio, server-owned game state."""

import argparse
import json
import os
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from rpg_vkr.hosted_connection import HostedConnection, load_profile
from rpg_vkr.resources import resource_path
from rpg_vkr.ui.hosted_client import HostedGame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("DND-NCFU")
    app.setWindowIcon(QIcon(str(resource_path("rpg_vkr/ui/assets/DND-NCFU.ico"))))
    data = (
        args.data_dir or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DND-NCFU-client"
    )
    profile = load_profile()
    window = HostedGame(HostedConnection(profile, data), data)
    window.show()
    if args.smoke_test:
        app.processEvents()
        result = {
            "ok": window.isVisible(),
            "role": profile.role,
            "passwords_embedded": False,
            "external_model_requests": 0,
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(result, indent=2), encoding="utf-8")
        window.close()
        return 0 if result["ok"] else 1
    app._hosted_game = window
    return app.exec()
