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
from typing import TYPE_CHECKING, Any, Literal, Protocol

import aiohttp

from hagent_app.machine.incus import IncusError
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Kind = Literal["start", "stop", "crash", "oom"]
type Change = Literal["start", "stop"]
type Action = Literal["stop", "start", "restart"]
# A step that can fail: ``limits`` is the change of the limits in Incus.
type Step = Action | Literal["limits"]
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
# The OOM count of a mark whose machine ran before the records: the next count is
# the base, and it gives no record.
UNCOUNTED = -1
# Incus keeps its metrics for 8 s. So a count directly after a start can be
# the one of the last run.
OOM_AGE = timedelta(seconds=20)
# The app writes the time of the last look this often, not at each look.
SEEN_AGE = timedelta(minutes=5)
MAX_RECORDS = 200
# The most characters of the error of a failed step.
MAX_ERROR = 300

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
    # The machine is off because it stopped by itself.
    crashed: bool = False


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
# The steps of the operator, with their reason and the changes that they make.
OPERATOR: dict[Action, str] = {
    "stop": "The operator stopped it",
    "start": "The operator started it",
    "restart": "The operator restarted it",
}
_CHANGES: dict[Action, tuple[Change, ...]] = {
    "stop": ("stop",),
    "start": ("start",),
    "restart": ("stop", "start"),
}

type Explain = Callable[[Change], tuple[Cause, datetime | None, bool]]


def _older(mark: Mark | None, seen: Seen, begun: str | None) -> bool:
    """A machine that the app sees for the first time, and that ran before this
    run of the app: its start is older than the records."""
    return (
        mark is None
        and seen.running
        and begun is not None
        and seen.started_at is not None
        and seen.started_at < begun
    )


def compare(
    mark: Mark | None,
    seen: Seen,
    explain: Explain,
    now: datetime,
    begun: str | None = None,
) -> list[Record]:
    """The records between ``mark`` and ``seen``, oldest first. ``begun`` is the
    start of this run of the app. A machine with no mark that ran before it has
    no record: its start is older than the records."""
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

    old = _older(mark, seen, begun)
    if seen.running:
        if was and again:
            stop(seen.started_at or iso(now))
        if (not was or again) and not old:
            start()
    elif was:
        stop(iso(now))
    elif again:
        # It ran and stopped between two looks.
        start()
        stop(iso(now))
    if seen.running and seen.oom_kills is not None and not old:
        base = mark.oom_kills if mark is not None and was and not again else 0
        if base != UNCOUNTED and seen.oom_kills > base:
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


def read_mark(conn: sqlite3.Connection, agent_id: str) -> Mark | None:
    row = conn.execute(
        "SELECT running, started_at, oom_kills, seen_at, crashed"
        " FROM machine_state_marks WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return None
    return Mark(bool(row[0]), row[1], row[2], row[3], bool(row[4]))


def running_marks(conn: sqlite3.Connection) -> list[str]:
    """The agents whose machine ran at the last look."""
    rows = conn.execute("SELECT agent_id FROM machine_state_marks WHERE running = 1")
    return [str(r[0]) for r in rows]


# Runs in the transaction of the records, with the old mark, the new one and the
# records.
type Also = Callable[[sqlite3.Connection, Mark | None, Mark, list[Record]], None]


def apply(  # noqa: PLR0913, PLR0917 - the facts of one look
    conn: sqlite3.Connection,
    agent_id: str,
    seen: Seen,
    explain: Explain,
    now: datetime,
    last_look: str | None = None,
    *,
    wait: bool = False,
    begun: str | None = None,
    also: Also | None = None,
) -> list[Record] | None:
    """Write the records of the changes since the mark, and the new mark. A
    deleted agent gets none. ``last_look`` is the time of the last good look at
    this machine in this run of the app: the mark in the database can be older.
    With ``wait``, a change that the app cannot explain changes nothing and
    gives ``None``: its event can come a moment later."""
    with transaction(conn):
        live = conn.execute(
            "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL", (agent_id,)
        ).fetchone()
        if live is None:
            return []
        stored = mark = read_mark(conn, agent_id)
        if mark is not None and last_look is not None and last_look > mark.seen_at:
            mark = Mark(mark.running, mark.started_at, mark.oom_kills, last_look)
        found = compare(mark, seen, explain, now, begun)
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
        if stored is not None and same_run:
            kept = stored.oom_kills
        else:
            kept = UNCOUNTED if _older(stored, seen, begun) else 0
        ends = [r.kind for r in found if r.kind in {"stop", "crash"}]
        crashed = ends[-1] == "crash" if ends else stored is not None and stored.crashed
        new = Mark(
            seen.running,
            seen.started_at or (None if stored is None else stored.started_at),
            kept if seen.oom_kills is None else seen.oom_kills,
            iso(now),
            crashed and not seen.running,
        )
        if (
            stored is None
            or found
            or (stored.running, stored.started_at, stored.oom_kills, stored.crashed)
            != (new.running, new.started_at, new.oom_kills, new.crashed)
            or new.seen_at >= iso(datetime.fromisoformat(stored.seen_at) + SEEN_AGE)
        ):
            conn.execute(
                "INSERT OR REPLACE INTO machine_state_marks (agent_id, running,"
                " started_at, oom_kills, seen_at, crashed)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    agent_id,
                    int(new.running),
                    new.started_at,
                    new.oom_kills,
                    new.seen_at,
                    int(new.crashed),
                ),
            )
        if also is not None:
            also(conn, mark, new, found)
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


def held(conn: sqlite3.Connection, agent_id: str) -> bool:
    """The operator stopped the machine, and it stays off."""
    row = conn.execute(
        "SELECT 1 FROM machine_holds WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return row is not None


def end_hold(conn: sqlite3.Connection, agent_id: str) -> None:
    with transaction(conn):
        conn.execute("DELETE FROM machine_holds WHERE agent_id = ?", (agent_id,))


def begin_step(
    conn: sqlite3.Connection, agent_id: str, action: Action, now: datetime
) -> None:
    """The operator asked for ``action``. The database knows it before the step
    runs, so a stop of the app in the step loses neither the hold nor the
    cause."""
    with transaction(conn):
        if action == "stop":
            conn.execute(
                "INSERT OR IGNORE INTO machine_holds VALUES (?, ?)",
                (agent_id, iso(now)),
            )
        else:
            conn.execute("DELETE FROM machine_holds WHERE agent_id = ?", (agent_id,))
        conn.execute(
            "INSERT OR REPLACE INTO machine_steps VALUES (?, ?, ?)",
            (agent_id, action, iso(now)),
        )


def end_step(conn: sqlite3.Connection, agent_id: str) -> None:
    with transaction(conn):
        conn.execute("DELETE FROM machine_steps WHERE agent_id = ?", (agent_id,))


def _cut_steps(conn: sqlite3.Connection) -> list[tuple[str, Action]]:
    """Take the steps that the last run of the app did not end."""
    with transaction(conn):
        rows = conn.execute("SELECT agent_id, action FROM machine_steps").fetchall()
        conn.execute("DELETE FROM machine_steps")
    return [(r[0], r[1]) for r in rows]


# ----------------------------------------------------------------- status


@dataclass(frozen=True, slots=True)
class MachineStatus:
    """``value`` is ``up`` (the machine runs, or the agent has none yet),
    ``stopped`` or ``error``: it is off after a fault. ``failed`` is the last
    step that failed and whose state did not come yet."""

    value: Literal["up", "stopped", "error"]
    held: bool
    failed: Step | None
    # The text of the failure, for the operator (TASK-292.22).
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Failure:
    """A step that failed, with its error."""

    step: Step
    error: str

    @classmethod
    def of(cls, step: Step, err: BaseException) -> Failure:
        return cls(step, error_text(err))


def error_text(err: BaseException) -> str:
    """The text of an error for a page, in one line and not too long."""
    text = " ".join(str(err).split()) or type(err).__name__
    return text if len(text) <= MAX_ERROR else text[: MAX_ERROR - 1] + "…"


def status_of(mark: Mark | None, failed: Step | None, *, held: bool) -> MachineStatus:
    """The status of a machine, for the sensor and for the panel. The real state
    comes first: a hold is a wish of the operator, and not a state."""
    running = mark is not None and mark.running
    if failed == ("start" if running else "stop"):
        failed = None
    if running:
        return MachineStatus("up", held, failed)
    if held:
        return MachineStatus("stopped", held, failed)
    if failed is not None or (mark is not None and mark.crashed):
        return MachineStatus("error", held, failed)
    return MachineStatus("up" if mark is None else "stopped", held, failed)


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


class Watch(Protocol):
    """Reads the use of the machines in the same look (``resources.Resources``)."""

    async def read(
        self,
        found: Mapping[str, Mapping[str, Any]],
        metrics: str | None,
        counts: Mapping[str, int],
        now: datetime,
    ) -> None: ...

    def write(  # noqa: PLR0913, PLR0917 - the facts of one look
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        old: Mark | None,
        new: Mark,
        records: list[Record],
        now: datetime,
        *,
        counted: bool,
    ) -> None: ...

    def written(self, agent_id: str) -> None: ...

    def settled(self, agent_id: str) -> None: ...


# ``settle`` looks this many times, with this wait between them: Incus keeps its
# metrics for 8 s.
SETTLE_LOOKS = 6
SETTLE_PAUSE = 2.0


class StateRecords:
    """Compares the machines with their marks and writes the records.

    ``changed`` gets the agent ID and the records after each new record. ``watch``
    reads the use of the machines in the same look."""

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
        watch: Watch | None = None,
        pause: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._db = db
        self.watch = watch
        self._pause = pause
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
        # The time of the last good look at each machine in this run. A look that
        # waits for an event, or that meets a machine between two states, is none.
        self._looked: dict[str, str] = {}
        self._begun = iso(clock())
        self._cut_read = False
        # The last record of each change by machine name: an event from before it
        # is about a change that has its record.
        self._recorded: dict[str, dict[Change, datetime]] = {}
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

    async def done(self, agent_id: str, change: Change) -> None:
        """The app made ``change``: look now. The change can get its record
        later, when the look fails or waits for the event of an older change. Its
        cause then stays."""
        if not await self.look() or agent_id in self._waits:
            self.late(agent_id, change)

    async def settle(self, agent_id: str, kills: int) -> None:
        """The app stops the machine next. The machine counted ``kills`` memory
        kills since its start, and the metrics of Incus can be some seconds old. So
        wait until the host has them too. Only the count of the host gives a record:
        a machine with a wrong count makes only its own stop longer. When the count
        does not come, the next run asks the journal (``Resources``)."""
        for turn in range(SETTLE_LOOKS):
            mark = await self._db.run(lambda c: read_mark(c, agent_id))
            if not kills or (mark is not None and mark.oom_kills >= kills):
                if self.watch is not None:
                    self.watch.settled(agent_id)
                return
            if mark is None or mark.oom_kills == UNCOUNTED:
                return
            if turn:
                await self._pause(SETTLE_PAUSE)
            await self.look(metrics=True)

    async def _read_cut_steps(self) -> None:
        """The steps of the operator that a stop of the app cut. Incus can have
        made the change at each time since then, so their age counts from now."""
        now = self._clock()
        for agent_id, action in await self._db.run(_cut_steps):
            cause = Cause("operator", OPERATOR[action])
            mine = self._late.setdefault(agent_id, {})
            for change in _CHANGES[action]:
                mine.setdefault(change, (cause, now))
        self._cut_read = True

    def poke(self) -> None:
        """Look soon."""
        self._poke.set()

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
        first = agent_id not in self._looked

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

    def _also(self, agent_id: str, seen: Seen, now: datetime) -> Also | None:
        watch = self.watch
        if watch is None:
            return None
        counted = seen.oom_kills is not None

        def write(
            conn: sqlite3.Connection, old: Mark | None, new: Mark, found: list[Record]
        ) -> None:
            watch.write(conn, agent_id, old, new, found, now, counted=counted)

        return write

    async def _read_metrics(self) -> str | None:
        if self._metrics is None:
            return None
        try:
            async with asyncio.timeout(READ_SECONDS):
                return await self._metrics()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the OOM counts of Incus: %r", err)
            return None

    async def _look(self, *, metrics: bool) -> None:
        if not self._cut_read:
            await self._read_cut_steps()
        async with asyncio.timeout(READ_SECONDS):
            found = await self._listing()
        text = await self._read_metrics() if metrics else None
        counts = {} if text is None else oom_counts(text, self._project)
        now = self._clock()
        if self.watch is not None:
            await self.watch.read(found, text, counts, now)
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
                    last_look=self._looked.get(agent_id),
                    wait=wait,
                    begun=self._begun,
                    also=self._also(agent_id, seen, now),
                )
            )
            if new is None:
                self._waits.add(agent_id)
                self._poke.set()
                continue
            if self.watch is not None:
                self.watch.written(agent_id)
            self._waits.discard(agent_id)
            self._looked[agent_id] = iso(now)
            if new:
                changed[agent_id] = new
                for record in new:
                    if record.kind != "oom":
                        used: Change = "start" if record.kind == "start" else "stop"
                        self._events.get(name, {}).pop(used, None)
                        self._late.get(agent_id, {}).pop(used, None)
                        self._recorded.setdefault(name, {})[used] = now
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
