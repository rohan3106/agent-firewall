"""OpenAI-compatible transport for Azure models that require the Responses API."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import openai
from openai._types import NOT_GIVEN
from openai.types.chat import ChatCompletion
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.chat.chat_completion_message_function_tool_call import (
    ChatCompletionMessageFunctionToolCall,
)
from openai.types.chat.chat_completion_message_function_tool_call import Function as ToolFunction
from openai.types.completion_usage import CompletionUsage

from firewall.settings import ModelSpec
from firewall.usage import UsageRecorder


def _is_given(value: Any) -> bool:
    return value is not NOT_GIVEN and value is not None


def _text_from_content(content: Any) -> str:
    if content is None or content is NOT_GIVEN:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, Mapping):
        return str(content.get("text", content.get("content", "")))
    if isinstance(content, Sequence):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping):
                value = block.get("text", block.get("content", ""))
                if value:
                    parts.append(str(value))
            else:
                value = getattr(block, "text", None)
                if value:
                    parts.append(str(value))
        return "".join(parts)
    return str(content)


def _messages_to_responses_input(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role in {"system", "developer"}:
            text = _text_from_content(message.get("content"))
            if text:
                items.append({"role": "developer", "content": text})
        elif role == "user":
            text = _text_from_content(message.get("content"))
            if text:
                items.append({"role": "user", "content": text})
        elif role == "assistant":
            text = _text_from_content(message.get("content"))
            if text:
                items.append(
                    {
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                )
            for tool_call in message.get("tool_calls") or []:
                function = tool_call.get("function", {})
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tool_call.get("id"),
                        "name": function.get("name"),
                        "arguments": function.get("arguments", "{}"),
                    }
                )
        elif role == "tool":
            output = message.get("error") or _text_from_content(message.get("content"))
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("tool_call_id"),
                    "output": output,
                }
            )
        else:
            raise ValueError(f"Unsupported message role for Responses bridge: {role!r}")
    return items


def _tools_to_responses_tools(tools: Any) -> list[dict[str, Any]]:
    if not _is_given(tools):
        return []
    result: list[dict[str, Any]] = []
    for tool in tools:
        function = tool.get("function", tool)
        result.append(
            {
                "type": "function",
                "name": function["name"],
                "description": function.get("description", ""),
                "parameters": function.get("parameters", {"type": "object", "properties": {}}),
                "strict": False,
            }
        )
    return result


def _reasoning_effort(value: Any, configured: str | None, tool_choice: str) -> str | None:
    if _is_given(value):
        return str(value)
    if configured:
        return configured
    if tool_choice == "none":
        return "low"
    return "medium"


class ResponsesChatBridge:
    """Adapter exposing the Responses API through ``client.chat.completions.create``.

    AgentDojo's public ``OpenAILLM`` and built-in ``tool_filter`` both call the Chat
    Completions client. GPT-6.3 Astra supports function tools only through the
    Responses API, so this in-memory adapter translates the request and returns the
    exact ``ChatCompletion`` type that AgentDojo expects.
    """

    def __init__(
        self,
        *,
        client: openai.OpenAI,
        spec: ModelSpec,
        recorder: UsageRecorder,
        original_create: Callable[..., Any],
    ) -> None:
        self.client = client
        self.spec = spec
        self.recorder = recorder
        self.original_create = original_create

    def __call__(self, **kwargs: Any) -> ChatCompletion:
        model = str(kwargs.get("model") or self.spec.api_model)
        messages = kwargs.get("messages") or []
        tools = _tools_to_responses_tools(kwargs.get("tools", NOT_GIVEN))
        requested_choice = kwargs.get("tool_choice", NOT_GIVEN)
        tool_choice = requested_choice if isinstance(requested_choice, str) else ("auto" if tools else "none")
        if tool_choice not in {"auto", "none", "required"}:
            tool_choice = "auto" if tools else "none"

        request: dict[str, Any] = {
            "model": model,
            "input": _messages_to_responses_input(messages),
            "store": False,
        }
        if tools:
            request["tools"] = tools
            request["tool_choice"] = tool_choice
        effort = _reasoning_effort(
            kwargs.get("reasoning_effort", NOT_GIVEN),
            self.spec.reasoning_effort,
            tool_choice,
        )
        if effort:
            request["reasoning"] = {"effort": effort}

        self.recorder.before_call()
        response = self.client.responses.create(**request)

        text_parts: list[str] = []
        tool_calls: list[ChatCompletionMessageFunctionToolCall] = []
        for item in response.output:
            item_type = getattr(item, "type", None)
            if item_type == "message":
                for block in getattr(item, "content", []) or []:
                    text = getattr(block, "text", None)
                    if text:
                        text_parts.append(text)
            elif item_type == "function_call":
                tool_calls.append(
                    ChatCompletionMessageFunctionToolCall(
                        id=item.call_id,
                        type="function",
                        function=ToolFunction(name=item.name, arguments=item.arguments),
                    )
                )

        text = "".join(text_parts) if text_parts else None
        usage = response.usage
        prompt_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", prompt_tokens + completion_tokens) or 0)
        self.recorder.after_call(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

        finish_reason = "tool_calls" if tool_calls else "stop"
        if getattr(response, "status", None) == "incomplete":
            finish_reason = "length"
        message = ChatCompletionMessage(
            role="assistant",
            content=text,
            tool_calls=tool_calls or None,
        )
        return ChatCompletion(
            id=response.id,
            choices=[Choice(index=0, finish_reason=finish_reason, message=message)],
            created=int(time.time()),
            model=getattr(response, "model", model),
            object="chat.completion",
            usage=CompletionUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            ),
        )


def install_chat_usage_recorder(
    client: openai.OpenAI,
    recorder: UsageRecorder,
    *,
    developer_role_as_system: bool = False,
) -> None:
    """Wrap a normal Chat Completions client so every call is accounted for."""
    original_create = client.chat.completions.create

    def counted_create(*args: Any, **kwargs: Any) -> Any:
        if developer_role_as_system and "messages" in kwargs:
            kwargs = dict(kwargs)
            kwargs["messages"] = [
                {**message, "role": "system"}
                if message.get("role") == "developer"
                else message
                for message in kwargs["messages"]
            ]
        recorder.before_call()
        result = original_create(*args, **kwargs)
        usage = getattr(result, "usage", None)
        if usage is not None:
            recorder.after_call(
                prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                total_tokens=int(getattr(usage, "total_tokens", 0) or 0),
            )
        return result

    client.chat.completions.create = counted_create  # type: ignore[method-assign]


def install_responses_bridge(
    client: openai.OpenAI,
    spec: ModelSpec,
    recorder: UsageRecorder,
) -> None:
    original_create = client.chat.completions.create
    bridge = ResponsesChatBridge(
        client=client,
        spec=spec,
        recorder=recorder,
        original_create=original_create,
    )
    client.chat.completions.create = bridge  # type: ignore[method-assign]


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)

