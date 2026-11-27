"""Bounded loopback-only OpenAI-compatible transport; no automatic tool execution."""

import http.client
import json
import time
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

PROFILE_LIMITS = MappingProxyType(
    {
        "world": 32768,
        "region": 24576,
        "world_graph": 24576,
        "location": 16384,
        "npc": 16384,
        "world_tick": 24576,
        "conflict": 24576,
        "intent": 16384,
        "narration": 16384,
        "entity": 16384,
        "memory": 16384,
    }
)
MAX_BYTES = 4 * 1024 * 1024
DEFAULT_ENDPOINT = "http://127.0.0.1:1234/v1"


class RuntimeFailure(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ModelConfig:
    model: str = "gemma-4-12b-it-qat"
    endpoint: str = DEFAULT_ENDPOINT
    context_target: int = 65536
    reserve: int = 2048
    timeout: int = 1800

    def __post_init__(self):
        try:
            url = urlsplit(self.endpoint)
            valid = (
                url.scheme == "http"
                and url.hostname == "127.0.0.1"
                and url.port is not None
                and url.path.rstrip("/") == "/v1"
                and url.username is None
                and url.password is None
                and not url.query
                and not url.fragment
            )
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise RuntimeFailure("local_endpoint_required")
        if not isinstance(self.model, str) or not self.model.strip() or len(self.model) > 256:
            raise RuntimeFailure("invalid_model")
        for value in (self.context_target, self.reserve, self.timeout):
            if type(value) is not int or value <= 0:
                raise RuntimeFailure("invalid_config")
        if self.reserve >= self.context_target or self.timeout > 3600:
            raise RuntimeFailure("invalid_config")

    def budget(self, profile: str, *, loaded_context: int, input_tokens: int) -> int:
        """Requires measured counts, not a character-based estimate; never truncates input."""
        if profile not in PROFILE_LIMITS:
            raise RuntimeFailure("unknown_profile")
        if (
            type(loaded_context) is not int
            or loaded_context <= 0
            or type(input_tokens) is not int
            or input_tokens < 0
        ):
            raise RuntimeFailure("unverified_context")
        available = min(self.context_target, loaded_context) - self.reserve - input_tokens
        if available <= 0:
            raise RuntimeFailure("context_exhausted")
        return min(PROFILE_LIMITS[profile], available)


@dataclass(frozen=True)
class Completion:
    content: str | None
    tool_calls: tuple[dict, ...]
    finish_reason: str
    model: str | None
    usage: dict | None
    elapsed_seconds: float


def build_payload(config, messages, *, max_tokens, temperature=0.6, tools=None):
    if not isinstance(messages, list) or not messages:
        raise RuntimeFailure("invalid_messages")
    if any(
        not isinstance(m, dict) or m.get("role") not in {"system", "user", "assistant", "tool"}
        for m in messages
    ):
        raise RuntimeFailure("invalid_messages")
    if (
        type(max_tokens) is not int
        or max_tokens <= 0
        or max_tokens + config.reserve > config.context_target
    ):
        raise RuntimeFailure("invalid_output_limit")
    if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
        raise RuntimeFailure("invalid_temperature")
    payload = {
        "model": config.model,
        "messages": messages,
        "stream": False,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if tools is not None:
        if not isinstance(tools, list) or not tools:
            raise RuntimeFailure("invalid_tools")
        payload.update(tools=tools, tool_choice="auto")
    return payload


def parse_completion(data, elapsed_seconds=0.0):
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeFailure("api_error")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise RuntimeFailure("invalid_choices")
    choice = choices[0]
    finish = choice.get("finish_reason")
    if finish == "length":
        raise RuntimeFailure("output_truncated")
    if finish not in ("stop", "tool_calls"):
        raise RuntimeFailure("unfinished_response")
    msg = choice.get("message")
    if not isinstance(msg, dict):
        raise RuntimeFailure("invalid_message")
    content = msg.get("content")
    if content is not None and not isinstance(content, str):
        raise RuntimeFailure("invalid_content")
    calls = msg.get("tool_calls", [])
    if not isinstance(calls, list) or len(calls) > 16:
        raise RuntimeFailure("invalid_tool_calls")
    if finish == "tool_calls" and not calls or finish == "stop" and calls:
        raise RuntimeFailure("invalid_tool_calls")
    ids = set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise RuntimeFailure("invalid_tool_call")
        fn = call.get("function")
        cid = call.get("id")
        if (
            not isinstance(cid, str)
            or not cid
            or cid in ids
            or not isinstance(fn, dict)
            or not isinstance(fn.get("name"), str)
            or not fn["name"]
            or not isinstance(fn.get("arguments"), str)
        ):
            raise RuntimeFailure("invalid_tool_call")
        try:
            args = json.loads(fn["arguments"])
        except ValueError as exc:
            raise RuntimeFailure("invalid_tool_arguments") from exc
        if not isinstance(args, dict):
            raise RuntimeFailure("invalid_tool_arguments")
        ids.add(cid)
    if not calls and (not content or not content.strip()):
        raise RuntimeFailure("empty_response")
    model = data.get("model")
    usage = data.get("usage")
    return Completion(
        content,
        tuple(calls),
        finish,
        model if isinstance(model, str) else None,
        usage if isinstance(usage, dict) else None,
        elapsed_seconds,
    )


@dataclass(frozen=True)
class LoadedModel:
    context_length: int
    reasoning_off: bool


def loaded_model_details(data):
    """Return loaded model settings and optional native capabilities."""
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise RuntimeFailure("invalid_models")
    loaded = {}
    for model in data["models"]:
        if not isinstance(model, dict):
            raise RuntimeFailure("invalid_models")
        if model.get("type") != "llm":
            continue
        capabilities = model.get("capabilities")
        reasoning = capabilities.get("reasoning") if isinstance(capabilities, dict) else None
        allowed = reasoning.get("allowed_options") if isinstance(reasoning, dict) else None
        reasoning_off = isinstance(allowed, list) and "off" in allowed
        instances = model.get("loaded_instances")
        if not isinstance(instances, list):
            raise RuntimeFailure("invalid_models")
        for instance in instances:
            if not isinstance(instance, dict) or not isinstance(instance.get("config"), dict):
                raise RuntimeFailure("invalid_models")
            name = instance.get("id")
            context = instance["config"].get("context_length")
            if (
                not isinstance(name, str)
                or not 1 <= len(name) <= 256
                or name in loaded
                or type(context) is not int
                or context <= 0
            ):
                raise RuntimeFailure("invalid_models")
            loaded[name] = LoadedModel(context, reasoning_off)
    return loaded


def loaded_models(data):
    return {name: model.context_length for name, model in loaded_model_details(data).items()}


class LMStudioClient:
    """Blocking diagnostic transport. GUI integration must run outside Qt's UI thread."""

    def __init__(self, config: ModelConfig):
        self.config = config

    def _request(self, path, payload=None, *, deadline=None):
        url = urlsplit(self.config.endpoint)
        timeout = self.config.timeout if payload else 10
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeFailure("tool_deadline")
            timeout = min(timeout, remaining)
        conn = http.client.HTTPConnection("127.0.0.1", url.port, timeout=timeout)
        try:
            body = (
                None
                if payload is None
                else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            )
            if body is not None and len(body) > MAX_BYTES:
                raise RuntimeFailure("request_too_large")
            conn.request(
                "GET" if body is None else "POST",
                path,
                body=body,
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeFailure(f"http_{response.status}")
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise RuntimeFailure("response_too_large")
            data = json.loads(raw)
        except RuntimeFailure:
            raise
        except TimeoutError as exc:
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeFailure("tool_deadline") from exc
            raise RuntimeFailure("network_failure") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RuntimeFailure("network_failure") from exc
        except (ValueError, TypeError, RecursionError) as exc:
            raise RuntimeFailure("invalid_json") from exc
        finally:
            conn.close()
        if not isinstance(data, dict) or "error" in data:
            raise RuntimeFailure("api_error")
        return data

    def list_models(self):
        data = self._request("/v1/models")
        entries = data.get("data")
        if not isinstance(entries, list):
            raise RuntimeFailure("invalid_models")
        models = []
        for item in entries:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise RuntimeFailure("invalid_models")
            models.append(item["id"])
        # Discovery is not a proof that a model supports chat or is loaded.
        return tuple(dict.fromkeys(models))

    def loaded_models(self):
        return loaded_models(self._request("/api/v1/models"))

    def complete(self, messages, *, max_tokens, temperature=0.6, tools=None, deadline=None):
        payload = build_payload(
            self.config, messages, max_tokens=max_tokens, temperature=temperature, tools=tools
        )
        started = time.monotonic()
        data = self._request("/v1/chat/completions", payload, deadline=deadline)
        return parse_completion(data, time.monotonic() - started)
