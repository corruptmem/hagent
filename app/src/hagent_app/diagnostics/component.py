"""The diagnostics component: the stall watch and the memory report
(TASK-180, ``docs/api.md`` "Diagnostics").

Plug it in first in ``default_components()``, so that the stall watch also
sees the start of the other components::

    diagnostics = DiagnosticsComponent(code=code)
    http.add_routes(diagnostics.routes())

The routes are for the operator only. No agent tool and no call of a code
worker reaches them: the component gives no handle to the tools, and the
sandbox has no network.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.common.heap import heap_report
from hagent_app.diagnostics.allocations import (
    MAX_FRAMES,
    MAX_TOP,
    MIN_FRAMES,
    AllocationTrace,
)
from hagent_app.diagnostics.loop_watch import (
    MAX_STALL_SECONDS,
    MIN_STALL_SECONDS,
    LoopWatch,
)
from hagent_app.diagnostics.memory import (
    CGROUP_ROOT,
    PROC_ROOT,
    Owners,
    memory_report,
)
from hagent_app.http.errors import ApiError, json_response, read_json

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.code.runtime import CodeRuntime

_LOG = logging.getLogger(__name__)
_BASE = "/api/diagnostics"
DEFAULT_TOP = 20
_PATCH_KEYS = frozenset({"stall_seconds", "tracemalloc", "tracemalloc_frames"})


class DiagnosticsComponent:
    """Owns the stall watch, the allocation trace and their routes."""

    name = "diagnostics"

    def __init__(
        self,
        *,
        runtime: Callable[[], CodeRuntime | None] | None = None,
        watch: LoopWatch | None = None,
        proc_root: Path = PROC_ROOT,
        cgroup_root: Path = CGROUP_ROOT,
    ) -> None:
        self._runtime = runtime
        self.watch = watch or LoopWatch()
        self.trace = AllocationTrace()
        self._proc = proc_root
        self._cgroup = cgroup_root
        self._ctx: AppContext | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get(_BASE, self._get),
            web.patch(_BASE, self._patch),
            web.get(_BASE + "/memory", self._memory),
        ]

    async def start(self, ctx: AppContext) -> None:
        """Start the stall watch."""
        self._ctx = ctx
        self.watch.start()

    async def stop(self) -> None:
        """Stop the stall watch and the allocation trace."""
        self.watch.stop()
        self.trace.disable()
        self._ctx = None

    # ------------------------------------------------------------ data

    def status(self) -> dict[str, Any]:
        """The loop figures and the trace state. It reads no file."""
        return {
            "now": datetime.now(UTC).isoformat(),
            "loop": self.watch.snapshot(),
            "tracemalloc": self.trace.status(),
        }

    async def _owners(self) -> Owners:
        chains: dict[int, str] = {}
        runtime = self._runtime() if self._runtime is not None else None
        if runtime is not None:
            for agent_id, worker in runtime.live_workers().items():
                pid = worker.chain_pid
                if pid is not None:
                    chains[pid] = agent_id
        uids: dict[int, str] = {}
        if self._ctx is not None:
            rows = await self._ctx.db.run(
                lambda conn: conn.execute(
                    "SELECT uid, agent_id FROM sandbox_uids"
                ).fetchall()
            )
            uids = {int(uid): str(agent_id) for uid, agent_id in rows}
        return Owners(app_pid=os.getpid(), worker_chains=chains, sandbox_uids=uids)

    async def memory(self, top: int) -> dict[str, Any]:
        """The memory report, with the allocation sites when tracing."""
        owners = await self._owners()
        report = await asyncio.to_thread(
            memory_report, owners, self._proc, self._cgroup
        )
        allocations = (
            await asyncio.to_thread(self.trace.report, top)
            if self.trace.enabled
            else self.trace.status()
        )
        return {
            "now": datetime.now(UTC).isoformat(),
            **report,
            "heap": await asyncio.to_thread(heap_report),
            "allocations": allocations,
        }

    # ------------------------------------------------------------ routes

    async def _get(self, _request: web.Request) -> web.Response:
        return json_response(self.status())

    async def _memory(self, request: web.Request) -> web.Response:
        raw = request.query.get("top", str(DEFAULT_TOP))
        if not raw.isdigit() or not 1 <= int(raw) <= MAX_TOP:
            raise ApiError(400, "invalid_query", f"top must be 1 to {MAX_TOP}")
        return json_response(await self.memory(int(raw)))

    async def _patch(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        if not isinstance(body, dict) or not body:
            raise ApiError(400, "invalid_body", "the body must be a non-empty object")
        unknown = sorted(set(body) - _PATCH_KEYS)
        if unknown:
            raise ApiError(400, "invalid_body", f"unknown keys: {', '.join(unknown)}")
        stall = body.get("stall_seconds")
        trace = body.get("tracemalloc")
        frames = body.get("tracemalloc_frames")
        _check(stall, trace, frames)
        if stall is not None:
            self.watch.stall_seconds = float(stall)
            _LOG.info("diagnostics: stall threshold is now %.1f s", float(stall))
        if trace is True:
            count = frames if isinstance(frames, int) else None
            await asyncio.to_thread(self.trace.enable, count)
            _LOG.info(
                "diagnostics: tracemalloc on (%d frames)",
                self.trace.status()["frames"] or 0,
            )
        elif trace is False:
            await asyncio.to_thread(self.trace.disable)
            _LOG.info("diagnostics: tracemalloc off")
        return json_response(self.status())


def _check(stall: object, trace: object, frames: object) -> None:
    if stall is not None and (
        isinstance(stall, bool)
        or not isinstance(stall, int | float)
        or not MIN_STALL_SECONDS <= stall <= MAX_STALL_SECONDS
    ):
        msg = (
            "stall_seconds must be a number from "
            f"{MIN_STALL_SECONDS} to {MAX_STALL_SECONDS}"
        )
        raise ApiError(400, "invalid_body", msg)
    if trace is not None and not isinstance(trace, bool):
        raise ApiError(400, "invalid_body", "tracemalloc must be true or false")
    if frames is None:
        return
    if trace is not True:
        msg = "tracemalloc_frames needs tracemalloc: true"
        raise ApiError(400, "invalid_body", msg)
    if (
        isinstance(frames, bool)
        or not isinstance(frames, int)
        or not MIN_FRAMES <= frames <= MAX_FRAMES
    ):
        msg = f"tracemalloc_frames must be an integer from {MIN_FRAMES} to {MAX_FRAMES}"
        raise ApiError(400, "invalid_body", msg)
