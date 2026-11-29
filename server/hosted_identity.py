"""Owner signing key stays DPAPI-protected outside both application bundles."""

import base64
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rpg_vkr.discovery import canonical, public_endpoint
from rpg_vkr.storage.connection import load_secret, save_secret
from server.campaign_accounts import check_id
from server.gateway import Denied


class HostIdentity:
    def __init__(self, directory, installation, *, private=None):
        path = Path(directory) / "host-signing-key.dpapi"
        if private is None:
            saved = load_secret(path)
            if saved:
                private = Ed25519PrivateKey.from_private_bytes(
                    base64.b64decode(saved, validate=True)
                )
            elif path.exists():
                raise ValueError("Не удалось прочитать ключ сервера. Существующий ключ не заменён.")
            else:
                private = Ed25519PrivateKey.generate()
                save_secret(path, base64.b64encode(private.private_bytes_raw()).decode("ascii"))
        self.private = private
        self.public_key = base64.b64encode(private.public_key().public_bytes_raw()).decode("ascii")
        self.installation = installation
        self.endpoint = ""

    def set_endpoint(self, endpoint):
        self.endpoint = public_endpoint(endpoint)

    def identity(self, nonce):
        check_id(nonce)
        if not self.endpoint:
            raise Denied(503, "identity_not_ready")
        value = {
            "service": "dnd-hosted-game",
            "protocol": 1,
            "nonce": nonce,
            "audience": self.endpoint,
            "issued": int(time.time()),
            "installation": self.installation,
        }
        return value | {
            "signature": base64.b64encode(self.private.sign(canonical(value))).decode("ascii")
        }

    def manifest(self, sequence):
        if not self.endpoint:
            raise Denied(503, "identity_not_ready")
        now = int(time.time())
        value = {
            "version": 1,
            "sequence": sequence,
            "issued": now,
            "expires": now + 7 * 86400,
            "endpoint": self.endpoint,
        }
        return value | {
            "signature": base64.b64encode(self.private.sign(canonical(value))).decode("ascii")
        }
