"""The results that are on their way.

Each finished turn of an inbox item writes a **record** here before anything goes out,
also when nothing goes out (the place ``none``). The record has all that a retry needs:
the text, the place, the turn that made it and how that turn ended. So a retry of any
reader sends the same result to the same place, with no new model call and no second use
of a tool.

The ID of a record is the one of the inbox item, or the session and the turn of a
prompt. It is also the key of the post (``Channel.post``) and of the item
(``Channel.add``), so the app takes a repeated one only once. Plain stdout has no such
check: after a crash between the write and the note of it, the text comes again. The
JSON events have the ID.

A turn that sends a message before its end writes its replies so far (``Reply``) into a
file of its own. The next attempt of the item reads them, so it sends none of them a
second time. This file is no record of a result: an older program would take it for the
end of the turn.

A record goes after the end of the item is on the disk. The file of a long reply stays
longer, because its reader is another session (``Store.tidy``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from agent_cli.history import read_json, write_file

log = logging.getLogger(__name__)

# The places of a turn with no text for anybody, and of the result of an invocation.
NOWHERE = "none"
CALLER = "caller"
# The states of a record: the history of the session does not have the turn yet, the
# place does not have the result yet, or it has it.
MADE = "made"
READY = "ready"
DELIVERED = "delivered"
_PLAIN = re.compile(r"[A-Za-z0-9_-]{1,100}")


class Remark(TypedDict):
    """A text before more work, on its way to the chat. ``key`` is the one of its
    post, and ``draft`` the ID of its draft or empty. ``hidden``: the model knows that
    nobody reads it, so it never becomes a part of the answer."""

    text: str
    key: str
    draft: str
    hidden: NotRequired[bool]


class Reply(Remark):
    """A message that the model sent with the tool ``reply``. ``mark`` names its text
    and the content of its files. ``out``: it goes to the chat before the end of the
    turn. ``id`` is the one of its message, or empty while nobody knows that it
    arrived."""

    mark: str
    files: list[str]
    out: bool
    id: str


@dataclass(slots=True)
class Delivery:
    """One result. ``place`` is as the option ``--default-reply`` names it, a room
    (``room:ID``) or ``caller``. ``None``: a record of an older program, and then the
    item decides.
    ``item`` is empty for a prompt. ``file`` has the whole text of a long reply.
    ``count`` tells how many triggers, events or messages the app had merged into the
    item: with more of them, the item has new work. ``said`` has the texts of the turn
    that are messages of their own, and ``before`` the ones of them that nobody saw
    arrive. ``text_key`` is the key of the draft that the answer can have. ``files`` has
    the IDs of the files that the answer shows. ``reply`` is the answer when it is a
    message of ``said``: then it only gets its name as the answer."""

    id: str
    place: str | None
    text: str
    item: str = ""
    session: str = ""
    turn: str = ""
    state: str = READY
    reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    file: str = ""
    count: int = 0
    said: str = ""
    before: list[Remark] = field(default_factory=list)
    text_key: str = ""
    files: list[str] = field(default_factory=list)
    reply: Reply | None = None

    @property
    def whole(self) -> str:
        """All that the model wrote in the turn."""
        if self.reply is not None:
            return self.said
        return "\n\n".join(t for t in (self.said, self.text) if t)

    @property
    def key(self) -> str:
        """The key of the message or of the inbox item."""
        return self.text_key or f"reply:{self.id}" + (
            f":{self.count}" if self.count > 1 else ""
        )


class Deliveries:
    """The records in ``folder``, one file for each. ``room`` tells if the store has
    room for some bytes more, and makes it."""

    def __init__(self, folder: Path, room: Callable[[int], bool] | None = None) -> None:
        self._folder = folder
        self._room = room
        # The records that a full disk refused. This process still knows them.
        self._memory: dict[str, Delivery] = {}
        self._begun: dict[str, list[Reply]] = {}

    def _path(self, ident: str, ending: str) -> Path:
        """An ID can come from outside, so it is only a name here."""
        plain = ident.replace(":", ".").removeprefix(".")
        if not _PLAIN.fullmatch(plain.replace(".", "")):
            plain = hashlib.sha256(ident.encode(errors="replace")).hexdigest()
        return self._folder / f"{plain}.{ending}"

    def get(self, ident: str) -> Delivery | None:
        if ident in self._memory:
            return self._memory[ident]
        path = self._path(ident, "json")
        return _read(path) if path.exists() else None

    def begun(self, ident: str) -> list[Reply]:
        """The replies of a turn that did not end."""
        if ident in self._begun:
            return self._begun[ident]
        path = self._path(ident, "replies")
        found = read_json(path) if path.exists() else None
        return found if isinstance(found, list) else []

    def save_begun(self, ident: str, replies: list[Reply]) -> None:
        """Save the replies of a turn that runs. A full disk must not stop it."""
        data = json.dumps(replies, ensure_ascii=False).encode(errors="surrogatepass")
        try:
            write_file(self._path(ident, "replies"), data)
        except OSError as err:
            log.warning("cannot save the replies of a turn: %s", err.strerror)
            self._begun[ident] = replies
        else:
            self._begun.pop(ident, None)

    def save(self, delivery: Delivery) -> None:
        """Write the record. A full disk must not stop the delivery."""
        data = json.dumps(asdict(delivery), ensure_ascii=False)
        try:
            write_file(
                self._path(delivery.id, "json"), data.encode(errors="surrogatepass")
            )
        except OSError as err:
            log.warning("cannot write the record of a result: %s", err.strerror)
            self._memory[delivery.id] = delivery
        else:
            self._memory.pop(delivery.id, None)

    @property
    def safe(self) -> bool:
        """True when each record is on the disk."""
        return not self._memory

    def keep_text(self, ident: str, text: str) -> str:
        """Save the whole text of a long reply. Return its path, or an empty text."""
        path, data = self._path(ident, "txt"), text.encode(errors="replace")
        if self._room is not None and not self._room(len(data)):
            log.warning("no room for the text of a long reply")
            return ""
        try:
            write_file(path, data)
        except OSError as err:
            log.warning("cannot keep the text of a long reply: %s", err.strerror)
            return ""
        return str(path)

    def remove(self, ident: str) -> None:
        """The result is at its place, and nothing brings its work back."""
        self._memory.pop(ident, None)
        self._begun.pop(ident, None)
        try:
            self._path(ident, "replies").unlink(missing_ok=True)
            self._path(ident, "json").unlink(missing_ok=True)
        except OSError as err:
            log.warning("cannot delete the record of a result: %s", err.strerror)

    def of_prompts(self, session: str) -> Iterator[Delivery]:
        """The records of the prompts of ``session``, the oldest first."""
        files = [p for p in self._folder.glob("*.json") if p.is_file()]
        for path in sorted(files):
            found = _read(path)
            if found is not None and not found.item and found.session == session:
                yield found

    def old_texts(self) -> Iterator[Path]:
        """The texts of the replies that arrived. The store can delete them."""
        for path in self._folder.glob("*.txt"):
            record = path.with_suffix(".json")
            found = _read(record) if record.exists() else None
            if not record.exists() or (found and found.state == DELIVERED):
                yield path

    def tidy(self, seconds: float) -> None:
        """Delete the files that are older than ``seconds``. A record of this age
        belongs to an item or to a session that is gone."""
        for path in self._folder.glob("*"):
            with contextlib.suppress(FileNotFoundError):
                if time.time() - path.stat().st_mtime > seconds:
                    path.unlink()

    def all(self) -> Iterator[Delivery]:
        """The records on the disk."""
        for path in sorted(self._folder.glob("*.json")):
            if (found := _read(path)) is not None:
                yield found


def _read(path: Path) -> Delivery | None:
    data = read_json(path)
    names = {f.name for f in fields(Delivery)}
    try:
        return Delivery(**{k: v for k, v in data.items() if k in names})
    except (AttributeError, TypeError):
        log.warning("%s is no record of a result", path)
        return None
