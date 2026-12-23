"""The model fields of a chat message, which no message can use now.

A message to an agent of a removed harness could choose the model of its
turn. A machine agent declares its choices as options
(``machine/options.py``). So a body with a model field is an error, not a
field that the app ignores.
"""

from __future__ import annotations

from typing import Any

from hagent_app.http.errors import ApiError

_FIELDS = ("model", "reasoning_effort")


def refuse_model_choice(body: dict[str, Any]) -> None:
    """Raise ``bad_request`` for a body that chooses a model."""
    if any(body.get(name) is not None for name in _FIELDS):
        raise ApiError(
            400,
            "bad_request",
            "a machine agent takes no model or reasoning_effort: use options",
        )
