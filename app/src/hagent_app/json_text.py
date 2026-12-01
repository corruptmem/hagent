"""JSON text that is always valid JSON (RFC 8259).

``json.dumps`` writes ``NaN``, ``Infinity`` and ``-Infinity`` by default.
These are not JSON: ``JSON.parse`` in the UI fails on them, and one bad
value then hides a full page of rows. ``dumps`` writes each non-finite
float as ``null``. The channel of a code worker refuses such numbers
(``code.channel``); this module is the second line for each store and API
that writes data of an agent.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any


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
