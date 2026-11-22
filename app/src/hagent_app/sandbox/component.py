"""The sandbox component: the start-up probe, the status route and the
handle that the ``sandbox`` tool group uses (design section 19.1).

Routes (``docs/api.md``, "Sandbox"):

- ``GET /api/sandbox``: the result of the last probe and the default
  limits.
- ``POST /api/sandbox/probe``: run the probe again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.errors import ApiError
from hagent_app.sandbox.launcher import MIB, Runtime
from hagent_app.sandbox.service import (
    EffectiveLimits,
    Sandbox,
    SandboxUids,
    effective_limits,
)
from hagent_app.settings.model import DEFAULT_SANDBOX_LIMITS
from hagent_app.tools.base import ToolUnavailableError

if TYPE_CHECKING:
    from hagent_app.app import AppContext


class SandboxHandle:
    """The view of the sandbox that the tool executor holds."""

    def __init__(
        self, settings_limits: Callable[[], Mapping[str, Any]] | None = None
    ) -> None:
        self.sandbox: Sandbox | None = None
        self._settings_limits = settings_limits

    def service(self) -> Sandbox:
        """The running sandbox service. Raise before start."""
        if self.sandbox is None:
            msg = "the sandbox is not available yet"
            raise ToolUnavailableError(msg)
        return self.sandbox

    def limits_for(self, definition: AgentDefinition) -> EffectiveLimits:
        """The limits of a run for this definition."""
        settings = self._settings_limits() if self._settings_limits else {}
        return effective_limits(definition, settings)


class SandboxComponent:
    """Runs the probe at start and serves the sandbox status."""

    name = "sandbox"

    def __init__(
        self,
        *,
        settings_limits: Callable[[], Mapping[str, Any]] | None = None,
        min_free_disk_mb: Callable[[], int | None] | None = None,
        runtime: Runtime | None = None,
    ) -> None:
        self._runtime = runtime
        self._settings_limits = settings_limits
        self._min_free_disk_mb = min_free_disk_mb
        self.handle = SandboxHandle(settings_limits)

    async def start(self, ctx: AppContext) -> None:
        """Build the service and run the probe once."""
        sandbox = Sandbox(
            SandboxUids(ctx.db),
            ctx.config.data_dir,
            self._runtime,
            min_free_disk_mb=self._min_free_disk_mb,
        )
        self.handle.sandbox = sandbox
        # Scratch folders of rule scripts that a stopped app left.
        await asyncio.to_thread(sandbox.clear_scratch)
        await sandbox.probe()

    async def stop(self) -> None:
        """Drop the service."""
        self.handle.sandbox = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get("/api/sandbox", self._status),
            web.post("/api/sandbox/probe", self._probe),
        ]

    def _service(self) -> Sandbox:
        if self.handle.sandbox is None:
            raise ApiError(503, "not_ready", "the sandbox is not running")
        return self.handle.sandbox

    def _view(self, sandbox: Sandbox) -> dict[str, Any]:
        settings = dict(self._settings_limits()) if self._settings_limits else {}
        return {
            **sandbox.status.to_data(),
            "limits": {
                name: settings.get(name) or default
                for name, default in DEFAULT_SANDBOX_LIMITS.items()
            },
            "min_free_disk_mb": sandbox.min_free_disk_bytes() // MIB,
        }

    async def _status(self, request: web.Request) -> web.Response:
        return web.json_response(self._view(self._service()))

    async def _probe(self, request: web.Request) -> web.Response:
        sandbox = self._service()
        await sandbox.probe()
        return web.json_response(self._view(sandbox))
