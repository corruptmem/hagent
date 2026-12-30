"""The files of the program from before the sessions, as this program used them.

It is a small copy of its readers and writers (``history.py``), so
the tests of an update and of the way back do not use the code under test."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    UserPromptPart,
)


class Older:
    def __init__(self, state: Path) -> None:
        self.state = state
        self.chat = state / "threads" / "chat.json"
        self.ended_file = state / "ended-items.json"
        self.ready_file = state / "ready-answers.json"

    def texts(self) -> list[str]:
        if not self.chat.exists():
            return []
        found = ModelMessagesTypeAdapter.validate_json(self.chat.read_bytes())
        return [str(m.parts[0].content) for m in found]  # type: ignore[union-attr]

    @property
    def ended(self) -> list[str]:
        return list(json.loads(self.ended_file.read_bytes()))

    @property
    def ready(self) -> dict[str, str]:
        return dict(json.loads(self.ready_file.read_bytes()))

    def works(self, text: str, item: str) -> None:
        """One turn: the answer to ``item`` arrived."""
        messages: list[ModelMessage] = [
            ModelRequest(parts=[UserPromptPart(t)]) for t in [*self.texts(), text]
        ]
        self.chat.parent.mkdir(parents=True, exist_ok=True)
        self.chat.write_bytes(ModelMessagesTypeAdapter.dump_json(messages))
        self.ended_file.write_text(json.dumps([*self.ended, item]))
        ready = {k: v for k, v in self.ready.items() if k != item}
        self.ready_file.write_text(json.dumps(ready))

    def waits(self, item: str, text: str) -> None:
        """The answer to ``item`` did not arrive yet."""
        self.ready_file.write_text(json.dumps({**self.ready, item: text}))
