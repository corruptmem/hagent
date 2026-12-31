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
from pydantic_ai_harness.compaction import estimate_token_count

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


def size_of(messages: Sequence[ModelMessage]) -> int:
    """About how many tokens ``messages`` have, with no instructions: the file does not
    have them. The meter, the check and the command all use this size."""
    return estimate_token_count(
        [
            replace(m, instructions=None) if isinstance(m, ModelRequest) else m
            for m in messages
        ]
    )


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


def check(
    messages: Sequence[ModelMessage], *, prompt: str | None, limit: int | None
) -> None:
    """Raise ``BadContextError`` when no call can use ``messages``. ``prompt`` is the
    fingerprint of the prompt of the current turn, and ``limit`` the most tokens."""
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
    if prompt is not None and not any(
        isinstance(p, UserPromptPart) and fingerprint(prompt_text(p)) == prompt
        for m in messages
        for p in m.parts
    ):
        msg = "the prompt of the current turn is not there, or its text changed"
        raise BadContextError(msg)
    size = size_of(messages)
    if limit is not None and size > limit:
        msg = f"the messages have about {size} tokens, and the limit is {limit}"
        raise BadContextError(msg)


def check_pairs(messages: Sequence[ModelMessage]) -> None:
    """Each tool call needs its result in the next request, and each result its call."""
    waits: dict[str, str] = {}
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
            waits = {
                p.tool_call_id: f"{index}.{number}"
                for number, p in enumerate(message.parts)
                if isinstance(p, ToolCallPart)
            }
            continue
        for number, part in enumerate(message.parts):
            ident = _answers(part)
            if ident is not None and waits.pop(ident, None) is None:
                msg = f"the tool result {index}.{number} has no call before it"
                raise BadContextError(msg)
    _check_open(waits)


def _answers(part: Any) -> str | None:
    """The ID of the tool call that ``part`` of a request answers."""
    if getattr(part, "tool_name", None) is None:
        return None
    ident = getattr(part, "tool_call_id", None)
    return ident if isinstance(ident, str) else None


def _check_open(waits: Mapping[str, str]) -> None:
    for place in waits.values():
        msg = f"the tool call {place} has no result after it"
        raise BadContextError(msg)
