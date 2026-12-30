"""The planned shutdown and the maintenance mode (TASK-288, design-machine
section 22).

``planned`` -> ``stopping`` -> ``maintenance`` -> ``ended``, or ``planned`` ->
``cancelled``. One row of ``shutdowns`` holds the state, so a restart and an update
of the app keep it. ``Maintenance`` loads the row before a component can start a
machine or call a model. ``Runner`` starts after these components and moves the
state on. The app never ends the maintenance mode by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import Agent
from hagent_app.agents import store as agent_store
from hagent_app.common.people import Person
from hagent_app.http.errors import ApiError
from hagent_app.machine import states
from hagent_app.machine.inbox import SHUTDOWN, expire_items, insert_item, iso
from hagent_app.machine.shutdown_routes import ShutdownError
from hagent_app.maintenance import store
from hagent_app.maintenance.gate import RunGate
from hagent_app.maintenance.store import Part, Shutdown, moment
from hagent_app.storage import transaction

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

TOPIC = "maintenance"
PREPARE_SECONDS = 300
MAX_PREPARE_SECONDS = 24 * 3600
EXPECTED_SECONDS = 300
MAX_EXPECTED_SECONDS = 7 * 24 * 3600
MAX_REASON = 500
MAX_NOTE = 500
# An agent says that it is ready inside a turn. The app gives the turn this time to
# end, but never more than the time to prepare.
SETTLE = timedelta(seconds=30)
# The time between two looks: while something moves, and in the maintenance mode.
TICK_SECONDS = 1.0
REST_SECONDS = 5.0
# The time to the next try to stop a machine that still runs.
RETRY_SECONDS = 2.0
# The machines that stop or start at the same time.
PARALLEL = 6
# The time that the open calls get to end after the last machine stopped. Then the
# app cancels them.
DRAIN_SECONDS = 10.0

FAULT_HARNESS = (
    "The machine harness does not run, so hagent cannot tell if a machine still runs."
    " Look at the machine harness in Settings, repair it and restart hagent."
)
FAULT_LOOK = (
    "Incus does not answer, so hagent cannot tell if a machine still runs. hagent"
    " tries again."
)
FAULT_CALLS = "{count} calls of agents do not end. hagent tries again."

_READY = (
    "hagent stops all agents at {stops_at}. Bring your work to a safe state before"
    " then. When you are ready, you can run `hagent-cli shutdown ready --shutdown"
    " {shutdown_id} 'NOTE'` as your last step."
)
_CANCELLED = "The planned stop of all agents is cancelled. No stop comes."
_ENDED = (
    "hagent stopped all agents at {stopped_at} and started them again at {ended_at}."
    " Nothing ran in between: check what changed and what you missed."
)


class CannotLookError(RuntimeError):
    """The app cannot tell which machines run. The text is for the operator."""


class MachinePort(Protocol):
    """The part of ``MachineComponent`` that this module uses."""

    def starting(self) -> set[str]: ...

    async def look(self) -> set[str] | None: ...

    async def rest(self, agent_id: str) -> None: ...

    async def resume(self, agent_id: str) -> None: ...


def _whole(value: Any, name: str, default: int, limit: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        msg = f"{name} is a whole number from 0 to {limit}"
        raise ApiError(400, "invalid_request", msg)
    return value


def _text(value: Any, limit: int) -> str | None:
    """A text on one line, or ``None`` for no text. Raise ``ValueError``."""
    if value is None:
        return None
    if not isinstance(value, str):
        msg = "is not a text"
        raise ValueError(msg)  # noqa: TRY004 - the caller names the field
    text = " ".join(value.split())
    if len(text) > limit:
        msg = f"has at most {limit} characters"
        raise ValueError(msg)
    return text or None


def _on(conn: sqlite3.Connection) -> dict[str, Agent]:
    """The agents that can run: turned on, and not stopped by the operator."""
    return {
        a.id: a
        for a in agent_store.list_agents(conn)
        if a.enabled and not states.held(conn, a.id)
    }


def _starts(conn: sqlite3.Connection, found: Shutdown) -> set[str]:
    """The agents that start at the end. The app works them out from the stored facts,
    so no crash and no late request loses one: the agent ran before, a start was asked
    for, the agent is new, a person turned it on or changed it, or it got work."""
    parts = store.parts(conn, found.id)
    worked = {
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT agent_id FROM machine_inbox WHERE state = 'queued'"
            " AND kind != ? AND max(created_at, updated_at) >= ?",
            (SHUTDOWN, found.closed_at),
        )
    }

    def again(agent: Agent) -> bool:
        part = parts.get(agent.id)
        return (
            part is None
            or part.ran
            or part.wants
            or not part.was_on
            or part.version != agent.version
            or agent.id in worked
        )

    return {a.id for a in _on(conn).values() if again(a)}


class Maintenance:
    """The state, its changes and what each side reads of it."""

    name = "maintenance"

    def __init__(
        self,
        gate: RunGate,
        machine: MachinePort,
        events: ChangeEvents,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.gate = gate
        self._machine = machine
        self._events = events
        self.clock = clock
        # Wakes the readers of an inbox (``Inbox.added``).
        self.added: Callable[[str], None] = lambda _: None
        self._db: Database | None = None
        # One change of the state at a time.
        self._lock = asyncio.Lock()
        self._poke = asyncio.Event()
        self._running: frozenset[str] = frozenset()
        # The agents that start at the end, as the last step saw them.
        self._again: frozenset[str] = frozenset()
        # Why ``stopping`` does not go on.
        self.fault: str | None = None
        self.drain_seconds = DRAIN_SECONDS
        self._resumes: set[asyncio.Task[None]] = set()
        self.active = False

    async def start(self, ctx: AppContext) -> None:
        """Close the gate again when the app stopped in the maintenance mode, and
        also when the time to prepare ended while the app was off."""
        self._db = ctx.db
        found = await ctx.db.run(store.open_shutdown)
        now = self.clock()
        if (
            found is not None
            and found.state == "planned"
            and now >= moment(found.stops_at)
        ):
            # The machine harness does not run yet: the marks say what ran.
            await self._close(found, set(await ctx.db.run(states.running_marks)), now)
        elif found is not None and found.closed:
            self.gate.seal() if found.state == "maintenance" else self.gate.close()
            _LOG.warning("the maintenance mode is on: no agent runs")

    async def stop(self) -> None:
        self._db = None

    # ------------------------------------------------------------- changes

    async def plan(
        self, body: Any, *, person: Person | None = None, host: bool = False
    ) -> None:
        """Start a planned shutdown and tell each running agent. ``body`` is
        ``{prepare_seconds?, expected_seconds?, reason?}``."""
        if not isinstance(body, dict) or set(body) - {
            "prepare_seconds",
            "expected_seconds",
            "reason",
        }:
            msg = "the body is {prepare_seconds, expected_seconds, reason}"
            raise ApiError(400, "invalid_request", msg)
        prepare = _whole(
            body.get("prepare_seconds"),
            "prepare_seconds",
            PREPARE_SECONDS,
            MAX_PREPARE_SECONDS,
        )
        expected = _whole(
            body.get("expected_seconds"),
            "expected_seconds",
            EXPECTED_SECONDS,
            MAX_EXPECTED_SECONDS,
        )
        try:
            reason = _text(body.get("reason"), MAX_REASON)
        except ValueError as err:
            raise ApiError(400, "invalid_request", f"reason {err}") from None
        async with self._lock:
            running = await self._inventory()
            now = self.clock()
            shutdown = Shutdown(
                id=uuid.uuid4().hex,
                state="planned",
                origin="host" if host else "ui",
                by_id=None if person is None else person.id,
                by_name=None if person is None else person.name,
                reason=reason,
                prepare_seconds=prepare,
                expected_seconds=expected,
                created_at=iso(now),
                stops_at=iso(now + timedelta(seconds=prepare)),
                closed_at=None,
                reached_at=None,
                ended_at=None,
            )

            def write(conn: sqlite3.Connection) -> list[str]:
                with transaction(conn):
                    if store.open_shutdown(conn) is not None:
                        msg = "a planned shutdown or the maintenance mode is on already"
                        raise ApiError(409, "maintenance_open", msg)
                    store.insert(conn, shutdown)
                    return _notify(conn, shutdown, running, now)

            told = await self._run(write)
            self._running, self.fault = frozenset(running), None
        _LOG.info("a planned shutdown began: %d agents got the notice", len(told))
        self._changed(told)

    async def cancel(self) -> None:
        """End a planned shutdown before it takes effect."""
        async with self._lock:
            now = self.clock()

            def write(conn: sqlite3.Connection) -> list[str]:
                with transaction(conn):
                    found = store.open_shutdown(conn)
                    if found is None:
                        raise ApiError(409, "no_shutdown", "no shutdown is planned")
                    if not store.move(
                        conn, found.id, ["planned"], "cancelled", iso(now)
                    ):
                        msg = "the agents stop already: end the maintenance mode"
                        raise ApiError(409, "already_stopping", msg)
                    told = {
                        a: p.notice
                        for a, p in store.parts(conn, found.id).items()
                        if p.notice is not None
                    }
                    ended = expire_items(conn, list(told.values()), now)
                    here = [a.id for a in agent_store.list_agents(conn) if a.id in told]
                    data = {
                        "event": "cancelled",
                        "shutdown_id": found.id,
                        "reason": found.reason,
                        "text": _CANCELLED,
                    }
                    for agent_id in here:
                        _put(conn, agent_id, "The planned stop is cancelled", data, now)
                    return [*here, *ended]

            told = await self._run(write)
        _LOG.info("the planned shutdown was cancelled")
        self._changed(told)

    async def end(self) -> None:
        """End the maintenance mode and start the agents that ran before it."""
        async with self._lock:
            now = self.clock()

            def write(conn: sqlite3.Connection) -> tuple[list[str], set[str]]:
                with transaction(conn):
                    found = store.open_shutdown(conn)
                    starts = _starts(conn, found) if found and found.closed else set()
                    if found is None or not store.move(
                        conn, found.id, ["stopping", "maintenance"], "ended", iso(now)
                    ):
                        msg = "the app is not in the maintenance mode"
                        raise ApiError(409, "not_in_maintenance", msg)
                    stopped = found.closed_at or iso(now)
                    data = {
                        "event": "ended",
                        "shutdown_id": found.id,
                        "stopped_at": stopped,
                        "ended_at": iso(now),
                        "seconds": max(
                            0, round((now - moment(stopped)).total_seconds())
                        ),
                        "expected_seconds": found.expected_seconds,
                        "reason": found.reason,
                        "text": _ENDED.format(
                            stopped_at=_short(stopped), ended_at=_short(iso(now))
                        ),
                    }
                    known = store.parts(conn, found.id)
                    ran = [a for a in known if a in starts and known[a].ran]
                    for agent_id in ran:
                        _put(conn, agent_id, "The agents run again", data, now)
                    return ran, starts.difference(ran)

            ran, others = await self._run(write)
            self.gate.open()
            self.fault = None
        _LOG.info("the maintenance mode ended: %d agents start again", len(ran))
        self._changed(ran)
        task = asyncio.create_task(
            self._each([*ran, *others], self._machine.resume, "start"),
            name="maintenance-resume",
        )
        self._resumes.add(task)
        task.add_done_callback(self._resumes.discard)

    # -------------------------------------------------------- the agents

    async def for_agent(self, agent_id: str) -> dict[str, Any]:
        """``ShutdownPort.for_agent``."""

        def read(conn: sqlite3.Connection) -> tuple[Shutdown | None, Part | None]:
            found = store.open_shutdown(conn)
            if found is None:
                return None, None
            return found, store.parts(conn, found.id).get(agent_id)

        found, part = await self._run(read)
        if found is None:
            return {"state": "none"}
        left = (moment(found.stops_at) - self.clock()).total_seconds()
        return {
            "state": found.state,
            "shutdown_id": found.id,
            "stops_at": found.stops_at,
            "seconds_left": max(0, round(left)),
            "expected_seconds": found.expected_seconds,
            "reason": found.reason,
            "ready_at": None if part is None else part.ready_at,
            "note": None if part is None else part.note,
        }

    async def ready(self, agent_id: str, shutdown_id: Any, note: Any) -> dict[str, Any]:
        """``ShutdownPort.ready``. A second call replaces the note. An answer to an
        earlier shutdown says nothing about this one."""
        if not isinstance(shutdown_id, str) or not shutdown_id:
            msg = "shutdown_id is missing: GET /shutdown and the inbox item give it"
            raise ShutdownError("bad_request", msg)
        try:
            text = _text(note, MAX_NOTE)
        except ValueError as err:
            raise ShutdownError("bad_request", f"note {err}") from None
        now = iso(self.clock())

        def write(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                found = store.open_shutdown(conn)
                if found is None or found.state != "planned":
                    raise ShutdownError("conflict", "no shutdown is planned")
                if found.id != shutdown_id:
                    msg = "this shutdown is over, and another one is planned"
                    raise ShutdownError("conflict", msg)
                store.put(conn, found.id, agent_id, {"ready_at": now, "note": text})

        await self._run(write)
        self._changed([])
        return await self.for_agent(agent_id)

    async def wanted(self, agent_id: str) -> bool:
        """A caller needs the machine: start it after the mode. False when the mode is
        over: the caller starts the machine now. The lock makes the answer sure: the
        end of the mode writes its list and opens the gate under it."""

        def write(conn: sqlite3.Connection) -> bool:
            with transaction(conn):
                found = store.open_shutdown(conn)
                if found is None or not found.closed:
                    return False
                store.put(conn, found.id, agent_id, {"wants": 1})
                return True

        async with self._lock:
            noted = await self._run(write)
        if noted:
            self._changed([])
        return noted

    # ------------------------------------------------------ the operator

    async def view(self) -> dict[str, Any]:
        """``GET /api/maintenance``."""
        running = await self._inventory()

        def read(conn: sqlite3.Connection) -> dict[str, Any]:
            found = store.open_shutdown(conn)
            last = store.last_shutdown(conn)
            answer: dict[str, Any] = {
                "state": "off" if found is None else found.state,
                "now": iso(self.clock()),
                "current": None,
                "last": None if last is None else _shown(last),
                "defaults": {
                    "prepare_seconds": PREPARE_SECONDS,
                    "expected_seconds": EXPECTED_SECONDS,
                },
                "limits": {
                    "prepare_seconds": MAX_PREPARE_SECONDS,
                    "expected_seconds": MAX_EXPECTED_SECONDS,
                    "reason": MAX_REASON,
                },
            }
            if found is not None:
                known = store.parts(conn, found.id)
                again = (
                    _starts(conn, found) if found.closed else running & _on(conn).keys()
                )
                answer["current"] = _shown(found) | {
                    "fault": self.fault if found.state == "stopping" else None,
                    "agents": [
                        _agent_row(a, found, known.get(a.id), a.id in again, running)
                        for a in agent_store.list_agents(conn)
                    ],
                }
            return answer

        return await self._run(read)

    async def short(self) -> dict[str, Any]:
        """The state alone, for a program that waits."""
        found = await self._run(store.open_shutdown)
        state = "off" if found is None else found.state
        return {"state": state, "fault": self.fault if state == "stopping" else None}

    # ---------------------------------------------------------- the loop

    async def run(self) -> None:
        """Move the state on. ``Runner`` runs it."""
        while True:
            self._poke.clear()
            wait: float | None = TICK_SECONDS
            try:
                wait = await self.step()
            except Exception:
                _LOG.exception("the maintenance mode: a step failed; it runs again")
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(wait):
                    await self._poke.wait()

    async def step(self) -> float | None:
        """One look. Return the time to the next one, ``None`` for no open
        shutdown."""
        async with self._lock:
            found = await self._run(store.open_shutdown)
            if found is not None and found.state == "planned":
                found = await self._prepare(found)
        if found is None:
            return None
        if found.state == "planned":
            return TICK_SECONDS
        if found.state == "maintenance":
            await self._each(await self._inventory(), self._machine.rest, "stop")
            await self._tell_starts(found)
            return REST_SECONDS
        wait = await self._stop(found)
        await self._tell_starts(found)
        return wait

    async def _inventory(self, *, look: bool = False) -> set[str]:
        """The agents whose machine runs, starts, or has no settled state. ``look``:
        ask Incus first, else use the last look. Raise ``CannotLookError``."""
        unsettled: set[str] | None = set()
        if look:
            try:
                unsettled = await self._machine.look()
            except Exception as err:
                raise CannotLookError(FAULT_LOOK) from err
            if unsettled is None and await self._run(states.known_machine):
                raise CannotLookError(FAULT_HARNESS)
        marks = await self._run(states.running_marks)
        return {*marks, *(unsettled or ()), *self._machine.starting()}

    async def _stop(self, found: Shutdown) -> float:
        """``stopping``: stop the machines, end the open calls, and only then say that
        no agent runs. What the app cannot check stays in this state with a fault."""
        try:
            running = await self._inventory(look=True)
            await self._run(lambda c: _note_ran(c, found.id, running))
            await self._each(running, self._machine.rest, "stop")
            # The machines had their time to end in a clean way.
            async with self._lock:
                if not await self._is_stopping(found):
                    return TICK_SECONDS
                self.gate.seal()
                left = await self._inventory(look=True)
        except CannotLookError as err:
            self._say(str(err))
            return RETRY_SECONDS
        if left:
            # A machine that does not stop: try again.
            self._changed([], poke=False)
            return RETRY_SECONDS
        # A call can be open after its machine stopped, for example a model answer.
        count = await self.gate.drain(self.drain_seconds)
        async with self._lock:
            if not await self._is_stopping(found):
                return TICK_SECONDS
            if count:
                self._say(FAULT_CALLS.format(count=count))
                return RETRY_SECONDS
            now = iso(self.clock())
            await self._run(
                lambda c: store.move(c, found.id, ["stopping"], "maintenance", now)
            )
            self.fault = None
        _LOG.info("the maintenance mode is on: no machine runs")
        self._changed([], poke=False)
        return REST_SECONDS

    async def _is_stopping(self, found: Shutdown) -> bool:
        now_open = await self._run(store.open_shutdown)
        return (
            now_open is not None
            and now_open.id == found.id
            and now_open.state == "stopping"
        )

    def _say(self, fault: str) -> None:
        if fault != self.fault:
            self.fault = fault
            _LOG.warning("the maintenance mode waits: %s", fault)
            self._changed([], poke=False)

    async def _tell_starts(self, found: Shutdown) -> None:
        """Tell the readers when another set of agents starts at the end."""
        again = frozenset(await self._run(lambda c: _starts(c, found)))
        if again != self._again:
            self._again = again
            self._changed([], poke=False)

    async def _prepare(self, found: Shutdown) -> Shutdown:
        """The time to prepare: tell the agents that started meanwhile, and close
        the gate when each agent is ready or the time is over."""
        running, now = await self._inventory(), self.clock()
        if running != self._running:
            self._running = frozenset(running)
            self._changed([], poke=False)
        over = now >= moment(found.stops_at)
        if not over and not await self._all_ready(found, running, now):
            return found
        starts = self.gate.starts
        try:
            running = await self._inventory(look=True)
        except CannotLookError as err:
            if not over:
                # An agent that the app does not see can still prepare.
                return found
            _LOG.warning("the last look says which machines ran: %s", err)
        if not over:
            # A machine can run since the last look: its agent prepares too.
            if not await self._all_ready(found, running, now):
                return found
            if self.gate.starts != starts or self._machine.starting() - running:
                return found
        ended = await self._close(found, running, now)
        self._changed(ended, poke=False)
        return await self._run(store.open_shutdown) or found

    async def _all_ready(
        self, found: Shutdown, running: set[str], now: datetime
    ) -> bool:
        """Give the notice to each agent that has none, and ask if all are ready."""

        def read(conn: sqlite3.Connection) -> tuple[list[str], bool]:
            with transaction(conn):
                told = _notify(conn, found, running, now)
                known, on = store.parts(conn, found.id), _on(conn)
                mine = [known.get(a) for a in running if a in on]
                return told, all(p is not None and _settled(p, now) for p in mine)

        told, ready = await self._run(read)
        if told:
            self._changed(told, poke=False)
        return ready

    async def _close(
        self, found: Shutdown, running: set[str], now: datetime
    ) -> list[str]:
        """Close the gate and store what is true now. Return the agents whose notice
        ended."""

        def write(conn: sqlite3.Connection) -> list[str]:
            with transaction(conn):
                store.move(conn, found.id, ["planned"], "stopping", iso(now))
                on = _on(conn)
                for agent in agent_store.list_agents(conn):
                    facts = {"was_on": agent.id in on, "version": agent.version}
                    store.put(conn, found.id, agent.id, facts)
                _note_ran(conn, found.id, running)
                known = store.parts(conn, found.id).values()
                notices = [p.notice for p in known if p.notice is not None]
                return expire_items(conn, notices, now)

        # First the gate: no machine starts between the list and the stops.
        self.gate.close()
        try:
            ended = await self._run(write)
        except BaseException:
            self.gate.open()
            raise
        self.fault, self._again = None, frozenset()
        _LOG.info("the maintenance mode begins: %d machines stop", len(running))
        return ended

    async def _each(
        self, agents: Iterable[str], act: Callable[[str], Awaitable[None]], what: str
    ) -> None:
        """Stop or start some machines side by side. A fault stops no other one."""
        limit = asyncio.Semaphore(PARALLEL)

        async def one(agent_id: str) -> None:
            async with limit:
                try:
                    await act(agent_id)
                except Exception:
                    _LOG.exception("cannot %s the machine of agent %s", what, agent_id)

        async with asyncio.TaskGroup() as group:
            for agent_id in agents:
                group.create_task(one(agent_id))

    async def close(self) -> None:
        """Stop the starts after an end. The next start of the app starts each
        agent that is on."""
        for task in list(self._resumes):
            task.cancel()
        await asyncio.gather(*self._resumes, return_exceptions=True)

    # ---------------------------------------------------------- helpers

    async def _run[R](self, fn: Callable[[sqlite3.Connection], R]) -> R:
        if self._db is None:
            raise ApiError(503, "starting", "the app starts or stops now")
        return await self._db.run(fn)

    def _changed(self, agents: Iterable[str], *, poke: bool = True) -> None:
        for agent_id in dict.fromkeys(agents):
            self.added(agent_id)
        self._events.publish(TOPIC, "updated", TOPIC)
        if poke:
            self._poke.set()


class Runner:
    """Runs the loop. List it after the machine harness."""

    name = "maintenance-runner"

    def __init__(self, maintenance: Maintenance) -> None:
        self._maintenance = maintenance
        self._task: asyncio.Task[None] | None = None

    async def start(self, ctx: AppContext) -> None:
        del ctx
        self._task = asyncio.create_task(self._maintenance.run(), name="maintenance")
        self._maintenance.active = True

    async def stop(self) -> None:
        self._maintenance.active = False
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._maintenance.close()


# ------------------------------------------------------------------- rows


def _short(stamp: str) -> str:
    """A UTC time for a sentence."""
    return moment(stamp).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _put(  # noqa: PLR0913, PLR0917 - one value for each part of the item
    conn: sqlite3.Connection,
    agent_id: str,
    cause: str,
    data: dict[str, Any],
    now: datetime,
    deadline: datetime | None = None,
) -> int | None:
    """An item that no limit refuses and that merges with no other one."""
    item = insert_item(
        conn,
        agent_id,
        SHUTDOWN,
        "operator",
        cause,
        data,
        now=now,
        deadline=deadline,
        over_limit=True,
    ).item
    return None if item is None else item.row_id


def _notify(
    conn: sqlite3.Connection, shutdown: Shutdown, running: set[str], now: datetime
) -> list[str]:
    """Give the notice to each running agent that has none."""
    stops = moment(shutdown.stops_at)
    known = store.parts(conn, shutdown.id)
    told = []
    for agent_id in _on(conn):
        part = known.get(agent_id)
        if agent_id not in running or (part is not None and part.notice is not None):
            continue
        data = {
            "event": "planned",
            "shutdown_id": shutdown.id,
            "stops_at": shutdown.stops_at,
            "prepare_seconds": shutdown.prepare_seconds,
            "expected_seconds": shutdown.expected_seconds,
            "reason": shutdown.reason,
            "text": _READY.format(
                stops_at=_short(shutdown.stops_at), shutdown_id=shutdown.id
            ),
        }
        cause = "The operator plans a stop of all agents"
        notice = _put(conn, agent_id, cause, data, now, stops)
        store.put(conn, shutdown.id, agent_id, {"notice": notice})
        told.append(agent_id)
    return told


def _note_ran(conn: sqlite3.Connection, shutdown_id: str, running: set[str]) -> None:
    """These machines ran before the mode, so they start again at its end."""
    for agent_id in running & _on(conn).keys():
        store.put(conn, shutdown_id, agent_id, {"ran": 1})


def _settled(part: Part, now: datetime) -> bool:
    """The agent is ready, and the turn that said so had time to end."""
    if part.ready_at is None:
        return False
    return part.notice_state != "leased" or now >= moment(part.ready_at) + SETTLE


def _shown(shutdown: Shutdown) -> dict[str, Any]:
    return {
        "id": shutdown.id,
        "state": shutdown.state,
        "origin": shutdown.origin,
        "by": shutdown.by_name,
        "reason": shutdown.reason,
        "prepare_seconds": shutdown.prepare_seconds,
        "expected_seconds": shutdown.expected_seconds,
        "created_at": shutdown.created_at,
        "stops_at": shutdown.stops_at,
        "closed_at": shutdown.closed_at,
        "reached_at": shutdown.reached_at,
        "ended_at": shutdown.ended_at,
        "seconds": shutdown.seconds(),
    }


def _agent_row(
    agent: Agent, shutdown: Shutdown, part: Part | None, again: bool, running: set[str]
) -> dict[str, Any]:
    """One agent for the operator. ``status``: ``preparing``, ``ready``,
    ``stopping`` or ``off``. ``starts_again``: the end of the mode starts it."""
    if agent.id not in running:
        status = "off"
    elif shutdown.closed:
        status = "stopping"
    else:
        status = "ready" if part and part.ready_at else "preparing"
    return {
        "agent_id": agent.id,
        "name": agent.name,
        "status": status,
        "ready_at": part.ready_at if part else None,
        "note": part.note if part else None,
        "starts_again": again,
    }
