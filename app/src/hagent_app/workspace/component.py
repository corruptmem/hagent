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
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.settings.model import (
    DEFAULT_WORKSPACE_MAX_ENTRIES,
    DEFAULT_WORKSPACE_QUOTA_MB,
)
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.workspace.files import (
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
        """Build the workspaces and remove the folders of deleted agents."""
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
        live = {a.id for a in await self._reader.list_agents()}
        removed = await workspaces.remove_orphans(live)
        if removed:
            _LOG.info("removed %d workspaces of deleted agents", len(removed))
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
            web.delete(base + "/files/{path:.+}", self._delete),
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
        return web.json_response(data)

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
        return web.json_response(result)

    async def _clear(self, request: web.Request) -> web.Response:
        workspace = await self._workspace(request)
        count = await workspace.clear()
        return web.json_response({"cleared": True, "entries": count})
