"""The channel routes of the proposals (design-machine section 21.10, TASK-274.4).

A connected program proposes a change to a repository of the agent. The agent
reads its own proposals, gets their commits as a git bundle, and can decline one.
To take one, the agent merges it in its own repository. ``outside/proposals.py``
holds the service.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import IO, Any, Protocol

from aiohttp import web

from hagent_app.common.threads import run_to_end
from hagent_app.http.errors import json_response
from hagent_app.machine.bodies import read_json

_ONE = "/proposals/{id}"
_CHUNK = 256 * 1024
# The bundles that one agent gets at a time.
MAX_BUNDLES = 2


class Shown(Protocol):
    def for_agent(self) -> dict[str, Any]: ...


class AgentProposals(Protocol):
    """The part of ``Proposals`` for an agent. A refusal has ``code`` and
    ``message``."""

    async def of_agent(self, agent_id: str, state: str) -> list[dict[str, Any]]: ...

    async def get(self, agent_id: str, proposal_id: str) -> Shown: ...

    async def decline(self, agent_id: str, proposal_id: str, body: object) -> Shown: ...

    async def bundle(self, agent_id: str, proposal_id: str) -> Path: ...

    @property
    def refusal(self) -> type[Exception]: ...


class ProposalRoutes:
    """``/proposals...`` of one channel. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        proposals: AgentProposals,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._proposals = proposals
        self._error = error
        self._agent_of = agent_of
        self._bundles = 0

    def add(self, app: web.Application) -> None:
        app.router.add_get("/proposals", self._guard(self._list))
        app.router.add_get(_ONE, self._guard(self._get))
        app.router.add_get(_ONE + "/bundle", self._guard(self._bundle))
        app.router.add_post(_ONE + "/decline", self._guard(self._decline))

    def _guard(
        self, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def guarded(request: web.Request) -> web.StreamResponse:
            try:
                return await handler(request)
            except self._proposals.refusal as err:
                found: Any = err
                return self._error(found.code, found.message)

        return guarded

    async def _list(self, request: web.Request) -> web.Response:
        found = await self._proposals.of_agent(
            self._agent_of(request), request.query.get("state", "open")
        )
        return json_response({"proposals": found})

    async def _get(self, request: web.Request) -> web.Response:
        found = await self._proposals.get(
            self._agent_of(request), request.match_info["id"]
        )
        return json_response(found.for_agent())

    async def _decline(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        found = await self._proposals.decline(
            self._agent_of(request), request.match_info["id"], body
        )
        return json_response(found.for_agent())

    async def _bundle(self, request: web.Request) -> web.StreamResponse:
        if self._bundles >= MAX_BUNDLES:
            return self._error(
                "rate_limited", "too many bundles at a time", retry_after=5
            )
        self._bundles += 1
        try:
            path = await self._proposals.bundle(
                self._agent_of(request), request.match_info["id"]
            )
            file, size = await run_to_end(_take, path)
            try:
                return await _send(request, file, size)
            finally:
                await run_to_end(file.close)
        finally:
            self._bundles -= 1


def _take(path: Path) -> tuple[IO[bytes], int]:
    """Open the file and remove its name: it goes with the handle."""
    file = path.open("rb")
    path.unlink()
    file.seek(0, 2)
    size = file.tell()
    file.seek(0)
    return file, size


async def _send(request: web.Request, file: IO[bytes], size: int) -> web.StreamResponse:
    response = web.StreamResponse(
        headers={
            "Content-Type": "application/x-git-bundle",
            "Cache-Control": "no-store",
        }
    )
    response.content_length = size
    await response.prepare(request)
    while chunk := await asyncio.to_thread(file.read, _CHUNK):
        await response.write(chunk)
    await response.write_eof()
    return response
