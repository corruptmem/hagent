"""The files that the default agent keeps between its turns.

``store`` has the folders of these files."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextContent,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)

from agent_cli.edit import BadContextError, check_pairs, parse
from agent_cli.files import without_files
from agent_cli.journal import log_cause
from agent_cli.rooms import Mark

log = logging.getLogger(__name__)
# The file of the history in the folder of a session.
CONTEXT = "context.json"
# In the last message of the file while its turn runs, with the folder name of the turn.
# No provider gets it.
OPEN = "open_turn"
# Beside it, in the first turn of a session: no history was there before.
FIRST = "first_turn"
# The ended items that the agent remembers.
MAX_ENDED = 500
# The open room items that the agent remembers.
MAX_OPEN = 20
# What the operator reads when the provider refused the saved history or the file
# does not parse, from the smallest loss to the largest one.
NO_REASONING = (
    "The model provider refused my saved chat history. I removed my earlier"
    " reasoning from it. The messages are still there."
)
ONLY_NEWEST = (
    "The model provider refused my saved chat history. I kept only its newest"
    " messages, with no reasoning, so I lost the older ones."
)
NO_HISTORY = (
    "I could not use my saved chat history. I started a new one, so I lost the"
    " context of the earlier chat."
)
# In the history in place of a text that nobody got.
NOT_SENT = "[This text was not sent.]"
LOSSES = (NO_REASONING, ONLY_NEWEST, NO_HISTORY)


@contextlib.contextmanager
def replacing(path: Path, data: bytes) -> Iterator[None]:
    """Write with an atomic rename. The block runs when the new data is on the
    disk, just before the rename. A failure keeps the old file and frees the
    space of the new one."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    try:
        tmp.touch(mode=0o600)
        tmp.write_bytes(data)
        with tmp.open("rb") as file:
            os.fsync(file.fileno())
        yield
        os.replace(tmp, path)  # noqa: PTH105 - atomic rename
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def write_file(path: Path, data: bytes) -> None:
    with replacing(path, data):
        pass


def read_json(path: Path) -> Any:
    """The JSON value of ``path``, or ``None``."""
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except ValueError:
        log.warning("%s does not parse; the agent starts a new one", path)
        return None


def try_write(path: Path, value: Any) -> bool:
    """Write ``value`` as JSON. A full disk must not stop the agent: the
    process still has the value in its memory. False when the file is not written."""
    try:
        write_file(path, json.dumps(value).encode())
    except OSError as err:
        log.warning("cannot write %s: %s", path, log_cause(err))
        return False
    return True


def line_of(message: ModelMessage) -> bytes:
    """``message`` as JSON on one line."""
    return ModelMessagesTypeAdapter.dump_json([message])[1:-1]


def dump(lines: Sequence[bytes]) -> bytes:
    """A JSON list with one message on each line. A model can edit it with line tools,
    and each older program reads it too."""
    return b"[\n" + b",\n".join(lines) + b"\n]\n" if lines else b"[]\n"


def open_turn(messages: Sequence[ModelMessage]) -> str | None:
    """The folder name of the turn that ``messages`` stop in, because its process
    ended."""
    last = messages[-1] if messages else None
    found = (last.metadata or {}).get(OPEN) if last is not None else None
    return found if isinstance(found, str) else None


def not_open(message: ModelMessage) -> ModelMessage:
    """``message`` without the note of a turn that runs."""
    if OPEN not in (message.metadata or {}):
        return message
    names = (OPEN, FIRST)
    kept = {k: v for k, v in (message.metadata or {}).items() if k not in names}
    return replace(message, metadata=kept or None)


class History:
    """The model messages of a session, in one file of its folder. A run compacts
    them, so the file holds what the next run needs, not the whole past. While a turn
    runs, the file has the messages of its last model call (``show``)."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / CONTEXT
        # What the program wrote last in a turn that runs. The agent can change the file
        # at that time, and the process can die before it checks the change.
        self._good = folder / "context.good.json"
        self._note = folder / "context.lost"
        # A loss that is not in the file ``_note`` yet, or an empty text.
        self._unwritten = ""

    @property
    def lost(self) -> str:
        """What the operator must still read about a lost history, or an
        empty text. It is in a file, so it also arrives after a turn that
        fails and after a restart. When the file cannot be written, the
        process still knows it."""
        if self._unwritten:
            return self._unwritten
        try:
            return self._note.read_text()
        except OSError:
            return ""

    def told(self) -> None:
        """The operator has the text of ``lost``."""
        self._unwritten = ""
        with contextlib.suppress(OSError):
            self._note.unlink(missing_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    def _undo_bad_edit(self) -> None:
        """Bring the last good file back, when a turn ended with its process after a
        bad change of the file."""
        try:
            good = self._good.read_bytes()
        except OSError:
            return
        try:
            data = self._path.read_bytes()
        except FileNotFoundError:
            data = b""
        if data == good:
            return
        try:
            if messages := parse(data):
                check_pairs(messages)
                return
        except BadContextError as err:
            log.warning("a changed context is not valid: %s", err)
        try:
            write_file(self._path, good)
        except OSError as err:
            log.warning("cannot bring the context back: %s", log_cause(err))

    def first_turn_runs(self) -> bool:
        """True when the file has only messages of the first turn, which still runs."""
        try:
            messages = parse(self._path.read_bytes())
        except (OSError, BadContextError):
            return False
        return open_turn(messages) is not None and FIRST in (
            messages[-1].metadata or {}
        )

    def load(self) -> list[ModelMessage]:
        self._undo_bad_edit()
        try:
            return ModelMessagesTypeAdapter.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return []
        except ValidationError:
            # A file that does not parse must not stop each later turn.
            log.exception("the chat history does not parse; the agent starts a new one")
            self._unwritten = NO_HISTORY
            try:
                self._keep()
            except OSError as err:
                log.warning(
                    "cannot keep the chat history that is not valid: %s", log_cause(err)
                )
            self._write_loss()
            return []

    def _write_loss(self) -> None:
        """Write the loss that only the memory has. A failure: the next save
        tries again."""
        if not self._unwritten:
            return
        try:
            write_file(self._note, self._unwritten.encode())
        except OSError as err:
            log.warning("cannot note the lost chat history: %s", log_cause(err))
        else:
            self._unwritten = ""

    def save(self, messages: Sequence[ModelMessage], lost: str = "") -> None:
        """Save ``messages`` with no pinned prompt: only the prompt of the
        current turn must survive the compaction. The files that the model saw
        and the instructions go too: each run sends its own instructions.

        With ``lost``, the messages replace a history that the provider refused.
        The old file stays as ``context.bad``. A full disk changes nothing. After a
        stop at any step, the old or the new history is there, and no loss is
        without its note."""
        if messages and _only_reasoning(messages[-1]):
            messages = messages[:-1]
        self._replace(
            [line_of(without_files(_plain(not_open(m)))) for m in messages], lost
        )
        with contextlib.suppress(OSError):
            self._good.unlink(missing_ok=True)

    def _replace(self, lines: Sequence[bytes], lost: str) -> None:
        with replacing(self._path, dump(lines)):
            self._write_loss()
            if lost:
                self._keep()
                # The operator did not read the old note yet: the larger loss
                # stays.
                if self.lost not in LOSSES[LOSSES.index(lost) :]:
                    write_file(self._note, lost.encode())

    def show(
        self,
        messages: Sequence[ModelMessage],
        turn: str,
        *,
        lost: str = "",
        first: bool = False,
    ) -> list[bytes]:
        """Write the messages of a model call of ``turn``, in the form of ``save`` and
        with the same ``lost``. ``first``: the session had no history before. Return the
        line of each message."""
        shown = [without_files(_plain(not_open(m))) for m in messages]
        if shown:
            last = shown[-1]
            note = {OPEN: turn} | ({FIRST: True} if first else {})
            shown[-1] = replace(last, metadata={**(last.metadata or {}), **note})
        lines = [line_of(m) for m in shown]
        self._replace(lines, lost)
        write_file(self._good, dump(lines))
        return lines

    def _keep(self) -> None:
        """Keep the history file also as ``context.bad``, but never in place of a
        larger one: after two losses, the first file holds the old talk. A
        hard link needs no space."""
        bad = self._path.with_suffix(".bad")
        if not self._path.exists():
            return
        if bad.exists() and bad.stat().st_size >= self._path.stat().st_size:
            return
        tmp = bad.with_name(f"{bad.name}.tmp")
        tmp.unlink(missing_ok=True)
        tmp.hardlink_to(self._path)
        tmp.replace(bad)


def _plain(message: ModelMessage) -> ModelMessage:
    """``message`` with no instructions and no pin (``Turns`` pins a prompt as one
    ``TextContent``). The prompt stays a list: an OpenAI request writes a list
    and a plain text in two forms, and a provider reads its prompt cache only
    for the same form."""
    if not isinstance(message, ModelRequest):
        return message
    parts = [
        replace(part, content=[part.content[0].content])
        if isinstance(part, UserPromptPart)
        and not isinstance(part.content, str)
        and len(part.content) == 1
        and isinstance(part.content[0], TextContent)
        else part
        for part in message.parts
    ]
    return replace(message, parts=parts, instructions=None)


def _only_reasoning(message: ModelMessage) -> bool:
    """True for a response with no text and no tool call. A provider can
    refuse a history with reasoning that nothing follows."""
    return isinstance(message, ModelResponse) and all(
        isinstance(p, ThinkingPart) for p in message.parts
    )


def without_reasoning(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """``messages`` with no reasoning of the model. The other parts lose the
    IDs of the provider: OpenAI can refuse an ID without its reasoning."""
    return [
        replace(
            m,
            parts=[
                replace(p, id=None) if isinstance(p, TextPart | ToolCallPart) else p
                for p in m.parts
                if not isinstance(p, ThinkingPart)
            ],
        )
        if isinstance(m, ModelResponse)
        else m
        for m in messages
        if not _only_reasoning(m)
    ]


def _newest_half(messages: list[ModelMessage]) -> list[ModelMessage]:
    """The newest turns of ``messages``, at most half of the text. The last turn
    stays also when it is larger. Empty when there is only one turn. The cut is
    at the start of a turn, so no tool output loses its call."""
    starts = [
        i
        for i, m in enumerate(messages)
        if i
        and isinstance(m, ModelRequest)
        and all(isinstance(p, UserPromptPart) for p in m.parts)
    ]
    sizes = [len(str(m.parts)) for m in messages]
    half = sum(sizes) / 2
    cut = next((i for i in starts if sum(sizes[i:]) <= half), None)
    if cut is None:
        cut = starts[-1] if starts else len(messages)
    return messages[cut:]


def smaller(history: list[ModelMessage]) -> list[tuple[list[ModelMessage], str]]:
    """The histories to try after the provider refused ``history``, each with
    the text for the operator. The first one has the same messages. So one
    wrong refusal of a history with no reasoning loses nothing."""
    if not history:
        return []
    plain = without_reasoning(history)
    thinks = any(isinstance(p, ThinkingPart) for m in history for p in m.parts)
    tries = [(plain, NO_REASONING if thinks else "")]
    if newest := _newest_half(plain):
        tries.append((newest, ONLY_NEWEST))
    return [*tries, ([], NO_HISTORY)]


def after_failure(messages: Sequence[ModelMessage], text: str) -> list[ModelMessage]:
    """The history after a failed run. It keeps the finished part and adds
    ``text`` as the answer, so the next turn knows what happened.

    The last response can be open: the stream broke, or a tool call has no
    result. A provider refuses such a history, and one that ends with
    reasoning. So this response goes, and only its text stays."""
    kept = list(messages)
    said: list[str] = []
    if kept and isinstance(last := kept[-1], ModelResponse):
        calls = any(isinstance(p, ToolCallPart) for p in last.parts)
        if calls or last.state != "complete" or _only_reasoning(last):
            kept.pop()
            said = [p.content for p in last.parts if isinstance(p, TextPart)]
    if not kept or not isinstance(kept[-1], ModelRequest):
        return kept
    answer = "\n\n".join(t for t in (*said, text) if t)
    return [*kept, ModelResponse(parts=[TextPart(answer)])]


def after_cut(messages: Sequence[ModelMessage], text: str) -> list[ModelMessage]:
    """The history of a turn whose process ended in it, with ``text`` as its answer."""
    return after_failure([*messages[:-1], not_open(messages[-1])], text)


def after_stop(messages: Sequence[ModelMessage], text: str) -> list[ModelMessage]:
    """The history after somebody stopped the last turn of ``messages``, with ``text``
    as its end. The texts of the model in this turn were the answer, and nobody got it.
    So they go, and the tool calls stay."""
    starts = [
        i
        for i, m in enumerate(messages)
        if isinstance(m, ModelRequest)
        and any(isinstance(p, UserPromptPart) for p in m.parts)
    ]
    first = starts[-1] if starts else 0
    kept: list[ModelMessage] = list(messages[:first])
    for message in messages[first:]:
        if isinstance(message, ModelResponse):
            parts: list[Any] = [p for p in message.parts if not isinstance(p, TextPart)]
            if len(parts) < len(message.parts) and not any(
                isinstance(p, ToolCallPart) for p in parts
            ):
                # A provider can refuse reasoning that nothing follows, and a response
                # with nothing in it.
                parts = [TextPart(NOT_SENT)]
            kept.append(replace(message, parts=parts))
        else:
            kept.append(message)
    if kept and isinstance(last := kept[-1], ModelResponse) and last.text == NOT_SENT:
        kept.pop()
    return after_failure(kept, text)


class EndedItems:
    """The IDs of the inbox items that the agent finished. The channel gives
    an item again when its ack got lost. The agent then only acks it."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "ended-items.json"
        found = read_json(self._path)
        self._ids = [str(i) for i in found] if isinstance(found, list) else []

    def __contains__(self, item_id: str) -> bool:
        return item_id in self._ids

    def all(self) -> list[str]:
        return list(self._ids)

    def add(self, *item_ids: str) -> bool:
        """Remember the IDs. True when they are on the disk."""
        self._ids = [*self._ids, *item_ids][-MAX_ENDED:]
        return try_write(self._path, self._ids)


class Briefs:
    """The brief that the agent checked last, so a wake can show what changed.

    ``show`` notes the brief of a running turn. ``settle`` makes it the last
    one when the item ended. So a second attempt of the item shows the same
    change, also after a crash."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "brief.json"
        found = read_json(self._path)
        data = found if isinstance(found, dict) else {}
        last, item, shown = (data.get(k) for k in ("last", "item", "shown"))
        self.last: str | None = last if isinstance(last, str) else None
        self._shown: tuple[str, str] | None = (
            (item, shown) if isinstance(item, str) and isinstance(shown, str) else None
        )

    def show(self, item_id: str, brief: str) -> None:
        if self._shown != (item_id, brief):
            self._shown = (item_id, brief)
            self._save()

    def settle(self, item_id: str) -> None:
        if self._shown is not None and self._shown[0] == item_id:
            self.last, self._shown = self._shown[1], None
            self._save()

    def _save(self) -> None:
        item, shown = self._shown or (None, None)
        try_write(self._path, {"last": self.last, "item": item, "shown": shown})


# The longest time that open news holds its messages as new. An item comes back
# after 10 minutes at the latest.
HOLD_SECONDS = 3600.0


class RoomReads:
    """The newest message that the agent read in each room.

    ``show`` notes what a running turn shows. ``settle`` moves the cursor of the room
    when the item ended. So a second attempt gets the same messages as new, and it
    finds out what the first one did in the room (``Mark.acted``).

    ``hold`` notes where the messages of a news item start. When the turn of the item
    dies, newer news can come before the item comes back. The turn of the newer news
    then gets all messages after this place as new. The first turn that ends in the
    room ends the hold, so an item that never comes back does not keep it."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "room-reads.json"
        found = read_json(self._path)
        data = found if isinstance(found, dict) else {}
        self._read: dict[str, int] = {}
        self._open: dict[str, Mark] = {}
        # For each room: the newest message before the open news, and the time.
        self._holds: dict[str, tuple[int, float]] = {}
        try:
            self._read = {str(k): int(v) for k, v in data.get("read", {}).items()}
            for item, m in data.get("open", {}).items():
                mine = frozenset((int(n), str(emoji)) for n, emoji in m["mine"])
                self._open[item] = Mark(
                    m["room"], m["own"], m["first"], m["last"], mine
                )
            for room, (number, at) in data.get("holds", {}).items():
                self._holds[room] = (int(number), float(at))
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            log.warning("%s has a wrong form: %s", self._path, log_cause(err))

    def read(self, room: str) -> int | None:
        """The newest read message, or ``None`` for an unknown room."""
        return self._read.get(room)

    def shown(self, item_id: str) -> Mark | None:
        """What an earlier attempt of the item showed."""
        return self._open.get(item_id)

    def shown_in(self, room: str) -> list[Mark]:
        """What the open items of the room showed."""
        return [m for m in self._open.values() if m.room == room]

    def held(self, room: str) -> int | None:
        """The newest message before the news that a turn did not end."""
        number, at = self._holds.get(room, (None, 0.0))
        return number if abs(time.time() - at) < HOLD_SECONDS else None

    def hold(self, room: str, number: int) -> None:
        self._holds[room] = (number, time.time())
        self._save()

    def free(self, room: str, last: int = 0) -> None:
        """No open news holds the room. The agent read all up to ``last``."""
        self._holds.pop(room, None)
        if last:
            self._read[room] = max(self.read(room) or 0, last)
        self._save()

    def show(self, item_id: str, mark: Mark) -> None:
        # An item that the app gave up never comes back: drop the oldest.
        kept = list(self._open.items())[-(MAX_OPEN - 1) :]
        self._open = {**dict(kept), item_id: mark}
        self._save()

    def forget(self, item_id: str) -> None:
        """No model call of the turn worked, so it did nothing in the room."""
        if self._open.pop(item_id, None) is not None:
            self._save()

    def settle(self, item_id: str) -> None:
        mark = self._open.pop(item_id, None)
        if mark is not None:
            self.free(mark.room, mark.last)

    def _save(self) -> None:
        opened = {
            item: {
                "room": m.room,
                "own": m.own,
                "first": m.first,
                "last": m.last,
                "mine": sorted(m.mine),
            }
            for item, m in self._open.items()
        }
        try_write(
            self._path, {"read": self._read, "open": opened, "holds": self._holds}
        )
