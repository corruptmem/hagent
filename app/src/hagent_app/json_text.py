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
from typing import Any


def dumps(value: Any, **kwargs: Any) -> str:
    """``json.dumps`` with ``allow_nan=False``. Each non-finite float
    becomes ``null``."""
    try:
        return json.dumps(value, allow_nan=False, **kwargs)
    except ValueError:
        return json.dumps(finite(value), allow_nan=False, **kwargs)


def finite(value: Any) -> Any:
    """A copy of ``value`` with each non-finite float replaced by ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [finite(item) for item in value]
    return value
