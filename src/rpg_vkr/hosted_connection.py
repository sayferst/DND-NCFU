"""Thin HTTPS client: signed host discovery and no persisted passwords or game snapshots."""

import base64
import http.client
import json
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from rpg_vkr.discovery import canonical, discovery_url, fetch, public_endpoint
from rpg_vkr.resources import resource_path
from rpg_vkr.ui.workspace_tools import atomic_text


class HostedError(ValueError):
    pass


@dataclass(frozen=True)
class HostedProfile:
    role: str
    endpoint: str = ""
    discovery: str = ""
    public_key: str = ""

    def __post_init__(self):
        if self.role not in {"owner", "tester"}:
            raise ValueError("Неверный профиль игрового клиента.")
        if self.role == "owner":
            url = urlsplit(self.endpoint)
            if (
                url.scheme != "http"
                or url.hostname != "127.0.0.1"
                or url.path != "/api/v1"
                or url.username
                or url.password
                or url.query
                or url.fragment
                or url.port is None
                or not 1 <= url.port <= 65535
            ):
                raise ValueError("Локальный клиент владельца подключается только к своему серверу.")
        else:
            discovery_url(self.discovery)
            Ed25519PublicKey.from_public_bytes(base64.b64decode(self.public_key, validate=True))
            if self.endpoint:
                raise ValueError("Клиент тестера использует подписанный адрес сервера.")


def load_profile():
    path = resource_path("hosted-client.json")
    if not path.exists() and not getattr(sys, "frozen", False):
        return HostedProfile("owner", endpoint="http://127.0.0.1:8787/api/v1")
    if path.stat().st_size > 4096:
        raise ValueError("Профиль подключения слишком большой.")
    return HostedProfile(**json.loads(path.read_text(encoding="utf-8")))


def verify_identity(value, public_key, endpoint, nonce, *, now=None):
    try:
        if set(value) != {
            "service",
            "protocol",
            "nonce",
            "audience",
            "issued",
            "installation",
            "signature",
        }:
            raise ValueError
        body = {key: item for key, item in value.items() if key != "signature"}
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
        key.verify(base64.b64decode(value["signature"], validate=True), canonical(body))
        clock = time.time() if now is None else now
        if (
            body["service"] != "dnd-hosted-game"
            or body["protocol"] != 1
            or body["nonce"] != nonce
            or body["audience"] != endpoint
            or type(body["issued"]) is not int
            or abs(clock - body["issued"]) > 300
            or not isinstance(body["installation"], str)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, InvalidSignature):
        raise HostedError("host_identity_failed") from None


class HostedConnection:
    def __init__(self, profile, directory):
        self.profile, self.directory = profile, Path(directory)
        self.token = ""
        self.endpoint = profile.endpoint
        self.lock = threading.Lock()
        self.proven_endpoint = ""
        self.proof_expires = 0
        self.sequence = 0
        self.sequence_path = self.directory / "address-sequence.json"
        try:
            if self.sequence_path.stat().st_size < 1024:
                value = json.loads(self.sequence_path.read_text(encoding="utf-8"))
                if (
                    isinstance(value, dict)
                    and value.get("public_key") == profile.public_key
                    and type(value.get("sequence")) is int
                ):
                    self.sequence = max(0, value["sequence"])
        except (OSError, ValueError, TypeError):
            pass

    def connect(self, *, force=False):
        with self.lock:
            if self.profile.role == "owner":
                return self.endpoint
            if (
                not force
                and self.endpoint
                and self.proven_endpoint == self.endpoint
                and time.monotonic() < self.proof_expires
            ):
                return self.endpoint
            try:
                manifest = fetch(
                    self.profile.discovery, self.profile.public_key, previous=self.sequence
                )
                endpoint = public_endpoint(manifest["endpoint"])
                nonce = secrets.token_hex(24)
                value = self.exchange(endpoint, "identity", {"nonce": nonce}, token="")
                verify_identity(value, self.profile.public_key, endpoint, nonce)
                self.sequence = manifest["sequence"]
                atomic_text(
                    self.sequence_path,
                    json.dumps({"public_key": self.profile.public_key, "sequence": self.sequence}),
                )
                self.endpoint = self.proven_endpoint = endpoint
                self.proof_expires = time.monotonic() + 60
                return endpoint
            except HostedError:
                raise
            except (OSError, ValueError, http.client.HTTPException):
                raise HostedError("host_unavailable") from None

    def exchange(self, endpoint, route, payload, *, token=None, timeout=10):
        url = urlsplit(endpoint)
        connection_type = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(url.hostname, url.port, timeout=timeout)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        access = self.token if token is None else token
        if access:
            headers["Authorization"] = "Bearer " + access
        try:
            connection.request(
                "POST",
                url.path + "/" + route,
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                headers,
            )
            response = connection.getresponse()
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or response.status in range(300, 400):
                raise HostedError("invalid_response")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise HostedError("invalid_response")
            if response.status != 200:
                code = value.get("error", "invalid_response")
                raise HostedError(code if isinstance(code, str) else "invalid_response")
            return value
        except HostedError:
            raise
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise HostedError("host_unavailable") from None
        finally:
            connection.close()

    def call(self, route, *, _token=None, _timeout=10, **payload):
        endpoint = self.connect(
            force=route in {"accounts/login", "accounts/register", "accounts/password"}
        )
        try:
            return self.exchange(endpoint, route, payload, token=_token, timeout=_timeout)
        except HostedError as error:
            if str(error) == "host_unavailable" and self.profile.role == "tester":
                with self.lock:
                    self.endpoint = self.proven_endpoint = ""
            raise
