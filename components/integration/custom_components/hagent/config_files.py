"""The config files of HA for the app: list, read, check and write (TASK-300,
see docs/link.md, "Config files").

The app asks for an agent, and a person approved each write there. This side
does not trust the app: it checks each path, each text and each size again
(``config_rules.py``). The option "Allow hagent to read and change config
files" must be on. Without it, each call fails before it touches a file.

**The folder.** Each step into a folder opens it with ``O_NOFOLLOW`` below the
folder before. So no symlink is ever followed, also when somebody puts one there
during a call. The rename uses the same open folder.

**A write**, one at a time:

1. Compare each file with the digest that the app names.
2. Make two copies of the folder with links: ``before`` and ``after``. Check
   both with HA in a process of its own (``config_check.py``). A problem ends the
   write here: the live folder never had the change.
3. Compare the digests again, and that no other YAML file changed meanwhile.
4. Write the **journal** to the disk: the old and the new contents, the mode and the
   owner of each file, and the decision ``commit``.
5. Write each file next to its target and rename it.
6. Write the result, then delete the journal.

**The journal is the only truth** about a write that did not end. ``_drive`` brings it
to its end, and each step of it can run again:

- With ``commit``, it writes each file that is not new yet. When it cannot, it first
  changes the decision on the disk to ``rollback``.
- With ``rollback``, it puts each old content back. It looks at each file, also at the
  one whose write failed.
- An error leaves the journal there. The operation is then ``pending``, and no other
  write starts. The next question of the app, the next write and the next start of HA
  try again.

The result ``refused`` says that no file has the change. ``cut`` says the same, but
another program changed a file during the write, and that file keeps its content.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import re
import shutil
import signal
import stat
import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from homeassistant.loader import IntegrationNotLoaded, async_get_loaded_integration

from . import config_rules as rules
from .config_rules import RuleError

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# The check of a changed configuration must end in this time.
CHECK_SECONDS = 180.0
# The most memory for the data of the check process.
CHECK_MEMORY = 1024 * 1024 * 1024
MAX_LISTED: Final = 2000
# The most entries of the config folder that a copy can have.
MAX_LINKS: Final = 20_000
MAX_RESULTS: Final = 50
WORK: Final = ".storage/hagent_files"
JOURNAL: Final = "journal.json"
COMMIT: Final = "commit"
ROLLBACK: Final = "rollback"
RESULTS: Final = "results.json"
# The registries that the check of a device automation reads.
STORES: Final = (
    "core.area_registry",
    "core.config_entries",
    "core.device_registry",
    "core.entity_registry",
    "core.floor_registry",
    "core.label_registry",
)
_TMP: Final = ".hagent-"
_IDENT: Final = re.compile(r"[A-Za-z0-9_-]{8,64}")
OPTION_OFF: Final = "option_off"
OPTION_OFF_TEXT: Final = (
    "the option for config files is off in Home Assistant: a person turns it on in "
    "Settings > Devices & services > hagent > Configure, Allow hagent to read and "
    "change config files"
)
# The variables that the check process gets. No other one: the environment of HA can
# hold a token, for example ``SUPERVISOR_TOKEN``.
CHECK_ENV: Final = (
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PATH",
    "PYTHONHOME",
    "PYTHONPATH",
    "TZ",
    "VIRTUAL_ENV",
)
# The tokens of the Supervisor. No check gets them, also not for an ``!env_var``.
NO_ENV: Final = frozenset({"SUPERVISOR_TOKEN", "HASSIO_TOKEN"})
# How often the check process can ask for more variables.
MAX_ASKED: Final = 4
_DIR: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
type Parts = tuple[str, ...]
# The mode, the user and the group of a file.
type Owner = tuple[int, int, int]


class PendingError(Exception):
    """The journal of a write is open, and nobody knows its end now."""


@dataclass(frozen=True, slots=True)
class Edit:
    """One file of a change. ``None`` is no file."""

    parts: Parts
    old: str | None
    new: str | None
    # What the file has now, or what an undo gives it. ``None`` for a new file.
    owner: Owner | None = None

    @property
    def path(self) -> str:
        return "/".join(self.parts)

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "old": self.old, "new": self.new}

    def to_journal(self) -> dict[str, Any]:
        return {**self.to_json(), "owner": self.owner}


class Folder:
    """The config folder. Each method runs in a thread."""

    def __init__(self, root: str) -> None:
        # HA itself can be behind a symlink. The folders below it cannot.
        self.root = os.path.realpath(root)

    @contextlib.contextmanager
    def parent(
        self, parts: Parts, *, make: bool = False, mode: int = 0o755
    ) -> Iterator[int]:
        """The open folder of the file. Raise ``FileNotFoundError``."""
        current = os.open(self.root, _DIR)
        try:
            for name in parts[:-1]:
                try:
                    inner = _open(name, _DIR, current)
                except FileNotFoundError:
                    if not make:
                        raise
                    os.mkdir(name, mode, dir_fd=current)
                    os.fsync(current)
                    inner = _open(name, _DIR, current)
                os.close(current)
                current = inner
            yield current
        finally:
            os.close(current)

    def read(self, parts: Parts) -> str | None:
        """The text of the file, or ``None``. Raise ``RuleError``."""
        found = self.look(parts)
        return None if found is None else found[0]

    def look(self, parts: Parts) -> tuple[str, Owner] | None:
        try:
            with self.parent(parts) as folder:
                return self._read_in(folder, parts)
        except FileNotFoundError:
            return None

    def _read_in(self, folder: int, parts: Parts) -> tuple[str, Owner] | None:
        """Read the file in its open folder."""
        try:
            # A pipe must not hold the thread.
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
            handle = _open(parts[-1], flags, folder)
        except FileNotFoundError:
            return None
        with os.fdopen(handle, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                msg = f"{'/'.join(parts)} is no plain file, or it is a hard link"
                raise RuleError("closed_path", msg)
            data = file.read(rules.MAX_FILE_BYTES + 1)
        if len(data) > rules.MAX_FILE_BYTES:
            msg = f"{'/'.join(parts)} has more than {rules.MAX_FILE_BYTES} bytes"
            raise RuleError("too_large", msg)
        try:
            owner = (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
            return data.decode("utf-8"), owner
        except UnicodeDecodeError:
            msg = f"{'/'.join(parts)} is not UTF-8 text"
            raise RuleError("invalid", msg) from None

    def bring(self, edit: Edit, *, back: bool = False) -> None:
        """Bring the file to its new content, or ``back`` to its old one, and wait for
        the disk. It can run again after an error. Raise ``RuleError`` ``changed`` when
        the file has another content."""
        new = edit.old if back else edit.new
        try:
            with self.parent(edit.parts, make=new is not None) as folder:
                self._bring_in(folder, edit, new)
        except FileNotFoundError:
            if new is not None:
                raise
            # There is no folder, so there is no file.

    def _bring_in(self, folder: int, edit: Edit, new: str | None) -> None:
        parts = edit.parts
        found = self._read_in(folder, parts)
        text = None if found is None else found[0]
        if text not in {edit.old, edit.new}:
            raise _changed(edit.path)
        if text != new and new is None:
            os.unlink(parts[-1], dir_fd=folder)
        elif text != new and new is not None:
            name = f"{_TMP}{uuid.uuid4().hex}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
            try:
                with open(_open(name, flags, folder, 0o600), "wb") as file:
                    file.write(new.encode())
                    file.flush()
                    _own(file.fileno(), edit.owner if found is None else found[1])
                    os.fsync(file.fileno())
                os.rename(name, parts[-1], src_dir_fd=folder, dst_dir_fd=folder)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=folder)
                raise
        # Also when the file is as it must be: the call before can have failed here.
        os.fsync(folder)

    def listed(self) -> dict[str, Any]:
        """Each file that an agent can read."""
        found: list[dict[str, Any]] = []
        for parts, entry in self._walk(()):
            with contextlib.suppress(RuleError, OSError):
                rules.parse_path("/".join(parts))
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    found.append(
                        {
                            "path": "/".join(parts),
                            "size": info.st_size,
                            "modified": info.st_mtime,
                        }
                    )
        found.sort(key=lambda f: str(f["path"]))
        return {"files": found[:MAX_LISTED], "truncated": len(found) > MAX_LISTED}

    def _walk(self, parts: Parts) -> Iterator[tuple[Parts, os.DirEntry[str]]]:
        """Each entry that is not closed. It enters no symlink."""
        with (
            contextlib.suppress(OSError),
            os.scandir(Path(self.root, *parts)) as entries,
        ):
            for entry in sorted(entries, key=lambda e: e.name):
                inner = (*parts, entry.name)
                if rules.closed(inner) is not None or len(inner) > rules.MAX_PARTS:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    yield from self._walk(inner)
                else:
                    yield inner, entry

    def plain_target(self, target: Parts) -> bool:
        """False if a symlink is on the way to an include."""
        path = str(Path(self.root, *target))
        return os.path.realpath(path) == path

    # ------------------------------------------------------------ the copies

    def stage(self, work: int, edits: Sequence[Edit]) -> None:
        """Make the copies ``before`` and ``after`` in the open folder ``work``. It
        reads no file of HA.

        A copy has real folders with links to the files. HA does not enter a linked
        folder in an ``!include_dir``, so a folder cannot be a link. A closed folder
        can. An edited file is a real file in both copies, and no part of its path is a
        link: each step goes over an open folder. So no write can leave the copy, also
        when another program puts a symlink into the config folder now."""
        for side in ("before", "after"):
            texts = {e.parts: e.old if side == "before" else e.new for e in edits}
            os.mkdir(side, 0o700, dir_fd=work)
            target = _open(side, _DIR, work)
            try:
                source = os.open(self.root, _DIR)
                try:
                    _Copy(self.root, texts).fill(source, target, ())
                finally:
                    os.close(source)
                os.mkdir(".storage", 0o700, dir_fd=target)
                stores = _open(".storage", _DIR, target)
                try:
                    for name in STORES:
                        path = f"{self.root}/.storage/{name}"
                        os.symlink(path, name, dir_fd=stores)
                finally:
                    os.close(stores)
            finally:
                os.close(target)

    def marks(self) -> dict[Path, tuple[int, int, int]]:
        """The state of each file that the check can read, also of the secrets
        files."""
        found = {}
        for folder, dirs, files in os.walk(self.root):
            if folder == self.root:
                dirs[:] = [d for d in dirs if d not in rules.CLOSED_FOLDERS]
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if name.endswith(rules.SUFFIXES) and not name.startswith("."):
                    path = Path(folder, name)
                    with contextlib.suppress(OSError):
                        info = path.stat()
                        found[path] = (info.st_mtime_ns, info.st_size, info.st_ino)
        return found


class _Copy:
    """One copy of the config folder. ``texts`` has the content of each edited
    file."""

    def __init__(self, root: str, texts: Mapping[Parts, str | None]) -> None:
        self._root = root
        self._texts = texts
        self._count = 0

    def fill(self, source: int | None, target: int, parts: Parts) -> None:
        """Fill the open folder ``target``. ``source`` is the open folder of HA, or
        ``None`` for a new one."""
        depth = len(parts)
        below = [t for t in self._texts if t[:depth] == parts]
        files = {t[depth]: self._texts[t] for t in below if len(t) == depth + 1}
        # The folders on the way to an edited file.
        ways = {t[depth] for t in below if len(t) > depth + 1}
        entries: list[tuple[str, bool]] = []
        if source is not None:
            with os.scandir(source) as found:
                entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in found]
        for name, is_dir in entries:
            self._count += 1
            if self._count > MAX_LINKS:
                msg = f"the config folder has more than {MAX_LINKS} entries"
                raise RuleError("failed", msg)
            path = (*parts, name)
            if name in files or name in ways or path == (".storage",):
                continue
            closed = name.startswith(".") or (
                not parts and rules.closed((name,)) is not None
            )
            if is_dir and not closed:
                self._folder(source, target, path)
            else:
                os.symlink("/".join((self._root, *path)), name, dir_fd=target)
        for name in sorted(ways):
            self._folder(source, target, (*parts, name))
        for name, text in files.items():
            if text is None:
                continue
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
            with open(_open(name, flags, target), "wb") as file:
                file.write(text.encode())

    def _folder(self, source: int | None, target: int, path: Parts) -> None:
        """Copy one folder. It is never a symlink."""
        inner = None
        if source is not None:
            # A folder that is not there is a new one of the change.
            with contextlib.suppress(FileNotFoundError):
                inner = _open(path[-1], _DIR, source)
        try:
            os.mkdir(path[-1], 0o700, dir_fd=target)
            made = _open(path[-1], _DIR, target)
            try:
                self.fill(inner, made, path)
            finally:
                os.close(made)
        finally:
            if inner is not None:
                os.close(inner)


def _open(name: str, flags: int, folder: int, mode: int = 0o600) -> int:
    """Open one entry of an open folder, and never a symlink."""
    try:
        return os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=folder)
    except OSError as err:
        if err.errno in {errno.ELOOP, errno.ENOTDIR, errno.EMLINK}:
            msg = f"{name} is a symlink or no folder"
            raise RuleError("closed_path", msg) from None
        raise


def _own(handle: int, owner: Owner | None) -> None:
    """Give the file its mode and its owner. A new one gets the mode that HA uses."""
    if owner is None:
        os.fchmod(handle, 0o644)
        return
    mode, user, group = owner
    try:
        os.fchown(handle, user, group)
    except PermissionError:
        info = os.fstat(handle)
        if (info.st_uid, info.st_gid) != (user, group):
            # The bits of the group stand for another group now. So the group and the
            # others get only what both had.
            both = (mode >> 3) & mode & 0o7
            mode = mode & 0o700 | both << 3 | both
            _LOGGER.warning(
                "hagent cannot give a config file its owner %s:%s back. The file "
                "belongs to Home Assistant now, with the mode %o",
                user,
                group,
                mode,
            )
    os.fchmod(handle, mode)


def _environment(names: set[str]) -> dict[str, str]:
    """The environment of a check process. ``names`` are the variables that a tag of the
    configuration uses. Raise ``RuleError`` for a token."""
    if tokens := sorted(names & NO_ENV & os.environ.keys()):
        msg = (
            f"the configuration uses !env_var {tokens[0]}. hagent gives this token to "
            "no check, so it cannot check a change"
        )
        raise RuleError("invalid", msg)
    # The same hashes each time: the order of the problems must not change.
    env = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"}
    env |= {k: os.environ[k] for k in CHECK_ENV if k in os.environ}
    # A tag must get the value that it gets in HA, or none.
    for name in names:
        env.pop(name, None)
    return env | {k: os.environ[k] for k in names if k in os.environ}


def _deleted(path: str, content: str) -> str:
    """The name of a deleted file in ``owners`` of a result."""
    return f"{rules.digest(content)} {path}"


def _shown(result: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a result for the app."""
    return {k: v for k, v in result.items() if k != "owners"}


def _changed(path: str) -> RuleError:
    return RuleError("changed", f"{path} has another content now")


def _save(folder: int, name: str, data: Any) -> None:
    """Write JSON to the disk, all of it or nothing. After an error, the file can
    have the old or the new data."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC
    handle = _open(f"{name}.tmp", flags, folder)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    os.rename(f"{name}.tmp", name, src_dir_fd=folder, dst_dir_fd=folder)
    os.fsync(folder)


def _load(folder: int, name: str) -> dict[str, Any] | None:
    """The object in a JSON file, or ``None`` for no file. Raise ``RuleError`` for a
    broken file: nobody knows then what it said."""
    try:
        handle = _open(name, os.O_RDONLY | os.O_CLOEXEC, folder)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, encoding="utf-8") as file:
        try:
            found = json.load(file)
        except ValueError:
            found = None
    if not isinstance(found, dict):
        msg = (
            f"the file {WORK}/{name} is broken, so hagent does not know the end of a "
            "write. A person must look at the config files, then delete this file"
        )
        raise RuleError("failed", msg)
    return found


def _drop(folder: int) -> None:
    """Delete the journal."""
    os.unlink(JOURNAL, dir_fd=folder)
    os.fsync(folder)


def _order(edit: Edit) -> tuple[int, str]:
    """New files first, then changed ones, ``configuration.yaml`` and the
    deletes. So HA can load most states in between."""
    if edit.new is None:
        return 3, edit.path
    if edit.parts == ("configuration.yaml",):
        return 2, edit.path
    return (0 if edit.old is None else 1), edit.path


class ConfigFiles:
    """The config files of one HA. All config entries share it: one write runs
    at a time."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self.folder = Folder(hass.config.config_dir)
        self._lock = asyncio.Lock()
        # The checks of proposals run one at a time. A write does not wait for them.
        self._check_lock = asyncio.Lock()
        self._running: set[str] = set()
        # The journal belongs to one thread at a time, also when a task ended early.
        self._disk = threading.RLock()
        # The files of a cut write that a person must look at, and who tells it.
        self.cut: list[str] = []
        self.on_cut: Callable[[], None] | None = None
        # Another value after each start of HA.
        self.boot = uuid.uuid4().hex

    # ----------------------------------------------------------- the calls

    async def handle(
        self, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> dict[str, Any]:
        """The data of one ``config_files`` message. ``allowed`` gives the option
        of now: a person can turn it off during a check. Raise ``RuleError``."""
        op = msg.get("op")
        try:
            if op == "list":
                found: dict[str, Any] = await self._thread(self.folder.listed)
                return found
            if op == "read":
                return await self._thread(self._read, msg.get("path"))
            if op == "check":
                return await self._check(msg)
            if op == "write":
                return await self._write(msg, allowed)
            if op == "status":
                return await self._status(str(msg.get("operation")))
        except OSError as err:
            _LOGGER.warning("hagent: a call for a config file failed: %s", err)
            msg_text = f"Home Assistant cannot use the file: {err.strerror}"
            raise RuleError("failed", msg_text) from None
        raise RuleError("bad_message", "the operation is not known")

    async def _thread[**P, R](
        self, call: Callable[P, R], *args: P.args, **kwargs: P.kwargs
    ) -> R:
        return await self._hass.async_add_executor_job(lambda: call(*args, **kwargs))

    def _read(self, path: Any) -> dict[str, Any]:
        parts = rules.parse_path(path)
        content = self.folder.read(parts)
        if content is None:
            raise RuleError("not_found", f"there is no file {'/'.join(parts)}")
        return {
            "path": "/".join(parts),
            "content": content,
            "digest": rules.digest(content),
        }

    def _edits(self, files: Any) -> list[Edit]:
        """The change that the app asks for, against the files of now. Raise
        ``RuleError``."""
        if not isinstance(files, list) or not 1 <= len(files) <= rules.MAX_FILES:
            msg = f"a change has 1 to {rules.MAX_FILES} files"
            raise RuleError("too_large", msg)
        edits: dict[str, Edit] = {}
        total = 0
        for file in files:
            if not isinstance(file, Mapping):
                raise RuleError("bad_message", "a file must be an object")
            parts = rules.parse_path(file.get("path"), write=True)
            base, new = file.get("base"), file.get("content")
            if not isinstance(base, str | None) or not isinstance(new, str | None):
                raise RuleError("bad_message", "base and content are texts or null")
            found = self.folder.look(parts)
            old, owner = (None, None) if found is None else found
            if (None if old is None else rules.digest(old)) != base:
                raise _changed("/".join(parts))
            if new == old:
                msg = f"the change of {'/'.join(parts)} changes nothing"
                raise RuleError("bad_message", msg)
            if new is not None:
                total += len(new.encode(errors="replace"))
                for target in rules.check_content(parts, new, old):
                    if not self.folder.plain_target(target):
                        msg = f"the include of {'/'.join(target)} goes over a symlink"
                        raise RuleError("closed_include", msg)
            edit = Edit(parts, old, new, owner)
            if edits.setdefault(edit.path.casefold(), edit) is not edit:
                raise RuleError("bad_message", f"{edit.path} is there two times")
        if total > rules.MAX_CHANGE_BYTES:
            msg = f"the change has {total} bytes; the limit is {rules.MAX_CHANGE_BYTES}"
            raise RuleError("too_large", msg)
        return sorted(edits.values(), key=_order)

    def _way_back(self, edits: Sequence[Edit]) -> str | None:
        """Check the undo of the change. Raise ``RuleError`` when the rules would
        refuse it. Return the reason when an old content is broken: a repair has no
        undo, because an undo passes the same checks."""
        total = sum(len(e.old.encode()) for e in edits if e.old is not None)
        if total > rules.MAX_CHANGE_BYTES:
            msg = (
                f"an undo of this change would write {total} bytes; the limit is "
                f"{rules.MAX_CHANGE_BYTES}. Send some smaller changes"
            )
            raise RuleError("too_large", msg)
        reason = None
        for edit in edits:
            if edit.old is None:
                continue
            start = f"an undo could not put the old content of {edit.path} back"
            try:
                targets = rules.check_content(edit.parts, edit.old, edit.new)
            except RuleError as err:
                if err.code != "invalid":
                    raise RuleError(err.code, f"{start}: {err.message}") from None
                reason = reason or f"{start}: {err.message}"
                continue
            for target in targets:
                if not self.folder.plain_target(target):
                    msg = f"{start}: its include goes over a symlink"
                    raise RuleError("closed_include", msg)
        return reason

    def _loaded(self) -> dict[str, list[str]]:
        """The integrations that this HA has set up. ``custom`` names the ones that are
        no part of HA. An integration is not there when HA only imported a module of
        it, for example for the dialog that adds it."""
        found: dict[bool, set[str]] = {True: set(), False: set()}
        for name in {p for c in self._hass.config.components for p in c.split(".")}:
            with contextlib.suppress(IntegrationNotLoaded):
                one = async_get_loaded_integration(self._hass, name)
                found[one.is_built_in].add(name)
        return {"all": sorted(found[True]), "custom": sorted(found[False])}

    async def _check(self, msg: Mapping[str, Any]) -> dict[str, Any]:
        """Check a change that nobody approved yet. It writes nothing, and it runs no
        code that HA does not run already."""
        async with self._check_lock:
            edits = await self._thread(self._edits, msg.get("files"))
            broken = await self._thread(self._way_back, edits)
            facts = await self._checked(edits, self._loaded(), broken)
        return {**facts, "files": [e.to_json() for e in edits]}

    async def _status(self, ident: str) -> dict[str, Any]:
        if ident in self._running:
            return {"state": "running", "boot": self.boot}
        if self._lock.locked():
            # Another write runs. It brings the journal to its end first.
            found = await self._thread(self._outcome, ident)
        else:
            async with self._lock:
                found = await self._ended(ident)
        return {**found, "boot": self.boot}

    async def _ended(self, ident: str) -> dict[str, Any]:
        """The result of an operation, after a new try to end an open journal."""
        found = await self._thread(self._outcome, ident)
        if found["state"] != "pending":
            return found
        with contextlib.suppress(PendingError):
            await self._settle()
        return await self._thread(self._outcome, ident)

    async def _write(
        self, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> dict[str, Any]:
        ident = msg.get("operation")
        if not isinstance(ident, str) or not _IDENT.fullmatch(ident):
            raise RuleError("bad_message", "a write needs the ID of its operation")
        if ident in self._running:
            raise RuleError("busy", "this write runs already")
        # A question about the state comes after this line, so it never says
        # "unknown" for a write that can still happen.
        self._running.add(ident)
        try:
            async with self._lock:
                # The app can send a write again.
                result = await self._ended(ident)
                if result["state"] == "unknown":
                    result = await self._sure_write(ident, msg, allowed)
            return {**result, "boot": self.boot}
        finally:
            self._running.discard(ident)

    async def _sure_write(
        self, ident: str, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> dict[str, Any]:
        """The app takes an error as "nothing is written". So an error goes there
        only when there is no journal of this write."""
        try:
            return await self._one_write(ident, msg, allowed)
        except Exception:
            try:
                found = await self._thread(self._outcome, ident)
            except OSError, RuleError:
                found = {"state": "pending"}
            if found["state"] == "unknown":
                raise
            _LOGGER.exception("hagent: a write of config files failed")
            return found

    async def _one_write(
        self, ident: str, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> dict[str, Any]:
        try:
            await self._no_journal()
            edits, facts = await self._ready(msg, allowed)
            result = {"state": "done", "written_at_boot": self.boot, **facts}
            # A cancel must not leave the thread alone with half of the write.
            result = await asyncio.shield(
                self._thread(self._commit, ident, edits, result)
            )
        except PendingError as err:
            _LOGGER.warning("hagent: a write of config files did not end yet: %s", err)
            return {"state": "pending"}
        except (RuleError, OSError) as err:
            # There is no journal of this write, so it did not touch a file.
            result = refused(err)
            await self._thread(self._keep, ident, result)
        self._tell()
        if result["state"] == "done":
            _LOGGER.warning(
                "hagent changed config files that a person approved: %s",
                ", ".join(e.path for e in edits),
            )
        else:
            _LOGGER.info("hagent wrote no config file: %s", result["code"])
        return result

    async def _no_journal(self) -> None:
        """Bring an older write to its end first. Raise ``RuleError``."""
        try:
            await self._settle()
        except PendingError as err:
            msg = f"an earlier write of the config files did not end yet: {err}"
            raise RuleError("busy", msg) from None

    async def _ready(
        self, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> tuple[list[Edit], dict[str, Any]]:
        """The checked change. A person approved it, so the check can load each
        integration. Raise ``RuleError``."""
        undo, seen = msg.get("undo") is True, msg.get("no_undo")
        marks = await self._thread(self.folder.marks)
        edits = await self._thread(self._edits, msg.get("files"))
        broken = None
        if undo:
            edits = await self._thread(self._owned, edits)
        else:
            broken = await self._thread(self._way_back, edits)
        facts = await self._checked(edits, None, broken)
        if marks != await self._thread(self.folder.marks):
            text = (
                "a config file changed during the check, so hagent wrote nothing; "
                "try again"
            )
            raise RuleError("busy", text)
        if undo:
            facts["no_undo"] = None
        elif facts["no_undo"] != seen:
            raise UndoChangedError(facts["no_undo"])
        if not allowed():
            raise RuleError(OPTION_OFF, OPTION_OFF_TEXT)
        return edits, facts

    def _owned(self, edits: list[Edit]) -> list[Edit]:
        """An undo gives a deleted file its old mode and owner back."""
        with self._disk, self._work() as work:
            results = list(self._results(work).values())
        found = []
        for edit in edits:
            if edit.old is None and edit.new is not None:
                name = _deleted(edit.path, edit.new)
                owner = next(
                    (r["owners"][name] for r in results[::-1] if name in r["owners"]),
                    # Nobody knows who could read the file. So only HA can now.
                    (0o600, os.getuid(), os.getgid()),
                )
                edit = replace(edit, owner=tuple(owner))  # noqa: PLW2901
            found.append(edit)
        return found

    # ----------------------------------------------------------- the check

    async def _checked(
        self,
        edits: list[Edit],
        loaded: Mapping[str, list[str]] | None,
        broken: str | None,
    ) -> dict[str, Any]:
        """Check the change with HA in a process of its own. ``loaded`` names the
        integrations that it can load, ``None`` stands for all. ``broken`` is the
        result of ``_way_back``. Return what must load again. Raise ``RuleError``
        ``invalid``."""
        known: set[str] = set()
        for _ in range(MAX_ASKED):
            found = await self._one_check(edits, loaded, known)
            if not found["asked"]:
                break
            known.update(found["asked"])
        else:
            msg = "the check of Home Assistant always asks for more variables"
            raise RuleError("check_failed", msg)
        if missed := found["missed"]:
            msg = (
                "hagent cannot check this change. A tag of the configuration reaches "
                "the changed files in a way that the check cannot follow, for example "
                f"over a symlink: {', '.join(missed)}"
            )
            raise RuleError("invalid", msg)
        problems = [found["fatal"]] if found["fatal"] else found["problems"]
        if problems:
            raise RuleError("invalid", "\n".join(problems))
        if broken is None and found["back"]:
            broken = "an undo would bring this problem back: " + found["back"][0]
        return {**self._activation(edits, found), "no_undo": broken}

    async def _one_check(
        self, edits: list[Edit], loaded: Mapping[str, list[str]] | None, known: set[str]
    ) -> dict[str, Any]:
        """The result of one check process. It gets the variables of ``known``."""
        env = _environment(known)
        name = f"check-{uuid.uuid4().hex}"
        try:
            await self._thread(self._copies, name, edits, loaded, sorted(known))
            return await self._run_check(Path(self.folder.root, WORK, name), env)
        finally:
            await asyncio.shield(self._thread(self._clean, name))

    @contextlib.contextmanager
    def _work(self) -> Iterator[int]:
        """The open folder of hagent. No part of its path is a symlink."""
        with self.folder.parent((*WORK.split("/"), "x"), make=True, mode=0o700) as work:
            yield work

    def _copies(
        self,
        name: str,
        edits: list[Edit],
        loaded: Mapping[str, list[str]] | None,
        known: list[str],
    ) -> None:
        """Make the folder of one check."""
        folder = f"{self.folder.root}/{WORK}/{name}"
        request = {
            "live": self.folder.root,
            "before": f"{folder}/before",
            "after": f"{folder}/after",
            "paths": [e.path for e in edits],
            "templates": [e.path for e in edits if e.path.endswith(".jinja")],
            "loaded": loaded,
            "known": known,
        }
        with self._work() as work:
            os.mkdir(name, 0o700, dir_fd=work)
            stage = _open(name, _DIR, work)
            try:
                self.folder.stage(stage, edits)
                _save(stage, "request.json", request)
            finally:
                os.close(stage)

    def _clean(self, name: str) -> None:
        with contextlib.suppress(OSError, RuleError), self._work() as work:
            shutil.rmtree(name, ignore_errors=True, dir_fd=work)

    async def _run_check(self, work: Path, env: Mapping[str, str]) -> dict[str, Any]:
        program = await asyncio.create_subprocess_exec(
            sys.executable,
            # Not the folder of the program in the path: it has files with the names of
            # modules of Python, for example select.py.
            "-P",
            str(Path(__file__).with_name("config_check.py")),
            f"{work}/request.json",
            f"{work}/result.json",
            str(CHECK_MEMORY),
            cwd=work,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(CHECK_SECONDS):
                await program.wait()
        except TimeoutError:
            msg = f"the check of Home Assistant did not end in {CHECK_SECONDS:g} s"
            raise RuleError("check_failed", msg) from None
        finally:
            if program.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(program.pid, signal.SIGKILL)
                await asyncio.shield(program.wait())
        try:
            text = await self._thread(Path(work, "result.json").read_text, "utf-8")
            found: dict[str, Any] = json.loads(text)
        except OSError, ValueError:
            msg = (
                "the check of Home Assistant ended with no result. It can need more "
                f"than its limit of {CHECK_MEMORY // 1024**2} MiB of memory"
            )
            raise RuleError("check_failed", msg) from None
        return found

    def _activation(
        self, edits: list[Edit], found: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The actions that make the change active, and the domains that only a
        restart of HA loads again."""
        reload: set[str] = set()
        restart: set[str] = set()
        for domain, details in found["changed"].items():
            actions = self._reloads(domain, details)
            reload |= actions
            if not actions:
                restart.add(domain)
        unused = []
        for edit in edits:
            top = edit.parts[0]
            if top == "custom_templates":
                reload.add("homeassistant.reload_custom_templates")
            elif top == "blueprints":
                actions = self._reloads(edit.parts[1], [])
                reload |= actions
                if not actions:
                    restart.add(edit.parts[1])
            elif edit.path not in found["loaded"]:
                unused.append(edit.path)
        if not found["known"]:
            # The files before the change did not load.
            restart.add("configuration.yaml")
        return {
            "reload": sorted(reload),
            "restart": sorted(restart),
            "unused": unused,
            "unchecked": found["unchecked"],
        }

    def _reloads(self, domain: str, details: list[str]) -> set[str]:
        """The actions that load the domain again. None: only a restart does."""
        has = self._hass.services.has_service
        platforms = [d for d in details if d]
        if domain == "homeassistant":
            return {"homeassistant.reload_core_config"}
        if domain == "frontend" and details == ["themes"]:
            return {"frontend.reload_themes"}
        if has(domain, "reload"):
            return {f"{domain}.reload"}
        if platforms and all(has(p, "reload") for p in platforms):
            return {f"{p}.reload" for p in platforms}
        return set()

    # --------------------------------------------------------- the journal

    def _results(self, work: int) -> dict[str, Any]:
        return _load(work, RESULTS) or {}

    def _outcome(self, ident: str) -> dict[str, Any]:
        """The result of an operation. ``unknown``: it never started."""
        with self._disk, self._work() as work:
            found: dict[str, Any] | None = self._results(work).get(ident)
            if found is not None:
                return _shown(found)
            journal = _load(work, JOURNAL)
        if journal is not None and journal["id"] == ident:
            return {"state": "pending"}
        return {"state": "unknown"}

    def _keep(self, ident: str, result: Mapping[str, Any]) -> None:
        with self._disk, self._work() as work:
            results = self._results(work)
            results[ident] = {"owners": {}, **result}
            while len(results) > MAX_RESULTS:
                del results[next(iter(results))]
            _save(work, RESULTS, results)

    async def _settle(self) -> None:
        """Bring an open journal to its end. Raise ``PendingError``."""
        await asyncio.shield(self._thread(self._drive))
        self._tell()

    def _tell(self) -> None:
        if self.cut and self.on_cut is not None:
            self.on_cut()

    def _commit(
        self, ident: str, edits: list[Edit], result: dict[str, Any]
    ) -> dict[str, Any]:
        """Steps 3 to 6. Return the result. Raise ``RuleError`` or ``OSError`` when
        there is no journal, so no file changed. Raise ``PendingError`` when the end
        is not known."""
        with self._disk, self._work() as work:
            if _load(work, JOURNAL) is not None:
                msg = "an earlier write of the config files did not end yet"
                raise RuleError("busy", msg)
            for edit in edits:
                if self.folder.read(edit.parts) != edit.old:
                    raise _changed(edit.path)
            # An undo of the write needs them after the end of the journal.
            owners = {
                _deleted(e.path, e.old): e.owner
                for e in edits
                if e.old is not None and e.new is None
            }
            journal = {
                "id": ident,
                "boot": self.boot,
                "decision": COMMIT,
                "files": [e.to_journal() for e in edits],
                "result": {**result, "owners": owners},
            }
            try:
                _save(work, JOURNAL, journal)
            except OSError as err:
                self._no_commit(work, journal, err)
                raise
            with contextlib.suppress(PendingError):
                self._drive()
            try:
                found: dict[str, Any] | None = self._results(work).get(ident)
            except (OSError, RuleError) as err:
                raise PendingError(_why(err)) from err
        if found is None:
            msg = "the disk refused a step"
            raise PendingError(msg)
        return _shown(found)

    def _no_commit(self, work: int, journal: Mapping[str, Any], err: OSError) -> None:
        """The journal could not be saved. Return when it is not on the disk. Else the
        decision on the disk must change before the write is over."""
        try:
            if _load(work, JOURNAL) is None:
                return
            back = {**journal, "decision": ROLLBACK, "result": refused(err)}
            _save(work, JOURNAL, back)
            self._drive()
        except (OSError, RuleError) as other:
            raise PendingError(_why(other)) from other

    def _drive(self) -> None:
        """Bring the journal on the disk to its end, if there is one. Each step can run
        again. Raise ``PendingError``; then the journal stays."""
        try:
            with self._disk, self._work() as work:
                journal = _load(work, JOURNAL)
                if journal is None:
                    return
                # With a result, only the last step is left. Another program can have
                # changed the files since then.
                if journal["id"] not in self._results(work):
                    self._keep(journal["id"], self._finish(work, journal))
                _drop(work)
        except (OSError, RuleError) as err:
            raise PendingError(_why(err)) from err

    def _finish(self, work: int, journal: dict[str, Any]) -> dict[str, Any]:
        """Do what the journal says, and return the result."""
        edits = [
            Edit(tuple(f["path"].split("/")), f["old"], f["new"], f["owner"])
            for f in journal["files"]
        ]
        if journal["decision"] == COMMIT:
            try:
                return self._forward(work, journal, edits)
            except (OSError, RuleError) as err:
                # First the decision, then the files.
                journal = {**journal, "decision": ROLLBACK, "result": refused(err)}
                _save(work, JOURNAL, journal)
        return self._back(journal, edits)

    def _forward(
        self, work: int, journal: dict[str, Any], edits: list[Edit]
    ) -> dict[str, Any]:
        texts = [self.folder.read(e.parts) for e in edits]
        for edit, text in zip(edits, texts, strict=True):
            if text not in {edit.old, edit.new}:
                raise _changed(edit.path)
        result: dict[str, Any] = journal["result"]
        if journal["boot"] != self.boot and any(
            text != edit.new for edit, text in zip(edits, texts, strict=True)
        ):
            # HA started with a part of the change.
            restart = [*result["restart"], "Home Assistant"]
            result = {**result, "reload": [], "restart": restart}
            result["written_at_boot"] = self.boot
            _save(work, JOURNAL, {**journal, "boot": self.boot, "result": result})
        for edit in edits:
            self.folder.bring(edit)
        return result

    def _back(self, journal: Mapping[str, Any], edits: list[Edit]) -> dict[str, Any]:
        other = []
        for edit in reversed(edits):
            try:
                self.folder.bring(edit, back=True)
            except RuleError:
                # Another program changed the file. Its content stays.
                other.append(edit.path)
        result: dict[str, Any] = journal["result"]
        if journal["boot"] != self.boot:
            # HA can have started with a part of the change.
            self.cut = [e.path for e in edits]
        if not other:
            return result
        self.cut = [e.path for e in edits]
        msg = (
            f"{result['message']}. Another program changed {', '.join(sorted(other))} "
            "during the write, and hagent kept that content. The other files have "
            "their old content"
        )
        return {**result, "state": "cut", "code": "cut", "message": msg}

    async def recover(self) -> None:
        """End a write that a stop of HA cut. Without success, the journal stays, and
        the next question or write tries again."""
        if not await self._thread(Path(self.folder.root, WORK).is_dir):
            return
        await self._thread(self._sweep)
        try:
            await self._settle()
        except PendingError as err:
            _LOGGER.warning("hagent cannot end a write of config files yet: %s", err)

    def _sweep(self) -> None:
        """Delete the copies of the checks before the start."""
        with contextlib.suppress(OSError, RuleError), self._work() as work:
            for name in os.listdir(work):  # noqa: PTH208 - an open folder
                if name.startswith("check-"):
                    shutil.rmtree(name, ignore_errors=True, dir_fd=work)


class UndoChangedError(RuleError):
    """The approval names another state of the undo than the check found."""

    def __init__(self, no_undo: str | None) -> None:
        what = (
            "it can be undone now"
            if no_undo is None
            else f"it has no undo now: {no_undo}"
        )
        msg = (
            "the check after the approval found something new about this change: "
            f"{what}. hagent wrote nothing. Look at the card and decide again"
        )
        super().__init__("undo_changed", msg)
        self.no_undo = no_undo


def _why(err: OSError | RuleError) -> str:
    return err.message if isinstance(err, RuleError) else (err.strerror or str(err))


def refused(err: RuleError | OSError) -> dict[str, Any]:
    """The result of a write that changed nothing."""
    if isinstance(err, RuleError):
        found = {"state": "refused", "code": err.code, "message": err.message}
        if isinstance(err, UndoChangedError):
            return {**found, "no_undo": err.no_undo}
        return found
    text = f"Home Assistant cannot write the file: {err.strerror}"
    return {"state": "refused", "code": "failed", "message": text}
