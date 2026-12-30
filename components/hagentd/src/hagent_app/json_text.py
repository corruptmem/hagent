"""JSON text that is always valid JSON (RFC 8259).

``json.dumps`` writes ``NaN``, ``Infinity`` and ``-Infinity`` by default.
These are not JSON: ``JSON.parse`` in the UI fails on them, and one bad
value then hides a full page of rows. ``dumps`` writes each non-finite
float as ``null``. The channel of a code worker refuses such numbers
(``code.channel``); this module is the second line for each store and API
that writes data of an agent.

``loads_bounded`` reads JSON text that an agent sent. ``json.loads`` makes
one Python object for each value, and it holds the interpreter lock for the
full text. So a small text with millions of empty lists needs gigabytes and
stops the event loop, also from a worker thread. ``loads_bounded`` counts the
values first and refuses such a text.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

# The limits of one JSON text of an agent. One value needs about 100 bytes of
# memory, so a text in the limits needs about 100 MiB beside its strings.
MAX_VALUES = 1_000_000
MAX_DEPTH = 100
# The longest number: ``int`` needs quadratic time for its digits.
MAX_NUMBER = 400

# Group 1 is a string, a bracket, a number, or a literal such as ``true``.
# The text is UTF-8, so no byte of another character has the value of one of
# them. ``re`` holds the interpreter lock for one match, so one match reads
# a limited part of a string (group 2 is its end) or of the bytes between
# two tokens.
_STRING = rb'(?:[^"\\]{1,1024}+|\\.){0,256}+(")?'
_GAP = rb'[^"\[\]{}0-9A-Za-z]'
_TOKEN = re.compile(
    rb'("%s|[\[\]{}]|[0-9][0-9.eE+-]{0,%d}+|[A-Za-z]{1,64}+)%s{0,4096}+|%s{1,4096}+'
    % (_STRING, MAX_NUMBER, _GAP, _GAP),
    re.DOTALL,
)
_STRING_PART = re.compile(_STRING, re.DOTALL)
_QUOTE = ord('"')
_OPEN, _CLOSE, _DIGITS = frozenset(b"[{"), frozenset(b"]}"), frozenset(b"0123456789")


type Raw = bytes | bytearray | memoryview


class JsonLimitError(ValueError):
    """The JSON text passes a limit of ``loads_bounded``."""


def _tokens(raw: Raw) -> Iterator[tuple[int, int]]:
    """The start and the end of each token of a UTF-8 JSON text. Other
    threads run between two parts of a long string."""
    size, pos = len(raw), 0
    while pos < size:
        for match in _TOKEN.finditer(raw, pos):
            start, end = match.span(1)
            if start < 0:
                continue
            if raw[start] != _QUOTE or match[2] or end == size:
                yield start, end
                continue
            pos = end
            while (part := _STRING_PART.match(raw, pos)) and part.end() > pos:
                pos = part.end()
                if part.lastindex:
                    break
            yield start, pos
            break  # search again after the string
        else:
            return


def count_values(
    raw: Raw, max_values: int = MAX_VALUES, max_depth: int = MAX_DEPTH
) -> int:
    """The count of the values and the keys of a UTF-8 JSON text. Raise
    ``JsonLimitError`` at the first limit. It makes no object for a value,
    and other threads run between two values."""
    count = depth = 0
    for start, end in _tokens(raw):
        first = raw[start]
        if first in _CLOSE:
            depth -= 1
            if depth < 0:
                msg = "a bracket closes nothing"
                raise JsonLimitError(msg)
            continue
        if first in _OPEN:
            depth += 1
            if depth > max_depth:
                msg = f"the JSON is more than {max_depth} levels deep"
                raise JsonLimitError(msg)
        elif first in _DIGITS and end - start > MAX_NUMBER:
            msg = f"a number has more than {MAX_NUMBER} characters"
            raise JsonLimitError(msg)
        count += 1
        if count > max_values:
            msg = f"the JSON has more than {max_values} values"
            raise JsonLimitError(msg)
    return count


def longest_item(raw: bytes) -> int:
    """The bytes of the longest item of a JSON array. Call ``count_values``
    first: it limits the work. Like the count, it makes no object for a
    value."""
    longest = depth = item = 0
    for start, end in _tokens(raw):
        first = raw[start]
        if first in _CLOSE:
            depth -= 1
        elif depth == 1:
            item = start
        if first in _OPEN:
            depth += 1
        if depth == 1:
            longest = max(longest, end - item)
    return longest


def refuse_constant(token: str) -> Any:
    """``parse_constant`` of ``json.loads``: ``NaN`` and the infinities are
    not JSON."""
    msg = f"{token} is not JSON"
    raise ValueError(msg)


def finite_float(token: str) -> float:
    """``parse_float`` of ``json.loads``: a number that is too large for a
    float is not an infinity."""
    number = float(token)
    if not math.isfinite(number):
        msg = f"the number {token[:40]} is too large"
        raise ValueError(msg)
    return number


def loads_strict(raw: str | bytes) -> Any:
    """``json.loads`` that raises ``ValueError`` for each number that is not
    finite."""
    return json.loads(raw, parse_constant=refuse_constant, parse_float=finite_float)


def loads_counted(
    raw: Raw,
    max_values: int = MAX_VALUES,
    parse_constant: Callable[[str], Any] | None = refuse_constant,
) -> tuple[Any, int]:
    """The value of a JSON text of an agent, and its count of values. Raise
    ``ValueError`` when it is not UTF-8 JSON, or ``JsonLimitError`` when it
    passes a limit. Run it in a worker thread for a large text."""
    count = count_values(raw, max_values)
    # ``json.loads`` of bytes also reads UTF-16, and the count does not. It
    # permits a byte order mark of UTF-8, and so does this function.
    text = str(raw, "utf-8-sig")
    return json.loads(text, parse_constant=parse_constant), count


def loads_bounded(raw: bytes) -> Any:
    """``loads_counted`` without the count."""
    return loads_counted(raw)[0]


# The bytes of UTF-8 text that grow in ASCII JSON, and the growth of each.
# DEL is 1 byte and becomes 6. The first byte of a character gives its size:
# 2 and 3 bytes become 6 (one escape), and 4 bytes become 12 (two escapes).
_GROWTH = (
    (b"\x7f", 5),
    (bytes(range(0xC0, 0xE0)), 4),
    (bytes(range(0xE0, 0xF0)), 3),
    (bytes(range(0xF0, 0xF8)), 8),
)
# The most growth of one value outside its text: the space after a comma or a
# colon, and a number such as ``1e15``, which becomes ``1000000000000000.0``.
_VALUE_GROWTH = 16


def dump_size(size: int, count: int) -> int:
    """The most bytes of ``encode(dumps(value, ensure_ascii=False))`` for a
    JSON text of ``size`` bytes with ``count`` values. A character never grows:
    the dump escapes only characters that have an escape in each JSON text."""
    return size + count * _VALUE_GROWTH


def ascii_size(data: bytes) -> int:
    """The size of the UTF-8 JSON text ``data`` after a dump in ASCII."""
    return len(data) + sum(
        growth * (len(data) - len(data.translate(None, characters)))
        for characters, growth in _GROWTH
    )


def encode(text: str) -> bytes:
    """The UTF-8 bytes of a JSON text. UTF-8 has no lone surrogate, so it
    becomes its JSON escape: a backslash, ``u`` and 4 hexadecimal digits."""
    return text.encode("utf-8", "backslashreplace")


def dumps(value: Any, **kwargs: Any) -> str:
    """``json.dumps`` with ``allow_nan=False``. Each non-finite float
    becomes ``null``."""
    try:
        return json.dumps(value, allow_nan=False, **kwargs)
    except ValueError:
        return json.dumps(finite(value), allow_nan=False, **kwargs)


# ``dumps_large`` gives at most this many items of a list to the encoder at
# once, and looks for lists and maps to split down to this depth.
_LARGE_PART = 20
_LARGE_DEPTH = 3


def dumps_large(value: Any) -> str:
    """The same text as ``dumps``, for a value of some MB. Call it in a thread.

    One ``json.dumps`` call holds the interpreter lock to its end, also in a
    thread: the event loop then stops. This function gives the encoder small
    parts, so another thread can run between two of them (TASK-188).
    """
    out: list[str] = []
    _large_parts(value, out, _LARGE_DEPTH)
    return "".join(out)


def _large_parts(value: Any, out: list[str], depth: int) -> None:
    lead = ""
    if depth and isinstance(value, dict) and all(isinstance(k, str) for k in value):
        out.append("{")
        for key, item in value.items():
            out.append(f"{lead}{dumps(key)}: ")
            _large_parts(item, out, depth - 1)
            lead = ", "
        out.append("}")
    elif depth and isinstance(value, list):
        out.append("[")
        for nested, items in itertools.groupby(value, lambda i: isinstance(i, list)):
            for part in itertools.batched(
                items, 1 if nested else _LARGE_PART, strict=False
            ):
                out.append(lead)
                if nested:
                    _large_parts(part[0], out, depth - 1)
                else:
                    out.append(dumps(part)[1:-1])
                lead = ", "
        out.append("]")
    else:
        out.append(dumps(value))


def has_non_finite(value: Any) -> bool:
    """True when ``value`` holds a float that is ``NaN``, ``Infinity`` or
    ``-Infinity``, at any depth of its maps, lists and tuples."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, Mapping):
        return any(has_non_finite(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(has_non_finite(item) for item in value)
    return False


def finite(value: Any) -> Any:
    """A copy of ``value`` with each non-finite float replaced by ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [finite(item) for item in value]
    return value
