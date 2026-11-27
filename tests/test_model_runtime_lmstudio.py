import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from rpg_vkr.model_runtime import LMStudioClient, ModelConfig, RuntimeFailure
from rpg_vkr.model_runtime.lmstudio import build_payload, parse_completion
from rpg_vkr.model_runtime.tools import ReadTool, complete_with_tools


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:1234/v1",
        "http://example.org:1234/v1",
        "http://127.0.0.1:1234/v1?x=1",
        "http://127.0.0.1:1234/api",
    ],
)
def test_no_remote_endpoint(url):
    with pytest.raises(RuntimeFailure, match="local_endpoint_required"):
        ModelConfig(endpoint=url)


def test_budget():
    config = ModelConfig()
    assert config.budget("world", loaded_context=65536, input_tokens=8192) == 32768
    assert config.budget("world", loaded_context=32768, input_tokens=8192) == 22528
    with pytest.raises(RuntimeFailure, match="context_exhausted"):
        config.budget("world", loaded_context=8192, input_tokens=8192)


def test_payload():
    p = build_payload(ModelConfig(), [{"role": "user", "content": "test"}], max_tokens=16384)
    assert p["max_tokens"] == 16384 and p["stream"] is False
    assert "options" not in p and "num_ctx" not in p


def completion(finish="stop", content="ok", **kwargs):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, **kwargs}}]}


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (completion("length"), "output_truncated"),
        (completion(None), "unfinished_response"),
        (completion(content=""), "empty_response"),
        ({"error": "unexpected"}, "api_error"),
        ({"choices": []}, "invalid_choices"),
        (completion("tool_calls", None), "invalid_tool_calls"),
    ],
)
def test_reject_unusable_responses(data, code):
    with pytest.raises(RuntimeFailure, match=code):
        parse_completion(data)


def test_tool_calls_not_executed():
    call = {"id": "test1", "type": "function", "function": {"name": "test", "arguments": "{}"}}
    result = parse_completion(completion("tool_calls", None, tool_calls=[call]))
    assert result.tool_calls == (call,)
    call["function"]["arguments"] = "[]"
    with pytest.raises(RuntimeFailure, match="invalid_tool_arguments"):
        parse_completion(completion("tool_calls", None, tool_calls=[call]))


@pytest.mark.parametrize("name", ["lookup", "unknown"])
def test_tool_exchange_links_receipt_and_rejects_unregistered_handlers(name):
    call = {"id": "request-1", "type": "function", "function": {"name": name, "arguments": "{}"}}
    responses = iter(
        [
            parse_completion(completion("tool_calls", None, tool_calls=[call])),
            parse_completion(completion()),
        ]
    )
    client = SimpleNamespace(
        config=ModelConfig(), complete=lambda messages, **options: next(responses)
    )
    reads = []
    tool = ReadTool("Lookup", {"type": "object"}, lambda args: reads.append(args) or {"ok": True})
    messages = [{"role": "user", "content": "lookup"}]
    if name == "unknown":
        with pytest.raises(RuntimeFailure, match="unknown_tool"):
            complete_with_tools(client, messages, {"lookup": tool}, max_tokens=100)
        assert not reads
    else:
        run = complete_with_tools(client, messages, {"lookup": tool}, max_tokens=100)
        assert reads == [{}]
        assert run.transcript[2] == {
            "role": "tool",
            "tool_call_id": "request-1",
            "content": '{"ok": true}',
        }
        assert run.final.content == "ok"
    assert len(messages) == 1


def test_tool_exchange_uses_one_deadline_for_all_requests(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr("rpg_vkr.model_runtime.tools.time.monotonic", lambda: clock[0])
    call = {"id": "first", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    deadlines = []

    def complete(messages, *, max_tokens, temperature, tools, deadline):
        deadlines.append(deadline)
        clock[0] += 2
        return (
            parse_completion(completion("tool_calls", None, tool_calls=[call]))
            if len(deadlines) == 1
            else parse_completion(completion())
        )

    client = SimpleNamespace(complete=complete)
    tool = ReadTool("Lookup", {"type": "object"}, lambda args: {"ok": True})
    with pytest.raises(RuntimeFailure, match="tool_deadline"):
        complete_with_tools(
            client,
            [{"role": "user", "content": "lookup"}],
            {"lookup": tool},
            max_tokens=100,
            timeout=3,
        )
    assert deadlines == [13.0, 13.0]


def test_loopback_http_roundtrip():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append(self.path)
            self.send_json({"data": [{"id": "test-model"}]})

        def do_POST(self):
            seen.append(self.path)
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(payload)
            self.send_json(
                {
                    **completion(content='{"status":"ok"}'),
                    "model": "test-model",
                    "usage": {"prompt_tokens": 10},
                }
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = LMStudioClient(
            ModelConfig(model="test-model", endpoint=f"http://127.0.0.1:{server.server_port}/v1")
        )
        assert client.list_models() == ("test-model",)
        r = client.complete([{"role": "user", "content": "hello"}], max_tokens=4096)
        assert r.model == "test-model" and r.usage == {"prompt_tokens": 10}
        assert seen[:2] == ["/v1/models", "/v1/chat/completions"]
        assert seen[2]["model"] == "test-model"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
