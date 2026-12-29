"""The management API of the versions of a machine agent (design-machine
section 11, TASK-210.7).

- ``GET /api/agents/<id>/machine/versions``: the versions, the disk use
  and the version at ``/mnt/broken``.
- ``POST /api/agents/<id>/machine/versions/<version>/revert``: the
  operator revert, with ``{"mount_broken": true}`` as an option.
- ``DELETE /api/agents/<id>/machine/versions/<version>``: remove a
  version.
- ``DELETE /api/agents/<id>/machine/broken``: take ``/mnt/broken`` away.
- ``GET /api/agents/<id>/machine/versions/<version>/export``: a gzip tar
  of the version without the backup exclusions of the agent. The app
  reads the snapshot path on the host, so the app container needs the
  snapshot directory of the pool (``deploy/machine/README.md``).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.export import write_export
from hagent_app.machine.incus import IncusError
from hagent_app.machine.versions import VersionError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.versions import MachineVersions

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
VERSION = BASE + "/versions/{version:[a-z0-9-]{1,64}}"
STATUS = {
    "bad_request": 400,
    "not_found": 404,
    "old_layout": 409,
    "unsupported_layout": 409,
    "too_large": 413,
    "rate_limited": 429,
}
# Bytes in flight between the export thread and the response.
_CHUNKS = 16


class VersionApi:
    """The version routes. ``parts`` gives the running parts of the machine
    harness, or ``None`` while it does not run."""

    def __init__(
        self, parts: Callable[[], tuple[AgentReader, MachineVersions] | None]
    ) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(f"{BASE}/versions", self._list),
            web.post(f"{VERSION}/revert", self._revert),
            web.delete(VERSION, self._delete),
            web.get(f"{VERSION}/export", self._export),
            web.delete(f"{BASE}/broken", self._unmount),
        ]

    async def _agent(self, request: web.Request) -> tuple[str, MachineVersions]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        reader, versions = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "no machine agent with this ID")
        return agent.id, versions

    async def _list(self, request: web.Request) -> web.Response:
        agent_id, versions = await self._agent(request)
        with _errors():
            found = await versions.listing(agent_id)
        return json_response(found.to_json())

    async def _revert(self, request: web.Request) -> web.Response:
        agent_id, versions = await self._agent(request)
        body: Any = await read_json(request) if request.can_read_body else {}
        if not isinstance(body, dict) or set(body) - {"mount_broken"}:
            raise ApiError(
                400, "bad_request", 'the body must be {"mount_broken": true|false}'
            )
        mount = body.get("mount_broken", False)
        if not isinstance(mount, bool):
            raise ApiError(400, "bad_request", "mount_broken must be true or false")
        with _errors():
            result = await versions.revert(
                agent_id, request.match_info["version"], mount_broken=mount
            )
        return json_response(
            {
                "version": result.version,
                "broken_version": result.broken,
                "broken_mounted": result.mounted,
                "started": result.started,
            }
        )

    async def _delete(self, request: web.Request) -> web.Response:
        agent_id, versions = await self._agent(request)
        with _errors():
            await versions.delete(agent_id, request.match_info["version"])
        return web.Response(status=204)

    async def _unmount(self, request: web.Request) -> web.Response:
        agent_id, versions = await self._agent(request)
        with _errors():
            found = await versions.unmount(agent_id)
        if not found:
            raise ApiError(404, "not_found", "no version is at /mnt/broken")
        return web.Response(status=204)

    async def _export(self, request: web.Request) -> web.StreamResponse:
        agent_id, versions = await self._agent(request)
        version = request.match_info["version"]
        with _errors():
            if not await versions.has(agent_id, version):
                raise VersionError("not_found", "no version with this ID")
            root = Path(versions.snapshot_root(agent_id, version))
            patterns = await versions.exclude(agent_id)
        if not await asyncio.to_thread(root.is_dir):
            raise ApiError(
                503,
                "export_unavailable",
                "the app cannot read the snapshots of the pool; "
                "see deploy/machine/README.md",
            )
        response = web.StreamResponse(
            headers={
                "Content-Type": "application/gzip",
                "Content-Disposition": (
                    f'attachment; filename="{agent_id}-{version}.tar.gz"'
                ),
            }
        )
        await response.prepare(request)
        await _stream(root, patterns, response)
        await response.write_eof()
        return response


class _QueueWriter:
    """A file object for the export thread: each write waits for room in
    the queue of the response."""

    def __init__(
        self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[bytes | None]
    ) -> None:
        self._loop = loop
        self._queue = queue

    def write(self, data: bytes) -> int:
        if data:
            asyncio.run_coroutine_threadsafe(
                self._queue.put(bytes(data)), self._loop
            ).result()
        return len(data)

    def flush(self) -> None:
        return None


async def _stream(
    root: Path, patterns: list[str], response: web.StreamResponse
) -> None:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_CHUNKS)
    writer = _QueueWriter(loop, queue)

    def run() -> None:
        try:
            # ty: _QueueWriter has the methods that write_export calls, not all of IO[bytes].
            write_export(root, patterns, writer)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        finally:
            asyncio.run_coroutine_threadsafe(queue.put(None), loop).result()

    task = asyncio.create_task(asyncio.to_thread(run))
    try:
        while (chunk := await queue.get()) is not None:
            await response.write(chunk)
    except ConnectionError, aiohttp.ClientError:
        # The browser went away: drain the queue so that the thread ends.
        while not task.done():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(queue.get(), 1)
        raise
    await task


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except VersionError as err:
        raise ApiError(STATUS.get(err.code, 400), err.code, err.message) from err
    except IncusError as err:
        raise ApiError(502, "incus_error", err.message) from err
