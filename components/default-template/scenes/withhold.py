"""One rule for the key of a provider: nobody sees an answer that has it.

The scenes (``models.py``) and the recorder of the playground (``recorder.py`` in
``components/playground``) send model calls to a provider, so they know its key. A
provider can write the key into an answer or an error. ``Guard`` reads each answer
before anything keeps or shows it. It decodes the answer and looks for the key, or a
piece of it with ``PIECE`` or more characters:

- in each text, also behind the escapes of JSON in JSON;
- in the texts of the same field, joined over the events of a stream in their order.

When it finds one, or when it cannot decode the answer, there is no answer: only
``withheld`` with the reason. Until then, it gives only the lines that it read to the
end. An answer that is no stream comes at its end.

It has only the standard library. The recorder runs it with Python 3.14, the tests of
the agent with Python 3.13.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Any

SENT_BACK = "withheld: the provider sent the key back"
UNREADABLE = "withheld: the answer has a form that the program cannot check for the key"
PIECE = 12
# A shorter text is no key, for example the one for the fake model.
SHORTEST = 8
# Each piece has one of the parts of the key that start at a multiple of this number.
STEP = PIECE // 2
# The end of a field that stays for the next event. A piece with escapes is longer.
TAIL = 256
# A stream with more fields than this is no normal answer.
MOST_FIELDS = 20_000

# The ends of a line in a stream of events. Python knows more, and a text can have
# those.
LINE = re.compile(r"\r\n|\n|\r")
FIELD = re.compile(r"(?:data|event|id|retry)?:")
MAYBE = re.compile(r"\\(?:u00[2-7]|/)")
ESCAPE = re.compile(r"\\+(?:u00([2-7][0-9a-fA-F])|(/))")

# The three ways to join a field over the events: by its name only, by the numbers of
# its place, and also by the kind of the event. An event can leave out each of these.
NUMBERS = ("output_index", "content_index", "summary_index", "index")
WAYS = ((), NUMBERS, (*NUMBERS, "type", "item_id"))

type Place = tuple[object, ...]


def events_of(text: str) -> list[dict[str, Any]]:
    """The events of a stream that are JSON objects. Each ``data:`` line is one event,
    as in the app."""
    found = []
    for line in LINE.split(text):
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:])
        except ValueError:
            continue  # For example ``[DONE]``.
        if isinstance(event, dict):
            found.append(event)
    return found


class WithheldError(Exception):
    """The reason why nobody sees the answer."""


class Guard:
    """One answer. ``feed`` and ``end`` give the bytes that others can see."""

    def __init__(self, keys: Iterable[str]) -> None:
        keys = {k for k in keys if len(k) >= SHORTEST}
        self._pieces = {
            k[i : i + PIECE] for k in keys for i in range(max(1, len(k) - PIECE + 1))
        }
        # Most texts have none of these few parts, so the search is fast.
        self._parts = {
            k[i : i + STEP] for k in keys for i in range(0, len(k) - STEP + 1, STEP)
        }
        self._buffer = bytearray()
        self._stream: bool | None = None  # ``None``: not known yet.
        self._tails: dict[int, str] = {}
        self.withheld = ""

    @property
    def held(self) -> int:
        """The bytes that nobody sees yet."""
        return len(self._buffer)

    def feed(self, data: bytes) -> bytes:
        if self.withheld:
            return b""
        before = len(self._buffer)
        self._buffer += data
        end = 1 + max(
            self._buffer.rfind(b"\n", before), self._buffer.rfind(b"\r", before)
        )
        if not end or self._stream is False:
            return b""
        if self._stream is None:
            start = _text_of(self._buffer[:end])
            if not start:
                return b""
            self._stream = FIELD.match(start) is not None
            if not self._stream:
                return b""
        return self._give(end, self._read_lines)

    def end(self) -> bytes:
        """The rest, when the answer has its end or stops before it."""
        if self.withheld or not self._buffer:
            return b""
        rest = _text_of(self._buffer)
        if self._stream is None:
            self._stream = FIELD.match(rest) is not None
        if not self._stream:
            return self._give(len(self._buffer), self._read_body)
        data = rest.removeprefix("data:").strip()
        if rest.startswith("data:") and data != "[DONE]" and not _is_json(data):
            self._buffer.clear()  # Half a line. No program can read it.
            return b""
        return self._give(len(self._buffer), self._read_lines)

    def _give(self, size: int, read: Callable[[str], None]) -> bytes:
        try:
            self._buffer[:size].decode()  # Another form can hide the key.
            read(_text_of(self._buffer[:size]))
        except (WithheldError, UnicodeError, RecursionError) as err:
            self.withheld = str(err) if isinstance(err, WithheldError) else UNREADABLE
            self._buffer.clear()
            self._tails.clear()
            return b""
        found = bytes(self._buffer[:size])
        del self._buffer[:size]
        return found

    def _read_body(self, text: str) -> None:
        self._look(text)
        try:
            value = json.loads(text)
        except ValueError as err:
            if text.startswith(("{", "[")):  # Else it is a plain text.
                raise WithheldError(UNREADABLE) from err
            return
        self._read(value, [() for _ in WAYS])

    def _read_lines(self, text: str) -> None:
        for line in LINE.split(text):
            self._look(line)
            name, _, value = line.partition(":")
            if name != "data":
                self._join(value.strip(), [(name,)])
            elif value.strip() not in {"", "[DONE]"}:
                try:
                    event = json.loads(value)
                except ValueError as err:
                    raise WithheldError(UNREADABLE) from err
                self._read(event, [() for _ in WAYS])

    def _read(self, value: Any, places: list[Place]) -> None:
        """Each text in a value of JSON."""
        if isinstance(value, dict):
            places = [
                (*place, *(str(value.get(n) or 0) for n in way))
                for place, way in zip(places, WAYS, strict=True)
            ]
            for name, each in value.items():
                self._look(name)
                self._read(each, [(*place, name) for place in places])
        elif isinstance(value, list):
            for each in value:
                self._read(each, places)
        elif isinstance(value, str):
            self._look(value)
            self._join(value, places)

    def _join(self, text: str, places: list[Place]) -> None:
        for way, place in enumerate(places):
            name = hash((way, place))
            tail = self._tails.get(name, "")
            self._look(tail + text[:TAIL])
            self._tails[name] = (tail + text[-TAIL:])[-TAIL:]
        if len(self._tails) > MOST_FIELDS:
            raise WithheldError(UNREADABLE)

    def _look(self, text: str) -> None:
        while True:
            if any(p in text for p in self._parts) and any(
                p in text for p in self._pieces
            ):
                raise WithheldError(SENT_BACK)
            if not MAYBE.search(text):
                return
            # This can make a new escape, for example from ``\\u005cu0073``.
            plain = ESCAPE.sub(lambda m: m[2] or chr(int(m[1], 16)), text)
            if plain == text:
                return
            text = plain


def _text_of(data: bytearray) -> str:
    return data.decode(errors="replace").removeprefix("\ufeff").strip()


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def withheld(data: bytes, keys: Iterable[str]) -> str:
    """The reason to withhold a whole text, or an empty text."""
    guard = Guard(keys)
    guard.feed(data)
    guard.end()
    return guard.withheld
