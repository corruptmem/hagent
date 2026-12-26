"""Checks of the values and options that a snapshot of the app holds.

The integration does not trust the app: a bad value must not raise from a
state write, and it must not stop another entity. Each function here gives
``None`` for a value that HA could not show. No function raises, and no
function writes a value to the log.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime, time
from typing import Any

from homeassistant.util import dt as dt_util
from yarl import URL

# The limits of docs/link.md.
MAX_SHORT_TEXT = 255
MAX_URL_CHARS = 500
MAX_PATTERN_CHARS = 100
# The most quantifiers of a pattern with more than one possible count. Each
# one multiplies the time of a failed match by the length of the text.
MAX_VARIABLE_QUANTIFIERS = 2
# The highest count of a quantifier: the longest text of HA.
MAX_REPEAT = 255
# An integer above it goes to HA as a float, so that its text stays short.
MAX_INT = 2**63

# A surrogate escape in a JSON text. Python reads a lone surrogate, but HA
# cannot encode it, so one such text would break the messages of HA.
_SURROGATE = re.compile(r"\\u[dD][89a-fA-F]")


def decode_json(text: str) -> Any:
    """The JSON value of ``text``, with only values that HA can encode: NaN
    and the infinite constants become ``None``, and a lone surrogate becomes
    a question mark. Raise ``ValueError`` for a text that is not JSON."""
    try:
        value = json.loads(text, parse_constant=lambda _name: None)
        if _SURROGATE.search(text):
            clean = json.dumps(value, ensure_ascii=False).encode("utf-8", "replace")
            value = json.loads(clean, parse_constant=lambda _name: None)
    except RecursionError as err:
        msg = "the JSON text has too many levels"
        raise ValueError(msg) from err
    return value


def number(value: Any) -> int | float | None:
    """A finite number, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, int) and abs(value) < MAX_INT:
        return value
    try:
        found = float(value)
    except OverflowError:
        return None
    return found if math.isfinite(found) else None


def whole(value: Any, low: int, high: int) -> int | None:
    """An integer from ``low`` to ``high``, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def text(value: Any, limit: int = MAX_SHORT_TEXT) -> str | None:
    """A text that is not empty and not too long, or ``None``."""
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def texts(value: Any) -> list[str]:
    """The texts of a list, each one once. Empty for another value."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v for v in value if isinstance(v, str) and v))


def parse_date(value: Any) -> date | None:
    """The date of a text ``YYYY-MM-DD``."""
    if not isinstance(value, str) or len(value) != len("2026-01-01"):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def parse_time(value: Any) -> time | None:
    """The time of day of a text ``HH:MM:SS``."""
    if not isinstance(value, str):
        return None
    try:
        found = time.fromisoformat(value)
    except ValueError:
        return None
    return None if found.tzinfo is not None else found


def parse_datetime(value: Any) -> datetime | None:
    """The time in UTC of an ISO 8601 text with an offset.

    The parser of HA is C code that ends the process for a text with a lone
    surrogate, so only an ASCII text goes to it.
    """
    if not isinstance(value, str) or not value.isascii():
        return None
    try:
        found = dt_util.parse_datetime(value)
        if found is None or found.tzinfo is None:
            return None
        return found.astimezone(UTC)
    except ValueError, OverflowError:
        return None


def web_url(value: Any) -> str | None:
    """A URL that HA accepts as the page of a device: http or https, with a
    host, and with no user name and no password. HA raises for another URL,
    and that would end the link."""
    found = text(value, MAX_URL_CHARS)
    if found is None:
        return None
    try:
        url = URL(found)
        ok = (
            url.scheme in {"http", "https"}
            and bool(url.host)
            and url.user is None
            and url.password is None
        )
    except ValueError:
        return None
    return found if ok else None


# One item of a pattern: an escape, a character class, a dot or a literal.
_ESCAPE = r"\\[dws!-/:-@\[-`{-~]"
_CLASS_CHAR = rf"(?:{_ESCAPE}|[^\[\]\\])"
_ITEM = re.compile(rf"{_ESCAPE}|\[\^?{_CLASS_CHAR}+\]|\.|[^\\\[\](){{}}|?*+^$.]")
_QUANTIFIER = re.compile(r"[?*+]|\{(\d{1,3})(?:,(\d{1,3}))?\}")
# Python warns about these in a character class: they can get a new meaning.
_SET_OPERATION = re.compile(r"--|&&|\|\||~~")


def safe_pattern(value: Any) -> str | None:
    """The pattern of a text input, or ``None`` for one that is not in the
    restricted grammar of docs/link.md.

    HA matches the pattern in its event loop, so a pattern that takes long
    would stop HA. The grammar has no group and at most two quantifiers with
    more than one possible count, which bounds the time.
    """
    pattern = text(value, MAX_PATTERN_CHARS)
    if pattern is None:
        return None
    position = variable = 0
    while position < len(pattern):
        item = _ITEM.match(pattern, position)
        if item is None or (item[0][0] == "[" and _SET_OPERATION.search(item[0])):
            return None
        position = item.end()
        count = _QUANTIFIER.match(pattern, position)
        if count is not None:
            position = count.end()
            low, high = count.groups()
            if low is not None and not 1 <= int(high or low) <= MAX_REPEAT:
                return None
            variable += low is None or (high is not None and high != low)
    if variable > MAX_VARIABLE_QUANTIFIERS:
        return None
    try:
        re.compile(pattern)
    except re.error, OverflowError:
        return None
    return pattern
