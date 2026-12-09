"""The chat history of the default agent, one JSON file for each thread.

The app sends only the new message of each run (design-machine section
7.1). So the agent keeps the history itself, in its machine.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter


class History:
    """The messages of each thread in ``folder``.

    A run loads the history at its start and appends its new messages at
    its end. Two runs of one thread at the same time both keep their
    messages: the second run does not see the first one.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._locks: dict[str, asyncio.Lock] = {}

    def _path(self, thread: str) -> Path:
        # The thread ID comes from the request: a hash makes it a safe
        # file name.
        name = hashlib.sha256(thread.encode()).hexdigest()[:32]
        return self._folder / f"{name}.json"

    def load(self, thread: str) -> list[ModelMessage]:
        path = self._path(thread)
        if not path.exists():
            return []
        return ModelMessagesTypeAdapter.validate_json(path.read_bytes())

    def save(self, thread: str, messages: Sequence[ModelMessage]) -> None:
        """Write the messages with an atomic rename."""
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self._path(thread)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(ModelMessagesTypeAdapter.dump_json(list(messages)))
        os.replace(tmp, path)  # noqa: PTH105 - atomic rename

    async def append(self, thread: str, messages: Sequence[ModelMessage]) -> None:
        """Add ``messages`` at the end of the history of ``thread``."""
        lock = self._locks.setdefault(thread, asyncio.Lock())
        async with lock:
            old = await asyncio.to_thread(self.load, thread)
            await asyncio.to_thread(self.save, thread, [*old, *messages])
