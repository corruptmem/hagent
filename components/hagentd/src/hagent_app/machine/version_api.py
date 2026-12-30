"""The management API of the versions of a machine agent (design-machine
section 11, TASK-210.7).

- ``GET /api/agents/<id>/machine/versions``: the versions, the disk use
  and the version at ``/mnt/broken``.
- ``POST /api/agents/<id>/machine/versions``: save a version, with
  ``{"label": "..."}`` as an option.
- ``POST /api/agents/<id>/machine/versions/<version>/revert``: the
  operator revert, with ``{"mount_broken": true}`` as an option.
- ``DELETE /api/agents/<id>/machine/versions/<version>``: remove a
  version.
- ``DELETE /api/agents/<id>/machine/broken``: take ``/mnt/broken`` away.
- ``GET /api/agents/<id>/machine/versions/<version>/export``: a gzip tar
  of the version without the backup exclusions of the agent. The app
  reads the snapshot path on the host, so the app container needs the
  snapshot directory of the pool (``deploy/machine/README.md``). The
  export runs as its own process with a byte limit and a time limit
  (``export_process.py``). It ends when the browser goes away.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.browse_api import watched
from hagent_app.machine.export import ExportError
from hagent_app.machine.export_process import export_chunks
from hagent_app.machine.incus import IncusError
from hagent_app.machine.versions import VersionError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.versions import MachineVersions

# The whole export, with the time that the browser takes for it.
EXPORT_SECONDS = 4 * 3600.0

_LOG = logging.getLogger(__name__)

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
VERSION = BASE + "/versions/{version:[a-z0-9-]{1,64}}"
STATUS = {
    "bad_request": 400,
    "not_found": 404,
    "old_layout": 409,
    "in_use": 409,
    "too_large": 413,
    "rate_limited": 429,
    "export_failed": 502,
}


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
            web.post(f"{BASE}/versions", self._save),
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

    async def _save(self, request: web.Request) -> web.Response:
        agent_id, versions = await self._agent(request)
        body: Any = await read_json(request) if request.can_read_body else {}
        label = body.get("label", "") if isinstance(body, dict) else None
        if not isinstance(label, str) or set(body) - {"label"}:
            raise ApiError(400, "bad_request", 'the body must be {"label": "..."}')
        with _errors():
            version = await versions.save_for_operator(agent_id, label)
        return json_response(version.to_json(), status=201)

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

    @contextlib.asynccontextmanager
    async def _source(
        self, request: web.Request, version: str
    ) -> AsyncIterator[tuple[Path, list[str]]]:
        """The root file system of a version on the host, and the backup
        exclusions of the agent. The version stays until the end of the block."""
        agent_id, versions = await self._agent(request)
        async with contextlib.AsyncExitStack() as stack:
            with _errors():
                try:
                    root = await stack.enter_async_context(
                        versions.reading(agent_id, version)
                    )
                except (aiohttp.ClientError, TimeoutError) as err:
                    raise ApiError(502, "incus_error", "Incus did not answer") from err
                patterns = await versions.exclude(agent_id)
            if root is None:
                raise ApiError(
                    503,
                    "export_unavailable",
                    "the app cannot read the snapshots of the pool; "
                    "see deploy/machine/README.md",
                )
            yield root, patterns

    async def _export(self, request: web.Request) -> web.StreamResponse:
        version = request.match_info["version"]
        name = f"{request.match_info['agent_id']}-{version}.tar.gz"
        response = web.StreamResponse(
            headers={
                "Content-Type": "application/gzip",
                "Content-Disposition": f'attachment; filename="{name}"',
            }
        )
        try:
            # The time limit and the watch hold for the whole request, also for
            # the calls before the archive starts.
            async with (
                asyncio.timeout(EXPORT_SECONDS) as limit,
                watched(request),
                self._source(request, version) as (root, patterns),
            ):
                async with contextlib.aclosing(export_chunks(root, patterns)) as chunks:
                    with _errors():
                        async for chunk in chunks:
                            # The first part comes after the check of the size,
                            # so an error before it gets an answer of its own.
                            if not response.prepared:
                                await response.prepare(request)
                            await response.write(chunk)
                await response.write_eof()
        except (ApiError, TimeoutError, ConnectionError) as err:
            if isinstance(err, ApiError):
                error = err
            elif limit.expired():
                msg = f"the export took more than {EXPORT_SECONDS / 3600:.0f} hours"
                error = ApiError(504, "timeout", msg)
            else:
                error = ApiError(504, "timeout", "the browser went away")
            if not response.prepared:
                raise error  # noqa: B904 - it can be err itself
            _LOG.info("the export of version %s stopped: %s", version, error.message)
            # The head of the answer is out. A closed connection before the
            # end of the body shows the browser that the download failed.
            if request.transport is not None:
                request.transport.abort()
        return response


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except (VersionError, ExportError) as err:
        raise ApiError(STATUS.get(err.code, 400), err.code, err.message) from err
    except IncusError as err:
        raise ApiError(502, "incus_error", err.message) from err
