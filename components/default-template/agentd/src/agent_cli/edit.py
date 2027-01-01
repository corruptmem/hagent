"""The check of a changed context, before a model call uses it."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextContent,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.usage import RequestUsage
from pydantic_ai_harness.compaction import estimate_token_count

from agent_cli.files import media_tokens

MAX_BYTES = 50 * 1024 * 1024


class BadContextError(ValueError):
    """The program must not use this context. The text tells the agent why."""


def prompt_text(part: UserPromptPart) -> str:
    content = [part.content] if isinstance(part.content, str) else part.content
    return "".join(
        c.content if isinstance(c, TextContent) else c
        for c in content
        if isinstance(c, str | TextContent)
    )


def fingerprint(text: str) -> str:
    """A short name of a prompt, so that the check needs no copy of it."""
    return hashlib.sha256(text.encode(errors="replace")).hexdigest()[:16]


def prompt_at(messages: Sequence[ModelMessage], prompt: str) -> int | None:
    """The place of the message with the prompt of the turn, by its fingerprint."""
    for index in range(len(messages) - 1, -1, -1):
        for part in messages[index].parts:
            if isinstance(part, UserPromptPart) and (
                fingerprint(prompt_text(part)) == prompt
            ):
                return index
    return None


def size_of(messages: Sequence[ModelMessage]) -> int:
    """About how many tokens ``messages`` have, with no instructions: the file does not
    have them. The meter, the check and the command all use this size."""
    texts = estimate_token_count(
        [
            replace(m, instructions=None) if isinstance(m, ModelRequest) else m
            for m in messages
        ]
    )
    return texts + media_tokens(messages)


def unmeasured(message: ModelMessage) -> ModelMessage:
    """``message`` with no usage, for a context that changed. The meter would take the
    old size of the context from it."""
    if isinstance(message, ModelResponse) and message.usage.input_tokens:
        return replace(message, usage=RequestUsage())
    return message


def parse(data: bytes) -> list[ModelMessage]:
    if len(data) > MAX_BYTES:
        msg = f"the file has more than {MAX_BYTES // 1024 // 1024} MiB"
        raise BadContextError(msg)
    try:
        return ModelMessagesTypeAdapter.validate_json(data)
    except ValidationError as err:
        first = err.errors(include_url=False, include_input=False)[0]
        place = ".".join(str(p) for p in first["loc"])
        msg = f"the file does not parse: {first['msg']}" + (place and f" at {place}")
        raise BadContextError(msg[:500]) from None


def check(messages: Sequence[ModelMessage], *, prompt: str | None) -> None:
    """Raise ``BadContextError`` when no call can use ``messages``. ``prompt`` is the
    fingerprint of the prompt of the current turn."""
    if not messages:
        msg = "the file has no message"
        raise BadContextError(msg)
    if not isinstance(messages[0], ModelRequest):
        msg = "the first message is not of the kind request"
        raise BadContextError(msg)
    if not isinstance(messages[-1], ModelRequest):
        msg = "the last message is not of the kind request"
        raise BadContextError(msg)
    check_pairs(messages)
    if prompt is not None and prompt_at(messages, prompt) is None:
        msg = "the prompt of the current turn is not there, or its text changed"
        raise BadContextError(msg)


def check_pairs(messages: Sequence[ModelMessage]) -> None:
    """Each tool call needs its result in the next request, and each result its call."""
    # The place and the tool of each call with no result yet.
    waits: dict[str, tuple[str, str]] = {}
    for index, message in enumerate(messages):
        if not message.parts:
            msg = f"the message {index} has no parts. Remove the whole message"
            raise BadContextError(msg)
        if isinstance(message, ModelResponse):
            _check_open(waits)
            if all(isinstance(p, ThinkingPart) for p in message.parts):
                msg = (
                    f"the message {index} has only reasoning. Remove the whole message"
                )
                raise BadContextError(msg)
            for number, call in enumerate(message.parts):
                if not isinstance(call, ToolCallPart):
                    continue
                if call.tool_call_id in waits:
                    first, _ = waits[call.tool_call_id]
                    msg = (
                        f"the tool calls {first} and {index}.{number} have the same ID"
                    )
                    raise BadContextError(msg)
                waits[call.tool_call_id] = f"{index}.{number}", call.tool_name
            continue
        for number, part in enumerate(message.parts):
            answered = _answers(part)
            if answered is None:
                continue
            ident, name = answered
            place, tool = waits.pop(ident, ("", ""))
            if not place:
                msg = f"the tool result {index}.{number} has no call before it"
                raise BadContextError(msg)
            if name != tool:
                msg = (
                    f"the tool result {index}.{number} is not of the tool of its call"
                    f" {place}"
                )
                raise BadContextError(msg)
    _check_open(waits)


def _answers(part: Any) -> tuple[str, str] | None:
    """The ID and the tool of the call that ``part`` of a request answers."""
    name = getattr(part, "tool_name", None)
    ident = getattr(part, "tool_call_id", None)
    return (ident, name) if isinstance(ident, str) and name is not None else None


def _check_open(waits: Mapping[str, tuple[str, str]]) -> None:
    for place, _ in waits.values():
        msg = f"the tool call {place} has no result after it"
        raise BadContextError(msg)
