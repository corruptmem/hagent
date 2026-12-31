"""The versions of a machine and the operator revert (design-machine
sections 5.8 and 11, TASK-210.7).

A version is an Incus snapshot of the root file system of a machine. The
snapshot name holds the reason (``allowlist.SNAPSHOT_NAME``), so retention
works also for a snapshot without a record. The table
``machine_versions`` holds the label, the definition version of a
definition-change version and the time of each agent save.

- Saves: at agent request (``POST /versions``), at the request of the
  operator (the versions panel, TASK-293.9), before each definition
  change that the operator saves (not for the budget alone), on a schedule
  (an app task, not ``snapshots.schedule``: the cap rule of section 5.8
  applies before each save) and as the broken version before a revert.
- A save writes its record first, then takes the snapshot, then confirms the record.
  Only a confirmed version takes the place of another one, and the other one goes
  after that (``_prune``). The order of the versions is the order of the records.
- Retention (``retention_victims``): the newest scheduled, agent, operator and
  definition-change versions stay; a definition-change version and a broken
  version stay for a number of days. Past the disk cap, the oldest scheduled
  version goes first, then
  the oldest agent version; the newest of each stays, and the cap removes
  nothing when the other versions fill it alone. The outer shell removes
  each version itself; Incus never expires one. Nothing removes a version that a
  revert or an export uses, and retention keeps the one at ``/mnt/broken``.
- The snapshot of an export (``EXPORT_PREFIX``, TASK-293.20) is no version. No
  list shows it, and retention does not count it. The export removes it, and the
  hourly task removes the one of an export that somebody killed.
- Disk use: the sum of the exclusive sizes (Incus ``size`` on btrfs).
  A new snapshot has almost no exclusive data: it grows when the machine
  changes its files. So the cap check runs before each save and in the
  hourly task too.
- Revert: only the operator. The outer shell saves the broken version,
  stops the machine, restores the version, mounts the broken version at
  ``/mnt/broken`` as an option, starts the machine when the agent is on,
  and adds a ``wake`` item with the event ``reverted`` to the inbox.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import string
import time
from collections import Counter
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Mapping,
)
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.machine.allowlist import INSTALLATION_KEY, SNAPSHOT_NAME, old_mount
from hagent_app.machine.definition_wake import (
    BUDGET,
    changed_fields,
    compared_version,
)
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError, foreign_text
from hagent_app.machine.states import caused, iso
from hagent_app.storage.database import transaction
from hagent_app.storage.retention import record_run

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.machine.config import MachineConfig
    from hagent_app.machine.lifecycle import Machines
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Reason = Literal[
    "agent", "schedule", "definition_change", "before_revert", "operator"
]
# The snapshot name prefix of each reason.
PREFIX: Mapping[Reason, str] = {
    "agent": "agent",
    "schedule": "schedule",
    "definition_change": "definition",
    "before_revert": "broken",
    "operator": "operator",
}
REASON: Mapping[str, Reason] = {v: k for k, v in PREFIX.items()}
# The snapshot of an export. It has no reason and no record.
EXPORT_PREFIX = "export"
# An export reads one snapshot for 4 hours at most (``backup/machines.py``).
EXPORT_HOURS = 6
_monotonic = time.monotonic
MAX_LABEL = 200
# Records of removed versions stay this long for the save count.
RECORD_DAYS = 2
_ALPHABET = string.ascii_lowercase + string.digits

OLD_LAYOUT_MESSAGE = (
    "This version has the old machine layout, from before 2026-12-19. "
    "hagent cannot start it any more."
)


class VersionError(Exception):
    """A refused version request. ``code`` is a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Version:
    """One version as ``GET /versions`` shows it."""

    id: str
    time: str
    label: str
    reason: Reason
    bytes: int
    broken: bool
    mounted: bool = False
    revert_error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "time": self.time,
            "label": self.label,
            "reason": self.reason,
            "bytes": self.bytes,
            "broken": self.broken,
            "mounted": self.mounted,
            "revert_error": self.revert_error,
        }


@dataclass(frozen=True, slots=True)
class VersionList:
    versions: list[Version]
    disk_used_bytes: int
    disk_cap_bytes: int
    mounted: str | None
    # The disk use that the cap cannot remove (``Retention.kept``). When it
    # fills the cap, no new version fits until the operator deletes versions
    # (TASK-237).
    disk_kept_bytes: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "versions": [v.to_json() for v in self.versions],
            "disk_used_bytes": self.disk_used_bytes,
            "disk_cap_bytes": self.disk_cap_bytes,
            "disk_kept_bytes": self.disk_kept_bytes,
            "cap_full": self.disk_kept_bytes >= self.disk_cap_bytes,
            "broken_mounted": self.mounted,
        }


@dataclass(frozen=True, slots=True)
class RevertResult:
    version: str
    broken: str
    mounted: bool
    started: bool

    def event(self) -> dict[str, Any]:
        """The ``reverted`` event of the wake run (section 11)."""
        return {
            "event": "reverted",
            "version": self.version,
            "broken_version": self.broken,
            "broken_mounted": self.mounted,
            "broken_path": "/mnt/broken" if self.mounted else None,
        }


@dataclass(frozen=True, slots=True)
class PendingRevert:
    """A row of ``machine_reverts``: a revert that did not end yet."""

    version: str
    broken: str
    mount_broken: bool
    started_at: str
    installation_id: str


def snapshot_name(reason: Reason, now: datetime) -> str:
    return _name(PREFIX[reason], now)


def _name(prefix: str, now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dt%H%M%Sz")
    tail = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return f"{prefix}-{stamp}-{tail}"


def reason_of(snapshot: str) -> Reason | None:
    """The reason in a version name, or ``None`` for a snapshot that the
    outer shell did not make."""
    if not SNAPSHOT_NAME.fullmatch(snapshot):
        return None
    return REASON.get(snapshot.split("-", 1)[0])


def _of_export(snapshot: str) -> bool:
    prefix = snapshot.split("-", 1)[0]
    return prefix == EXPORT_PREFIX and SNAPSHOT_NAME.fullmatch(snapshot) is not None


def time_of(snapshot: str) -> datetime:
    """The UTC time in a version name."""
    stamp = snapshot.split("-")[1]
    return datetime.strptime(stamp, "%Y%m%dt%H%M%Sz").replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class _Snap:
    name: str
    reason: Reason
    time: datetime
    bytes: int
    revert_error: str | None = None
    # The ID in the config of the version.
    installation_id: str = ""
    # The number of its record, or ``None`` with no record.
    seq: int | None = None
    # Incus and the database both have the whole version.
    confirmed: bool = False
    # The time that Incus gives.
    created: datetime | None = None


def _age(snap: _Snap) -> tuple[bool, int, datetime, str]:
    """The order of the versions, oldest first: the order of their records. The clock
    can go back, and the end of a name is random. A version with no record is newer
    than the records: it comes from after an older copy of the database. Incus knows
    its time."""
    return snap.seq is None, snap.seq or 0, snap.created or snap.time, snap.name


def _created(item: Mapping[str, Any]) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(item.get("created_at")))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


@dataclass(frozen=True, slots=True)
class Retention:
    """The result of the retention rules: the versions to remove, in order,
    and the disk use after their removal."""

    victims: list[str]
    used: int
    # The disk use that the cap cannot remove: definition-change, operator and
    # broken versions, the versions in use and the newest scheduled and agent
    # versions.
    kept: int


def retention_victims(
    snaps: list[_Snap],
    *,
    now: datetime,
    config: MachineConfig,
    adding: Reason | None = None,
    in_use: Collection[str] = (),
) -> Retention:
    """Decide which versions may go. No other function decides it. ``in_use`` holds
    the versions that never go now (``MachineVersions._in_use``). ``adding``: the
    result as it is after a good save with this reason, to see if the save fits.

    - Count: a scheduled, agent, definition-change or operator version goes when
      enough confirmed versions of its reason are newer. A version with no confirmed
      record takes the place of no other one, because its save can be a failed one.
    - Age: an old definition-change or broken version goes.
    - Cap: the oldest scheduled versions go first, then the oldest agent versions.
      The newest one of each reason stays, and the newest confirmed one. When the
      versions that the cap cannot remove fill it alone, the cap removes nothing
      (review B1)."""
    ordered = sorted(snaps, key=_age)
    counts = {
        "schedule": config.versions_scheduled,
        "agent": config.versions_agent,
        # The cap never removes a definition-change version: without this
        # count, many changes fill the cap (TASK-237).
        "definition_change": config.versions_definition,
        # The cap never removes one of these: the agent fills the cap, and it
        # must not push out a version of the operator (TASK-293.9).
        "operator": config.versions_operator,
    }
    days = timedelta(days=config.version_days)
    gone: set[str] = set()
    newest: set[str] = set()
    for reason, count in counts.items():
        newer = 1 if reason == adding else 0
        of_reason = [s for s in ordered if s.reason == reason]
        newest |= {s.name for s in of_reason[-1:]}
        newest |= {s.name for s in [s for s in of_reason if s.confirmed][-1:]}
        for snap in reversed(of_reason):
            if newer >= max(1, count):
                gone.add(snap.name)
            newer += snap.confirmed
    gone |= {
        s.name
        for s in ordered
        if s.reason in {"definition_change", "before_revert"} and now - s.time > days
    }
    gone -= set(in_use)
    left = [s for s in ordered if s.name not in gone]
    used = sum(s.bytes for s in left)
    candidates = [
        s
        for reason in ("schedule", "agent")
        for s in left
        if s.reason == reason and s.name not in newest and s.name not in in_use
    ]
    kept = used - sum(s.bytes for s in candidates)
    cap = config.version_cap_bytes

    def fits(use: int) -> bool:
        # A save needs room below the cap; the upkeep only brings the use
        # down to the cap.
        return use < cap or (adding is None and use == cap)

    if fits(kept):
        for snap in candidates:
            if fits(used):
                break
            gone.add(snap.name)
            used -= snap.bytes
    return Retention([s.name for s in ordered if s.name in gone], used, kept)


# --------------------------------------------------------------- store


def _now_text(now: datetime) -> str:
    return now.astimezone(UTC).isoformat()


def _records(conn: sqlite3.Connection, agent_id: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT seq, snapshot, reason, label, definition_version, created_at,"
        " confirmed"
        " FROM machine_versions WHERE agent_id = ? AND deleted_at IS NULL",
        (agent_id,),
    ).fetchall()
    return {row["snapshot"]: row for row in rows}


def _agent_saves(conn: sqlite3.Connection, agent_id: str, since: datetime) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_versions WHERE agent_id = ?"
        " AND reason = 'agent' AND confirmed = 1 AND created_at >= ?",
        (agent_id, _now_text(since)),
    ).fetchone()
    return int(row[0])


def _insert(  # noqa: PLR0913, PLR0917 - one row
    conn: sqlite3.Connection,
    agent_id: str,
    snapshot: str,
    reason: Reason,
    label: str,
    definition_version: int | None,
    now: datetime,
) -> None:
    """The record of a save that begins."""
    with transaction(conn):
        conn.execute(
            "INSERT INTO machine_versions (agent_id, snapshot, reason, label,"
            " definition_version, created_at, confirmed) VALUES (?, ?, ?, ?, ?, ?, 0)",
            (agent_id, snapshot, reason, label, definition_version, _now_text(now)),
        )


def _confirm(conn: sqlite3.Connection, agent_id: str, snapshot: str) -> None:
    """Incus has the whole snapshot."""
    with transaction(conn):
        changed = conn.execute(
            "UPDATE machine_versions SET confirmed = 1"
            " WHERE agent_id = ? AND snapshot = ?",
            (agent_id, snapshot),
        ).rowcount
    if changed != 1:
        raise VersionError("not_found", "a person deleted the agent")


def _match_records(conn: sqlite3.Connection, agent_id: str, snaps: list[_Snap]) -> None:
    """Give each snapshot with no record a record that is not confirmed: an older copy
    of the database does not know it. Its place in the order stays from now on. Then
    forget the saves that failed with no snapshot. The caller holds the lock of the
    agent, so no save runs now. When Incus still makes such a snapshot, the next call
    gives it a record."""
    with transaction(conn):
        conn.executemany(
            "INSERT INTO machine_versions (agent_id, snapshot, reason, created_at,"
            " confirmed) VALUES (?, ?, ?, ?, 0) ON CONFLICT (agent_id, snapshot)"
            " DO UPDATE SET deleted_at = NULL, confirmed = 0",
            [
                (agent_id, s.name, s.reason, _now_text(s.time))
                for s in sorted(snaps, key=_age)
                if s.seq is None
            ],
        )
        there = {s.name for s in snaps}
        failed = conn.execute(
            "SELECT snapshot FROM machine_versions WHERE agent_id = ?"
            " AND confirmed = 0 AND deleted_at IS NULL",
            (agent_id,),
        ).fetchall()
        conn.executemany(
            "DELETE FROM machine_versions WHERE agent_id = ? AND snapshot = ?",
            [(agent_id, r["snapshot"]) for r in failed if r["snapshot"] not in there],
        )


def _begin_revert(
    conn: sqlite3.Connection, agent_id: str, revert: PendingRevert
) -> bool:
    """Write the row. False: a person deleted the agent meanwhile. Its delete
    removes the row, so none may come after it."""
    with transaction(conn):
        cursor = conn.execute(
            "INSERT OR REPLACE INTO machine_reverts (agent_id, version, broken,"
            " mount_broken, started_at, installation_id)"
            " SELECT id, ?, ?, ?, ?, ? FROM agents"
            " WHERE id = ? AND deleted_at IS NULL",
            (
                revert.version,
                revert.broken,
                int(revert.mount_broken),
                revert.started_at,
                revert.installation_id,
                agent_id,
            ),
        )
        return cursor.rowcount == 1


def _end_revert(
    conn: sqlite3.Connection,
    agent_id: str,
    wake: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Delete the row. ``wake`` puts the wake item into the inbox, in the same
    transaction: so one revert gives one item."""
    with transaction(conn):
        if wake is not None:
            wake(conn)
        conn.execute("DELETE FROM machine_reverts WHERE agent_id = ?", (agent_id,))


def _pending_revert(conn: sqlite3.Connection, agent_id: str) -> PendingRevert | None:
    row = conn.execute(
        "SELECT version, broken, mount_broken, started_at, installation_id"
        " FROM machine_reverts WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    return (
        None
        if row is None
        else PendingRevert(row[0], row[1], bool(row[2]), row[3], row[4])
    )


def pending_reverts(conn: sqlite3.Connection) -> dict[str, str]:
    """The agents with a revert that did not end, and the install that began it."""
    return {
        row[0]: row[1]
        for row in conn.execute("SELECT agent_id, installation_id FROM machine_reverts")
    }


def _mark_deleted(
    conn: sqlite3.Connection, agent_id: str, names: list[str], now: datetime
) -> int:
    with transaction(conn):
        conn.executemany(
            "UPDATE machine_versions SET deleted_at = ?"
            " WHERE agent_id = ? AND snapshot = ? AND deleted_at IS NULL",
            [(_now_text(now), agent_id, n) for n in names],
        )
        return conn.execute(
            "DELETE FROM machine_versions WHERE agent_id = ?"
            " AND deleted_at IS NOT NULL AND deleted_at < ?",
            (agent_id, _now_text(now - timedelta(days=RECORD_DAYS))),
        ).rowcount


def _last_definition(conn: sqlite3.Connection, agent_id: str) -> int | None:
    row = conn.execute(
        "SELECT MAX(definition_version) FROM machine_versions"
        " WHERE agent_id = ? AND confirmed = 1",
        (agent_id,),
    ).fetchone()
    return None if row[0] is None else int(row[0])


def _exclude(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    row = conn.execute(
        "SELECT exclude FROM machine_backup WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    if row is None:
        return []
    found = json.loads(row[0])
    return [str(p) for p in found] if isinstance(found, list) else []


def _put_exclude(
    conn: sqlite3.Connection, agent_id: str, patterns: list[str], now: datetime
) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO machine_backup (agent_id, exclude, updated_at)"
            " VALUES (?, ?, ?) ON CONFLICT (agent_id) DO UPDATE SET"
            " exclude = excluded.exclude, updated_at = excluded.updated_at",
            (agent_id, json.dumps(patterns), _now_text(now)),
        )


# ------------------------------------------------------------- service

# Is the agent on: a revert starts the machine only then.
type AgentOn = Callable[[str], Awaitable[bool]]
# Put the wake item with the ``reverted`` event into the inbox, in the transaction of
# the caller.
type Wake = Callable[[sqlite3.Connection, str, dict[str, Any]], None]
# Tell the readers of the inbox after the commit.
type Woken = Callable[[str], None]
# Make the machine run. The component gives its own way to start a machine, so a
# revert and each other start do the same work. The caller holds the lock of the
# agent.
type Start = Callable[[str], Awaitable[object]]


class MachineVersions:
    """The versions of the machines of one install.

    ``lock`` gives the lock of an agent: the same lock as the lifecycle
    steps of the component, so a revert never runs beside a converge.
    """

    def __init__(  # noqa: PLR0913
        self,
        db: Database,
        config: MachineConfig,
        machines: Machines,
        lock: Callable[[str], asyncio.Lock],
        *,
        agent_on: AgentOn,
        wake: Wake | None = None,
        woken: Woken = lambda _agent_id: None,
        start: Start | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._config = config
        self._machines = machines
        self._lock = lock
        self._agent_on = agent_on
        self._wake = wake
        self._woken = woken
        self._start_machine = start or machines.start
        self._clock = clock
        # The exports of the browser that read a version now.
        self._readers: Counter[tuple[str, str]] = Counter()
        # The snapshot of each export with machines, and when the app saw it first.
        self._exports: dict[str, float] = {}

    # ------------------------------------------------------------ reads

    async def _snaps(self, agent_id: str) -> list[_Snap]:
        """The versions, oldest first."""
        records = await self._db.run(lambda c: _records(c, agent_id))
        found: list[_Snap] = []
        for item in await self._machines.snapshots(agent_id):
            name = str(item.get("name", ""))
            reason = reason_of(name)
            if reason is None:
                continue
            size, record = item.get("size"), records.get(name)
            found.append(
                _Snap(
                    name,
                    reason,
                    time_of(name),
                    int(size) if isinstance(size, int) and size > 0 else 0,
                    "old_layout" if old_mount(item) else None,
                    str((item.get("config") or {}).get(INSTALLATION_KEY) or ""),
                    seq=None if record is None else record["seq"],
                    confirmed=record is not None and bool(record["confirmed"]),
                    created=_created(item),
                )
            )
        return sorted(found, key=_age)

    async def listing(self, agent_id: str) -> VersionList:
        """The versions of the machine, newest first."""
        snaps = await self._snaps(agent_id)
        records = await self._db.run(lambda c: _records(c, agent_id))
        mounted = await self._machines.mounted(agent_id)
        # ``cap_full`` is about the saves of the agent and the schedule: a
        # definition-change save can remove one more definition-change
        # version, so it can fit when they do not (review N1).
        plan = await self._plan(agent_id, snaps, self._clock(), adding="agent")
        versions = [
            Version(
                id=s.name,
                time=s.time.isoformat(),
                label=str(records[s.name]["label"]) if s.name in records else "",
                reason=s.reason,
                bytes=s.bytes,
                broken=s.reason == "before_revert",
                mounted=s.name == mounted,
                revert_error=s.revert_error,
            )
            for s in reversed(snaps)
        ]
        return VersionList(
            versions,
            sum(s.bytes for s in snaps),
            self._config.version_cap_bytes,
            mounted,
            plan.kept,
        )

    async def exclude(self, agent_id: str) -> list[str]:
        """The backup exclusions of the agent (``GET /backup``)."""
        return await self._db.run(lambda c: _exclude(c, agent_id))

    async def put_exclude(self, agent_id: str, patterns: list[str]) -> None:
        """Replace the backup exclusions. ``export.parse_exclude`` checked
        them."""
        now = self._clock()
        await self._db.run(lambda c: _put_exclude(c, agent_id, patterns, now))

    def snapshot_root(self, agent_id: str, version: str) -> str:
        """The host path of the root file system of a version."""
        if reason_of(version) is None:
            raise VersionError("not_found", "no version with this ID")
        return f"{self._machines.paths(agent_id).snapshots_dir}/{version}/rootfs"

    async def has(self, agent_id: str, version: str) -> bool:
        return version in {s.name for s in await self._snaps(agent_id)}

    async def folder(self, agent_id: str, version: str) -> Path | None:
        """The root file system of a version on the host. ``None``: the app
        cannot see the snapshots of the pool."""
        root = Path(self.snapshot_root(agent_id, version))
        if not await self.has(agent_id, version):
            raise VersionError("not_found", "no version with this ID")
        return root if await asyncio.to_thread(root.is_dir) else None

    # ----------------------------------------------------------- writes

    async def save(self, agent_id: str, reason: Reason, label: str = "") -> Version:
        """Save a version under the lock of the agent."""
        async with self._lock(agent_id):
            return await self.save_locked(agent_id, reason, label)

    async def save_for_operator(self, agent_id: str, label: str) -> Version:
        """Save a version at the request of the operator (TASK-293.9)."""
        async with self._lock(agent_id):
            if await self._machines.get(agent_id) is None:
                raise VersionError("not_found", "the agent has no machine yet")
            return await self.save_locked(agent_id, "operator", label)

    async def save_locked(
        self,
        agent_id: str,
        reason: Reason,
        label: str = "",
        *,
        definition_version: int | None = None,
        deleted: Counter[str] | None = None,
    ) -> Version:
        """Save a version. The caller holds the lock of the agent.

        Raise ``VersionError``: ``rate_limited`` past the agent saves of a
        day, ``too_large`` when retention cannot bring the disk use below
        the cap. A broken version skips the cap: a revert must keep it. A save that
        fails removes no version. A good save removes the old ones at its end, but
        not the save of a broken version: its revert needs the other version."""
        if len(label) > MAX_LABEL:
            msg = f"the label has more than {MAX_LABEL} characters"
            raise VersionError("bad_request", msg)
        try:
            label.encode()
        except UnicodeEncodeError as err:
            raise VersionError("bad_request", "the label is no valid text") from err
        now = self._clock()
        if reason == "agent":
            day = now - timedelta(days=1)
            saves = await self._db.run(lambda c: _agent_saves(c, agent_id, day))
            if saves >= self._config.version_agent_saves:
                msg = (
                    f"more than {self._config.version_agent_saves} agent versions"
                    " in one day"
                )
                raise VersionError("rate_limited", msg)
        # First: a snapshot with no record is older than the new version.
        snaps = await self._matched(agent_id)
        if reason != "before_revert":
            plan = await self._plan(agent_id, snaps, now, adding=reason)
            if plan.used >= self._config.version_cap_bytes:
                gib = 1024**3
                msg = (
                    f"the versions use {plan.used / gib:.1f} GiB of the disk cap"
                    f" of {self._config.version_cap_gib} GiB after retention;"
                    f" {plan.kept / gib:.1f} GiB of it are definition-change,"
                    " operator and broken versions and the newest scheduled and"
                    " agent versions, which the cap does not remove. The"
                    " operator can delete versions, or lower"
                    " versions_definition."
                )
                raise VersionError("too_large", msg)
        name = snapshot_name(reason, now)
        await self._db.run(
            lambda c: _insert(c, agent_id, name, reason, label, definition_version, now)
        )
        await self._machines.snapshot(agent_id, name)
        await self._db.run(lambda c: _confirm(c, agent_id, name))
        _LOG.info("machine version %s saved for agent %s", name, agent_id)
        if reason != "before_revert":
            try:
                await self._prune(agent_id, now, deleted)
            except Exception:
                # The new version is there. The hourly task removes the old ones.
                _LOG.exception("old versions of agent %s stay", agent_id)
        return Version(
            name, now.isoformat(), label, reason, 0, reason == "before_revert"
        )

    async def save_export(self, agent_id: str) -> tuple[str, Path | None]:
        """Take the snapshot of an export. The caller holds the lock of the agent.
        Return its name and its root file system (``folder``)."""
        name = _name(EXPORT_PREFIX, self._clock())
        self._exports[name] = _monotonic()
        await self._machines.snapshot(agent_id, name)
        root = Path(self._machines.paths(agent_id).snapshots_dir) / name / "rootfs"
        return name, root if await asyncio.to_thread(root.is_dir) else None

    async def delete_export(self, agent_id: str, name: str) -> None:
        """Remove the snapshot of an export, and nothing else. The caller holds the
        lock of the agent."""
        if not _of_export(name):
            raise VersionError("not_found", "no snapshot of an export")
        await self._machines.delete_snapshot(agent_id, name)
        self._exports.pop(name, None)

    async def _drop_old_exports(self, agent_id: str) -> None:
        """Remove the snapshot of an export that somebody killed. The app cannot see
        such an export, so it waits for longer than an export can take. The clock of
        the host has no part in it. After a new start of the app, the time begins
        again."""
        for item in await self._machines.snapshots(agent_id):
            name = str(item.get("name", ""))
            if not _of_export(name):
                continue
            since = self._exports.setdefault(name, _monotonic())
            if _monotonic() - since > EXPORT_HOURS * 3600:
                _LOG.warning("removing the snapshot %s of an export that ended", name)
                await self.delete_export(agent_id, name)

    async def delete(self, agent_id: str, version: str) -> None:
        """Remove a version (the operator only)."""
        async with self._lock(agent_id):
            if version not in {s.name for s in await self._snaps(agent_id)}:
                raise VersionError("not_found", "no version with this ID")
            # The delete takes ``/mnt/broken`` away when it shows this version.
            if version in await self._in_use(agent_id, mounted=False):
                msg = "a revert or an export uses this version. Try again after it ends"
                raise VersionError("in_use", msg)
            await self._remove(agent_id, [version], self._clock())

    @contextlib.asynccontextmanager
    async def reading(self, agent_id: str, version: str) -> AsyncIterator[Path | None]:
        """The root file system of a version (``folder``). Nothing removes the version
        before the end of the block."""
        key = agent_id, version
        async with self._lock(agent_id):
            root = await self.folder(agent_id, version)
            self._readers[key] += 1
        try:
            yield root
        finally:
            self._readers[key] -= 1
            if not self._readers[key]:
                del self._readers[key]

    async def unmount(self, agent_id: str) -> bool:
        """Take ``/mnt/broken`` away (the operator only)."""
        async with self._lock(agent_id):
            return await self._machines.unmount_broken(agent_id)

    async def revert(
        self, agent_id: str, version: str, *, mount_broken: bool
    ) -> RevertResult:
        """Revert the machine to ``version`` (section 11). The wake item goes
        to the inbox as soon as the disk is back: also when the machine stays
        off, and before a start that can fail.

        The table ``machine_reverts`` has a row while the revert runs. When the
        app stops in the middle, ``finish_revert`` does the rest."""
        async with self._lock(agent_id):
            snaps = await self._snaps(agent_id)
            target = next((s for s in snaps if s.name == version), None)
            if target is None:
                raise VersionError("not_found", "no version with this ID")
            if code := target.revert_error:
                raise VersionError(code, OLD_LAYOUT_MESSAGE)
            broken = await self.save_locked(
                agent_id, "before_revert", f"before the revert to {version}"
            )
            revert = PendingRevert(
                version,
                broken.id,
                mount_broken,
                iso(self._clock()),
                self._config.installation_id,
            )
            if not await self._db.run(lambda c: _begin_revert(c, agent_id, revert)):
                raise VersionError("not_found", "a person deleted the agent")
            try:
                with caused("app", "The app restores a version"):
                    await self._machines.stop(agent_id)
                await self._machines.restore(agent_id, version)
            except Exception:
                # Incus did not restore: the agent that is on gets its
                # machine back as it was, then the error goes to the
                # operator.
                await self._forget_revert(agent_id)
                await self._start_again(agent_id)
                raise
            try:
                await self._machines.reset_after_restore(agent_id, broken.id)
            except Exception:
                # The machine holds the version, but not the values of the
                # outer shell: go back to the broken version, so the error
                # to the operator is true (review S1).
                await self._back_to(agent_id, broken.id)
                await self._forget_revert(agent_id)
                await self._start_again(agent_id)
                raise
            mounted = await self._end(agent_id, revert)
            started = await self._agent_on(agent_id)
            result = RevertResult(version, broken.id, mounted, started)
            if started:
                await self._start(agent_id)
        _LOG.warning(
            "machine of agent %s reverted to %s; broken version %s",
            agent_id,
            version,
            broken.id,
        )
        return result

    async def finish_revert(self, agent_id: str) -> bool:
        """Finish a revert that a stop of the app cut. The caller holds the lock of
        the agent. False: there is none. It does the restore again, because the app
        does not know how far Incus came. A machine that started since then keeps
        its disk: the agent can have new work on it. That is also the case of an
        old row in a restored database. This starts nothing. A fault leaves the
        row, so the next converge tries again.

        Only the install that began the revert goes on. Raise ``MachineError``
        for a machine of another install, and change nothing. After a person
        adopted the machine, the row of the other install ends."""
        revert = await self._db.run(lambda c: _pending_revert(c, agent_id))
        if revert is None:
            return False
        try:
            snaps = {s.name: s for s in await self._snaps(agent_id)}
            owner, last_start = await self._machines.owner(agent_id)
        except IncusError as err:
            if not err.not_found:
                raise
            await self._forget_revert(agent_id)
            return False
        own = self._config.installation_id
        ours = revert.installation_id == own
        target = snaps.get(revert.version)
        # The restore brings back the config of the version. A version from before
        # an adoption, or from before TASK-292.8, has another ID or none.
        restored = "" if target is None else target.installation_id
        if owner != own and not (ours and owner in {"", restored}):
            raise MachineError(foreign_text(self._machines.paths(agent_id).machine))
        goes_on = (
            ours
            and target is not None
            and revert.broken in snaps
            and (last_start is None or last_start < revert.started_at)
        )
        if goes_on:
            await self._machines.claim(agent_id, adopt=True)
        with caused("app", "The app restores a version"):
            await self._machines.stop(agent_id)
        if not goes_on:
            _LOG.error(
                "the revert of agent %s to %s does not go on: a version is gone, the"
                " machine started since then, or another installation began the"
                " revert. Its disk stays as it is",
                agent_id,
                revert.version,
            )
            await self._machines.reset_after_restore(agent_id)
            await self._forget_revert(agent_id)
            return True
        await self._machines.restore(agent_id, revert.version)
        await self._machines.reset_after_restore(agent_id, revert.broken)
        await self._end(agent_id, revert)
        _LOG.warning(
            "finished the revert of agent %s to %s; broken version %s",
            agent_id,
            revert.version,
            revert.broken,
        )
        return True

    async def _end(self, agent_id: str, revert: PendingRevert) -> bool:
        """The steps of a revert between the disk and the start: ``/mnt/broken``,
        the wake item, the end of the row. Return whether ``/mnt/broken`` is
        there. The item and the end of the row are one transaction. A fault there
        leaves the row, and the machine does not start. The row ends before the
        start: after it, the agent works on the disk, and nothing may restore it
        again."""
        mounted = False
        if revert.mount_broken:
            try:
                await self._machines.mount_broken(agent_id, revert.broken)
                mounted = True
            except Exception:
                # /mnt/broken is an option: the revert goes on without
                # it, and the result says so.
                _LOG.exception(
                    "machine of agent %s: /mnt/broken of %s failed",
                    agent_id,
                    revert.broken,
                )
        result = RevertResult(revert.version, revert.broken, mounted, started=False)
        event, put = result.event(), self._wake

        def wake(conn: sqlite3.Connection) -> None:
            if put is not None:
                put(conn, agent_id, event)

        await self._db.run(lambda c: _end_revert(c, agent_id, wake))
        self._woken(agent_id)
        return mounted

    async def _forget_revert(self, agent_id: str) -> None:
        await self._db.run(lambda c: _end_revert(c, agent_id))

    async def _back_to(self, agent_id: str, broken: str) -> None:
        """Restore the broken version after a revert that failed after its
        restore. The broken version holds the state before the revert."""
        try:
            await self._machines.restore(agent_id, broken)
            await self._machines.reset_after_restore(agent_id)
        except Exception:
            _LOG.exception(
                "the machine of agent %s did not go back to %s after a failed revert",
                agent_id,
                broken,
            )

    async def _start(self, agent_id: str) -> None:
        with caused("app", "The app restored a version"):
            await self._start_machine(agent_id)

    async def _start_again(self, agent_id: str) -> None:
        try:
            if await self._agent_on(agent_id):
                await self._start(agent_id)
        except Exception:
            _LOG.exception(
                "the machine of agent %s did not start after a failed revert",
                agent_id,
            )

    async def definition_changed(self, agent_id: str, definition_version: int) -> None:
        """Save a version before a definition change takes effect. The
        caller holds the lock of the agent. A change that keeps the
        definition version (on, off) and a change of the budget alone save
        nothing."""

        def due(conn: sqlite3.Connection) -> bool:
            # Each version since the last save counts: a brief and then a
            # budget in a short time still give a version of the machine.
            last = _last_definition(conn, agent_id)
            if last is None:
                # No save yet, or the record of an old one is gone. The mark of
                # the wake can already be at this version.
                mark = compared_version(conn, agent_id)
                last = max(1, min(mark, definition_version - 1))
            return definition_version > last and (
                changed_fields(conn, agent_id, last, definition_version) != {BUDGET}
            )

        if not await self._db.run(due):
            return
        if await self._machines.get(agent_id) is None:
            return
        try:
            await self.save_locked(
                agent_id,
                "definition_change",
                f"before definition version {definition_version}",
                definition_version=definition_version,
            )
        except VersionError as err:
            _LOG.warning(
                "no version before the definition change of agent %s: %s",
                agent_id,
                err.message,
            )

    async def tick(self, agent_ids: list[str]) -> None:
        """The hourly task: retention, the cap and the scheduled saves.
        Each machine that runs gets a scheduled version when its newest one
        is older than the schedule."""
        deleted: Counter[str] = Counter()
        for agent_id in agent_ids:
            try:
                await self._tick_one(agent_id, deleted)
            except Exception:
                _LOG.exception("version upkeep of agent %s failed", agent_id)

        await record_run(self._db, "versions", deleted)

    async def _tick_one(self, agent_id: str, deleted: Counter[str]) -> None:
        async with self._lock(agent_id):
            if await self._machines.get(agent_id) is None:
                return
            await self._drop_old_exports(agent_id)
            now = self._clock()
            plan = await self._prune(agent_id, now, deleted)
            if await self._db.run(lambda c: _pending_revert(c, agent_id)):
                return  # the disk can be of the time before the revert or after it
            if plan.used > self._config.version_cap_bytes:
                _LOG.warning(
                    "the versions of agent %s use %d bytes, above the cap of"
                    " %d bytes: the cap does not remove the versions that hold"
                    " this space",
                    agent_id,
                    plan.used,
                    self._config.version_cap_bytes,
                )
            if await self._machines.state(agent_id) != "running":
                return
            scheduled = [
                s
                for s in await self._snaps(agent_id)
                if s.reason == "schedule" and s.confirmed
            ]
            due = timedelta(hours=self._config.version_schedule_hours)
            # A time far in the future is of a clock that was wrong.
            if scheduled and abs(now - scheduled[-1].time) < due:
                return
            try:
                await self.save_locked(agent_id, "schedule", "", deleted=deleted)
            except VersionError as err:
                _LOG.warning(
                    "no scheduled version for agent %s: %s", agent_id, err.message
                )

    # ---------------------------------------------------------- helpers

    async def _in_use(self, agent_id: str, *, mounted: bool = True) -> set[str]:
        """The versions that must stay: the two of a revert that did not end, those
        that an export reads, and the one at ``/mnt/broken``. The caller holds the
        lock of the agent, so no new one comes before a delete."""
        found = {v for (agent, v) in self._readers if agent == agent_id}
        revert = await self._db.run(lambda c: _pending_revert(c, agent_id))
        if revert is not None:
            found |= {revert.version, revert.broken}
        if mounted and (name := await self._machines.mounted(agent_id)) is not None:
            found.add(name)
        return found

    async def _plan(
        self,
        agent_id: str,
        snaps: list[_Snap],
        now: datetime,
        *,
        adding: Reason | None = None,
    ) -> Retention:
        """What the rules remove (``retention_victims``). It removes nothing."""
        return retention_victims(
            snaps,
            now=now,
            config=self._config,
            adding=adding,
            in_use=await self._in_use(agent_id),
        )

    async def _matched(self, agent_id: str) -> list[_Snap]:
        """The versions, each with a record (``_match_records``)."""
        snaps = await self._snaps(agent_id)
        await self._db.run(lambda c: _match_records(c, agent_id, snaps))
        if any(s.seq is None for s in snaps):
            return await self._snaps(agent_id)
        return snaps

    async def _prune(
        self, agent_id: str, now: datetime, deleted: Counter[str] | None
    ) -> Retention:
        """Remove what the rules allow, and count it in ``deleted``. The caller holds
        the lock of the agent."""
        snaps = await self._matched(agent_id)
        plan = await self._plan(agent_id, snaps, now)
        await self._remove(agent_id, plan.victims, now, deleted)
        return plan

    async def _remove(
        self,
        agent_id: str,
        names: list[str],
        now: datetime,
        deleted: Counter[str] | None = None,
    ) -> None:
        for name in names:
            await self._machines.delete_snapshot(agent_id, name)
            if deleted is not None:
                deleted["snapshots"] += 1
            _LOG.info("machine version %s of agent %s removed", name, agent_id)
            rows = await self._db.run(
                partial(_mark_deleted, agent_id=agent_id, names=[name], now=now)
            )
            if deleted is not None:
                deleted["machine_versions"] += rows
