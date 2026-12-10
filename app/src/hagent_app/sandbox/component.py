"""The sandbox component: the start-up probe, the status route and the
handle that the ``sandbox`` tool group uses (design section 19.1).

Routes (``docs/api.md``, "Sandbox"):

- ``GET /api/sandbox``: the result of the last probe and the default
  limits.
- ``POST /api/sandbox/probe``: run the probe again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.errors import ApiError, json_response
from hagent_app.sandbox.host_guard import HostMemoryGuard, Thresholds
from hagent_app.sandbox.launcher import MIB, Runtime
from hagent_app.sandbox.service import (
    SCRATCH_MAX_AGE_SECONDS,
    EffectiveLimits,
    Sandbox,
    SandboxUids,
    effective_limits,
)
from hagent_app.settings.model import (
    DEFAULT_SANDBOX_LIMITS,
    DEFAULT_SANDBOX_MEMORY_GUARD,
)
from hagent_app.tools.base import ToolUnavailableError

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)
# The time between two removals of old scratch folders (design 10.8).
SWEEP_SECONDS = 900.0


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
        memory_guard: Callable[[], Mapping[str, int]] | None = None,
        runtime: Runtime | None = None,
    ) -> None:
        self._runtime = runtime
        # The setting ``sandbox_memory_guard`` (TASK-189).
        self._memory_guard_setting = memory_guard
        self.memory_guard: HostMemoryGuard | None = None
        self._settings_limits = settings_limits
        self._min_free_disk_mb = min_free_disk_mb
        self.handle = SandboxHandle(settings_limits)
        self._sweeper: asyncio.Task[None] | None = None
        # The time between two removals of old scratch folders.
        self.sweep_seconds = SWEEP_SECONDS

    async def start(self, ctx: AppContext) -> None:
        """Build the service, start the host memory guard and run the probe
        once."""
        self.memory_guard = HostMemoryGuard(self._thresholds)
        self.memory_guard.start()
        sandbox = Sandbox(
            SandboxUids(ctx.db),
            ctx.config.data_dir,
            self._runtime,
            min_free_disk_mb=self._min_free_disk_mb,
            memory_guard=self.memory_guard,
        )
        self.handle.sandbox = sandbox
        # Scratch folders of rule scripts that a stopped app left.
        await asyncio.to_thread(sandbox.clear_scratch)
        self._sweeper = asyncio.create_task(self._sweep(sandbox))
        await sandbox.probe()

    def _thresholds(self) -> Thresholds:
        """The thresholds of the host memory guard: the setting, else the
        defaults. The guard thread calls it once each second."""
        values = dict(DEFAULT_SANDBOX_MEMORY_GUARD)
        if self._memory_guard_setting is not None:
            values.update(self._memory_guard_setting())
        return Thresholds(
            min_available_mb=values["min_available_mb"],
            pressure_percent=values["pressure_percent"],
        )

    async def _sweep(self, sandbox: Sandbox) -> None:
        """Remove old scratch folders that a run could not remove."""
        while True:
            await asyncio.sleep(self.sweep_seconds)
            try:
                count = await asyncio.to_thread(
                    sandbox.clear_scratch, SCRATCH_MAX_AGE_SECONDS
                )
            except OSError:
                _LOG.exception("cannot clear old scratch folders")
                continue
            if count:
                _LOG.warning("removed %d old scratch folders", count)

    async def stop(self) -> None:
        """Stop the timer and drop the service."""
        if self._sweeper is not None:
            self._sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sweeper
            self._sweeper = None
        if self.memory_guard is not None:
            await asyncio.to_thread(self.memory_guard.close)
            self.memory_guard = None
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
            "memory_guard": self._guard_view(),
        }

    def _guard_view(self) -> dict[str, Any]:
        """The thresholds of the host memory guard and its stops since the
        start of the app (TASK-189)."""
        thresholds = self._thresholds()
        guard = self.memory_guard
        last = None if guard is None else guard.last
        available = None if last is None else last.available_bytes
        return {
            "min_available_mb": thresholds.min_available_mb,
            "pressure_percent": thresholds.pressure_percent,
            "stops": 0 if guard is None else guard.stops,
            # TASK-231.1: the last reading of the guard (each second).
            "available_mb": None if available is None else available // MIB,
            "pressure_now_percent": None if last is None else last.pressure_percent,
        }

    async def _status(self, request: web.Request) -> web.Response:
        return json_response(self._view(self._service()))

    async def _probe(self, request: web.Request) -> web.Response:
        sandbox = self._service()
        await sandbox.probe()
        return json_response(self._view(sandbox))
