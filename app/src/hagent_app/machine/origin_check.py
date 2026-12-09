"""The Origin check of the management API (design-machine section 9,
TASK-210.5).

The sandbox origins of the machine agents are on the same host as the UI,
on other ports. A page on a sandbox origin must never call the management
API. So, while the machine harness runs:

- the API refuses each request with an ``Origin`` header that is not the
  origin of the UI (the scheme and the ``Host`` of the request);
- a request that can change data (not GET, HEAD or OPTIONS) must have an
  ``Origin`` header or the header ``X-Hagent-UI: 1``. A browser sends
  ``Origin`` with each such request, and a page of another origin cannot
  set ``X-Hagent-UI`` without a CORS preflight, which the API refuses.

The check does not apply while the machine harness does not run: then no
sandbox origin exists. An HA app install is such an install; there,
Ingress and the HA login protect the API.
"""

from __future__ import annotations

from collections.abc import Callable

from aiohttp import web
from aiohttp.typedefs import Handler, Middleware

from hagent_app.http.errors import ApiError

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
UI_HEADER = "X-Hagent-UI"


def origin_middleware(active: Callable[[], bool]) -> Middleware:
    """The middleware. ``active`` tells if the machine harness runs."""

    @web.middleware
    async def check(request: web.Request, handler: Handler) -> web.StreamResponse:
        if active() and request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            if origin is not None and origin != f"{request.scheme}://{request.host}":
                msg = "the request comes from another origin"
                raise ApiError(403, "foreign_origin", msg)
            if (
                origin is None
                and request.method not in SAFE_METHODS
                and request.headers.get(UI_HEADER) != "1"
            ):
                msg = f"a change needs an Origin header or {UI_HEADER}: 1"
                raise ApiError(403, "origin_required", msg)
        return await handler(request)

    return check
