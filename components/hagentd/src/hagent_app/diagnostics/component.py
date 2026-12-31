"""The diagnostics component: the stall watch, the memory report
(TASK-180, ``docs/api.md`` "Diagnostics") and the database size (TASK-219).

The stall threshold is the setting ``stall_threshold_ms`` (TASK-231.1).
The app calls ``apply_stall_threshold`` after the settings load and after
each change of the setting. ``pulse`` and ``pulse_history`` give the live
responsiveness feed of the event WebSocket (``HttpServer.pulse``).

The component reads the database size every ``DATABASE_CHECK_SECONDS``.
When the used size goes above the setting ``database_warning_mb`` or back
below it, it calls ``on_database_change``: the link then sends the
``database`` message, and HA raises or clears a repair issue.

Plug it in first in ``default_components()``, so that the stall watch also
sees the start of the other components::

    diagnostics = DiagnosticsComponent()
    http.add_routes(diagnostics.routes())

The routes are for the operator only. No agent tool reaches them:
the component gives no handle to the tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.common.heap import heap_report
from hagent_app.diagnostics import storage
from hagent_app.diagnostics.allocations import (
    MAX_FRAMES,
    MAX_TOP,
    MIN_FRAMES,
    AllocationTrace,
)
from hagent_app.diagnostics.database import database_size, database_state
from hagent_app.diagnostics.loop_watch import (
    MAX_STALL_SECONDS,
    MIN_STALL_SECONDS,
    LoopWatch,
)
from hagent_app.diagnostics.memory import (
    CGROUP_ROOT,
    PROC_ROOT,
    memory_report,
)
from hagent_app.http.errors import ApiError, json_response, read_json

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)
_BASE = "/api/diagnostics"
DEFAULT_TOP = 20
# The wait of a storage request. It is longer than ``storage.SCAN_SECONDS``.
ANSWER_SECONDS = 1.95
# ``stall_seconds`` is the old form of the stall threshold (before
# TASK-231.1). The app stores it as the setting ``stall_threshold_ms``.
_PATCH_KEYS = frozenset({"stall_seconds", "tracemalloc", "tracemalloc_frames"})
# The time between two reads of the database size, and the time from the
# start to the first read: the settings start after this component.
DATABASE_CHECK_SECONDS = 900.0
DATABASE_FIRST_SECONDS = 30.0


class DiagnosticsComponent:
    """Owns the stall watch, the allocation trace and their routes."""

    name = "diagnostics"

    def __init__(  # noqa: PLR0913 - keyword options, most for the tests
        self,
        *,
        watch: LoopWatch | None = None,
        proc_root: Path = PROC_ROOT,
        cgroup_root: Path = CGROUP_ROOT,
        database_warning_mb: Callable[[], int] | None = None,
        database_check_seconds: float = DATABASE_CHECK_SECONDS,
        database_first_seconds: float = DATABASE_FIRST_SECONDS,
        stall_threshold_ms: Callable[[], int] | None = None,
        save_stall_threshold_ms: (Callable[[int], Awaitable[None]] | None) = None,
    ) -> None:
        # TASK-231.1: the setting ``stall_threshold_ms``, and the call that
        # stores a new value (``PATCH api/settings``).
        self._stall_ms = stall_threshold_ms
        self._save_stall_ms = save_stall_threshold_ms
        # TASK-219: the threshold of the repair issue, and the call that
        # sends a change of its state (``LinkComponent.database_changed``).
        self._warning_mb = database_warning_mb
        self._check_seconds = database_check_seconds
        self._first_seconds = database_first_seconds
        self.on_database_change: Callable[[], None] | None = None
        # TASK-254.1: the settings and counts of the radio tap
        # (``LinkComponent.radio_stats``).
        self.radio: Callable[[], dict[str, Any]] | None = None
        # The state of the HA registries (``HARegistry.status``), or ``None``
        # before the tools run.
        self.ha_registry: Callable[[], dict[str, Any] | None] = lambda: None
        self._size: dict[str, Any] | None = None
        self._large: bool | None = None
        self._db_task: asyncio.Task[None] | None = None
        self.watch = watch or LoopWatch()
        self.trace = AllocationTrace()
        self._proc = proc_root
        self._cgroup = cgroup_root
        self._scan_stop = threading.Event()
        self._scan: asyncio.Task[dict[str, Any]] | None = None
        self._ctx: AppContext | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get(_BASE, self._get),
            web.patch(_BASE, self._patch),
            web.get(_BASE + "/storage", self._storage),
            web.get(_BASE + "/memory", self._memory),
        ]

    async def start(self, ctx: AppContext) -> None:
        """Start the stall watch."""
        self._ctx = ctx
        self._scan_stop.clear()
        self.apply_stall_threshold()
        self.watch.start()
        self._db_task = asyncio.create_task(self._database_loop(), name="db-size")

    async def stop(self) -> None:
        """Stop the stall watch, the allocation trace and the size reads."""
        self._ctx = None
        self._scan_stop.set()
        task, self._db_task = self._db_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.watch.stop()
        self.trace.disable()
        # Cancelling to_thread would leave the reader holding the WAL.
        # Wait for SQLite to release the snapshot before Database.close.
        scan, self._scan = self._scan, None
        if scan is not None:
            with contextlib.suppress(sqlite3.Error):
                await asyncio.shield(scan)

    # ------------------------------------------------------------ data

    def status(self) -> dict[str, Any]:
        """The loop figures and the trace state. It reads no file."""
        return {
            "now": datetime.now(UTC).isoformat(),
            "loop": self.watch.snapshot(),
            "tracemalloc": self.trace.status(),
            "database": self._database(),
            "radio": None if self.radio is None else self.radio(),
            "ha_registry": self.ha_registry(),
        }

    def apply_stall_threshold(self) -> None:
        """Give the stall watch the setting ``stall_threshold_ms``."""
        if self._stall_ms is None:
            return
        try:
            seconds = self._stall_ms() / 1000
            self.watch.stall_seconds = min(
                max(seconds, MIN_STALL_SECONDS), MAX_STALL_SECONDS
            )
        except Exception:
            _LOG.exception("cannot read the setting stall_threshold_ms")

    def pulse(self) -> dict[str, Any]:
        """One pulse message of the event WebSocket (TASK-231.1)."""
        return {"ms": self.watch.pulse_ms(), "stall_ms": self._threshold_ms()}

    def pulse_history(self) -> dict[str, Any]:
        """The pulse of each of the last 120 s, for the ``ready`` message."""
        return {
            "pulses": self.watch.pulse_history(),
            "stall_ms": self._threshold_ms(),
        }

    def _threshold_ms(self) -> int:
        return round(self.watch.stall_seconds * 1000)

    # ------------------------------------------------------------ database

    def _threshold_mb(self) -> int:
        if self._warning_mb is None:
            return 0
        try:
            return int(self._warning_mb())
        except Exception:
            _LOG.exception("cannot read the setting database_warning_mb")
            return 0

    def database_state(self) -> dict[str, Any]:
        """The ``database`` object of the link (revision 13), from the last
        read. ``large`` is ``None`` before the first read."""
        return database_state(self._size, self._threshold_mb())

    def _database(self) -> dict[str, Any] | None:
        if self._size is None:
            return None
        state = self.database_state()
        return {
            **self._size,
            "large": state["large"],
            "warning_mb": state["threshold_mb"],
        }

    async def read_database(self) -> dict[str, Any] | None:
        """Read the database size now. Call ``on_database_change`` when the
        large state changed, and after the first read."""
        if self._ctx is None:
            return None
        self._size = await self._ctx.db.run(database_size)
        large = self.database_state()["large"]
        if large != self._large:
            self._large = large
            if large:
                _LOG.warning(
                    "the database uses %s MiB, above the warning of %s MiB",
                    self.database_state()["used_mb"],
                    self._threshold_mb(),
                )
            if self.on_database_change is not None:
                self.on_database_change()
        return self._database()

    async def _database_loop(self) -> None:
        await asyncio.sleep(self._first_seconds)
        while True:
            try:
                await self.read_database()
            except Exception:
                _LOG.exception("cannot read the database size")
            await asyncio.sleep(self._check_seconds)

    async def memory(self, top: int) -> dict[str, Any]:
        """The memory report, with the allocation sites when tracing."""
        report = await asyncio.to_thread(
            memory_report, os.getpid(), self._proc, self._cgroup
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
        try:
            await self.read_database()
        except Exception:
            _LOG.exception("cannot read the database size")
        return json_response(self.status())

    async def _storage(self, _request: web.Request) -> web.Response:
        if self._ctx is None:
            raise ApiError(503, "unavailable", "The database is not ready.")
        if self._scan is None or self._scan.done():
            deadline = time.monotonic() + storage.SCAN_SECONDS
            self._scan = asyncio.create_task(
                asyncio.to_thread(
                    storage.scan,
                    self._ctx.config.database_path,
                    deadline,
                    self._scan_stop,
                )
            )
        try:
            # Let SQLite interrupt the scan and return partial results. Bound
            # the HTTP wait separately in case a file read stalls.
            async with asyncio.timeout(ANSWER_SECONDS):
                return json_response(await asyncio.shield(self._scan))
        except (TimeoutError, sqlite3.Error) as exc:
            _LOG.warning("cannot measure storage: %s", exc)
            raise ApiError(
                503, "unavailable", "Cannot read storage now. Try again later."
            ) from exc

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
            ms = round(float(stall) * 1000)
            if self._save_stall_ms is not None:
                await self._save_stall_ms(ms)
                self.apply_stall_threshold()
            else:
                self.watch.stall_seconds = ms / 1000
            _LOG.info("diagnostics: stall threshold is now %d ms", ms)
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
