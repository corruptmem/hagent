"""``hagent-remote``, the command-line program for a computer outside hagent.

``GET /hagent-remote`` gives the program (``hagent_remote.py``) as plain text. The
route needs no session: a person gets the file with ``curl``, and it holds no
secret. The app never imports the program. It runs with the Python of the other
computer, 3.9 or newer (``docs/hagent-remote.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final

from aiohttp import web

REMOTE_PATH: Final = "/hagent-remote"
PROGRAM: Final = Path(__file__).with_name("hagent_remote.py")


def remote_routes(check: Callable[[], object]) -> list[web.RouteDef]:
    """The route. ``check`` raises ``ApiError`` when the login is off."""

    async def handle(_request: web.Request) -> web.FileResponse:
        check()
        return web.FileResponse(
            PROGRAM,
            headers={
                "Content-Type": "text/plain; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return [web.get(REMOTE_PATH, handle)]
