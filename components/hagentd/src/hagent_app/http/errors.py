"""JSON errors for the HTTP API.

Every error response has this body::

    {"error": {"code": "<stable code>", "message": "<text>", "details": ...}}

A handler raises ``ApiError``. The error middleware of ``HttpServer``
converts it, and every ``web.HTTPException``, to this format.

JSON has no ``NaN``, ``Infinity`` or ``-Infinity`` (task-67). ``read_json``
refuses a body with these tokens, and a number that is too large for a
float. ``json_response`` writes each non-finite number as ``null``. Every
route uses ``json_response``, not ``web.json_response``: a test checks this.
"""

from __future__ import annotations

import json
import math
from typing import Any

from aiohttp import web

from hagent_app import json_text


class ApiError(Exception):
    """An error that the API returns with an HTTP status."""

    def __init__(
        self, status: int, code: str, message: str, details: Any = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def error_response(
    status: int, code: str, message: str, details: Any = None
) -> web.Response:
    """A JSON error response."""
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return json_response({"error": body}, status=status)


def json_response(*args: Any, **kwargs: Any) -> web.Response:
    """``web.json_response`` with ``json_text.dumps``: the body is always
    JSON. Each non-finite number becomes ``null``. A caller that gives
    ``text`` gives JSON text that it made with ``json_text.dumps``."""
    return web.json_response(*args, dumps=json_text.dumps, **kwargs)


class _NonFiniteError(ValueError):
    pass


def _no_constant(token: str) -> Any:
    msg = f"{token} is not a JSON number"
    raise _NonFiniteError(msg)


def _finite(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        msg = f"the number {token[:40]} is too large"
        raise _NonFiniteError(msg)
    return number


async def read_json(request: web.Request) -> Any:
    """The parsed JSON body. Raise ``ApiError`` 400 if it is not JSON.

    The tokens ``NaN``, ``Infinity`` and ``-Infinity`` are not JSON, so a
    body with them fails too. So does a number that Python reads as an
    infinity, for example ``1e999``.
    """
    try:
        return json.loads(
            await request.read(), parse_constant=_no_constant, parse_float=_finite
        )
    except (json.JSONDecodeError, UnicodeDecodeError, _NonFiniteError) as err:
        raise ApiError(400, "invalid_json", f"the body is not JSON: {err}") from err
