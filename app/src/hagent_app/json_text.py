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

import json
import math
import re
from collections.abc import Mapping
from typing import Any

# The limits of one JSON text of an agent. One value needs about 100 bytes of
# memory, so a text in the limits needs about 100 MiB beside its strings.
MAX_VALUES = 1_000_000
MAX_DEPTH = 100
# The longest number: ``int`` needs quadratic time for its digits.
MAX_NUMBER = 400

# A string, a bracket, a number, or a literal such as ``true``. The text is
# UTF-8, so no byte of another character has the value of one of them.
_TOKEN = re.compile(
    rb'"(?:[^"\\]++|\\.)*+"?|[\[\]{}]|[0-9][0-9.eE+-]*+|[A-Za-z]++', re.DOTALL
)
_OPEN, _CLOSE, _DIGITS = frozenset(b"[{"), frozenset(b"]}"), frozenset(b"0123456789")


class JsonLimitError(ValueError):
    """The JSON text passes a limit of ``loads_bounded``."""


def count_values(
    raw: bytes, max_values: int = MAX_VALUES, max_depth: int = MAX_DEPTH
) -> int:
    """The count of the values and the keys of a UTF-8 JSON text. Raise
    ``JsonLimitError`` at the first limit. It makes no object for a value,
    and other threads run between two values."""
    count = depth = 0
    for match in _TOKEN.finditer(raw):
        first = raw[match.start()]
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
        elif first in _DIGITS and match.end() - match.start() > MAX_NUMBER:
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
    longest = depth = start = 0
    for match in _TOKEN.finditer(raw):
        first = raw[match.start()]
        if first in _CLOSE:
            depth -= 1
        elif depth == 1:
            start = match.start()
        if first in _OPEN:
            depth += 1
        if depth == 1:
            longest = max(longest, match.end() - start)
    return longest


def refuse_constant(token: str) -> Any:
    """``parse_constant`` of ``json.loads``: ``NaN`` and the infinities are
    not JSON."""
    msg = f"{token} is not JSON"
    raise ValueError(msg)


def loads_bounded(raw: bytes) -> Any:
    """The value of a JSON text of an agent. Raise ``ValueError`` when it is
    not UTF-8 JSON, or ``JsonLimitError`` when it passes a limit. Run it in a
    worker thread for a large text."""
    # ``json.loads`` of bytes also reads UTF-16, and the count does not. It
    # permits a byte order mark of UTF-8, and so does this function.
    text = raw.decode("utf-8-sig")
    count_values(raw)
    return json.loads(text, parse_constant=refuse_constant)


def dumps(value: Any, **kwargs: Any) -> str:
    """``json.dumps`` with ``allow_nan=False``. Each non-finite float
    becomes ``null``."""
    try:
        return json.dumps(value, allow_nan=False, **kwargs)
    except ValueError:
        return json.dumps(finite(value), allow_nan=False, **kwargs)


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
