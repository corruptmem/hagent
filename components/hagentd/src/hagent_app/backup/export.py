"""The export and restore of the agent state (TASK-209.3).

The **export** is one file that holds the agent state of an installation. A
**restore** writes it into an empty data folder on a new host, and the app
then starts with the same agents. Terms:

- **Export file**: a gzip-compressed tar file, mode 0600. It holds
  ``manifest.json`` and the folder ``data/``, the export of the data
  folder. ``EXPORT_DIR`` in the data folder is the default place.
- **Manifest**: ``manifest.json``, the first member. It holds the format
  version (``FORMAT``), the time of the export, the installation ID, the
  applied migration versions, the database file names and the agents.
- **Machines** (``--machines``, ``hagent_app.backup.machines``): after ``data/``,
  the root file system of each machine, then ``machines.json``. Such a file has the
  format 2.
- **Left out**: the entries of the data folder that the export does not
  hold (``LEFT_OUT``), each with its reason. Every other entry comes along,
  so a new state folder of a later version is in the export by default.

The export is consistent while the app runs
(``hagent_app.backup.snapshot``, ``hagent_app.backup.control``):

0. It asks the running app if it uses the database of the data folder
   (``hagent_app.backup.identity``). Each request for a machine asks it again.
1. It pauses the git writes of the running app through the control socket.
   When no app runs, no pause is necessary.
2. It copies each database file with the SQLite online backup API. The
   copy of ``hagent.db`` loses the provider API keys (``api_key.*`` rows of
   ``app_settings``), the login sessions, the Web Push devices and the
   decisions on the webhook ports with a secret.
   ``secure_delete`` and ``VACUUM`` remove their bytes.
3. It adds the copies and the other entries of the data folder to the
   export file. The git directories do not change during the pause.
4. It ends the pause.
5. With ``machines``, it adds the archive of each machine.

The restore refuses a data folder that is not empty, and an export with a
migration that this version of the app does not know. It extracts each
member only if the ``data`` filter of ``tarfile`` accepts it: no absolute
path, no path or link outside the data folder, no link to an absolute
path, no device file, no member in its staging folder. It leaves out a
refused member and logs it. A failed restore leaves the data folder empty.
It keeps the numeric owner of each file when it runs as root. It keeps the
installation ID and the link secret, so the entry of the HA integration
works with the new host. ``new_identity``
drops both: the app makes new ones at the first start, and the operator
adds the integration again.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import logging
import os
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import IO, Any, cast

from hagent_app.backup import machines as machine_part
from hagent_app.backup.control import PAUSE_MAX_SECONDS, send, socket_path
from hagent_app.backup.identity import Identity, read_identity
from hagent_app.backup.machines import RESTORE_DIR, Index, MachinesError
from hagent_app.backup.snapshot import (
    SIDE_SUFFIXES,
    SnapshotError,
    copy_database,
    database_files,
)
from hagent_app.config import DATABASE_FILE, OPTIONS_FILE, Config
from hagent_app.link.secret import SECRET_FILE
from hagent_app.storage.migrate import default_source, discover

_LOG = logging.getLogger(__name__)

FORMAT = 1
MACHINES_FORMAT = 2
MANIFEST = "manifest.json"
DATA = "data"
# The staging folder of a restore, in the data folder.
STAGING = ".restore"
EXPORT_DIR = "exports"
# The prefix of the provider API keys in ``app_settings``
# (``hagent_app.settings.service``).
KEY_PREFIX = "api_key."
# The table of the deploy keys of machine templates (TASK-210.30). TASK-264.2
# removed it, but an older database can still hold it. The name
# is text here: a shared module does not import a harness package.
TEMPLATE_KEYS = "machine_template_keys"
# The sessions of the people who signed in (TASK-267.1).
SESSIONS = "login_sessions"
# The devices that get Web Push notices (TASK-267.4). Each belongs to a session.
PUSH_DEVICES = "push_devices"
# The decisions on the webhook ports, with their secrets (TASK-293.17).
HOOK_DECISIONS = "machine_port_optins"
# The connected programs and their secrets (TASK-274).
OUTSIDE_TOKENS = "outside_tokens"
OUTSIDE_ACCESS = "outside_access"
# The changes that they propose (TASK-274.4): the export leaves out the commits.
OUTSIDE_PROPOSALS = "outside_proposals"
# The export ends with an error when the pause of the git writes is this
# close to its end (``PAUSE_MAX_SECONDS``): the app could then commit
# during the copy of the repositories.
PAUSE_MARGIN_SECONDS = 60.0
# The largest part of a file that the export holds in memory. A larger
# file goes to a temporary file first.
_SPOOL_BYTES = 8 * 1024 * 1024

# The entries of the data folder that the export leaves out, with the
# reason. The data folder of an install that is older than TASK-255 can
# still hold the folders of the removed parts.
LEFT_OUT: Mapping[str, str] = {
    "workspaces": "the data files of agents of the removed code harness",
    "tool-output": "the spill stores of the removed code harness",
    "envs": "the Python environments of the removed code harness",
    "uv-cache": "the download cache of uv, of the removed code harness",
    "radio": "the radio store (TASK-254.2): a cache of the radio tap; the "
    "tap collects the data again",
    "backup-token": "a file of the removed HA backup of the app",
    "backup": "the database snapshots of the removed HA backup of the app",
    OPTIONS_FILE: "the options of the host: the allowed addresses, the link "
    "host and the provider API keys",
    EXPORT_DIR: "earlier export files",
    "skill-imports": "the work folder of the skill imports; the app fetches again",
    RESTORE_DIR: "the machines of a restore that wait for their first start "
    "(TASK-293.20); an export with the machines names each of them",
    "machine-images": "the downloads of machine images (TASK-264.2); the app "
    "downloads a pinned image again",
    "machine-templates": "a work folder of the removed machine templates",
    "machine-templates-git": "a work folder of the removed machine templates; "
    "it can hold a deploy key",
    "machine-templates-known_hosts": "a file of the removed machine templates",
    "machine-repos": "the mirrors of the git repositories of machines "
    "(TASK-241.7); the app copies them again from the machines",
    "machine-proposals": "the changes that connected programs propose "
    "(TASK-274.4); a program pushes again after a restore",
    "sandbox-probe": "a work folder of the removed code harness",
    "sandbox-rules": "a work folder of the removed code harness",
    # The name is text here, as TEMPLATE_KEYS: github/store.py GITHUB_FILE.
    "github-app.json": "the private key of the GitHub App (TASK-66.11.1); "
    "connect GitHub again after a restore on another host",
    # The name is text here: push/keys.py KEY_FILE.
    "web-push-key": "the private key of Web Push (TASK-267.4); the app makes a "
    "new one, and each person turns the notices on again",
}


class ExportError(Exception):
    """The export or the restore cannot run."""


@dataclass(frozen=True, slots=True)
class ExportResult:
    """The result of an export. ``machines`` is ``None`` without the machines."""

    path: Path
    agents: int
    files: int
    size: int
    machines: Index | None = None


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """The result of a restore."""

    manifest: dict[str, Any]
    files: int
    skipped: list[str]
    machines: Index | None = None


def default_output(data_dir: Path, now: datetime | None = None) -> Path:
    """The default export file: ``<data>/exports/hagent-export-<time>.tar.gz``."""
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    return data_dir / EXPORT_DIR / f"hagent-export-{stamp}.tar.gz"


async def export(
    config: Config,
    output: Path,
    *,
    control: Path | None = None,
    machines: bool = False,
) -> ExportResult:
    """Write the export file ``output``. See the module documentation.

    ``output`` must not exist. ``control`` is the control socket of the app
    (default: ``socket_path()``). ``machines`` adds the root file system of each
    machine, which needs the running app. Raise ``ExportError``.
    """
    data_dir = config.data_dir
    if await asyncio.to_thread(_exists, output):
        msg = f"{output} exists"
        raise ExportError(msg)
    path = control or socket_path()
    identity = await _check_identity(path, config.database_path)
    if machines:
        try:
            await machine_part.check_app(path, identity)
        except MachinesError as err:
            msg = f"the export cannot get the machines: {err}"
            raise ExportError(msg) from err
    paused = await _pause(path)
    paused_at = time.monotonic() if paused else None
    draft: _Draft | None = None
    try:
        try:
            draft = await asyncio.to_thread(
                _Draft,
                data_dir,
                database_files(config),
                output,
                paused_at,
                machines,
                identity,
            )
        finally:
            if paused:
                await _resume(path)
        index = None
        if machines:
            index = await machine_part.add_machines(
                path, identity, draft.agents, draft.work, draft.add_archive
            )
        return await asyncio.to_thread(draft.finish, index)
    except OSError as err:
        msg = f"the export failed: {err}"
        raise ExportError(msg) from err
    finally:
        if draft is not None:
            await asyncio.to_thread(draft.close)


async def _check_identity(path: Path, database: Path) -> Identity:
    """The identity of the database. Raise ``ExportError`` when the app on the
    control socket uses another one."""
    if not await asyncio.to_thread(database.exists):
        msg = f"no database in {database.parent}"
        raise ExportError(msg)
    try:
        found = await asyncio.to_thread(read_identity, database)
        # ``None``: no app runs.
        answer = await send(path, f"check {json.dumps(found.to_json())}")
    except (sqlite3.Error, OSError, ValueError) as err:
        msg = f"the export cannot check the app on {path}: {err}; run it as root"
        raise ExportError(msg) from err
    if answer is not None and not answer.get("ok"):
        raise ExportError(str(answer.get("error")))
    return found


async def _pause(path: Path) -> bool:
    """Send ``pause``. Return false when no app runs."""
    try:
        answer = await send(path, "pause")
    except TimeoutError as err:
        # The app can still pause after the client stops to wait.
        await _resume(path)
        msg = "the app did not answer the pause in time; the export sent resume"
        raise ExportError(msg) from err
    except OSError as err:
        msg = f"the export cannot use the control socket {path}: {err}; run it as root"
        raise ExportError(msg) from err
    if answer is None:
        _LOG.warning(
            "no control socket at %s: no pause; stop the app or check the socket",
            path,
        )
    elif not answer.get("ok"):
        msg = f"the app cannot pause the git writes: {answer.get('error')}"
        raise ExportError(msg)
    return answer is not None


async def _resume(path: Path) -> None:
    """Send ``resume``. Log a failure."""
    try:
        done = await send(path, "resume")
    except OSError as err:
        _LOG.error("the export cannot send resume: %s", err)
        return
    if done is not None and not done.get("ok"):
        _LOG.error("the app cannot resume: %s", done.get("error"))


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _check(good: bool, message: str) -> None:
    if not good:
        raise ExportError(message)


class _Gzip:
    """A gzip file whose level can change: a new level starts a new part. Each
    reader of gzip joins the parts."""

    def __init__(self, raw: IO[bytes]) -> None:
        self._raw = raw
        self._part = gzip.GzipFile("", "wb", 9, raw)
        self._at = 0

    def write(self, data: bytes) -> int:
        self._at += len(data)
        return self._part.write(data)

    def tell(self) -> int:
        return self._at

    def level(self, level: int) -> None:
        self._part.close()
        self._part = gzip.GzipFile("", "wb", level, self._raw)

    def close(self) -> None:
        self._part.close()


class _Draft:
    """An export file until its end: ``.<name>.partial`` with mode 0600, and the
    folder ``work`` beside it. The constructor writes the data folder. Then come
    the machines. ``finish`` gives the file its name. ``close`` removes the rest."""

    def __init__(  # noqa: PLR0913, PLR0917 - the facts of one export
        self,
        data_dir: Path,
        databases: list[Path],
        output: Path,
        paused_at: float | None,
        machines: bool,
        identity: Identity,
    ) -> None:
        self._output = output
        self._partial = output.with_name(f".{output.name}.partial")
        self._file: IO[bytes] | None = None
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix=".hagent-export-", dir=output.parent))
        try:
            copies: list[Path] = []
            for database in databases:
                if database.exists():
                    copy_database(database, self.work / database.name)
                    copies.append(self.work / database.name)
            main = self.work / DATABASE_FILE
            _check(main.exists(), f"no database in {data_dir}")
            _check(
                read_identity(data_dir / DATABASE_FILE, main) == identity,
                "another database file took the place of the first one",
            )
            _drop_keys(main)
            self._manifest = _manifest(main, [c.name for c in copies])
            # The machines of the export are the ones of this copy.
            self.agents: list[machine_part.Agent] = []
            if machines:
                self._manifest["format"] = MACHINES_FORMAT
                self.agents = machine_part.agents_of(main)
            fd = os.open(self._partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self._file = os.fdopen(fd, "wb")
            self._gzip = _Gzip(self._file)
            self._tar = tarfile.open(  # noqa: SIM115 - ``finish`` closes it
                fileobj=cast("IO[bytes]", self._gzip), mode="w"
            )
            self._files = self._add_data(data_dir, copies, databases)
            _check(
                paused_at is None
                or time.monotonic() - paused_at
                <= PAUSE_MAX_SECONDS - PAUSE_MARGIN_SECONDS,
                "the pause of the git writes ended before the copy",
            )
            for copy in copies:
                copy.unlink()
        except (SnapshotError, MachinesError, OSError, sqlite3.Error) as err:
            self.close()
            msg = f"the export failed: {err}"
            raise ExportError(msg) from err
        except BaseException:
            self.close()
            raise

    def _add_data(
        self, data_dir: Path, copies: list[Path], databases: list[Path]
    ) -> int:
        """Add the manifest and the data folder. Return the file count."""
        skip = {d.name for d in databases}
        skip |= {d.name + s for d in databases for s in SIDE_SUFFIXES}
        skip |= set(LEFT_OUT)
        # An export file inside the data folder, outside ``exports``, and the
        # work folder of the database copies.
        own = {self._output.resolve(), self._partial.resolve(), self.work.resolve()}
        files = 0
        _add_bytes(self._tar, MANIFEST, json.dumps(self._manifest, indent=2).encode())
        for copy in copies:
            self._tar.add(copy, f"{DATA}/{copy.name}", recursive=False)
            files += 1
        for entry in sorted(data_dir.iterdir()):
            if entry.name in skip or entry.name.endswith(".tmp"):
                continue
            if entry.resolve() in own:
                continue
            files += _add_tree(self._tar, entry, f"{DATA}/{entry.name}", own)
        return files

    def add_archive(self, name: str, path: Path) -> None:
        """Add the archive of a machine. It is gzip already."""
        self._gzip.level(0)
        self._tar.add(path, name, recursive=False)

    def finish(self, index: Index | None) -> ExportResult:
        assert self._file is not None  # noqa: S101 - the constructor set it
        if index is not None:
            _add_bytes(self._tar, machine_part.INDEX, index.to_json())
        self._tar.close()
        self._gzip.close()
        self._file.flush()
        os.fsync(self._file.fileno())
        try:
            os.link(self._partial, self._output)
        except FileExistsError as err:
            msg = f"{self._output} exists"
            raise ExportError(msg) from err
        size = self._output.stat().st_size
        agents = len(self._manifest["agents"])
        return ExportResult(self._output, agents, self._files, size, index)

    def close(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()
            self._partial.unlink(missing_ok=True)
        shutil.rmtree(self.work, ignore_errors=True)


def _drop_keys(database: Path) -> None:
    """Remove the provider API keys, the deploy keys of the machine templates
    (TASK-210.30), the login sessions (TASK-267.1), the devices of Web Push
    (TASK-267.4), the connected programs with their proposals (TASK-274) and the
    decisions on the webhook ports with a secret (TASK-293.17) from the copy, and their
    bytes. Such a port waits for the operator after a restore."""
    conn = sqlite3.connect(database, autocommit=True)
    try:
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute(
            "DELETE FROM app_settings WHERE substr(key, 1, ?) = ?",
            (len(KEY_PREFIX), KEY_PREFIX),
        )
        for table in (
            TEMPLATE_KEYS,
            PUSH_DEVICES,
            SESSIONS,
            OUTSIDE_TOKENS,
            OUTSIDE_ACCESS,
            OUTSIDE_PROPOSALS,
        ):
            found = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if found is not None:
                conn.execute(f"DELETE FROM {table}")  # noqa: S608 - a constant
        columns = conn.execute(f"PRAGMA table_info({HOOK_DECISIONS})").fetchall()
        if any(c[1] == "secret_way" for c in columns):
            conn.execute(
                f"DELETE FROM {HOOK_DECISIONS}"  # noqa: S608 - a constant
                " WHERE secret_way IS NOT NULL OR secret_key IS NOT NULL"
            )
        conn.execute("VACUUM")
    finally:
        conn.close()


def _manifest(database: Path, names: list[str]) -> dict[str, Any]:
    conn = sqlite3.connect(database)
    try:
        row = conn.execute(
            "SELECT value FROM app_info WHERE key = 'installation_id'"
        ).fetchone()
        migrations = sorted(
            int(v) for (v,) in conn.execute("SELECT version FROM schema_migrations")
        )
        agents = [
            {"id": str(i), "name": str(n), "version": int(v)}
            for i, n, v in conn.execute(
                "SELECT id, name, current_version FROM agents "
                "WHERE deleted_at IS NULL ORDER BY id"
            )
        ]
    finally:
        conn.close()
    return {
        "format": FORMAT,
        "created_at": datetime.now(UTC).isoformat(),
        "installation_id": str(row[0]) if row is not None else None,
        "migrations": migrations,
        "databases": names,
        "agents": agents,
        "left_out": sorted(LEFT_OUT),
    }


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o600
    info.mtime = int(time.time())
    tar.addfile(info, BytesIO(data))


def _add_tree(tar: tarfile.TarFile, path: Path, name: str, own: set[Path]) -> int:
    """Add ``path`` and, for a folder, its content. Return the file count."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        # A turn removed it during the export.
        return 0
    if stat.S_ISDIR(mode):
        tar.add(path, name, recursive=False)
        count = 0
        for child in sorted(_list(path)):
            if child.resolve() in own:
                continue
            count += _add_tree(tar, child, f"{name}/{child.name}", own)
        return count
    if stat.S_ISLNK(mode):
        tar.add(path, name, recursive=False)
        return 1
    if stat.S_ISREG(mode):
        return _add_file(tar, path, name)
    _LOG.warning("the export leaves out %s: not a file, folder or link", path)
    return 0


def _list(path: Path) -> Iterable[Path]:
    try:
        return list(path.iterdir())
    except FileNotFoundError:
        return []


def _add_file(tar: tarfile.TarFile, path: Path, name: str) -> int:
    """Add one regular file. The member holds the bytes that the export
    read, also when a turn changes the file during the read."""
    try:
        source = path.open("rb")
    except FileNotFoundError:
        return 0
    with source, tempfile.SpooledTemporaryFile(_SPOOL_BYTES) as spool:
        info = tar.gettarinfo(fileobj=source, arcname=name)
        if info.islnk():
            # A second name of a file that the export holds already.
            tar.addfile(info)
            return 1
        shutil.copyfileobj(source, spool)
        info.size = spool.tell()
        spool.seek(0)
        tar.addfile(info, spool)
    return 1


# ------------------------------------------------------------------ restore


def restore(
    archive: Path, data_dir: Path, *, new_identity: bool = False
) -> RestoreResult:
    """Write the export ``archive`` into the empty folder ``data_dir``.

    The app must not run on ``data_dir``. See the module documentation.
    Raise ``ExportError``.
    """
    if data_dir.exists() and any(data_dir.iterdir()):
        msg = f"{data_dir} is not empty; a restore needs an empty data folder"
        raise ExportError(msg)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = data_dir / STAGING
    staging.mkdir(mode=0o700)
    skipped: list[str] = []
    moved: list[Path] = []
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            manifest = _read_manifest(tar)
            members = [m for m in tar.getmembers() if m.name != MANIFEST]
            names = [m.name for m in members]
            index = None
            if manifest["format"] == MACHINES_FORMAT:
                index = machine_part.read_index(tar)
                members = [m for m in members if not machine_part.belongs(m.name)]
            else:
                _check(
                    not any(map(machine_part.belongs, names)),
                    "the export holds machines, and its manifest does not say so",
                )

            def keep(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
                return _member(member, dest, skipped)

            # ``keep`` applies the ``tar`` filter to each member.
            tar.extractall(  # noqa: S202
                staging, members=members, filter=keep, numeric_owner=True
            )
            _check_database(staging / DATABASE_FILE, manifest)
            if index is not None:
                machine_part.check_index(index, names, staging / DATABASE_FILE)
                machine_part.check_new(index, staging / DATABASE_FILE)
                machine_part.restore_machines(tar, index, staging)
        if new_identity:
            _drop_identity(staging)
        files = sum(1 for m in members if not m.isdir()) - len(skipped)
        # The database moves last: a data folder without it is incomplete.
        for entry in sorted(staging.iterdir(), key=lambda e: e.name == DATABASE_FILE):
            target = data_dir / entry.name
            entry.replace(target)
            moved.append(target)
        staging.rmdir()
    except (
        OSError,
        EOFError,
        tarfile.TarError,
        sqlite3.Error,
        ValueError,
        MachinesError,
    ) as err:
        _undo(staging, moved)
        msg = f"the restore failed: {err}"
        raise ExportError(msg) from err
    except ExportError:
        _undo(staging, moved)
        raise
    data_dir.chmod(0o700)
    return RestoreResult(manifest, files, skipped, index)


def _undo(staging: Path, moved: list[Path]) -> None:
    """Remove the staging folder and the entries that moved out of it. The
    data folder was empty before the restore."""
    for path in moved:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    shutil.rmtree(staging, ignore_errors=True)


def _read_manifest(tar: tarfile.TarFile) -> dict[str, Any]:
    first = tar.next()
    if first is None or first.name != MANIFEST or not first.isfile():
        msg = "the file is not a hagent export: no manifest"
        raise ExportError(msg)
    handle = tar.extractfile(first)
    if handle is None:
        msg = "the manifest cannot be read"
        raise ExportError(msg)
    manifest: dict[str, Any] = json.loads(handle.read())
    if manifest.get("format") not in {FORMAT, MACHINES_FORMAT}:
        msg = f"this app does not know the export format {manifest.get('format')!r}"
        raise ExportError(msg)
    known = {m.version for m in discover(default_source())}
    unknown = sorted(set(manifest.get("migrations", [])) - known)
    if unknown:
        msg = (
            f"the export comes from a newer version of the app (migrations "
            f"{unknown}); update the app first"
        )
        raise ExportError(msg)
    return manifest


def _member(
    member: tarfile.TarInfo, dest: str, skipped: list[str]
) -> tarfile.TarInfo | None:
    prefix = DATA + "/"
    if not member.name.startswith(prefix):
        skipped.append(member.name)
        return None
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        _LOG.warning("the restore leaves out %s: not a file", member.name)
        skipped.append(member.name)
        return None
    name = member.name.removeprefix(prefix)
    if PurePosixPath(name).parts[:1] in {(STAGING,), (RESTORE_DIR,)}:
        _LOG.warning("the restore leaves out %s: the name of its own folder", name)
        skipped.append(member.name)
        return None
    changes: dict[str, Any] = {"name": name}
    if member.islnk():
        if not member.linkname.startswith(prefix):
            _LOG.warning(
                "the restore leaves out %s: a hard link outside %s",
                member.name,
                prefix,
            )
            skipped.append(member.name)
            return None
        changes["linkname"] = member.linkname.removeprefix(prefix)
    renamed = member.replace(**changes, deep=False)
    try:
        # The ``data`` filter refuses links to an absolute path or outside
        # the folder; the ``tar`` filter keeps the owner and the mode.
        tarfile.data_filter(renamed, dest)
        return tarfile.tar_filter(renamed, dest)
    except tarfile.FilterError as err:
        # For example a link of an agent tree to an absolute path.
        _LOG.warning("the restore leaves out %s: %s", member.name, err)
        skipped.append(member.name)
        return None


def _check_database(database: Path, manifest: Mapping[str, Any]) -> None:
    if not database.exists():
        msg = f"the export holds no {DATABASE_FILE}"
        raise ExportError(msg)
    conn = sqlite3.connect(database)
    try:
        check = conn.execute("PRAGMA quick_check").fetchone()[0]
        row = conn.execute(
            "SELECT value FROM app_info WHERE key = 'installation_id'"
        ).fetchone()
    finally:
        conn.close()
    if check != "ok":
        msg = f"the database of the export fails quick_check: {check}"
        raise ExportError(msg)
    if (str(row[0]) if row else None) != manifest.get("installation_id"):
        msg = "the database does not match the manifest"
        raise ExportError(msg)


def _drop_identity(data_dir: Path) -> None:
    """Remove the installation ID and the link secret. The app makes new
    ones at the first start."""
    conn = sqlite3.connect(data_dir / DATABASE_FILE, autocommit=True)
    try:
        conn.execute(
            "DELETE FROM app_info WHERE key IN ('installation_id', 'created_at')"
        )
    finally:
        conn.close()
    with contextlib.suppress(FileNotFoundError):
        (data_dir / SECRET_FILE).unlink()
