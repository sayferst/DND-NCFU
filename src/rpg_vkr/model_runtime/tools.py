"""Bounded tool conversations with application-owned, read-only handlers."""

import json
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


def complete_with_tools(
    client: LMStudioClient,
    messages: list[dict],
    tools: dict[str, ReadTool],
    *,
    max_tokens: int,
    max_rounds: int = 4,
    max_calls: int = 8,
    cancelled: Callable[[], bool] = lambda: False,
) -> ToolConversation:
    """Run only registered queries and return the final response with the exact tool exchange."""
    if not tools or type(max_rounds) is not int or not 1 <= max_rounds <= 8:
        raise RuntimeFailure("invalid_tool_loop")
    if type(max_calls) is not int or not 1 <= max_calls <= 32:
        raise RuntimeFailure("invalid_tool_loop")
    transcript = list(messages)
    definitions = [tool.schema(name) for name, tool in tools.items()]
    seen = set()
    responses = []
    for round_index in range(max_rounds + 1):
        if cancelled():
            raise RuntimeFailure("cancelled")
        response = client.complete(transcript, max_tokens=max_tokens, tools=definitions)
        if cancelled():
            raise RuntimeFailure("cancelled")
        responses.append(response)
        assistant = {"role": "assistant", "content": response.content}
        if not response.tool_calls:
            transcript.append(assistant)
            return ToolConversation(response, tuple(transcript), tuple(responses))
        if round_index == max_rounds or len(seen) + len(response.tool_calls) > max_calls:
            raise RuntimeFailure("tool_limit")

        # Validate the entire batch before dispatch.
        for call in response.tool_calls:
            if call["id"] in seen:
                raise RuntimeFailure("duplicate_tool_call")
            if call["function"]["name"] not in tools:
                raise RuntimeFailure("unknown_tool")
            seen.add(call["id"])
        assistant["tool_calls"] = list(response.tool_calls)
        transcript.append(assistant)
        for call in response.tool_calls:
            if cancelled():
                raise RuntimeFailure("cancelled")
            fn = call["function"]
            result = tools[fn["name"]].read(json.loads(fn["arguments"]))
            content = json.dumps(result, ensure_ascii=False, allow_nan=False)
            if len(content.encode()) > 16384:
                raise RuntimeFailure("tool_result_too_large")
            transcript.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    raise RuntimeFailure("tool_limit")
