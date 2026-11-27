"""Bounded tool conversations with application-owned, read-only handlers."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from .lmstudio import Completion, LMStudioClient, RuntimeFailure


@dataclass(frozen=True)
class ReadTool:
    description: str
    parameters: dict
    read: Callable[[dict], dict]

    def schema(self, name):
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class ToolConversation:
    final: Completion
    transcript: tuple[dict, ...]
    responses: tuple[Completion, ...]


def tool_messages(response, tools, seen, max_calls, *, cancelled=lambda: False):
    calls = response.tool_calls
    if not calls or len(seen) + len(calls) > max_calls:
        raise RuntimeFailure("tool_limit")
    batch = set()
    for call in calls:
        ident = call["id"]
        if ident in seen or ident in batch:
            raise RuntimeFailure("duplicate_tool_call")
        if call["function"]["name"] not in tools:
            raise RuntimeFailure("unknown_tool")
        batch.add(ident)
    seen.update(batch)
    messages = [{"role": "assistant", "content": response.content, "tool_calls": list(calls)}]
    for call in calls:
        if cancelled():
            raise RuntimeFailure("cancelled")
        fn = call["function"]
        result = tools[fn["name"]].read(json.loads(fn["arguments"]))
        content = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(content.encode()) > 16384:
            raise RuntimeFailure("tool_result_too_large")
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    return messages


def complete_with_tools(
    client: LMStudioClient,
    messages: list[dict],
    tools: dict[str, ReadTool],
    *,
    max_tokens: int,
    temperature: float = 0.6,
    max_rounds: int = 4,
    max_calls: int = 8,
    timeout: float | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> ToolConversation:
    """Run only registered queries and return the final response with the exact tool exchange."""
    if not tools or type(max_rounds) is not int or not 1 <= max_rounds <= 8:
        raise RuntimeFailure("invalid_tool_loop")
    if type(max_calls) is not int or not 1 <= max_calls <= 32:
        raise RuntimeFailure("invalid_tool_loop")
    if timeout is not None and (type(timeout) not in {int, float} or not 0 < timeout <= 3600):
        raise RuntimeFailure("invalid_tool_loop")
    deadline = time.monotonic() + (client.config.timeout if timeout is None else timeout)
    transcript = list(messages)
    definitions = [tool.schema(name) for name, tool in tools.items()]
    seen = set()
    responses = []
    for round_index in range(max_rounds + 1):
        if cancelled():
            raise RuntimeFailure("cancelled")
        if time.monotonic() >= deadline:
            raise RuntimeFailure("tool_deadline")
        response = client.complete(
            transcript,
            max_tokens=max_tokens,
            temperature=temperature,
            tools=definitions,
            deadline=deadline,
        )
        if cancelled():
            raise RuntimeFailure("cancelled")
        if time.monotonic() >= deadline:
            raise RuntimeFailure("tool_deadline")
        responses.append(response)
        if not response.tool_calls:
            transcript.append({"role": "assistant", "content": response.content})
            return ToolConversation(response, tuple(transcript), tuple(responses))
        if round_index == max_rounds:
            raise RuntimeFailure("tool_limit")
        transcript.extend(tool_messages(response, tools, seen, max_calls, cancelled=cancelled))
    raise RuntimeFailure("tool_limit")
