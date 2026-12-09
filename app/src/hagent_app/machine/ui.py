"""The channel services of the operator chat and the ports
(design-machine sections 5.6 and 5.7).

``MachineUi`` serves the channel paths ``/ports`` (reserved modes only,
``ports.py``), ``GET /ui/thread`` and ``POST /ui/events``: the runs that
the agent starts itself. The scope is the agent of the channel: each
method takes the agent ID that the socket gave, never one from the
request.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hagent_app.agui_runs.store import AGENT_SOURCE, RunRecord, Runs
from hagent_app.machine import agui
from hagent_app.machine import ports as port_rows
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# Runaway limits of the runs that an agent starts itself (POST /ui/events),
# in one hour. They are far above normal use: the budget is the guardrail,
# these limits only stop a loop that fills the database.
AGENT_RUNS_PER_HOUR = 600
AGENT_RUN_BYTES_PER_HOUR = 512 * 1024 * 1024


class AgentRunLimitError(RuntimeError):
    """The agent started too many runs, or too many bytes, in one hour."""


# Add or replace the proxy device of a port: (agent ID, mode, port).
type Forward = Callable[[str, str, int], Awaitable[object]]


class MachineUi:
    """The ``/ports`` and ``/ui/...`` services of the channel."""

    def __init__(self, db: Database, runs: Runs, forward: Forward) -> None:
        self._db = db
        self._runs = runs
        self._forward = forward
        # One lock for each agent: two declarations of one agent must not
        # both pass the checks.
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ ports

    async def ports(self, agent_id: str) -> list[dict[str, Any]]:
        found = await self._db.run(lambda c: port_rows.list_ports(c, agent_id))
        return [p.to_json() for p in found]

    async def put_port(self, agent_id: str, name: str, body: Any) -> tuple[bool, Any]:
        """Declare a port. Return (created, the port). Raise
        ``port_rows.PortError``. The device comes first: a declaration that
        Incus refuses is not stored."""
        port = port_rows.parse(name, body)
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            created = await self._db.run(
                lambda c: port_rows.check_put(c, agent_id, port)
            )
            await self._forward(agent_id, port.mode, port.port)

            def save(conn: Any) -> None:
                with transaction(conn):
                    port_rows.save(conn, agent_id, port)

            await self._db.run(save)
        _LOG.info(
            "agent %s declared the %s port %s on %d",
            agent_id,
            port.mode,
            port.name,
            port.port,
        )
        return created, port.to_json()

    async def delete_port(self, agent_id: str, name: str) -> bool:
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            return await self._db.run(lambda c: port_rows.delete(c, agent_id, name))

    # --------------------------------------------------------------- ui

    async def thread(self, agent_id: str) -> dict[str, Any]:
        """``GET /ui/thread``. Pins over ``/ui/pins`` are not built yet, so
        the list of open pins is empty."""
        return {"thread_id": agui.thread_id(agent_id), "open_pins": []}

    async def agent_run(self, agent_id: str, events: AsyncIterator[Any]) -> str:
        """Record one run that the agent starts itself. Return its run ID.
        Raise ``agui.EventError`` for a bad event or order; the events
        before it stay in the record, and the run ends with an error."""
        thread = agui.thread_id(agent_id)
        state = agui.RunState(thread=thread)
        held: list[RunRecord] = []
        try:
            async with asyncio.timeout(agui.MAX_RUN_SECONDS):
                await self._follow(agent_id, state, events, held)
        except TimeoutError:
            message = "the run took longer than 1 hour"
            await _end_with_error(held, message, "timeout")
            raise agui.EventError(message) from None
        except agui.EventError as err:
            await _end_with_error(held, str(err), "bad_request")
            raise
        record = held[0]
        await record.end(state.status, error=state.error, result=state.outcome())
        return record.run_id

    async def _check_load(self, agent_id: str) -> None:
        since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        count, size = await self._runs.agent_load(agent_id, since)
        if count >= AGENT_RUNS_PER_HOUR or size >= AGENT_RUN_BYTES_PER_HOUR:
            _LOG.warning(
                "agent %s hit the run limit: %d runs, %d bytes in one hour",
                agent_id,
                count,
                size,
            )
            msg = (
                f"the agent started {count} runs ({size} bytes) in one hour;"
                f" the limit is {AGENT_RUNS_PER_HOUR} runs or"
                f" {AGENT_RUN_BYTES_PER_HOUR} bytes"
            )
            raise AgentRunLimitError(msg)

    async def _follow(
        self,
        agent_id: str,
        state: agui.RunState,
        events: AsyncIterator[Any],
        held: list[RunRecord],
    ) -> None:
        """Check and record each event. The record goes into ``held`` at
        the first event."""
        async for data in events:
            event = agui.check_event(data)
            state.feed(event)
            if not held:
                run_id = str(state.run_id)
                if not run_id or await self._runs.exists(run_id):
                    msg = "the run ID is empty or in use"
                    raise agui.EventError(msg)
                await self._check_load(agent_id)
                try:
                    record = await self._runs.start(
                        run_id=run_id,
                        agent_id=agent_id,
                        thread=state.thread,
                        source=AGENT_SOURCE,
                        invocation_id=None,
                        sent=None,
                    )
                except sqlite3.IntegrityError:
                    # Two runs with the same ID at the same time.
                    msg = "the run ID is in use"
                    raise agui.EventError(msg) from None
                held.append(record)
            await held[0].add(event)
        # An event after the end fails in ``feed``, so the whole body is
        # one run.
        if not state.ended:
            msg = "the run ended without RUN_FINISHED or RUN_ERROR"
            raise agui.EventError(msg)


async def _end_with_error(held: list[RunRecord], message: str, code: str) -> None:
    if held:
        await held[0].add(agui.error_event(message, code))
        await held[0].end("error", error=message)
