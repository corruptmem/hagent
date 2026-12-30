"""Checks of the fields of an object value (TASK-272)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any


class FieldError(ValueError):
    """A field of a value or of a patch is not valid."""


def is_text(value: Any) -> bool:
    """True for a text that UTF-8 can hold. JSON can carry a **lone surrogate**, half
    of a character such as ``\\ud800``. HA cannot send it to a browser, and its date
    parser crashes on it."""
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def shown(value: Any) -> str:
    """``value`` as a short text for an error message."""
    return str(value)[:300].encode("utf-8", "backslashreplace").decode()


def number(name: str, value: Any, low: float, high: float) -> float | int:
    """A finite number from ``low`` to ``high``, whole when it can be."""
    if not isinstance(value, bool) and isinstance(value, int | float):
        try:
            found = float(value)
        except OverflowError:
            found = math.inf
        if math.isfinite(found) and low <= found <= high:
            return int(found) if found.is_integer() else found
    msg = f"{name} must be a number from {low:g} to {high:g}"
    raise FieldError(msg)


def whole(name: str, value: Any, low: float, high: float) -> int:
    """A whole number from ``low`` to ``high``."""
    found = number(name, value, low, high)
    if not isinstance(found, int):
        msg = f"{name} must be a whole number"
        raise FieldError(msg)
    return found


def flag(name: str, value: Any) -> bool:
    """A boolean."""
    if not isinstance(value, bool):
        msg = f"{name} must be true or false"
        raise FieldError(msg)
    return value


def one_of(name: str, value: Any, options: Sequence[str]) -> str:
    """One of ``options``."""
    if not isinstance(value, str) or value not in options:
        msg = f"{name} must be one of: {', '.join(options)}"
        raise FieldError(msg)
    return value


def patch(value: Any, known: Sequence[str]) -> dict[str, Any]:
    """The patch ``value``: an object with one or more ``known`` fields."""
    if not isinstance(value, dict) or not value:
        msg = f"the value is an object with one or more of: {', '.join(known)}"
        raise FieldError(msg)
    unknown = sorted(shown(k) for k in value if k not in known)
    if unknown:
        msg = f"cannot set {', '.join(unknown)}; the fields are: {', '.join(known)}"
        raise FieldError(msg)
    return value
