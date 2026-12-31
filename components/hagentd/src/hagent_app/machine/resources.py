"""The use of the limits of a machine, and the messages about it (TASK-301,
design-machine section 6).

A **memory kill** (OOM kill): the kernel stops a process because the machine used
all of its memory. The agent gets one message in its inbox ``default`` for a kill,
and one before the memory, the disk or the processes are used up.

- **The numbers come from the host.** The app reads the metrics of Incus and the
  disk quota of the kernel. The machine cannot change them. Only two things come
  from the machine, and only its own agent sees them: the name of the service that
  lost a process, and a kill that the host did not count before the machine
  restarted. The app keeps this evidence until the message goes out.
- **One read.** The look of ``StateRecords`` every 30 s is the only poll. The
  record of a kill, its mark and the message are one transaction, so a stop of the
  app loses no message and gives none two times.
- **No flood.** The first kill gives a message at once. Later kills come together
  in one message after 10 minutes, and then in one each hour. A warning comes one
  time when the use passes 90 %. The next one needs a use below 80 % first, and one
  hour. A message that still waits takes the new facts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, get_args

from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.machine.inbox import AGENT_ONLY, insert_item
from hagent_app.machine.states import (
    OOM_AGE,
    UNCOUNTED,
    Mark,
    Record,
    iso,
    read_mark,
    start_time,
)

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Resource = Literal["memory", "disk", "processes"]
RESOURCES: tuple[Resource, ...] = get_args(Resource.__value__)

HIGH = 0.9
LOW = 0.8
# The high reads in a row before a warning. Memory and processes can be high for a
# moment. A disk does not become empty by itself.
READS: Mapping[Resource, int] = {"memory": 2, "disk": 1, "processes": 2}
WARNING_GAP = timedelta(hours=1)
# The seconds between two messages about kills that go on.
FIRST_GAP, NEXT_GAP = 600, 3600
# Incus can give metrics that are this old.
METRICS_AGE = timedelta(seconds=10)
# The app stops to look for a kill before a restart when the journal gives no answer
# in this time after the first try.
CHECK_AGE = timedelta(minutes=10)
# A CPU rate needs two reads that are not further apart.
RATE_AGE = timedelta(minutes=2)
# The app writes a new peak when it is this much higher: a slow growth must not
# write to the database at each look.
PEAK_STEP = 1.02
MAX_SERVICES = 5
MIB, GIB = 2**20, 2**30

_METRIC = re.compile(
    r"^incus_(memory_MemTotal_bytes|memory_MemFree_bytes|memory_Active_file_bytes"
    r"|memory_Inactive_file_bytes|procs_total|cpu_seconds_total)"
    r"\{([^}]*)\}\s+([0-9.eE+]+)\s*$",
    re.MULTILINE,
)
_LABEL = re.compile(r'(\w+)="([^"]*)"')
_UNIT = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9_.@-]{0,79}\.(?:service|scope)): A process of this unit"
    r" has been killed by the OOM killer\.",
    re.ASCII,
)


# ------------------------------------------------------------------ numbers


@dataclass(frozen=True, slots=True)
class Use:
    """The use of one machine now, in bytes and processes. ``None``: unknown."""

    memory: int | None = None
    disk: int | None = None
    processes: int | None = None
    cpus: float | None = None


@dataclass(frozen=True, slots=True)
class Sample:
    """One read of a machine: its use and its limits, in the same units."""

    at: datetime
    use: Use
    limits: Mapping[Resource, float | None]


@dataclass(frozen=True, slots=True)
class Metrics:
    memory: int | None
    processes: int | None
    cpu_seconds: float | None


def parse_metrics(text: str, project: str) -> dict[str, Metrics]:
    """The metrics by instance name. The memory is without the file cache: the
    kernel gives this part back when a program needs it. Incus gives the CPU time
    in one line for each CPU and mode, so the app adds them, without the idle time."""
    sums: dict[str, dict[str, float]] = {}
    for metric, labels, value in _METRIC.findall(text):
        label = dict(_LABEL.findall(labels))
        if label.get("project", project) != project or "name" not in label:
            continue
        if label.get("mode") == "idle":
            continue
        try:
            number = float(value)
        except ValueError:
            continue
        mine = sums.setdefault(label["name"], {})
        mine[metric] = mine.get(metric, 0.0) + number
    found = {}
    for name, mine in sums.items():
        memory = None
        if {"memory_MemTotal_bytes", "memory_MemFree_bytes"} <= mine.keys():
            memory = max(
                0,
                int(
                    mine["memory_MemTotal_bytes"]
                    - mine["memory_MemFree_bytes"]
                    - mine.get("memory_Active_file_bytes", 0)
                    - mine.get("memory_Inactive_file_bytes", 0)
                ),
            )
        processes = mine.get("procs_total")
        found[name] = Metrics(
            memory,
            None if processes is None else int(processes),
            mine.get("cpu_seconds_total"),
        )
    return found


def services_of(lines: Collection[bytes], since: datetime, until: datetime) -> set[str]:
    """The services that lost a process between the two times, from lines of the
    journal. The machine writes these lines, so each value has one form."""
    found: set[str] = set()
    for line in lines:
        try:
            data = json.loads(line)
            at = datetime.fromtimestamp(int(data["__REALTIME_TIMESTAMP"]) / 1e6, UTC)
            unit = _UNIT.fullmatch(data["MESSAGE"])
        except ValueError, KeyError, TypeError, OverflowError, OSError, RecursionError:
            continue
        if unit is not None and since <= at <= until and len(found) < MAX_SERVICES:
            found.add(unit[1])
    return found


# -------------------------------------------------------------------- rules


@dataclass(frozen=True, slots=True)
class Kills:
    """What the app told about the kills of a machine, and what it must tell."""

    unsent: int = 0
    since: str | None = None
    last_at: str | None = None
    sent_at: str | None = None
    gap: int = 0

    def seen(self, records: Collection[Record]) -> Kills:
        """With the kills of new records."""
        new = [r for r in records if r.kind == "oom" and r.count]
        if not new:
            return self
        first = min(r.after or r.at for r in new)
        return replace(
            self,
            unsent=self.unsent + sum(r.count or 0 for r in new),
            since=first if self.since is None else self.since,
            last_at=max(r.at for r in new),
        )

    def may_send(self, now: datetime) -> bool:
        return self.sent_at is None or iso(now) >= self._open_at()

    def _open_at(self) -> str:
        at = datetime.fromisoformat(self.sent_at or "")
        return iso(at + timedelta(seconds=self.gap))

    def sent(self, now: datetime) -> Kills:
        """After a message. When the first untold kill came in the last gap, the
        kills go on and the next gap is longer. After a quiet gap, a kill starts from
        the beginning."""
        goes_on = (
            self.sent_at is not None
            and self.since is not None
            and self.since < self._open_at()
        )
        gap = NEXT_GAP if goes_on else FIRST_GAP
        return Kills(0, None, self.last_at, iso(now), gap)


@dataclass(frozen=True, slots=True)
class Near:
    """How near a resource is to its limit."""

    high: bool = False
    seen: int = 0
    sent_at: str | None = None


def near(old: Near, share: float, reads: int, now: datetime) -> tuple[Near, bool]:
    """The state after a read of ``share`` (use divided by limit), and true for a
    warning."""
    if share < LOW:
        return Near(sent_at=old.sent_at), False
    if old.high:
        return old, False
    if share < HIGH:
        return replace(old, seen=0), False
    seen = min(old.seen + 1, reads)
    waits = old.sent_at is not None and iso(now) < iso(
        datetime.fromisoformat(old.sent_at) + WARNING_GAP
    )
    if seen < reads or waits:
        return replace(old, seen=seen), False
    return Near(high=True, seen=seen, sent_at=iso(now)), True


# -------------------------------------------------------------------- store


@dataclass(frozen=True, slots=True)
class Row:
    started_at: str | None = None
    memory_peak: int | None = None
    disk_peak: int | None = None
    processes_peak: int | None = None
    kills: Kills = field(default_factory=Kills)
    check_from: str | None = None
    check_to: str | None = None
    check_tried_at: str | None = None
    # The services that lost a process before a restart, with the two times. No
    # message told it yet.
    lost: str | None = None


def read_row(conn: sqlite3.Connection, agent_id: str) -> Row:
    row = conn.execute(
        "SELECT started_at, memory_peak, disk_peak, processes_peak, kills_unsent,"
        " kills_since, kills_last_at, kills_sent_at, kills_gap, check_from, check_to,"
        " check_tried_at, lost FROM machine_resources WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return Row()
    return Row(row[0], row[1], row[2], row[3], Kills(*row[4:9]), *row[9:])


def _write_row(conn: sqlite3.Connection, agent_id: str, row: Row) -> None:
    kills = row.kills
    conn.execute(
        "INSERT OR REPLACE INTO machine_resources (agent_id, started_at, memory_peak,"
        " disk_peak, processes_peak, kills_unsent, kills_since, kills_last_at,"
        " kills_sent_at, kills_gap, check_from, check_to, check_tried_at, lost)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            row.started_at,
            row.memory_peak,
            row.disk_peak,
            row.processes_peak,
            kills.unsent,
            kills.since,
            kills.last_at,
            kills.sent_at,
            kills.gap,
            row.check_from,
            row.check_to,
            row.check_tried_at,
            row.lost,
        ),
    )


def _read_near(conn: sqlite3.Connection, agent_id: str) -> dict[str, Near]:
    rows = conn.execute(
        "SELECT resource, high, seen, sent_at FROM machine_resource_warnings"
        " WHERE agent_id = ?",
        (agent_id,),
    )
    return {r[0]: Near(bool(r[1]), r[2], r[3]) for r in rows}


# ----------------------------------------------------------------- messages

_KILLS_KEY = "resources:memory_kills"
# The key of a kill that only the journal names. The operator does not see it.
_LOST_KEY = f"{AGENT_ONLY}memory_kills"


def _put(
    conn: sqlite3.Connection,
    agent_id: str,
    key: str,
    event: Mapping[str, Any],
    now: datetime,
) -> None:
    """Put a message, or give the one that still waits the new facts. The item goes
    in also at the limit of waiting items: the rules above bound the number."""
    insert_item(
        conn,
        agent_id,
        "wake",
        "app",
        str(event["text"]),
        event,
        now=now,
        merge_key=key,
        over_limit=True,
    )


def _waiting(conn: sqlite3.Connection, agent_id: str, key: str) -> dict[str, Any]:
    """The facts of the message with ``key`` that no program took yet."""
    row = conn.execute(
        "SELECT data FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
        " AND kind = 'wake' AND merge_key = ? AND state = 'queued'"
        " ORDER BY id DESC LIMIT 1",
        (agent_id, DEFAULT_INBOX, key),
    ).fetchone()
    return {} if row is None else dict(json.loads(row[0]).get("data") or {})


def _mib(value: float | None) -> int | None:
    return None if value is None else round(value / MIB)


def _kill_event(
    facts: Mapping[str, Any], old: Mapping[str, Any], *, confirmed: bool
) -> dict[str, Any]:
    """The message with ``facts``, and with those of ``old``, which still waits."""
    kills = None
    text = "The memory of your machine was perhaps full before its restart"
    if confirmed:
        kills = facts["kills"] + (old.get("kills") or 0)
        text = (
            f"The memory of your machine was full: the kernel stopped {kills}"
            f" process{'' if kills == 1 else 'es'}"
        )
    services = sorted({*facts["services"], *(old.get("services") or ())})
    return {
        "event": "memory_kills",
        "text": text,
        "data": {
            **facts,
            "kills": kills,
            "confirmed": confirmed,
            "first_at": min(facts["first_at"], old.get("first_at") or "9"),
            "services": services[:MAX_SERVICES],
        },
    }


_NAMES: Mapping[Resource, str] = {
    "memory": "memory",
    "disk": "disk",
    "processes": "process limit",
}


def _warning_event(resource: Resource, sample: Sample) -> dict[str, Any]:
    used, limit = getattr(sample.use, resource), sample.limits[resource] or 1
    unit, size = {
        "memory": ("MiB", MIB),
        "disk": ("GiB", GIB),
        "processes": ("processes", 1),
    }[resource]
    percent = int(100 * used / limit)
    digits = 2 if resource == "disk" else None
    return {
        "event": "resource_high",
        "text": f"Your machine uses {percent} % of its {_NAMES[resource]}",
        "data": {
            "resource": resource,
            "used": round(used / size, digits),
            "limit": round(limit / size, digits),
            "unit": unit,
            "percent": percent,
            "at": iso(sample.at),
        },
    }


# ------------------------------------------------------------------ service


@dataclass(frozen=True, slots=True)
class _Found:
    """What the journal of a machine told in this look: the services of the kills that
    the host counted, and those of a kill before a restart. ``lost`` is ``None`` when
    the journal gave no answer. ``checked``: the app asked for ``lost``."""

    services: set[str]
    lost: set[str] | None
    checked: bool


type Journal = Callable[[str], Awaitable[Collection[bytes] | None]]


async def _or_none[T](read: Awaitable[T | None], agent_id: str) -> T | None:
    """The answer of one machine, or ``None``. A fault of one machine must not stop
    the look at the others."""
    try:
        return await read
    except Exception as err:
        _LOG.warning("cannot read the use of the machine of %s: %r", agent_id, err)
        return None


class Resources:
    """The use of the machines. ``StateRecords`` calls ``read`` before it writes,
    ``write`` in its transaction and ``written`` after it.

    ``limits`` gives the limits of an instance in bytes and processes, ``disk`` the
    disk use in bytes without the image, and ``journal`` the lines of the journal of a
    machine about memory kills, or ``None`` when it cannot read them."""

    def __init__(  # noqa: PLR0913 - the sources of the numbers
        self,
        db: Database,
        *,
        limits: Callable[[str, Mapping[str, Any]], Mapping[Resource, float | None]],
        disk: Callable[[str], Awaitable[int | None]],
        journal: Journal,
        added: Callable[[str], None] = lambda _agent: None,
        project: str = "default",
    ) -> None:
        self._db = db
        self._limits = limits
        self._disk = disk
        self._journal = journal
        self._added = added
        self._project = project
        self._samples: dict[str, Sample] = {}
        self._cpu: dict[str, tuple[str | None, datetime, float]] = {}
        # The time of the last count of the kills, by agent ID.
        self._counted: dict[str, datetime] = {}
        # The facts for ``write`` of this look.
        self._new: set[str] = set()
        self._found: dict[str, _Found] = {}
        self._told: set[str] = set()
        # The machines whose last count the host confirmed before their stop.
        self._settled: set[str] = set()

    # ---------------------------------------------------------------- reads

    async def read(
        self,
        found: Mapping[str, Mapping[str, Any]],
        metrics: str | None,
        counts: Mapping[str, int],
        now: datetime,
    ) -> None:
        """Read the use of each machine that runs. Without ``metrics``, this look
        has no numbers."""
        self._new.clear()
        self._found.clear()
        self._samples = {a: s for a, s in self._samples.items() if a in found}
        if metrics is None:
            return
        values = parse_metrics(metrics, self._project)
        runs = {
            agent_id: item
            for agent_id, item in found.items()
            if str(item.get("status")).lower() in {"running", "frozen"}
        }
        await asyncio.gather(
            *(
                self._sample(agent_id, item, values.get(str(item.get("name"))), now)
                for agent_id, item in runs.items()
            ),
            *(
                self._ask(agent_id, item, counts.get(str(item.get("name"))), now)
                for agent_id, item in runs.items()
            ),
        )

    async def _sample(
        self,
        agent_id: str,
        item: Mapping[str, Any],
        values: Metrics | None,
        now: datetime,
    ) -> None:
        sample = await self._measure(agent_id, item, values, now)
        if sample is None or values is None:
            self._samples.pop(agent_id, None)
            return
        started, cpus = start_time(item.get("last_used_at")), None
        if values.cpu_seconds is not None:
            run, at, before = self._cpu.get(agent_id, (None, now, 0.0))
            passed = now - at
            if run == started and timedelta(0) < passed <= RATE_AGE:
                spent = max(0.0, values.cpu_seconds - before)
                cpus = round(spent / passed.total_seconds(), 2)
            self._cpu[agent_id] = (started, now, values.cpu_seconds)
        self._samples[agent_id] = replace(sample, use=replace(sample.use, cpus=cpus))
        self._new.add(agent_id)

    async def _measure(
        self,
        agent_id: str,
        item: Mapping[str, Any],
        values: Metrics | None,
        now: datetime,
    ) -> Sample | None:
        started = start_time(item.get("last_used_at"))
        # Directly after a start, the metrics can be those of the last run.
        if values is None or (started is not None and started >= iso(now - OOM_AGE)):
            return None
        disk = await _or_none(self._disk(agent_id), agent_id)
        use = Use(values.memory, disk, values.processes)
        return Sample(now, use, dict(self._limits(agent_id, item)))

    async def measure(
        self, agent_id: str, item: Mapping[str, Any], metrics: str, now: datetime
    ) -> Sample | None:
        """The use directly before a limit goes down, or ``None``: not known."""
        values = parse_metrics(metrics, self._project).get(str(item.get("name")))
        return await self._measure(agent_id, item, values, now)

    async def _ask(
        self, agent_id: str, item: Mapping[str, Any], count: int | None, now: datetime
    ) -> None:
        """Ask the journal of the machine for the names of the services: when a message
        goes out in this look, or for a kill before a restart until there is one good
        answer. The read runs a program of the machine."""
        started = start_time(item.get("last_used_at"))
        if started is not None and started >= iso(now - OOM_AGE):
            return
        row, mark = await self._db.run(
            lambda c: (read_row(c, agent_id), read_mark(c, agent_id))
        )
        more = (
            count is not None
            and mark is not None
            and mark.oom_kills != UNCOUNTED
            and count > (mark.oom_kills if mark.started_at == started else 0)
        )
        tells = row.kills.may_send(now) and (more or row.kills.unsent > 0)
        checks = row.check_from is not None and row.check_to is not None
        if not tells and not checks:
            return
        lines = await _or_none(self._journal(agent_id), agent_id)
        services: set[str] = set()
        lost = None
        if lines is not None and tells:
            start = row.kills.since or (iso(now) if mark is None else mark.seen_at)
            since = datetime.fromisoformat(start) - METRICS_AGE
            services = services_of(lines, since, now)
        if lines is not None and row.check_from and row.check_to:
            since = datetime.fromisoformat(row.check_from)
            lost = services_of(lines, since, datetime.fromisoformat(row.check_to))
        self._found[agent_id] = _Found(services, lost, checks)

    # --------------------------------------------------------------- writes

    def write(  # noqa: PLR0913, PLR0917 - the facts of one look
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        old: Mark | None,
        new: Mark,
        records: Collection[Record],
        now: datetime,
        *,
        counted: bool,
    ) -> None:
        """Write the peaks and the messages of one look, in the transaction of its
        records."""
        before = read_row(conn, agent_id)
        row = self._peaks(agent_id, before, new)
        row = self._answer(agent_id, row, now)
        row = self._window(agent_id, row, old, new, records)
        if counted:
            self._counted[agent_id] = now
        row = replace(row, kills=row.kills.seen(records))
        sample = self._samples.get(agent_id)
        if row.kills.unsent and row.kills.may_send(now):
            self._send_kills(conn, agent_id, row, new, now)
            row = replace(row, kills=row.kills.sent(now))
        if row.lost is not None and row.kills.may_send(now):
            self._send_kills(conn, agent_id, row, new, now, lost=json.loads(row.lost))
            row = replace(row, kills=row.kills.sent(now), lost=None)
        if row != before:
            _write_row(conn, agent_id, row)
        if sample is not None and agent_id in self._new:
            self._warn(conn, agent_id, sample, now)

    def _peaks(self, agent_id: str, row: Row, new: Mark) -> Row:
        if row.started_at != new.started_at:
            row = replace(
                row,
                started_at=new.started_at,
                memory_peak=None,
                disk_peak=None,
                processes_peak=None,
            )
        if agent_id not in self._new:
            return row
        use = self._samples[agent_id].use
        found: dict[str, Any] = {}
        for resource in RESOURCES:
            value: int | None = getattr(use, resource)
            peak: int | None = getattr(row, f"{resource}_peak")
            if value is not None and (peak is None or value > peak * PEAK_STEP):
                found[f"{resource}_peak"] = value
        return replace(row, **found) if found else row

    def _window(
        self,
        agent_id: str,
        row: Row,
        old: Mark | None,
        new: Mark,
        records: Collection[Record],
    ) -> Row:
        """Note the time in which a kill can miss in the count of the host: from the
        last count to the next start. After ``settled``, no kill can miss."""
        settled = agent_id in self._settled
        self._settled.discard(agent_id)
        ends = any(r.kind in {"stop", "crash"} for r in records)
        if ends and not settled and old is not None and old.running:
            start = row.check_from
            if start is None:
                counted = self._counted.get(agent_id)
                start = old.seen_at if counted is None else iso(counted)
                start = iso(datetime.fromisoformat(start) - METRICS_AGE)
                start = max(start, row.kills.last_at or start)
            row = replace(row, check_from=start, check_to=None, check_tried_at=None)
        if row.check_from is not None and row.check_to is None and new.running:
            row = replace(row, check_to=new.started_at or new.seen_at)
        return row

    def _answer(self, agent_id: str, row: Row, now: datetime) -> Row:
        """Keep the first good answer of the journal about a kill before a restart.
        The time limit starts at the first try: the machine can be off for long."""
        found = self._found.get(agent_id)
        if found is None or not found.checked:
            return row
        tried = row.check_tried_at or iso(now)
        end = datetime.fromisoformat(tried) + CHECK_AGE
        if found.lost is None and iso(now) < iso(end):
            return replace(row, check_tried_at=tried)
        lost = row.lost
        if found.lost:
            old = json.loads(lost or "{}")
            services = sorted(found.lost.union(old.get("services", ())))
            lost = json.dumps(
                {
                    "first_at": old.get("first_at", row.check_from),
                    "last_at": row.check_to,
                    "services": services[:MAX_SERVICES],
                }
            )
        return replace(
            row, check_from=None, check_to=None, check_tried_at=None, lost=lost
        )

    def _send_kills(  # noqa: PLR0913 - the facts of one message
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        row: Row,
        new: Mark,
        now: datetime,
        *,
        lost: Mapping[str, Any] | None = None,
    ) -> None:
        """Tell the kills that the host counted, or a kill that only the journal of the
        machine shows (``lost``). No record and no person gets the second one: the
        machine can write each line there."""
        sample = self._samples.get(agent_id)
        found = self._found.get(agent_id)
        limit = None if sample is None else sample.limits["memory"]
        facts = {
            "kills": row.kills.unsent,
            "first_at": row.kills.since or iso(now),
            "last_at": row.kills.last_at or iso(now),
            "services": sorted(found.services) if found is not None else [],
            "memory_limit_mib": _mib(limit),
            "memory_used_mib": None if sample is None else _mib(sample.use.memory),
            "memory_peak_mib": _mib(row.memory_peak),
            "kills_since_start": kills_of(new),
            **(lost or {}),
        }
        key = _KILLS_KEY if lost is None else _LOST_KEY
        event = _kill_event(
            facts, _waiting(conn, agent_id, key), confirmed=lost is None
        )
        _put(conn, agent_id, key, event, now)
        self._told.add(agent_id)

    def _warn(
        self, conn: sqlite3.Connection, agent_id: str, sample: Sample, now: datetime
    ) -> None:
        states = _read_near(conn, agent_id)
        for resource in RESOURCES:
            used, limit = getattr(sample.use, resource), sample.limits[resource]
            if used is None or not limit:
                continue
            old = states.get(resource, Near())
            new, warn = near(old, used / limit, READS[resource], now)
            if warn:
                event = _warning_event(resource, sample)
                _put(conn, agent_id, f"resources:{resource}", event, now)
                self._told.add(agent_id)
            if new != old:
                conn.execute(
                    "INSERT OR REPLACE INTO machine_resource_warnings"
                    " (agent_id, resource, high, seen, sent_at) VALUES (?, ?, ?, ?, ?)",
                    (agent_id, resource, int(new.high), new.seen, new.sent_at),
                )

    def written(self, agent_id: str) -> None:
        """The transaction of ``write`` is in the database: wake the readers."""
        if agent_id in self._told:
            self._told.discard(agent_id)
            self._added(agent_id)

    def settled(self, agent_id: str) -> None:
        """The host has the last count of the machine, which stops next."""
        self._settled.add(agent_id)

    # ---------------------------------------------------------------- facts

    def sample(self, agent_id: str) -> Sample | None:
        return self._samples.get(agent_id)


def kills_since(
    conn: sqlite3.Connection, agent_id: str, since: datetime
) -> tuple[int, str | None]:
    """The number of memory kills since then, and the time of the last one."""
    row = conn.execute(
        "SELECT COALESCE(SUM(count), 0), MAX(at) FROM machine_states"
        " WHERE agent_id = ? AND kind = 'oom' AND at >= ?",
        (agent_id, iso(since)),
    ).fetchone()
    return int(row[0]), row[1]


def kills_of(mark: Mark | None) -> int | None:
    """The kills since the start of the machine, or ``None`` when the app did not
    see the start."""
    if mark is None or mark.oom_kills == UNCOUNTED:
        return None
    return mark.oom_kills
