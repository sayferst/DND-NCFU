"""Isolated packaged-console acceptance; never opens the owner's accounts or model."""

import http.client
import json
import secrets
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from rpg_vkr.account_client import AccountClient
from rpg_vkr.console import OwnerConsole
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.v2_accounts import CampaignAccess


def smoke_test(app):
    from server.campaign_accounts import HOUR_MS, CampaignAccounts
    from server.hosted_api import HostedAPI, HostedServer
    from server.hosted_runtime import HostedRuntime
    from server.hosted_store import HostedStore
    from server.v2_accounts import AccountServer

    with TemporaryDirectory(prefix="ncfu-console-probe-") as temporary:
        root = Path(temporary)
        accounts = CampaignAccounts(root / "accounts.sqlite3")
        password = secrets.token_urlsafe(24)
        accounts.configure_account("admin", password, "ADMIN")
        accounts.configure_account("probe-player", password, "USER")
        profile = accounts.login("admin", password)
        player = accounts.login("probe-player", password)["token"]
        operation = uuid4().hex
        accounts.request_time(player, 5, operation)
        server = AccountServer(accounts, port=0, model_port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = AccountClient(server.server_port)
        client.token = profile["token"]
        controller = MainWindow(saves=SaveSlots(root / "saves"), multiline_chat=True)
        controller.account_access = CampaignAccess(
            controller, client, root / "unused.dpapi", profile
        )
        controller.account_access.install()
        console = OwnerConsole(controller)

        def wait_for(predicate):
            deadline = time.monotonic() + 10
            while not predicate():
                app.processEvents()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Owner console smoke test did not finish")
                time.sleep(0.01)

        try:
            console.show()
            wait_for(lambda: not console._polling and len(console.rows) == 1)
            revision = client.call("prompt-save", body="Пиши ясно и сохраняй подтверждённые факты.")
            client.call("prompt-activate", revision=revision["revision"])
            console.developer.prompt_studio.refresh()
            assert "подтверждённые факты" in console.developer.prompt_studio.body.toPlainText()
            console.table.setCurrentCell(0, 0)
            console.approve.click()
            wait_for(lambda: not console._polling and not console._deciding and not console.rows)
            accounts.resolve_request(profile["token"], operation, "approved")
            assert accounts.profile(player)["remaining_ms"] == 5 * HOUR_MS
            store = HostedStore(accounts)
            runtime = HostedRuntime(store, root, server.server_port, lambda: "not-loaded", console)
            public = HostedServer(HostedAPI(store, runtime), port=0)
            console.public_server, console.game_runtime = public, runtime
            threading.Thread(target=public.serve_forever, daemon=True).start()
            request = {
                "operation": uuid4().hex,
                "session_id": "",
                "kind": "create",
                "version": 0,
                "payload": {
                    "name": "Проверочный герой",
                    "class_id": "warrior",
                    "talent": "resilient",
                    "scores": {
                        key: 12
                        for key in (
                            "strength",
                            "dexterity",
                            "constitution",
                            "intelligence",
                            "wisdom",
                            "charisma",
                        )
                    },
                    "description": "",
                    "world_brief": "",
                },
            }
            connection = http.client.HTTPConnection("127.0.0.1", public.server_port, timeout=5)
            try:
                connection.request(
                    "POST",
                    "/api/v1/hosted/job",
                    json.dumps(request).encode(),
                    {"Content-Type": "application/json", "Authorization": "Bearer " + player},
                )
                response = connection.getresponse()
                accepted = json.loads(response.read())
                assert response.status == 200
            finally:
                connection.close()
            wait_for(
                lambda: store.status(player, accepted["job_id"])["status"] in {"done", "failed"}
            )
            assert store.status(player, accepted["job_id"])["status"] == "done"
            return {
                "ok": True,
                "application": "consoleDND",
                "server_account_login": True,
                "prompt_saved_and_activated": True,
                "time_request_approved_once": True,
                "public_game_job_created_server_session": True,
                "private_owner_database_opened": False,
                "external_model_requests": 0,
            }
        finally:
            console.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
