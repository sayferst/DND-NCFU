"""Loopback HTTP API and operator commands for the V2 account service."""

import argparse
import http.client
import json
import re
import sqlite3
import threading
import time
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from server.campaign_accounts import CampaignAccounts
from server.gateway import Denied
from server.host_metrics import HostMetrics
from server.prompt_revisions import PromptRevisions

MODEL_ROUTE = "/api/v2/accounts/model-chat"
MODEL_QUEUE_CAPACITY = 4
MODEL_FIELDS = {
    "model",
    "messages",
    "stream",
    "max_tokens",
    "temperature",
    "tools",
    "tool_choice",
    "response_format",
    "reasoning_effort",
}


class ModelRelay:
    def __init__(self, accounts, port, prompts):
        self.accounts, self.port = accounts, port
        self.prompts = prompts
        self.queue_changed = threading.Condition()
        self.pending = {}
        self.active_key = None
        self.host = HostMetrics()

    def monitor(self, token):
        started = time.perf_counter()
        with self.accounts.transaction() as db:
            self.accounts._identity(db, token, admin=True)
        account_sql_ms = round((time.perf_counter() - started) * 1000, 3)
        with self.queue_changed:
            active = self.active_key is not None
            queue = {
                "active": active,
                "waiting": len(self.pending) - int(active),
                "capacity": MODEL_QUEUE_CAPACITY,
            }
        return {"queue": queue, "host": self.host.snapshot(), "account_sql_ms": account_sql_ms}

    def list_models(self, token):
        self.accounts.profile(token)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", "/api/v1/models")
            response = connection.getresponse()
            limit = 512 * 1024
            raw = response.read(limit + 1)
            if response.status != 200 or len(raw) > limit:
                raise Denied(503, "model_unavailable")
            value = json.loads(raw)
            if not isinstance(value, dict) or not isinstance(value.get("models"), list):
                raise Denied(503, "model_unavailable")
            return value
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise Denied(503, "model_unavailable") from exc
        finally:
            connection.close()

    def complete(self, token, lease, payload):
        if (
            not isinstance(payload, dict)
            or payload.keys() - MODEL_FIELDS
            or payload.get("stream") is not False
            or not isinstance(payload.get("model"), str)
            or not isinstance(payload.get("messages"), list)
            or payload.get("reasoning_effort", "none") != "none"
        ):
            raise Denied(400, "invalid_model_request")
        revision, addition = self.prompts.active()
        if revision:
            messages = list(payload["messages"])
            policy = "Дополнения владельца к стилю и миру игрового мастера.\n" + addition
            if (
                messages
                and isinstance(messages[0], dict)
                and messages[0].get("role") == "system"
                and isinstance(messages[0].get("content"), str)
            ):
                messages[0] = messages[0] | {"content": policy + "\n\n" + messages[0]["content"]}
            else:
                messages.insert(0, {"role": "system", "content": policy})
            payload = payload | {"messages": messages}
        result = self.exchange(
            lease,
            payload,
            authorize=lambda: self.accounts.require_play(token, lease),
            on_wait=lambda waiting: self.accounts.confirmed_wait(lease, waiting),
        )
        result.pop("dnd_prompt_context", None)
        if revision:
            result["dnd_prompt_context"] = {"revision": revision, "characters": len(policy)}
        return result

    def preview_prompt(self, token, revision, model, reasoning_off):
        if (
            not isinstance(model, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:/~-]{1,256}", model)
            or type(reasoning_off) is not bool
        ):
            raise Denied(400, "invalid_model_request")
        name = self.prompts.authorize(token)
        candidate = self.prompts.lookup(token, revision)
        result = self.exchange(
            ("prompt", name),
            {
                "model": model,
                "stream": False,
                "max_tokens": 2048,
                "temperature": 0.4,
                **({"reasoning_effort": "none"} if reasoning_off else {}),
                "messages": [
                    {
                        "role": "system",
                        "content": candidate["body"]
                        + (
                            "\nОтвечай только двумя короткими предложениями по-русски. "
                            "Это изолированная проба стиля, персонаж и замысел кампании неизвестны."
                        ),
                    },
                    {
                        "role": "user",
                        "content": "Опиши заброшенный причал. Туман, лодочный звон, рассвет.",
                    },
                ],
            },
            authorize=lambda: self.prompts.authorize(token),
            timeout=55,
        )
        try:
            choice = result["choices"][0]
            text = choice["message"]["content"]
            if choice["finish_reason"] != "stop" or not isinstance(text, str) or not text.strip():
                raise ValueError("Incomplete preview")
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise Denied(503, "prompt_preview_failed") from exc
        return {"revision": revision, "model": model, "text": text[:6000]}

    def exchange(self, key, payload, *, authorize, on_wait=None, timeout=600):
        authorize()
        with self.queue_changed:
            if key in self.pending:
                raise Denied(409, "model_request_pending")
            if len(self.pending) >= MODEL_QUEUE_CAPACITY:
                raise Denied(503, "model_queue_full")
            self.pending[key] = None
            queued = next(iter(self.pending)) != key
        waiting = False
        try:
            if queued:
                if on_wait:
                    on_wait(True)
                    waiting = True
                deadline = time.monotonic() + 120
                with self.queue_changed:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise Denied(503, "model_queue_timeout")
                        if next(iter(self.pending)) == key:
                            break
                        self.queue_changed.wait(timeout=min(0.5, remaining))
                        authorize()
                if waiting:
                    on_wait(False)
                    waiting = False
            authorize()
            with self.queue_changed:
                self.active_key = key
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
            try:
                connection.request(
                    "POST",
                    "/v1/chat/completions",
                    json.dumps(payload).encode(),
                    {"Content-Type": "application/json"},
                )
                response = connection.getresponse()
                raw = response.read(4 * 1024 * 1024 + 1)
                if response.status != 200 or len(raw) > 4 * 1024 * 1024:
                    raise Denied(503, "model_unavailable")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise Denied(503, "model_unavailable")
                authorize()
                return result
            except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
                raise Denied(503, "model_unavailable") from exc
            finally:
                connection.close()
        finally:
            try:
                if waiting:
                    on_wait(False)
            finally:
                with self.queue_changed:
                    if self.active_key == key:
                        self.active_key = None
                    del self.pending[key]
                    self.queue_changed.notify_all()


def routes(accounts):
    return {
        "register": (accounts.register, ("name", "password", "confirmation"), False),
        "login": (accounts.login, ("name", "password"), False),
        "profile": (accounts.profile, (), True),
        "history": (lambda token: accounts.profile(token, history=True), (), True),
        "start": (accounts.start, ("campaign", "operation"), True),
        "heartbeat": (accounts.heartbeat, ("lease",), True),
        "finish": (
            lambda token, lease: accounts.heartbeat(token, lease, closing_play=True),
            ("lease",),
            True,
        ),
        "logout": (accounts.logout, (), True),
        "password": (accounts.change_password, ("old", "new", "confirmation"), True),
        "request-time": (accounts.request_time, ("hours", "operation"), True),
        "resolve-request": (accounts.resolve_request, ("operation", "decision"), True),
        "admin": (accounts.admin_overview, (), True),
        "grant": (accounts.grant, ("name", "seconds", "operation", "reason"), True),
        "manage": (accounts.manage, ("name", "role", "blocked"), True),
        "revoke": (accounts.revoke, ("name", "operation"), True),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if not self.server.slots.acquire(blocking=False):
            self.respond(503, {"error": "busy"})
            return
        try:
            self.connection.settimeout(5)
            model_request = self.path == MODEL_ROUTE
            route = self.server.routes.get(self.path.removeprefix("/api/v2/accounts/"))
            if not model_request and (
                not self.path.startswith("/api/v2/accounts/") or route is None
            ):
                raise Denied(404, "route_not_found")
            token, lease = "", ""
            if model_request:
                header = self.headers.get("Authorization", "")
                if not header.startswith("Bearer "):
                    raise Denied(401, "session_invalid")
                token = header[7:]
                lease = self.headers.get("X-DND-Lease", "")
                self.server.accounts.require_play(token, lease)
            if self.headers.get_content_type() != "application/json" or self.headers.get(
                "Transfer-Encoding"
            ):
                raise Denied(400, "content_type")
            length = int(self.headers.get("Content-Length", "0"))
            limit = 2 * 1024 * 1024 if model_request else 4096
            if self.path == "/api/v2/accounts/prompt-save":
                limit = 24 * 1024
            if not 0 < length <= limit:
                raise Denied(413, "request_size")
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise Denied(400, "incomplete_body")
            value = json.loads(payload)
            if model_request:
                self.respond(200, self.server.model.complete(token, lease, value))
                return
            method, keys, needs_token = route
            if not isinstance(value, dict) or value.keys() != set(keys):
                raise Denied(400, "invalid_request")
            args = tuple(value[key] for key in keys)
            if needs_token:
                header = self.headers.get("Authorization", "")
                if not header.startswith("Bearer "):
                    raise Denied(401, "session_invalid")
                args = (header[7:], *args)
            self.respond(200, method(*args))
        except Denied as error:
            self.respond(error.status, {"error": error.code})
        except (TypeError, ValueError, RecursionError, OverflowError):
            self.respond(400, {"error": "invalid_request"})
        except (OSError, sqlite3.Error):
            self.respond(503, {"error": "service_unavailable"})
        finally:
            self.server.slots.release()

    def respond(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass
        self.close_connection = True


class AccountServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, accounts, port=8765, model_port=1234):
        self.accounts = accounts
        self.prompts = PromptRevisions(accounts)
        self.model = ModelRelay(accounts, model_port, self.prompts)
        self.routes = routes(accounts)
        self.routes["model-list"] = (self.model.list_models, (), True)
        self.routes["monitor"] = (self.model.monitor, (), True)
        self.routes.update(
            {
                "prompt-history": (self.prompts.history, (), True),
                "prompt-revision": (self.prompts.lookup, ("revision",), True),
                "prompt-save": (self.prompts.save, ("body",), True),
                "prompt-activate": (self.prompts.activate, ("revision",), True),
                "prompt-preview": (
                    self.model.preview_prompt,
                    ("revision", "model", "reasoning_off"),
                    True,
                ),
            }
        )
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    action = parser.add_subparsers(dest="action", required=True)
    serve = action.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--model-port", type=int, default=1234)
    admin = action.add_parser("create-admin")
    admin.add_argument("name")
    configure = action.add_parser("configure-account")
    configure.add_argument("name")
    configure.add_argument("--role", choices=("ADMIN", "TESTER", "USER"), required=True)
    args = parser.parse_args()
    accounts = CampaignAccounts(args.db)
    if args.action in {"create-admin", "configure-account"}:
        password = getpass("Password: ")
        if getpass("Repeat password: ") != password:
            parser.error("Passwords differ")
        try:
            if args.action == "create-admin":
                accounts.provision_admin(args.name, password)
            else:
                accounts.configure_account(args.name, password, args.role)
        except Denied as error:
            parser.error(error.code)
        print("Server account configured.")
        return
    with AccountServer(accounts, args.port, args.model_port) as server:
        print(f"V2 accounts available on 127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
