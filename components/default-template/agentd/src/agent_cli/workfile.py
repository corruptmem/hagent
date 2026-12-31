"""The copy of the context that the agent can change in a turn.

``context.json`` is the history of the program, and no change of the agent gets into it
before a check. The agent works on ``context.edit.json``. The program takes this file
with a rename before it reads it, and it never writes over one that is there. So the
program either takes a change as a whole or finds it at its next look.

The message with the prompt of the turn has a version in its ``metadata``. It is a hash
of all messages of the file. It tells which copy a changed file comes from, and if a
file has a change at all.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pydantic_ai.messages import ModelMessage

from agent_cli.edit import BadContextError, parse, prompt_at
from agent_cli.history import dump, line_of

EDIT = "context.edit.json"
# A file that the program took, until the history has its change.
CLAIMED = "context.claimed.json"
REFUSED = "context.refused.json"
# What the agent must still read about its changes.
NOTICE = "context.notice.json"
VERSION = "context_version"


def version_of(lines: Sequence[bytes]) -> str:
    return hashlib.sha256(b"\n".join(lines)).hexdigest()[:16]


def stamped(messages: Sequence[ModelMessage], lines: list[bytes], prompt: str) -> bytes:
    """The file with ``messages``. ``lines`` has the line of each one, and ``prompt`` is
    the fingerprint of the prompt of the turn."""
    index = prompt_at(messages, prompt)
    if index is None:
        msg = "the prompt of the current turn is not there"
        raise BadContextError(msg)
    message = messages[index]
    note = {**(message.metadata or {}), VERSION: version_of(lines)}
    marked = line_of(replace(message, metadata=note))
    return dump([*lines[:index], marked, *lines[index + 1 :]])


def unstamped(data: bytes) -> tuple[list[ModelMessage], str]:
    """The messages of a file and its version, or an empty text for none."""
    found: set[str] = set()
    messages: list[ModelMessage] = []
    for message in parse(data):
        note = dict(message.metadata or {})
        if VERSION in note:
            found.add(str(note.pop(VERSION)))
            messages.append(replace(message, metadata=note or None))
        else:
            messages.append(message)
    return messages, found.pop() if len(found) == 1 else ""


def need_version(version: str) -> None:
    if not version:
        msg = "the metadata of the message with the prompt of this turn changed"
        raise BadContextError(msg)


def _unchanged(data: bytes) -> bool:
    try:
        messages, version = unstamped(data)
    except BadContextError:
        return False
    return version == version_of([line_of(m) for m in messages])


class WorkFile:
    def __init__(self, folder: Path) -> None:
        self.path = folder / EDIT
        self._claimed = folder / CLAIMED
        self.refused = folder / REFUSED
        self.notice = folder / NOTICE

    def publish(self, data: bytes) -> None:
        """Give the agent a new file. Raise ``FileExistsError`` when one is there."""
        tmp = self.path.with_name(f"{EDIT}.tmp")
        try:
            # An older one can be the same file as ``refused``: a link of it.
            tmp.unlink(missing_ok=True)
            tmp.touch(mode=0o600, exist_ok=False)
            tmp.write_bytes(data)
            # Unlike a rename, a link never replaces a file.
            os.link(tmp, self.path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    def take(self) -> bytes | None:
        """Take the file from the agent and return its bytes. ``None``: it is not
        there. It stays on the disk until ``refuse`` or ``drop``."""
        try:
            os.replace(self.path, self._claimed)  # noqa: PTH105 - atomic rename
        except FileNotFoundError:
            return None
        return self._claimed.read_bytes()

    def refuse(self) -> Path:
        """Keep the taken file for the agent. A rename needs no space, and it also keeps
        what a slow writer still adds."""
        os.replace(self._claimed, self.refused)  # noqa: PTH105 - atomic rename
        return self.refused

    def drop(self) -> None:
        """Delete the taken file: it has nothing new, or the history has its change."""
        with contextlib.suppress(OSError):
            self._claimed.unlink(missing_ok=True)

    def stopped(self) -> bool:
        """True when a turn stopped while it used a changed file."""
        try:
            data = self._claimed.read_bytes()
        except FileNotFoundError:
            return False
        if _unchanged(data):
            self.drop()
            return False
        return True

    def unread(self) -> bool:
        """The same for a file that the program did not look at."""
        return self.take() is not None and self.stopped()
