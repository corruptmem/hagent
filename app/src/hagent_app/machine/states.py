"""The state records of the machines (TASK-210.9, design-machine section 13).

A **state record** tells a start, a stop, a crash or an OOM kill of a machine,
with its time and its cause. (An **OOM kill**: the kernel stops a process
because the machine used all of its memory.)

The app does not count the events of Incus. It compares the state that Incus
gives now with the last state that it saw (the **mark**). So:

- an event that comes two times gives one record;
- a change while the app was off gives its record at the next start of the app;
- a fast stop and start gives both records: the start time of Incus changed.

The cause comes from two places. A step of the app names its cause before it
calls Incus (``caused`` and ``step``). For each other change, the lifecycle
event of Incus tells if somebody asked for it. Without an event, the cause is
``unknown``.

Incus does not tell a power-off inside the machine from a fault of its first
process. Both are a ``crash`` with the cause ``machine``: the machine stopped,
and nobody asked Incus for it.

A **hold** is the stop of the operator. It stays until the operator starts the
machine or turns the agent off. The app starts no machine with a hold.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

import aiohttp

from hagent_app.machine.incus import IncusError
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Kind = Literal["start", "stop", "crash", "oom"]
type Change = Literal["start", "stop"]
type CauseName = Literal["operator", "app", "host", "machine", "unknown"]

# The check with no event: it finds an OOM kill and each change whose event
# the app did not get.
CHECK_SECONDS = 30.0
# The wait after an event: Incus sends more than one event for a restart.
SETTLE_SECONDS = 0.5
# The time limit of one read of Incus.
READ_SECONDS = 15.0
# An event explains a change that the app sees in this time.
EVENT_AGE = timedelta(minutes=5)
# Incus keeps its metrics for 8 s. So a count directly after a start can be
# the one of the last run.
OOM_AGE = timedelta(seconds=20)
# The app writes the time of the last look this often, not at each look.
SEEN_AGE = timedelta(minutes=5)
MAX_RECORDS = 200

_STOP_ACTIONS = frozenset(
    {"instance-stopped", "instance-shutdown", "instance-restarted"}
)
_START_ACTIONS = frozenset({"instance-started", "instance-restarted"})
_ACTIONS: Mapping[Change, frozenset[str]] = {
    "stop": _STOP_ACTIONS,
    "start": _START_ACTIONS,
}
_SOURCE = re.compile(r"^/1\.0/instances/([a-zA-Z0-9-]{1,63})(?:\?|$)")
_OOM = re.compile(
    r"^\w+_memory_OOM_kills_total\{([^}]*)\}\s+([0-9.eE+]+)\s*$", re.MULTILINE
)
_LABEL = re.compile(r'(\w+)="([^"]*)"')


@dataclass(frozen=True, slots=True)
class Cause:
    name: CauseName
    reason: str


UNKNOWN = Cause("unknown", "The app did not see the cause")
WHILE_OFF = Cause("unknown", "This happened while the app was off")
_APP_STEP = Cause("app", "A step of the app")
_STEP_CAUSE: ContextVar[Cause] = ContextVar("machine_step_cause", default=_APP_STEP)


@contextlib.contextmanager
def caused(name: CauseName, reason: str) -> Iterator[None]:
    """Name the cause of each start and stop of the machine in this block."""
    token = _STEP_CAUSE.set(Cause(name, reason))
    try:
        yield
    finally:
        _STEP_CAUSE.reset(token)


@dataclass(frozen=True, slots=True)
class Event:
    """A lifecycle event of Incus. ``asked``: somebody asked Incus for it."""

    action: str
    at: datetime
    asked: bool


@dataclass(frozen=True, slots=True)
class Seen:
    """What Incus tells about a machine. ``oom_kills`` is ``None`` when the
    app did not read it."""

    running: bool
    started_at: str | None = None
    oom_kills: int | None = None


@dataclass(frozen=True, slots=True)
class Mark:
    running: bool
    started_at: str | None
    oom_kills: int
    seen_at: str


@dataclass(frozen=True, slots=True)
class Record:
    kind: Kind
    cause: CauseName
    reason: str
    at: str
    after: str | None = None
    count: int | None = None
    id: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "cause": self.cause,
            "reason": self.reason,
            "at": self.at,
            "after": self.after,
            "count": self.count,
        }


def iso(value: datetime) -> str:
    """A time with a fixed width, so that the texts sort by time."""
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def start_time(value: Any) -> str | None:
    """The start time of Incus (``last_used_at``), or ``None`` for a machine
    that never started. Incus gives nanoseconds."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"(\.\d{1,6})\d*", r"\1", value)
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    if found.tzinfo is None or found.year < 2000:  # noqa: PLR2004 - the zero time
        return None
    return iso(found)


def oom_counts(metrics: str, project: str) -> dict[str, int]:
    """The OOM count by instance name, from the metrics text of Incus."""
    found: dict[str, int] = {}
    for labels, value in _OOM.findall(metrics):
        label = dict(_LABEL.findall(labels))
        if label.get("project", project) == project and "name" in label:
            with contextlib.suppress(ValueError, OverflowError):
                found[label["name"]] = int(float(value))
    return found


# How the app explains a change: the cause, the time if it is known, and true
# for a stop that nobody asked for.
type Explain = Callable[[Change], tuple[Cause, datetime | None, bool]]


def compare(
    mark: Mark | None, seen: Seen, explain: Explain, now: datetime
) -> list[Record]:
    """The records between ``mark`` and ``seen``, oldest first."""
    found: list[Record] = []
    was = mark is not None and mark.running
    again = (
        mark is not None
        and seen.started_at is not None
        # The restore of a version can bring back an older start time.
        and (mark.started_at is None or seen.started_at > mark.started_at)
    )
    since = None if mark is None else mark.seen_at

    def stop(latest: str) -> None:
        cause, at, crash = explain("stop")
        found.append(
            Record(
                "crash" if crash else "stop",
                cause.name,
                cause.reason,
                latest if at is None else min(iso(at), latest),
                since if at is None and cause.name not in {"operator", "app"} else None,
            )
        )

    def start() -> None:
        cause, at, _ = explain("start")
        when = seen.started_at or iso(at or now)
        found.append(Record("start", cause.name, cause.reason, when))

    if seen.running:
        if was and again:
            stop(seen.started_at or iso(now))
        if not was or again:
            start()
    elif was:
        stop(iso(now))
    elif again:
        # It ran and stopped between two looks.
        start()
        stop(iso(now))
    if seen.running and seen.oom_kills is not None:
        base = mark.oom_kills if mark is not None and was and not again else 0
        if seen.oom_kills > base:
            count = seen.oom_kills - base
            found.append(
                Record(
                    "oom",
                    "machine",
                    "The machine used all of its memory, so the kernel stopped"
                    f" {count} process{'' if count == 1 else 'es'}",
                    iso(now),
                    since if was and not again else seen.started_at,
                    count,
                )
            )
    return found


# ------------------------------------------------------------------ store


def _mark(conn: sqlite3.Connection, agent_id: str) -> Mark | None:
    row = conn.execute(
        "SELECT running, started_at, oom_kills, seen_at FROM machine_state_marks"
        " WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    return None if row is None else Mark(bool(row[0]), row[1], row[2], row[3])


def running_marks(conn: sqlite3.Connection) -> list[str]:
    """The agents whose machine ran at the last look."""
    rows = conn.execute("SELECT agent_id FROM machine_state_marks WHERE running = 1")
    return [str(r[0]) for r in rows]


def apply(  # noqa: PLR0913, PLR0917 - the facts of one look
    conn: sqlite3.Connection,
    agent_id: str,
    seen: Seen,
    explain: Explain,
    now: datetime,
    last_look: str | None = None,
    *,
    wait: bool = False,
) -> list[Record] | None:
    """Write the records of the changes since the mark, and the new mark. A
    deleted agent gets none. ``last_look`` is the time of the last look of this
    run of the app: the mark in the database can be older. With ``wait``, a
    change that the app cannot explain changes nothing and gives ``None``: its
    event can come a moment later."""
    with transaction(conn):
        live = conn.execute(
            "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL", (agent_id,)
        ).fetchone()
        if live is None:
            return []
        stored = mark = _mark(conn, agent_id)
        if mark is not None and last_look is not None and last_look > mark.seen_at:
            mark = Mark(mark.running, mark.started_at, mark.oom_kills, last_look)
        found = compare(mark, seen, explain, now)
        if wait and any(UNKNOWN.reason == r.reason for r in found):
            return None
        conn.executemany(
            "INSERT INTO machine_states (agent_id, kind, cause, reason, at, after,"
            " count) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (agent_id, r.kind, r.cause, r.reason, r.at, r.after, r.count)
                for r in found
            ],
        )
        same_run = stored is not None and (
            seen.started_at is None or seen.started_at == stored.started_at
        )
        kept = stored.oom_kills if stored is not None and same_run else 0
        new = Mark(
            seen.running,
            seen.started_at or (None if stored is None else stored.started_at),
            kept if seen.oom_kills is None else seen.oom_kills,
            iso(now),
        )
        if (
            stored is None
            or found
            or (stored.running, stored.started_at, stored.oom_kills)
            != (new.running, new.started_at, new.oom_kills)
            or new.seen_at >= iso(datetime.fromisoformat(stored.seen_at) + SEEN_AGE)
        ):
            conn.execute(
                "INSERT OR REPLACE INTO machine_state_marks (agent_id, running,"
                " started_at, oom_kills, seen_at) VALUES (?, ?, ?, ?, ?)",
                (
                    agent_id,
                    int(new.running),
                    new.started_at,
                    new.oom_kills,
                    new.seen_at,
                ),
            )
    return found


def records(
    conn: sqlite3.Connection, agent_id: str, limit: int, before: int | None = None
) -> list[Record]:
    """The records of the agent, newest first."""
    rows = conn.execute(
        "SELECT kind, cause, reason, at, after, count, id FROM machine_states"
        " WHERE agent_id = ? AND (?2 IS NULL OR id < ?2) ORDER BY id DESC LIMIT ?3",
        (agent_id, before, limit),
    )
    return [Record(*r) for r in rows]


def last_change(conn: sqlite3.Connection, agent_id: str) -> Record | None:
    """The last start, stop or crash."""
    row = conn.execute(
        "SELECT kind, cause, reason, at, after, count, id FROM machine_states"
        " WHERE agent_id = ? AND kind != 'oom' ORDER BY id DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    return None if row is None else Record(*row)


def held(conn: sqlite3.Connection, agent_id: str) -> bool:
    """The operator stopped the machine, and it stays off."""
    row = conn.execute(
        "SELECT 1 FROM machine_holds WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return row is not None


def set_hold(conn: sqlite3.Connection, agent_id: str, now: datetime | None) -> None:
    """Set the hold, or end it with ``now`` as ``None``."""
    with transaction(conn):
        if now is None:
            conn.execute("DELETE FROM machine_holds WHERE agent_id = ?", (agent_id,))
        else:
            conn.execute(
                "INSERT OR IGNORE INTO machine_holds VALUES (?, ?)",
                (agent_id, iso(now)),
            )


def _event_cause(change: Change, event: Event) -> tuple[Cause, datetime, bool]:
    """The cause that the event of Incus tells."""
    if event.asked:
        word = "started" if change == "start" else "stopped"
        return Cause("host", f"A program on the host {word} it"), event.at, False
    if event.action == "instance-restarted":
        return Cause("machine", "The machine restarted itself"), event.at, False
    if event.action == "instance-shutdown":
        reason = (
            "The machine stopped by itself: a power-off inside it, or a fault of its"
            " first process"
        )
        return Cause("machine", reason), event.at, True
    return UNKNOWN, event.at, False


# ---------------------------------------------------------------- service

# The machines of this install by agent ID, each as the instance of Incus.
type Listing = Callable[[], Awaitable[Mapping[str, Mapping[str, Any]]]]
type Metrics = Callable[[], Awaitable[str]]
type Events = Callable[[], contextlib.AbstractAsyncContextManager[Any]]


class StateRecords:
    """Compares the machines with their marks and writes the records.

    ``changed`` gets the agent ID and the records after each new record."""

    def __init__(  # noqa: PLR0913 - the parts of Incus
        self,
        db: Database,
        listing: Listing,
        *,
        metrics: Metrics | None = None,
        events: Events | None = None,
        project: str = "default",
        changed: Callable[[str, list[Record]], None] = lambda _agent, _found: None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._listing = listing
        self._metrics = metrics
        self._open_events = events
        self._project = project
        self._changed = changed
        self._clock = clock
        # One look at a time: an old answer of Incus must not follow a new one.
        self._lock = asyncio.Lock()
        # The steps of the app that run now, and the last events, by agent ID
        # and by machine name.
        self._steps: dict[str, dict[Change, Cause]] = {}
        self._events: dict[str, dict[Change, Event]] = {}
        # The steps that failed or whose look failed: Incus can still make the
        # change after the time limit of the app.
        self._late: dict[str, dict[Change, tuple[Cause, datetime]]] = {}
        # The agents with a change that waits for its event.
        self._waits: set[str] = set()
        # The last record of each change by machine name: an event from before it
        # is about a change that has its record.
        self._recorded: dict[str, dict[Change, datetime]] = {}
        self._last_look: str | None = None
        self._poke = asyncio.Event()

    # ------------------------------------------------------------- steps

    @contextlib.contextmanager
    def step(self, agent_id: str, change: Change) -> Iterator[None]:
        """The app makes ``change`` in this block, for the cause of
        ``caused``."""
        mine = self._steps.setdefault(agent_id, {})
        before = mine.get(change)
        mine[change] = _STEP_CAUSE.get()
        try:
            yield
        except BaseException:
            self.late(agent_id, change)
            raise
        finally:
            if before is None:
                mine.pop(change, None)
            else:
                mine[change] = before
            if not mine:
                self._steps.pop(agent_id, None)

    def late(self, agent_id: str, change: Change) -> None:
        """Keep the cause of a step of the app: its change can come later."""
        self._late.setdefault(agent_id, {})[change] = (_STEP_CAUSE.get(), self._clock())

    # ------------------------------------------------------------ events

    def note(self, message: Any) -> None:
        """Keep a lifecycle event of Incus, and look soon."""
        if not isinstance(message, Mapping) or message.get("type") != "lifecycle":
            return
        meta = message.get("metadata")
        if not isinstance(meta, Mapping):
            return
        action = str(meta.get("action"))
        source = _SOURCE.match(str(meta.get("source")))
        if source is None or message.get("project", self._project) != self._project:
            return
        try:
            stamp = start_time(message.get("timestamp"))
            at = self._clock() if stamp is None else datetime.fromisoformat(stamp)
        except ValueError:
            at = self._clock()
        event = Event(action, at, bool(meta.get("requestor")))
        done = self._recorded.get(source[1], {})
        for change, actions in _ACTIONS.items():
            if action not in actions:
                continue
            if change in done and at <= done[change]:
                continue
            self._events.setdefault(source[1], {})[change] = event
            self._poke.set()

    def _explain(self, agent_id: str, machine: str, now: datetime) -> Explain:
        steps = dict(self._steps.get(agent_id, {}))
        events = dict(self._events.get(machine, {}))
        late = dict(self._late.get(agent_id, {}))
        first = self._last_look is None

        def explain(change: Change) -> tuple[Cause, datetime | None, bool]:
            if (cause := steps.get(change)) is not None:
                return cause, None, False
            event = events.get(change)
            if event is not None and now - event.at > EVENT_AGE:
                event = None
            cause, since = late.get(change, (None, now))
            # The event of a change that the machine made itself has no
            # ``requestor``: such a change is not the late step of the app.
            if (
                cause is not None
                and now - since <= EVENT_AGE
                and (event is None or event.asked)
            ):
                return cause, None if event is None else event.at, False
            if event is None:
                return WHILE_OFF if first else UNKNOWN, None, False
            return _event_cause(change, event)

        return explain

    # -------------------------------------------------------------- looks

    async def look(self, *, metrics: bool = False) -> bool:
        """Compare each machine with its mark. A fault of Incus changes
        nothing and gives false: the next look finds the same change."""
        try:
            async with self._lock:
                await self._look(metrics=metrics)
                return True
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the states of the machines: %r", err)
        except Exception:
            _LOG.exception("the state records failed")
        return False

    async def _look(self, *, metrics: bool) -> None:
        async with asyncio.timeout(READ_SECONDS):
            found = await self._listing()
        counts: dict[str, int] = {}
        if metrics and self._metrics is not None:
            try:
                async with asyncio.timeout(READ_SECONDS):
                    counts = oom_counts(await self._metrics(), self._project)
            except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
                _LOG.warning("cannot read the OOM counts of Incus: %r", err)
        now = self._clock()
        looks: list[tuple[str, str, Seen]] = []
        for agent_id, item in found.items():
            name, status = str(item.get("name")), str(item.get("status")).lower()
            if status not in {"running", "frozen", "stopped"}:
                continue  # between two states
            started = start_time(item.get("last_used_at"))
            old = started is not None and started < iso(now - OOM_AGE)
            looks.append(
                (
                    agent_id,
                    name,
                    Seen(
                        status != "stopped", started, counts.get(name) if old else None
                    ),
                )
            )
        looks.extend(
            (agent_id, "", Seen(running=False))
            for agent_id in await self._db.run(running_marks)
            if agent_id not in found
        )
        last = self._last_look
        changed: dict[str, list[Record]] = {}
        for agent_id, name, seen in looks:
            # A change can be there a moment before its event: look once more.
            wait = self._open_events is not None and agent_id not in self._waits
            new = await self._db.run(
                partial(
                    apply,
                    agent_id=agent_id,
                    seen=seen,
                    explain=self._explain(agent_id, name, now),
                    now=now,
                    last_look=last,
                    wait=wait,
                )
            )
            if new is None:
                self._waits.add(agent_id)
                self._poke.set()
                continue
            self._waits.discard(agent_id)
            if new:
                changed[agent_id] = new
                for record in new:
                    if record.kind != "oom":
                        used: Change = "start" if record.kind == "start" else "stop"
                        self._events.get(name, {}).pop(used, None)
                        self._late.get(agent_id, {}).pop(used, None)
                        self._recorded.setdefault(name, {})[used] = now
        self._last_look = iso(now)
        names = {str(item.get("name")) for item in found.values()}
        # The events of the other instances of the host, and the old ones.
        self._events = {
            name: kept
            for name, mine in self._events.items()
            if name in names
            and (kept := {c: e for c, e in mine.items() if now - e.at <= EVENT_AGE})
        }
        for agent_id, new in changed.items():
            for record in new:
                _LOG.info(
                    "machine of agent %s: %s (%s)", agent_id, record.kind, record.cause
                )
            self._changed(agent_id, new)

    async def run(self) -> None:
        """Look after each event and each ``CHECK_SECONDS``."""
        loop = asyncio.get_running_loop()
        while True:
            self._poke.clear()
            event = True
            try:
                async with asyncio.timeout(CHECK_SECONDS):
                    await self._poke.wait()
            except TimeoutError:
                event = False
            if not event:
                await self.look(metrics=True)
                continue
            await asyncio.sleep(SETTLE_SECONDS)
            await self.look()
            end = loop.time() + READ_SECONDS
            # Incus can send the event before the state changes.
            while self._waiting() and loop.time() < end:
                await asyncio.sleep(1)
                await self.look()

    def _waiting(self) -> bool:
        """An event has no record yet."""
        now = self._clock()
        return any(
            now - event.at < timedelta(seconds=READ_SECONDS)
            for mine in self._events.values()
            for event in mine.values()
        )

    async def follow(self) -> None:
        """Read the lifecycle events of Incus. After a fault, connect again."""
        delay = 1.0
        while self._open_events is not None:
            try:
                async with self._open_events() as messages:
                    # A change before the connection has no event.
                    self._poke.set()
                    async for message in messages:
                        delay = 1.0
                        self.note(message)
            except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
                _LOG.warning("no events from Incus: %r", err)
            except Exception:
                _LOG.exception("the events of Incus failed")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)
