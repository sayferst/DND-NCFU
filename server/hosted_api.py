"""Restricted loopback listener exposed by HTTPS tunnel; no model proxy or SQL endpoint."""

import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

from server.gateway import Denied


def creation_options():
    from rpg_vkr.domain.campaign import DESCRIPTION_LIMIT, WORLD_BRIEF_LIMIT
    from rpg_vkr.domain.character import ABILITY_NAMES
    from rpg_vkr.domain.unified import CLASSES, TALENTS, talents

    return {
        "classes": [
            {
                "id": key,
                "name": item[0],
                "talents": [
                    {"id": talent, "name": TALENTS[talent][0], "description": TALENTS[talent][1]}
                    for talent in talents(key)
                ],
            }
            for key, item in CLASSES.items()
        ],
        "abilities": ABILITY_NAMES,
        "score_min": 8,
        "score_max": 16,
        "score_budget": 24,
        "name_limit": 40,
        "description_limit": DESCRIPTION_LIMIT,
        "world_brief_limit": WORLD_BRIEF_LIMIT,
    }


def validate_job(kind, payload):
    keys = {
        "create": {"name", "scores", "class_id", "talent", "description", "world_brief"},
        "world": set(),
        "action": {"text"},
        "narrate": set(),
        "restore": {"slot"},
    }
    if not isinstance(kind, str) or kind not in keys or not isinstance(payload, dict):
        raise Denied(400, "invalid_job")
    if payload.keys() != keys[kind]:
        raise Denied(400, "invalid_job")
    if kind == "action" and (
        not isinstance(payload["text"], str)
        or not 1 <= len(payload["text"].strip()) <= 500
        or "\x00" in payload["text"]
    ):
        raise Denied(400, "invalid_action")
    if kind == "restore" and (type(payload["slot"]) is not int or not 1 <= payload["slot"] <= 3):
        raise Denied(400, "invalid_slot")


class HostedAPI:
    def __init__(self, store, runtime, *, identity=None):
        self.store, self.accounts, self.runtime = store, store.accounts, runtime
        self.identity = identity
        self.accounts_routes = {
            "register": (self.accounts.register, ("name", "password", "confirmation"), False),
            "login": (self.accounts.login, ("name", "password"), False),
            "profile": (self.accounts.profile, (), True),
            "history": (lambda token: self.accounts.profile(token, history=True), (), True),
            "logout": (self.accounts.logout, (), True),
            "password": (self.accounts.change_password, ("old", "new", "confirmation"), True),
            "request-time": (self.accounts.request_time, ("hours", "operation"), True),
            "cancel-time": (
                lambda token, operation: self.accounts.resolve_request(
                    token, operation, "cancelled"
                ),
                ("operation",),
                True,
            ),
            "heartbeat": (self.accounts.heartbeat, ("lease",), True),
            "finish": (
                lambda token, lease: self.accounts.heartbeat(token, lease, closing_play=True),
                ("lease",),
                True,
            ),
        }
        self.game_routes = {
            "metadata": (lambda token: self.metadata(token), ()),
            "sessions": (self.store.list_sessions, ()),
            "pending": (self.store.pending, ()),
            "view": (self.store.view, ("session_id",)),
            "open": (self.open, ("session_id",)),
            "job": (self.submit, ("operation", "session_id", "kind", "payload", "version")),
            "job-status": (self.status, ("job_id",)),
            "confirm": (self.store.answer_confirmation, ("job_id", "nonce", "answer")),
            "cancel": (self.cancel, ("job_id",)),
            "slots": (self.store.slots, ("session_id",)),
            "save": (self.store.save_checkpoint, ("session_id", "slot", "version", "overwrite")),
        }

    def metadata(self, token):
        self.accounts.profile(token)
        return creation_options()

    def lease(self, token, identity):
        saved = self.store.private_session(token, identity)
        if saved["body"] is None:
            raise Denied(409, "session_not_ready")
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            self.accounts._settle(db, actor["name"], self.accounts.now())
            active = db.execute(
                "SELECT * FROM play WHERE owner=? AND closed IS NULL", (actor["name"],)
            ).fetchone()
            if active:
                if active["auth"] != actor["token"] or active["campaign"] != saved["world_id"]:
                    raise Denied(409, "campaign_already_open")
                lease = active["id"]
            else:
                lease = None
        if lease:
            self.accounts.require_play(token, lease)
            return lease
        operation = uuid4().hex
        self.accounts.start(token, saved["world_id"], operation)
        return operation

    def open(self, token, identity):
        lease = self.lease(token, identity)
        return {
            "view": self.store.view(token, identity),
            "lease": lease,
            "profile": self.accounts.profile(token),
        }

    def submit(self, token, operation, identity, kind, payload, version):
        if not isinstance(identity, str):
            raise Denied(400, "invalid_job")
        validate_job(kind, payload)
        job = self.store.accept(token, operation, identity, kind, payload, version)
        if job["new"]:
            try:
                if kind != "create":
                    lease = self.lease(token, identity)
                    self.store.attach_lease(token, job["job_id"], lease)
                self.runtime.submitted.emit(job["job_id"], token)
            except (Denied, OSError):
                self.store.fail(job["job_id"], "game_access_unavailable")
                raise
        return job | {"profile": self.accounts.profile(token)}

    def status(self, token, identity):
        return self.store.status(token, identity) | {"profile": self.accounts.profile(token)}

    def cancel(self, token, identity):
        result = self.store.cancel(token, identity)
        if not result["committed"]:
            self.runtime.cancelled.emit(identity)
        return result

    def dispatch(self, path, payload, token):
        if path == "/api/v1/identity":
            if not isinstance(payload, dict) or payload.keys() != {"nonce"}:
                raise Denied(400, "invalid_request")
            if self.identity is None:
                raise Denied(503, "identity_not_ready")
            return self.identity.identity(payload["nonce"])
        if path.startswith("/api/v1/accounts/"):
            route = self.accounts_routes.get(path.removeprefix("/api/v1/accounts/"))
        elif path.startswith("/api/v1/hosted/"):
            item = self.game_routes.get(path.removeprefix("/api/v1/hosted/"))
            route = (*item, True) if item else None
        else:
            route = None
        if route is None:
            raise Denied(404, "route_not_found")
        method, keys, authenticated = route
        if not isinstance(payload, dict) or payload.keys() != set(keys):
            raise Denied(400, "invalid_request")
        if authenticated and not token:
            raise Denied(401, "session_invalid")
        args = tuple(payload[key] for key in keys)
        return method(token, *args) if authenticated else method(*args)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, value):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
        except (OSError, TimeoutError):
            pass
        self.close_connection = True

    def do_GET(self):
        if self.path == "/api/v1/health":
            self.respond(200, {"service": "dnd-hosted-game", "protocol": 1})
        else:
            self.respond(404, {"error": "route_not_found"})

    def do_POST(self):
        if not self.server.slots.acquire(blocking=False):
            self.respond(503, {"error": "server_busy"})
            return
        try:
            self.connection.settimeout(5)
            if self.headers.get_content_type() != "application/json" or self.headers.get(
                "Transfer-Encoding"
            ):
                raise Denied(400, "content_type")
            if self.path in {"/api/v1/accounts/register", "/api/v1/accounts/login"}:
                self.server.rate_limit(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32 * 1024:
                raise Denied(413, "request_size")
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise Denied(400, "incomplete_body")
            header = self.headers.get("Authorization", "")
            token = header[7:] if header.startswith("Bearer ") else ""

            def invalid_number(_):
                raise ValueError("Non-finite JSON number")

            payload = json.loads(raw, parse_constant=invalid_number)
            self.respond(200, self.server.api.dispatch(self.path, payload, token))
        except Denied as error:
            self.respond(error.status, {"error": error.code})
        except (TypeError, ValueError, RecursionError, OverflowError):
            self.respond(400, {"error": "invalid_request"})
        except (OSError, sqlite3.Error):
            self.respond(503, {"error": "service_unavailable"})
        finally:
            self.server.slots.release()


class HostedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, api, port=8787):
        self.api = api
        self.slots = threading.BoundedSemaphore(32)
        self.rate_lock = threading.Lock()
        self.attempts = {}
        super().__init__(("127.0.0.1", port), Handler)

    def rate_limit(self, path):
        with self.rate_lock:
            now = time.monotonic()
            attempts = [stamp for stamp in self.attempts.get(path, ()) if now - stamp < 60]
            limit = 6 if path.endswith("register") else 30
            if len(attempts) >= limit:
                raise Denied(429, "too_many_requests")
            self.attempts[path] = [*attempts, now]
