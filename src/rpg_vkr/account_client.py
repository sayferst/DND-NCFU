"""Local V2 account transport with no proxy, redirects or credential persistence."""

import http.client
import json


class AccountError(ValueError):
    pass


class AccountClient:
    def __init__(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid account service port")
        self.port = port
        self.token = ""

    def call(self, action, *, timeout=3, **payload):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            connection.request(
                "POST",
                "/api/v2/accounts/" + action,
                json.dumps(payload, ensure_ascii=False).encode(),
                headers,
            )
            response = connection.getresponse()
            raw = response.read(256 * 1024 + 1)
            if len(raw) > 256 * 1024:
                raise AccountError("invalid_response")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise AccountError("invalid_response")
            if response.status != 200:
                raise AccountError(data.get("error", "invalid_response"))
            return data
        except (OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeError) as exc:
            raise AccountError("service_unavailable") from exc
        finally:
            connection.close()
