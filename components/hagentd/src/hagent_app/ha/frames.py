"""The parse of a large HA WebSocket frame in pieces (TASK-188).

Python holds the interpreter lock for the whole of one ``json.loads``. A frame
of 50 MB holds the event loop for 0.4 to 1 s on the development host, and the
live app stalled for 2.89 s on one frame. ``loads`` parses a large frame in
short pieces and lets the event loop run between them.

Terms:

- **Flat container**: an object or a list with no object or list inside it,
  for example one history row ``{"s":"21.5","lu":1734000000.1}``.
- **Piece**: the work between two returns to the event loop. ``loads``
  gives a piece about ``PIECE_SECONDS`` of work.

Method: ``loads`` reads each object and each list item by item. It gives each
value to the C scanner of the ``json`` module, which returns the value and its
end. It gives a container to the C scanner only when the container is flat and
shorter than ``FLAT_CHARS``: the scanner then needs a few microseconds. Each
other container ``loads`` reads item by item. So no single scanner call reads
much text, and the shape of the frame does not matter (a large list deep in a
service response is no problem).

The result is equal to the result of ``json.loads``. The test compares both.
One exception: the parser keeps its open containers in a list, not on the
call stack, so it also reads a nesting depth at which ``json.loads`` raises
``RecursionError`` (for example 200,000 nested lists). HA is a trusted
source, so this needs no limit.

Measured on the development host (Python 3.14.3, 50 MB frames): ``json.loads``
needs 380 to 950 ms. ``loads`` needs 0.9 to 2.9 s in total, with no piece
longer than 8 ms when no garbage collection runs. A garbage collection inside
one piece made it 40 to 90 ms long, also with 300 MB of other live objects.
``loads`` does not stop the garbage collector: when it starts again after the
parse, its first collection needs about 170 ms in one step.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from json import decoder
from typing import Any

# A frame of at least this many characters goes to ``loads``. A smaller frame
# needs at most about 10 ms with ``json.loads``.
LARGE_FRAME = 1024 * 1024
# The log line of a large frame is a warning from this size. A real home
# sends a state list and registry lists of a few MiB at each connect, so a
# smaller large frame gets an info line.
WARN_FRAME = 16 * 1024 * 1024
# The work of one piece in seconds.
PIECE_SECONDS = 0.005
# The longest flat container that goes to the C scanner in one call.
FLAT_CHARS = 4096
# The time check runs after this many items.
_CHECK_EVERY = 64

# The C scanner of the json module: (text, position) -> (value, end). It
# raises StopIteration when no value starts at the position.
_SCAN: Callable[[str, int], tuple[Any, int]] = json.JSONDecoder().scan_once  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
# (text, position after the opening quote) -> (string, end).
_SCANSTRING: Callable[[str, int], tuple[str, int]] = decoder.scanstring  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
_SPACE = re.compile(r"[ \t\n\r]*")


async def loads(text: str) -> Any:
    """Parse ``text`` like ``json.loads``, in pieces. Raise
    ``json.JSONDecodeError`` for text that is not JSON."""
    parser = _Parser(text)
    while True:
        if parser.step(time.perf_counter() + PIECE_SECONDS):
            return parser.result
        # Let the event loop run between two pieces.
        await asyncio.sleep(0)


class _Parser:
    """A JSON parser that stops after a time limit and continues later."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._end = len(text)
        self._pos = 0
        # Each open container: [container, key of the next value, first item].
        self._stack: list[list[Any]] = []
        self._started = False
        self.result: Any = None

    def step(self, deadline: float) -> bool:
        """Parse until ``deadline``. Return true when the parse is complete."""
        if not self._started:
            self._started = True
            if self._begin():
                return True
        count = 0
        while self._stack:
            count += 1
            if count % _CHECK_EVERY == 0 and time.perf_counter() > deadline:
                return False
            self._item()
        self._finish()
        return True

    def _begin(self) -> bool:
        """Read the first value. Return true when it is not a container."""
        self._pos = self._space(self._pos)
        container, value = self._value()
        if container:
            self._stack.append([value, None, True])
            return False
        self.result = value
        self._finish()
        return True

    def _finish(self) -> None:
        self._pos = self._space(self._pos)
        if self._pos != self._end:
            msg = "Extra data"
            raise json.JSONDecodeError(msg, self._text, self._pos)

    def _space(self, pos: int) -> int:
        text = self._text
        if pos < self._end and text[pos] <= " ":
            match = _SPACE.match(text, pos)
            if match is not None:
                return match.end()
        return pos

    def _flat(self, pos: int, close: str) -> bool:
        """True if the container at ``pos`` is flat and short.

        The first ``close`` character ends a flat container, if it is not in a
        string. With no backslash, an even number of quotes before it means
        that it is not in a string.
        """
        text = self._text
        end = text.find(close, pos + 1, pos + FLAT_CHARS)
        return not (
            end < 0
            or text.find("{", pos + 1, end) >= 0
            or text.find("[", pos + 1, end) >= 0
            or text.find("\\", pos + 1, end) >= 0
            or text.count('"', pos + 1, end) % 2
        )

    def _value(self) -> tuple[bool, Any]:
        """Read the value at the position. Return ``(True, empty container)``
        for a container that the parser reads item by item."""
        pos = self._pos
        char = self._text[pos] if pos < self._end else ""
        if char == "{" and not self._flat(pos, "}"):
            self._pos = pos + 1
            return True, {}
        if char == "[" and not self._flat(pos, "]"):
            self._pos = pos + 1
            return True, []
        try:
            value, self._pos = _SCAN(self._text, pos)
        except StopIteration:
            msg = "Expecting value"
            raise json.JSONDecodeError(msg, self._text, pos) from None
        return False, value

    def _item(self) -> None:
        """Read the next item of the innermost open container."""
        text = self._text
        top = self._stack[-1]
        container = top[0]
        is_list = type(container) is list
        pos = self._space(self._pos)
        char = text[pos] if pos < self._end else ""
        if char == ("]" if is_list else "}"):
            self._pos = pos + 1
            self._close(container)
            return
        if top[2]:
            top[2] = False
        elif char == ",":
            pos = self._space(pos + 1)
        else:
            msg = "Expecting ',' delimiter"
            raise json.JSONDecodeError(msg, text, pos)
        if is_list:
            self._pos = pos
            opened, value = self._value()
            if opened:
                self._stack.append([value, None, True])
            else:
                container.append(value)
            return
        if pos >= self._end or text[pos] != '"':
            msg = "Expecting property name enclosed in double quotes"
            raise json.JSONDecodeError(msg, text, pos)
        key, pos = _SCANSTRING(text, pos + 1)
        pos = self._space(pos)
        if pos >= self._end or text[pos] != ":":
            msg = "Expecting ':' delimiter"
            raise json.JSONDecodeError(msg, text, pos)
        self._pos = self._space(pos + 1)
        opened, value = self._value()
        if opened:
            top[1] = key
            self._stack.append([value, None, True])
        else:
            container[key] = value

    def _close(self, container: Any) -> None:
        self._stack.pop()
        if not self._stack:
            self.result = container
            return
        parent = self._stack[-1]
        if type(parent[0]) is list:
            parent[0].append(container)
        else:
            parent[0][parent[1]] = container
