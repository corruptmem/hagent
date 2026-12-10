"""The files that the default agent keeps between its turns."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextContent,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)

log = logging.getLogger(__name__)
# The ended items that the agent remembers.
MAX_ENDED = 500


def _write(path: Path, data: bytes) -> None:
    """Write with an atomic rename."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)  # noqa: PTH105 - atomic rename


class History:
    """The model messages of the chat, in one file. A run compacts them, so
    the file holds what the next run needs, not the whole past."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "threads" / "chat.json"

    def load(self) -> list[ModelMessage]:
        try:
            return ModelMessagesTypeAdapter.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return []
        except ValidationError:
            # A file that does not parse must not stop each later turn.
            log.exception("the chat history does not parse; the agent starts a new one")
            self._path.replace(self._path.with_suffix(".bad"))
            return []

    def save(self, messages: Sequence[ModelMessage]) -> None:
        """Save ``messages`` with no pinned prompt: only the prompt of the
        current turn must survive the compaction."""
        plain = [_unpinned(m) for m in messages]
        _write(self._path, ModelMessagesTypeAdapter.dump_json(plain))


def _unpinned(message: ModelMessage) -> ModelMessage:
    """``message`` with each prompt as plain text (``Turns`` pins a prompt as
    one ``TextContent``)."""
    if not isinstance(message, ModelRequest):
        return message
    parts = [
        replace(part, content=part.content[0].content)
        if isinstance(part, UserPromptPart)
        and not isinstance(part.content, str)
        and len(part.content) == 1
        and isinstance(part.content[0], TextContent)
        else part
        for part in message.parts
    ]
    return replace(message, parts=parts)


def after_failure(messages: Sequence[ModelMessage], text: str) -> list[ModelMessage]:
    """The history after a failed run. It keeps the finished part and adds
    ``text`` as the answer, so the next turn knows what happened.

    The last response can be open: the stream broke, or a tool call has no
    result. A provider refuses such a history. So this response goes, and only
    its text stays."""
    kept = list(messages)
    said: list[str] = []
    if kept and isinstance(last := kept[-1], ModelResponse):
        calls = any(isinstance(p, ToolCallPart) for p in last.parts)
        if calls or last.state != "complete":
            kept.pop()
            said = [p.content for p in last.parts if isinstance(p, TextPart)]
    if not kept or not isinstance(kept[-1], ModelRequest):
        return kept
    answer = "\n\n".join(t for t in (*said, text) if t)
    return [*kept, ModelResponse(parts=[TextPart(answer)])]


class EndedItems:
    """The IDs of the inbox items that the agent finished. The channel gives
    an item again when its ack got lost. The agent then only acks it."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "ended-items.json"
        self._ids: list[str] = []
        try:
            found = json.loads(self._path.read_bytes())
            self._ids = [str(i) for i in found]
        except FileNotFoundError:
            pass
        except (ValueError, TypeError):
            log.warning("%s does not parse; the agent starts a new one", self._path)

    def __contains__(self, item_id: str) -> bool:
        return item_id in self._ids

    def add(self, item_id: str) -> None:
        self._ids = [*self._ids, item_id][-MAX_ENDED:]
        _write(self._path, json.dumps(self._ids).encode())
