"""Prompt revisions are an administrator action, with isolated preview through the model queue."""

import http.client
import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_adventure import started
from test_local_narrator import wait_for
from test_v2_account_access import PASSWORD

from rpg_vkr.account_client import AccountClient, AccountError
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.v2_accounts import CampaignAccess
from server.campaign_accounts import CampaignAccounts
from server.v2_accounts import AccountServer


def test_prompt_studio_versions_preview_and_relay(tmp_path, qt_app, monkeypatch):
    accounts = CampaignAccounts(tmp_path / "accounts.sqlite3")
    accounts.provision_admin("owner", PASSWORD)
    accounts.register("reader", PASSWORD, PASSWORD)
    reader = accounts.login("reader", PASSWORD)["token"]
    owner = accounts.login("owner", PASSWORD)["token"]
    accounts.grant(owner, "reader", 90, "grant-prompt-test", "test")
    seen = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            value = json.dumps(
                {
                    "model": "test-model",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "Доски влажны. Над водой гудит колокол."},
                        }
                    ],
                },
                ensure_ascii=False,
            ).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(value)

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as upstream,
        AccountServer(accounts, 0, upstream.server_port) as gateway,
    ):
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (upstream, gateway)
        ]
        for thread in threads:
            thread.start()
        client = AccountClient(gateway.server_port)
        client.token = reader
        for name, fields in (
            ("prompt-history", {}),
            ("prompt-save", {"body": "чужие настройки"}),
            ("prompt-activate", {"revision": ""}),
        ):
            with pytest.raises(AccountError, match="admin_required"):
                client.call(name, **fields)
        client.token = owner
        window = MainWindow(session=started(), saves=SaveSlots(tmp_path / "saves"))
        window.account_access = access = CampaignAccess(
            window, client, tmp_path / "unused.dpapi", client.call("profile")
        )
        monkeypatch.setattr("rpg_vkr.ui.narrator_panel.find_models", lambda *_: None)
        monkeypatch.setattr(window, "_confirm", lambda *_: True)
        access.install()
        window.local_model.clear()
        window.local_model.addItem("test-model")
        window.ollama.lmstudio_contexts = {"test-model": 32_768}
        try:
            assert window.developer_console.enter()
            developer = window.developer_console.v2
            assert developer.show_section("Промпты")
            studio = developer.prompt_studio
            studio.body.setPlainText("Пиши короткими фразами.")
            studio.save()
            first = studio.revisions.currentData()
            assert client.call("prompt-history")["active"] == ""
            studio.activate()
            assert client.call("prompt-history")["active"] == first

            studio.body.setPlainText("Используй звуки и запахи.")
            studio.save()
            second = studio.revisions.currentData()
            assert second != first
            studio.compare()
            assert "Используй звуки и запахи." in studio.output.toPlainText()
            studio.test_model()
            wait_for(qt_app, lambda: not studio.previewing)
            assert "Над водой гудит колокол" in studio.output.toPlainText()
            assert "Используй звуки и запахи." in seen[0]["messages"][0]["content"]
            assert not accounts.profile(owner)["active"]
            assert client.call("prompt-history")["active"] == first

            accounts.start(reader, "world-tested", "reader-lease")
            with closing(
                http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=5)
            ) as conn:
                conn.request(
                    "POST",
                    "/api/v2/accounts/model-chat",
                    json.dumps(
                        {
                            "model": "test-model",
                            "stream": False,
                            "messages": [{"role": "system", "content": "Основной контракт"}],
                        }
                    ),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + reader,
                        "X-DND-Lease": "reader-lease",
                    },
                )
                response = conn.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["dnd_prompt_context"]["revision"] == first
            assert seen[-1]["messages"][0]["content"].endswith("Основной контракт")
            assert "Пиши короткими фразами." in seen[-1]["messages"][0]["content"]
            assert "Используй звуки и запахи." not in seen[-1]["messages"][0]["content"]
            studio.revisions.setCurrentIndex(0)
            studio.activate()
            history = client.call("prompt-history")
            assert history["active"] == ""
            assert [row["revision"] for row in history["activations"]] == [None, first]
        finally:
            window._dirty = False
            window.close()
            qt_app.processEvents()
            gateway.shutdown()
            upstream.shutdown()
            for thread in threads:
                thread.join(5)
