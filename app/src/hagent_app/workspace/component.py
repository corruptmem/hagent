"""The workspaces component: one analysis workspace for each agent.

It owns ``Workspaces`` (``files.py``) and serves the management routes
under ``/api/agents/{agent_id}/workspace`` (``docs/api.md``). It also
removes the folder of an agent when the agent is deleted, and at start it
removes the folders of agents that no longer exist.

The tool executor gets ``handle`` before the app starts. The handle
forwards to the running ``Workspaces``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NoReturn

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.harness.descriptor import Feature, has
from hagent_app.http.errors import ApiError, json_response
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.settings.model import (
    DEFAULT_WORKSPACE_MAX_ENTRIES,
    DEFAULT_WORKSPACE_QUOTA_MB,
)
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.workspace.files import (
    DEFAULT_FOLDER_PAGE,
    DEFAULT_PREVIEW_BYTES,
    DOWNLOAD_CHUNK_BYTES,
    FOLDER_SORTS,
    MAX_FOLDER_PAGE,
    MAX_PREVIEW_BYTES,
    MIB,
    WORKSPACES_DIR,
    AgentWorkspace,
    WorkspaceError,
    Workspaces,
    check_path,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

TOPIC = "workspaces"
DEFAULT_QUOTA_MB = DEFAULT_WORKSPACE_QUOTA_MB
DEFAULT_MAX_ENTRIES = DEFAULT_WORKSPACE_MAX_ENTRIES
_ID = "{agent_id:[a-f0-9]{32}}"
_ERROR_STATUS = {"not_found": 404, "workspace_path": 400, "not_a_file": 400}
_DIGITS = re.compile(r"[0-9]{1,15}")
# Hostile sandbox code can write the files. The download never runs in the
# Ingress origin: the browser saves it and never sniffs or renders it.
_DOWNLOAD_HEADERS = {
    "Content-Type": "application/octet-stream",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cache-Control": "no-store",
}


def _query_int(request: web.Request, key: str, default: int, top: int) -> int:
    raw = request.query.get(key)
    if raw is None:
        return default
    if not _DIGITS.fullmatch(raw) or int(raw) > top:
        raise ApiError(400, "invalid_query", f"{key} must be an integer 0 to {top}")
    return int(raw)


def _query_choice(request: web.Request, key: str, choices: tuple[str, ...]) -> str:
    raw = request.query.get(key, choices[0])
    if raw not in choices:
        raise ApiError(400, "invalid_query", f"{key} must be one of {choices}")
    return raw


def _close_opened(task: asyncio.Task[tuple[int, int]]) -> None:
    """Close the descriptor of an open that nobody waits for any more."""
    if not task.cancelled() and task.exception() is None:
        with contextlib.suppress(OSError):
            os.close(task.result()[0])


async def _open_owned(workspace: AgentWorkspace, path: str) -> tuple[int, int]:
    """Open a file for a download in a worker thread.

    If the request is cancelled while the thread runs, the thread still
    finishes the open. A callback then closes the descriptor, so a cancel
    never leaks it.
    """
    task = asyncio.ensure_future(asyncio.to_thread(workspace.open_for_download, path))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_close_opened)
        raise


def _raise_workspace(err: WorkspaceError) -> NoReturn:
    raise ApiError(_ERROR_STATUS.get(err.code, 400), err.code, err.message) from err


class WorkspacesHandle:
    """The view of the workspaces that the tool executor holds."""

    def __init__(self) -> None:
        self.workspaces: Workspaces | None = None

    def for_agent(self, agent: Any) -> AgentWorkspace:
        """The workspace of an agent snapshot. Raise before start."""
        if self.workspaces is None:
            msg = "the workspace is not available yet"
            raise ToolUnavailableError(msg)
        return self.workspaces.for_agent(agent)


class WorkspacesComponent:
    """Per-agent analysis workspaces (design section 13.5)."""

    name = "workspaces"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        default_quota_mb: Callable[[], int | None] | None = None,
        max_entries: Callable[[], int | None] | None = None,
    ) -> None:
        self._events = events
        self._default_quota_mb = default_quota_mb
        self._max_entries = max_entries
        self.handle = WorkspacesHandle()
        self._reader: AgentReader | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    def default_quota_mb(self) -> int:
        """The ``workspace_quota_mb`` setting, or the built-in default."""
        value = self._default_quota_mb() if self._default_quota_mb else None
        return value if value is not None else DEFAULT_QUOTA_MB

    def max_entries(self) -> int:
        """The ``workspace_max_entries`` setting, or the built-in default."""
        value = self._max_entries() if self._max_entries else None
        return value if value is not None else DEFAULT_MAX_ENTRIES

    @property
    def workspaces(self) -> Workspaces:
        """The running workspaces. Raise before start."""
        if self.handle.workspaces is None:
            raise ApiError(503, "not_ready", "the workspaces are not running")
        return self.handle.workspaces

    async def start(self, ctx: AppContext) -> None:
        """Build the workspaces. Remove the folders of deleted agents and the
        old folders of code agents."""
        workspaces = Workspaces(
            ctx.config.data_dir / WORKSPACES_DIR,
            self.default_quota_mb,
            on_change=self._publish,
            max_entries=self.max_entries,
        )
        self._reader = AgentReader(ctx.db)
        self.handle.workspaces = workspaces
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        agents = await self._reader.list_agents()
        removed = await workspaces.remove_orphans({a.id for a in agents})
        if removed:
            _LOG.info("removed %d workspaces of deleted agents", len(removed))
        # TASK-98: a code agent has no analysis workspace (design-code-first
        # 18). Remove the folder that an earlier version made for it. Only
        # a harness with a repository (the code harness) gets this step:
        # an agent of an unknown kind (a harness that did not register) or
        # of another kind keeps its folder.
        retired = 0
        for agent in agents:
            definition = agent.definition
            if has(definition, Feature.REPOSITORY) and not has(
                definition, Feature.ANALYSIS_WORKSPACE
            ):
                retired += await workspaces.remove_folder(agent.id)
        if retired:
            _LOG.info("removed %d old workspaces of code agents", retired)
        # No write runs yet, so each temporary file is left over from a
        # write that the app could not finish.
        swept = await workspaces.sweep()
        if swept:
            _LOG.info("removed %d left-over temporary workspace files", swept)

    async def stop(self) -> None:
        """Stop listening for agent changes."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in list(self._tasks):
            await asyncio.gather(task, return_exceptions=True)
        if self.handle.workspaces is not None:
            await self.handle.workspaces.flush()
        self.handle.workspaces = None

    def _publish(self, agent_id: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, "changed", agent_id)

    def _on_change(self, event: ChangeEvent) -> None:
        if event.topic == "agents" and event.action == "deleted":
            task = asyncio.get_running_loop().create_task(self._remove(event.id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _remove(self, agent_id: str) -> None:
        workspaces = self.handle.workspaces
        if workspaces is None:
            return
        try:
            await workspaces.remove(agent_id)
        except Exception:
            _LOG.exception("cannot remove the workspace of agent %s", agent_id)

    # ------------------------------------------------------------ routes

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        base = f"/api/agents/{_ID}/workspace"
        return [
            web.get(base, self._list),
            web.delete(base, self._clear),
            web.get(base + "/folders", self._folder),
            web.get(base + "/folders/{path:.+}", self._folder),
            web.get(base + "/files/{path:.+}", self._read),
            web.delete(base + "/files/{path:.+}", self._delete),
            web.get(base + "/download/{path:.+}", self._download),
            web.put(base + "/pins/{path:.+}", self._pin),
            web.delete(base + "/pins/{path:.+}", self._unpin),
        ]

    async def _agent(self, request: web.Request) -> Agent:
        agent_id = request.match_info["agent_id"]
        if self._reader is None:
            raise ApiError(503, "not_ready", "the workspaces are not running")
        agent = await self._reader.get(agent_id)
        if agent is None:
            raise ApiError(404, "agent_not_found", "the agent does not exist")
        return agent

    async def _workspace(self, request: web.Request) -> AgentWorkspace:
        return self.workspaces.for_agent(await self._agent(request))

    async def _list(self, request: web.Request) -> web.Response:
        agent = await self._agent(request)
        workspace = self.workspaces.for_agent(agent)
        data = await workspace.listing()
        data["quota_mb"] = workspace.quota_bytes // MIB
        data["quota_source"] = (
            "settings" if agent.definition.workspace.quota_mb is None else "definition"
        )
        return json_response(data)

    def _quota(self, agent: Agent, workspace: AgentWorkspace) -> dict[str, Any]:
        return {
            "quota_mb": workspace.quota_bytes // MIB,
            "quota_source": (
                "settings"
                if agent.definition.workspace.quota_mb is None
                else "definition"
            ),
        }

    async def _folder(self, request: web.Request) -> web.Response:
        agent = await self._agent(request)
        workspace = self.workspaces.for_agent(agent)
        path = request.match_info.get("path", "")
        sort = _query_choice(request, "sort", FOLDER_SORTS)
        order = _query_choice(request, "order", ("asc", "desc"))
        offset = _query_int(request, "offset", 0, 10_000_000)
        limit = _query_int(request, "limit", DEFAULT_FOLDER_PAGE, MAX_FOLDER_PAGE)
        try:
            if path:
                check_path(path)
            data = await workspace.folder(
                path, sort=sort, order=order, offset=offset, limit=max(1, limit)
            )
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            _raise_workspace(err)
        data.update(self._quota(agent, workspace))
        return json_response(data)

    async def _read(self, request: web.Request) -> web.Response:
        workspace = await self._workspace(request)
        path = request.match_info["path"]
        offset = _query_int(request, "offset", 0, 104_857_600_000)
        length = _query_int(request, "length", DEFAULT_PREVIEW_BYTES, MAX_PREVIEW_BYTES)
        try:
            check_path(path)
            data = await workspace.preview(path, offset, max(1, length))
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            _raise_workspace(err)
        return json_response(data)

    async def _download(self, request: web.Request) -> web.StreamResponse:
        workspace = await self._workspace(request)
        path = request.match_info["path"]
        try:
            check_path(path)
            fd, size = await _open_owned(workspace, path)
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            _raise_workspace(err)
        await workspace.note_use(path)
        try:
            # check_path permits only plain characters, so the name needs no
            # escape inside the quotes.
            name = path.rsplit("/", 1)[-1]
            response = web.StreamResponse(
                headers={
                    **_DOWNLOAD_HEADERS,
                    "Content-Disposition": f'attachment; filename="{name}"',
                }
            )
            response.content_length = size
            await response.prepare(request)
            # The size at the open is the limit, so a file that grows during
            # the download cannot send more than the header says.
            done = 0
            while done < size:
                chunk = await asyncio.to_thread(
                    os.pread, fd, min(DOWNLOAD_CHUNK_BYTES, size - done), done
                )
                if not chunk:
                    # The file became shorter. The header promised more
                    # bytes, so close the connection: the client sees an
                    # error, not a short file.
                    response.force_close()
                    msg = f"{path!r} became shorter during the download"
                    raise ConnectionResetError(msg)
                await response.write(chunk)
                done += len(chunk)
            await response.write_eof()
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
        return response

    async def _delete(self, request: web.Request) -> web.Response:
        workspace = await self._workspace(request)
        path = request.match_info["path"]
        try:
            check_path(path)
            result = await workspace.delete(path)
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            status = _ERROR_STATUS.get(err.code, 400)
            raise ApiError(status, err.code, err.message) from err
        return json_response(result)

    async def _pin(self, request: web.Request) -> web.Response:
        workspace = await self._workspace(request)
        path = request.match_info["path"]
        try:
            check_path(path)
            result = await workspace.pin(path)
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            _raise_workspace(err)
        return json_response(result)

    async def _unpin(self, request: web.Request) -> web.Response:
        workspace = await self._workspace(request)
        path = request.match_info["path"]
        try:
            check_path(path)
            result = await workspace.unpin(path)
        except ValueError as err:
            raise ApiError(400, "workspace_path", str(err)) from err
        except WorkspaceError as err:
            _raise_workspace(err)
        return json_response(result)

    async def _clear(self, request: web.Request) -> web.Response:
        agent = await self._agent(request)
        workspace = self.workspaces.for_agent(agent)
        count = await workspace.clear()
        if has(agent.definition, Feature.ANALYSIS_WORKSPACE):
            return json_response({"cleared": True, "entries": count})
        # A code agent has no analysis workspace (design-code-first 18), so
        # the folder itself goes too.
        removed = await self.workspaces.remove_folder(agent.id)
        return json_response(
            {"cleared": True, "entries": count, "folder_removed": removed}
        )
