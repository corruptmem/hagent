"""The machines in an export (TASK-293.20, ``--machines``).

After ``data/``, the export file holds:

- ``machines/<agent>.tar.gz``: the root file system of one new snapshot of each
  machine (``hagent_app.machine.export``).
- ``machines.json``, the last member: the SHA-256 and the sizes of each archive, the
  agents whose machine is not in the export with the reason, and the agents with no
  machine yet. Each machine agent of the copied database is in exactly one of the
  three lists.

The export asks the running app for each snapshot (``hagent_app.machine
.export_control``), reads it from the pool, and lets the app remove it. A machine
that fails gives an entry in ``failed`` and no archive. The rest goes on. An agent
has "no machine yet" only when the app says so and the copied database has no trace of
a machine (``hagent_app.machine.evidence``). The restore looks for the traces too.

The restore refuses an export whose lists, archives and database do not agree. For
a machine in ``failed`` it writes the reason beside the archives, so the agent does
not start with an empty machine.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from hagent_app.backup.control import send
from hagent_app.backup.identity import Identity
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.evidence import with_machine

_LOG = logging.getLogger(__name__)

COMMAND = "machine-export"
FOLDER = "machines"
INDEX = "machines.json"
# The folder of the data folder with the machines that wait for their first start.
RESTORE_DIR = "machine-restore"
# The app has a shorter limit of its own.
CALL_SECONDS = 180.0
# The time of one archive.
ARCHIVE_SECONDS = 4 * 3600.0
# An export never fills the disk of the app.
KEEP_FREE_BYTES = 2 * 1024**3
_CHECK_BYTES = 64 * 1024**2
_CHUNK = 1024 * 1024
# The reason of a missing machine, in its file for the app.
_MAX_REASON = 2000
_LOST = "it had a machine, and the app did not find it at the export"
_MAX_INDEX = 16 * 1024**2
_AGENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class MachinesError(Exception):
    """The machines cannot go into the export, or not come out of it."""


@dataclass(frozen=True, slots=True)
class Archive:
    """One machine. ``size``: the bytes of the archive. ``data``: the bytes of its
    files."""

    agent: str
    name: str
    version: str
    sha256: str
    size: int
    data: int


@dataclass(frozen=True, slots=True)
class Failed:
    agent: str
    name: str
    error: str


@dataclass(frozen=True, slots=True)
class Agent:
    """A machine agent of the copied database. ``had_machine``: the database has a
    trace of a machine."""

    agent: str
    name: str
    had_machine: bool = field(default=False, compare=False)


@dataclass(slots=True)
class Index:
    machines: list[Archive] = field(default_factory=list)
    failed: list[Failed] = field(default_factory=list)
    none: list[Agent] = field(default_factory=list)

    def to_json(self) -> bytes:
        found = asdict(self)
        found["none"] = [{"agent": a.agent, "name": a.name} for a in self.none]
        return json.dumps(found, indent=2).encode()

    @staticmethod
    def read(raw: bytes) -> Index:
        try:
            found = json.loads(raw)
            index = Index(
                [Archive(**m) for m in found["machines"]],
                [Failed(**f) for f in found["failed"]],
                [Agent(a["agent"], a["name"]) for a in found["none"]],
            )
            good = all(_SHA256.fullmatch(m.sha256) for m in index.machines)
        except (ValueError, KeyError, TypeError) as err:
            msg = f"{INDEX} is damaged"
            raise MachinesError(msg) from err
        if not good:
            msg = f"{INDEX} is damaged"
            raise MachinesError(msg)
        return index

    def agents(self) -> list[str]:
        named: list[Archive | Failed | Agent] = [*self.machines, *self.failed]
        return [entry.agent for entry in (*named, *self.none)]


def agents_of(database: Path) -> list[Agent]:
    """The machine agents that a copy of the database holds."""
    conn = sqlite3.connect(database)
    try:
        rows = conn.execute(
            "SELECT id, name FROM agents WHERE deleted_at IS NULL AND kind = ?"
            " ORDER BY id",
            (MACHINE.kind,),
        ).fetchall()
        known = with_machine(conn)
    finally:
        conn.close()
    found = [Agent(str(i), str(n), str(i) in known) for i, n in rows]
    if bad := [a.name for a in found if not _AGENT.fullmatch(a.agent)]:
        msg = f"the ID of the agent {bad[0]} is no file name"
        raise MachinesError(msg)
    return found


# ------------------------------------------------------------------- export


async def _ask(control: Path, identity: Identity, **body: Any) -> dict[str, Any]:
    body["app"] = identity.to_json()
    try:
        answer = await send(control, f"{COMMAND} {json.dumps(body)}", CALL_SECONDS)
    except TimeoutError as err:
        msg = "the app did not answer in time"
        raise MachinesError(msg) from err
    except (OSError, ValueError) as err:
        msg = f"the app did not answer: {err}"
        raise MachinesError(msg) from err
    if answer is None:
        msg = "the app does not run, and only the app can save a version"
        raise MachinesError(msg)
    if not answer.get("ok"):
        raise MachinesError(str(answer.get("error")))
    return answer


async def check_app(control: Path, identity: Identity) -> None:
    """Raise ``MachinesError`` when no app can save the machines."""
    await _ask(control, identity, do="check")


async def add_machines(
    control: Path,
    identity: Identity,
    agents: list[Agent],
    work: Path,
    add: Callable[[str, Path], None],
) -> Index:
    """Give ``add`` the archive of each machine, one at a time. ``work`` is the
    folder of the archive until then."""
    index = Index()
    for agent in agents:
        agent_id, name = agent.agent, agent.name
        try:
            made = await _add(control, identity, agent, work, add)
        except MachinesError as err:
            _LOG.error("the machine of %s (%s) failed: %s", name, agent_id, err)
            index.failed.append(Failed(agent_id, name, str(err)))
            continue
        if made is None:
            index.none.append(agent)
        else:
            _LOG.info("the machine of %s (%s): %d bytes", name, agent_id, made.size)
            index.machines.append(made)
    return index


async def _add(
    control: Path,
    identity: Identity,
    agent: Agent,
    work: Path,
    add: Callable[[str, Path], None],
) -> Archive | None:
    """``None``: the agent has no machine yet."""
    agent_id = agent.agent
    saved = await _ask(control, identity, do="save", agent=agent_id)
    if saved["version"] is None:
        if agent.had_machine:
            raise MachinesError(_LOST)
        return None
    version, root = str(saved["version"]), Path(saved["root"])
    path = work / "machine.tar.gz"
    try:
        try:
            sha256, size, data = await _write(root, path)
            if not await asyncio.to_thread(root.is_dir):
                msg = "its snapshot went away before the end of the archive"
                raise MachinesError(msg)
        finally:
            try:
                await _ask(
                    control, identity, do="delete", agent=agent_id, version=version
                )
            except MachinesError as err:
                _LOG.warning(
                    "the snapshot %s of %s stays for some hours: %s",
                    version,
                    agent.name,
                    err,
                )
        _check_space(work, size)
        await asyncio.to_thread(add, f"{FOLDER}/{agent_id}.tar.gz", path)
    finally:
        path.unlink(missing_ok=True)
    return Archive(agent_id, agent.name, version, sha256, size, data)


def _check_space(folder: Path, more: int = 0) -> None:
    free = shutil.disk_usage(folder).free
    if free - more < KEEP_FREE_BYTES:
        msg = (
            f"the disk of the export has {free // 1024**2} MiB free; the export keeps"
            f" {KEEP_FREE_BYTES // 1024**2} MiB of it free"
        )
        raise MachinesError(msg)


async def _write(root: Path, path: Path) -> tuple[str, int, int]:
    """Write the archive of ``root``. Return its SHA-256, its size and the bytes of
    the files in it."""
    # Here, because most commands of this package need no machine.
    from hagent_app.machine.export import ExportError  # noqa: PLC0415
    from hagent_app.machine.export_process import whole_chunks  # noqa: PLC0415

    _check_space(path.parent)
    digest, size, checked = hashlib.sha256(), 0, 0
    done: dict[str, int] = {}
    chunks = whole_chunks(root, done)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as file:
            async with asyncio.timeout(ARCHIVE_SECONDS):
                async for chunk in chunks:
                    file.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if size - checked >= _CHECK_BYTES:
                        checked = size
                        _check_space(path.parent)
    except ExportError as err:
        raise MachinesError(err.message) from err
    except TimeoutError as err:
        msg = f"its archive took more than {ARCHIVE_SECONDS / 3600:.0f} hours"
        raise MachinesError(msg) from err
    except OSError as err:
        msg = f"the export cannot write its archive: {err.strerror}"
        raise MachinesError(msg) from err
    finally:
        await chunks.aclose()
    return digest.hexdigest(), size, done["data"]


# ------------------------------------------------------------------ restore


def read_index(tar: tarfile.TarFile) -> Index:
    """The index of an export with machines."""
    try:
        member = tar.getmember(INDEX)
    except KeyError as err:
        msg = f"the export is not complete: it has no {INDEX}"
        raise MachinesError(msg) from err
    file = tar.extractfile(member) if member.isreg() else None
    if file is None or member.size > _MAX_INDEX:
        msg = f"{INDEX} is damaged"
        raise MachinesError(msg)
    return Index.read(file.read())


def belongs(name: str) -> bool:
    """True for a member that only an export with machines has."""
    return name == INDEX or name.startswith(f"{FOLDER}/")


def check_index(index: Index, names: Iterable[str], database: Path) -> None:
    """Refuse an export whose lists, archives and database do not agree. An agent
    that no list names would start with an empty machine. ``names``: the members of
    the export."""
    wanted = sorted(a.agent for a in agents_of(database))
    if sorted(index.agents()) != wanted:
        odd = sorted(set(index.agents()) ^ set(wanted))
        msg = f"{INDEX} does not name each machine agent of the database one time"
        raise MachinesError(f"{msg}: {', '.join(odd[:5])}" if odd else msg)
    archives = [f"{FOLDER}/{m.agent}.tar.gz" for m in index.machines]
    there = sorted(n for n in names if belongs(n))
    if there != sorted([INDEX, *archives]):
        odd = sorted(set(there) ^ {INDEX, *archives})
        msg = f"the archives of the export are not the ones of {INDEX}"
        raise MachinesError(f"{msg}: {', '.join(odd[:5])}" if odd else msg)


def check_new(index: Index, database: Path) -> None:
    """An agent in ``none`` with a trace of a machine is not new: it goes to
    ``failed``, and a person decides."""
    had = {a.agent for a in agents_of(database) if a.had_machine}
    index.failed += [
        Failed(a.agent, a.name, _LOST) for a in index.none if a.agent in had
    ]
    index.none = [a for a in index.none if a.agent not in had]


def restore_machines(tar: tarfile.TarFile, index: Index, data_dir: Path) -> None:
    """Write each archive into ``RESTORE_DIR`` of ``data_dir``, and the reason of
    each machine with no archive. The app makes the machines
    (``hagent_app.machine.restores``)."""
    if not index.machines and not index.failed:
        return
    folder = data_dir / RESTORE_DIR
    folder.mkdir(mode=0o700)
    for failed in index.failed:
        (folder / f"{failed.agent}.json").write_text(
            json.dumps({"missing": failed.error[:_MAX_REASON]}), "utf-8"
        )
    for machine in index.machines:
        name = f"{FOLDER}/{machine.agent}.tar.gz"
        member = tar.getmember(name)
        source = tar.extractfile(member) if member.isreg() else None
        if source is None:
            msg = f"{name} is not a file"
            raise MachinesError(msg)
        digest = hashlib.sha256()
        path = folder / f"{machine.agent}.tar.gz"
        with path.open("xb") as file:
            path.chmod(0o600)
            while chunk := source.read(_CHUNK):
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != machine.sha256:
            msg = f"{name} is damaged: its SHA-256 is not the one of the export"
            raise MachinesError(msg)
        facts = {"sha256": machine.sha256, "data": machine.data}
        (folder / f"{machine.agent}.json").write_text(json.dumps(facts), "utf-8")
