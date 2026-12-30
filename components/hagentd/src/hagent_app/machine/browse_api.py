"""The management API of the files of a machine (TASK-210.14).

- ``GET /api/agents/<id>/machine/fs?path=<token>``: a directory with its
  entries, or a file with its text.
- ``GET /api/agents/<id>/machine/fs/download?path=<token>``: the bytes of a
  file as a download.

With ``version=<id>``, both read a version of the machine (TASK-293.18), also
when the machine does not run.

Only the management API has these routes: the channel of the agent has none.
``browse.py`` reads the files and has the limits.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine.browse import BrowseError, content_disposition
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.browse import MachineFiles

# How often the app looks if the browser of a request is still there.
WATCH_SECONDS = 0.25
BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/fs"
STATUS = {
    "bad_request": 400,
    "no_access": 403,
    "kernel_files": 403,
    "not_found": 404,
    "machine_not_running": 409,
    "not_a_file": 409,
    "place_lost": 409,
    "no_size": 409,
    "too_large": 413,
    "busy": 429,
    "read_failed": 502,
    "version_unavailable": 503,
    "timeout": 504,
}
# A file can hold a key: no cache keeps it, and no page of another origin
# (the sandbox origins of the machines) can load it.
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class BrowseApi:
    """The routes. ``parts`` gives the running parts of the machine harness,
    or ``None`` while it does not run."""

    def __init__(
        self, parts: Callable[[], tuple[AgentReader, MachineFiles] | None]
    ) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(BASE, self._view),
            web.get(f"{BASE}/download", self._download),
        ]

    async def _agent(self, request: web.Request) -> tuple[str, MachineFiles]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        reader, files = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        return agent.id, files

    async def _view(self, request: web.Request) -> web.Response:
        agent_id, files = await self._agent(request)
        try:
            async with watched(request):
                with _errors():
                    found = await files.view(
                        agent_id,
                        request.query.get("path"),
                        request.query.get("version"),
                    )
        except TimeoutError as err:
            raise ApiError(504, "timeout", "the browser went away") from err
        return json_response(found, headers=HEADERS)

    async def _download(self, request: web.Request) -> web.StreamResponse:
        agent_id, files = await self._agent(request)
        token = request.query.get("path")
        if token is None:
            raise ApiError(400, "bad_request", "path is missing")
        version = request.query.get("version")
        response: web.StreamResponse | None = None

        def sent() -> int:
            if response is None or not response.prepared:
                return 0
            return response.body_length

        try:
            async with watched(request, files.stall_seconds, sent):
                with _errors():
                    async with files.download(agent_id, token, version) as found:
                        response = web.StreamResponse(
                            headers={
                                **HEADERS,
                                "Content-Type": "application/octet-stream",
                                "Content-Disposition": content_disposition(found.path),
                                "Content-Security-Policy": "sandbox",
                            }
                        )
                        response.content_length = found.size
                        await response.prepare(request)
                        async for chunk in found.chunks:
                            await response.write(chunk)
                await response.write_eof()
        except (ApiError, TimeoutError, ConnectionError) as err:
            if response is None or not response.prepared:
                if isinstance(err, ApiError):
                    raise
                raise ApiError(504, "timeout", "the browser went away") from err
            # The head of the answer is out. A closed connection before the
            # full length shows the browser that the download failed.
            if request.transport is not None:
                request.transport.abort()
        return response


@asynccontextmanager
async def watched(
    request: web.Request,
    stall: float | None = None,
    sent: Callable[[], int] = lambda: 0,
) -> AsyncIterator[None]:
    """End the block when the browser goes away: the server does not cancel
    the request then. With ``stall``, also end it when the browser takes no
    byte for this time. ``sent`` is the number of bytes that the app wrote."""
    loop = asyncio.get_running_loop()
    last, since = (-1, -1), loop.time()
    timer: asyncio.TimerHandle | None = None

    def look() -> None:
        nonlocal last, since, timer
        transport, now = request.transport, loop.time()
        if transport is None or transport.is_closing():
            scope.reschedule(now)
            return
        # A slow browser takes a part of the buffer between two writes.
        state = (sent(), transport.get_write_buffer_size())
        if state != last:
            last, since = state, now
        elif stall is not None and now - since >= stall:
            scope.reschedule(now)
            return
        timer = loop.call_later(WATCH_SECONDS, look)

    async with asyncio.timeout(None) as scope:
        look()
        try:
            yield
        finally:
            if timer is not None:
                timer.cancel()


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except BrowseError as err:
        raise ApiError(
            STATUS.get(err.code, 502), err.code, err.message, err.details
        ) from err
    except (IncusError, MachineError) as err:
        raise ApiError(
            502, "incus_error", "Incus could not open the files of the machine"
        ) from err
