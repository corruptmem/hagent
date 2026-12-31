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
4. Write the **journal** with the old and the new content to the disk.
5. Write each file next to its target and rename it.
6. Write the result, then delete the journal.

**A stop in the middle.** ``recover`` runs at the start of HA, before any link. A
journal means that step 5 did not end. Each file then has the old or the new
content. The change passed its check, so ``recover`` writes the rest. If a file
has a third content, it puts the old content of the others back.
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
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from . import config_rules as rules
from .config_rules import RuleError

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# The check of a changed configuration must end in this time.
CHECK_SECONDS = 180.0
MAX_LISTED: Final = 2000
# The most entries of the config folder that a copy can have.
MAX_LINKS: Final = 20_000
MAX_RESULTS: Final = 50
WORK: Final = ".storage/hagent_files"
JOURNAL: Final = "journal.json"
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
type Parts = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Edit:
    """One file of a change. ``None`` is no file."""

    parts: Parts
    old: str | None
    new: str | None

    @property
    def path(self) -> str:
        return "/".join(self.parts)

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "old": self.old, "new": self.new}


class Folder:
    """The config folder. Each method runs in a thread."""

    def __init__(self, root: str) -> None:
        # HA itself can be behind a symlink. The folders below it cannot.
        self.root = os.path.realpath(root)

    @contextlib.contextmanager
    def _parent(self, parts: Parts, *, make: bool = False) -> Iterator[int]:
        """The open folder of the file. Raise ``FileNotFoundError``."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        current = os.open(self.root, flags)
        try:
            for name in parts[:-1]:
                try:
                    inner = _open(name, flags, current)
                except FileNotFoundError:
                    if not make:
                        raise
                    os.mkdir(name, 0o755, dir_fd=current)
                    os.fsync(current)
                    inner = _open(name, flags, current)
                os.close(current)
                current = inner
            yield current
        finally:
            os.close(current)

    def read(self, parts: Parts) -> str | None:
        """The text of the file, or ``None``. Raise ``RuleError``."""
        found = self._read(parts)
        return None if found is None else found[0]

    def _read(self, parts: Parts) -> tuple[str, os.stat_result] | None:
        try:
            with self._parent(parts) as folder:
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
            return data.decode("utf-8"), info
        except UnicodeDecodeError:
            msg = f"{'/'.join(parts)} is not UTF-8 text"
            raise RuleError("invalid", msg) from None

    def write(self, parts: Parts, old: str | None, new: str | None) -> None:
        """Bring the file from ``old`` to ``new``. Raise ``RuleError``
        ``changed`` when it has another content."""
        with self._parent(parts, make=new is not None) as folder:
            found = self._read(parts)
            if (None if found is None else found[0]) != old:
                raise _changed("/".join(parts))
            if new is None:
                if found is not None:
                    os.unlink(parts[-1], dir_fd=folder)
            else:
                name = f"{_TMP}{uuid.uuid4().hex}.tmp"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
                try:
                    with open(_open(name, flags, folder, 0o600), "wb") as file:
                        file.write(new.encode())
                        file.flush()
                        _same_owner(file.fileno(), None if found is None else found[1])
                        os.fsync(file.fileno())
                    os.rename(name, parts[-1], src_dir_fd=folder, dst_dir_fd=folder)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.unlink(name, dir_fd=folder)
                    raise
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

    def copy(self, target: Path) -> None:
        """A copy of the folder: real folders with links to the files. HA does
        not enter a linked folder in an ``!include_dir``, so a folder cannot be a
        link. A closed folder can."""
        count = 0

        def fill(source: str, into: Path, top: bool) -> None:
            nonlocal count
            into.mkdir(0o700)
            with os.scandir(source) as entries:
                for entry in entries:
                    count += 1
                    if count > MAX_LINKS:
                        msg = f"the config folder has more than {MAX_LINKS} entries"
                        raise RuleError("failed", msg)
                    if entry.name.startswith("."):
                        continue
                    goal = into / entry.name
                    whole = top and rules.closed((entry.name,)) is not None
                    if entry.is_dir(follow_symlinks=False) and not whole:
                        fill(entry.path, goal, False)
                    else:
                        goal.symlink_to(entry.path)

        fill(self.root, target, True)
        stores = target / ".storage"
        stores.mkdir(0o700)
        for name in STORES:
            (stores / name).symlink_to(f"{self.root}/.storage/{name}")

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


def _open(name: str, flags: int, folder: int, mode: int = 0o600) -> int:
    """Open one entry of an open folder, and never a symlink."""
    try:
        return os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=folder)
    except OSError as err:
        if err.errno in {errno.ELOOP, errno.ENOTDIR, errno.EMLINK}:
            msg = f"{name} is a symlink or no folder"
            raise RuleError("closed_path", msg) from None
        raise


def _same_owner(handle: int, info: os.stat_result | None) -> None:
    """Keep the mode and the owner of the file. A new one gets the mode that HA
    uses."""
    os.fchmod(handle, 0o644 if info is None else stat.S_IMODE(info.st_mode))
    if info is not None:
        with contextlib.suppress(PermissionError):
            os.fchown(handle, info.st_uid, info.st_gid)


def _changed(path: str) -> RuleError:
    return RuleError("changed", f"{path} has another content now")


def _save(path: Path, data: Any) -> None:
    """Write JSON to the disk, all of it or nothing."""
    tmp = path.with_name(f"{path.name}.tmp")
    with os.fdopen(
        os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w"
    ) as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    tmp.rename(path)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        _LOGGER.exception("hagent: %s is broken", path)
        return None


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
        # The files of a cut write that did not end.
        self.cut: list[str] = []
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
                return await self._status(msg.get("operation"))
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
            old = self.folder.read(parts)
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
            edit = Edit(parts, old, new)
            if edits.setdefault(edit.path.casefold(), edit) is not edit:
                raise RuleError("bad_message", f"{edit.path} is there two times")
        if total > rules.MAX_CHANGE_BYTES:
            msg = f"the change has {total} bytes; the limit is {rules.MAX_CHANGE_BYTES}"
            raise RuleError("too_large", msg)
        return sorted(edits.values(), key=_order)

    async def _check(self, msg: Mapping[str, Any]) -> dict[str, Any]:
        """Check a change that nobody approved yet. It writes nothing."""
        async with self._check_lock:
            edits = await self._thread(self._edits, msg.get("files"))
            facts = await self._checked(edits)
        return {**facts, "files": [e.to_json() for e in edits]}

    async def _status(self, ident: Any) -> dict[str, Any]:
        if ident in self._running:
            return {"state": "running", "boot": self.boot}
        results = await self._thread(self._results)
        return {**results.get(str(ident), {"state": "unknown"}), "boot": self.boot}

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
                results = await self._thread(self._results)
                if ident in results:
                    return {**results[ident], "boot": self.boot}
                result = await self._one_write(ident, msg, allowed)
            return {**result, "boot": self.boot}
        finally:
            self._running.discard(ident)

    async def _one_write(
        self, ident: str, msg: Mapping[str, Any], allowed: Callable[[], bool]
    ) -> dict[str, Any]:
        try:
            edits, facts = await self._ready(msg.get("files"), allowed)
            result = {"state": "done", "written_at_boot": self.boot, **facts}
            # A cancel must not leave the thread alone with half of the write.
            await asyncio.shield(self._thread(self._commit, ident, edits, result))
        except (RuleError, OSError) as err:
            result = refused(err)
            await self._thread(self._keep, ident, result)
            _LOGGER.info("hagent wrote no config file: %s", result["code"])
            return result
        _LOGGER.warning(
            "hagent changed config files that a person approved: %s",
            ", ".join(e.path for e in edits),
        )
        return result

    async def _ready(
        self, files: Any, allowed: Callable[[], bool]
    ) -> tuple[list[Edit], dict[str, Any]]:
        """The checked change. Raise ``RuleError``."""
        marks = await self._thread(self.folder.marks)
        edits = await self._thread(self._edits, files)
        facts = await self._checked(edits)
        if marks != await self._thread(self.folder.marks):
            msg = (
                "a config file changed during the check, so hagent wrote nothing; "
                "try again"
            )
            raise RuleError("busy", msg)
        if not allowed():
            raise RuleError(OPTION_OFF, OPTION_OFF_TEXT)
        return edits, facts

    # ----------------------------------------------------------- the check

    async def _checked(self, edits: list[Edit]) -> dict[str, Any]:
        """Check the change with HA in a process of its own. Return what must
        load again. Raise ``RuleError`` ``invalid``."""
        work = Path(self.folder.root, WORK, f"check-{uuid.uuid4().hex}")
        try:
            await self._thread(self._copies, work, edits)
            found = await self._run_check(work)
        finally:
            await asyncio.shield(self._thread(shutil.rmtree, work, ignore_errors=True))
        problems = [found["fatal"]] if found["fatal"] else found["problems"]
        if problems:
            raise RuleError("invalid", "\n".join(problems))
        return self._activation(edits, found)

    def _copies(self, work: Path, edits: list[Edit]) -> None:
        work.mkdir(0o700, parents=True)
        for name in ("before", "after"):
            self.folder.copy(work / name)
        for edit in edits:
            path = work.joinpath("after", *edit.parts)
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            if edit.new is not None:
                path.parent.mkdir(0o700, parents=True, exist_ok=True)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                with os.fdopen(os.open(path, flags, 0o600), "wb") as file:
                    file.write(edit.new.encode())
        request = {
            "live": self.folder.root,
            "before": f"{work}/before",
            "after": f"{work}/after",
            "paths": [e.path for e in edits],
            "templates": [e.path for e in edits if e.path.endswith(".jinja")],
        }
        text = json.dumps(request)
        (work / "request.json").write_text(text, encoding="utf-8")

    async def _run_check(self, work: Path) -> dict[str, Any]:
        program = await asyncio.create_subprocess_exec(
            sys.executable,
            # Not the folder of the program in the path: it has files with the names of
            # modules of Python, for example select.py.
            "-P",
            str(Path(__file__).with_name("config_check.py")),
            f"{work}/request.json",
            f"{work}/result.json",
            cwd=work,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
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
        found = await self._thread(_load, work / "result.json")
        if not isinstance(found, dict):
            msg = "the check of Home Assistant ended with no result"
            raise RuleError("check_failed", msg)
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

    # ------------------------------------------------------------- the disk

    def _path(self, name: str) -> Path:
        folder = Path(self.folder.root, WORK)
        folder.mkdir(0o700, parents=True, exist_ok=True)
        return folder / name

    def _results(self) -> dict[str, Any]:
        found = _load(self._path(RESULTS))
        return found if isinstance(found, dict) else {}

    def _keep(self, ident: str, result: Mapping[str, Any]) -> None:
        results = self._results()
        results[ident] = dict(result)
        while len(results) > MAX_RESULTS:
            del results[next(iter(results))]
        _save(self._path(RESULTS), results)

    def _commit(self, ident: str, edits: list[Edit], result: dict[str, Any]) -> None:
        """Steps 3 to 6. An error in the middle puts the old files back."""
        for edit in edits:
            if self.folder.read(edit.parts) != edit.old:
                raise _changed(edit.path)
        journal = self._path(JOURNAL)
        _save(
            journal,
            {"id": ident, "files": [e.to_json() for e in edits], "result": result},
        )
        done: list[Edit] = []
        try:
            for edit in edits:
                self.folder.write(edit.parts, edit.old, edit.new)
                done.append(edit)
        except Exception:
            # The journal stays when this fails, and the next start goes on.
            self._put_back(done)
            journal.unlink()
            raise
        self._keep(ident, result)
        journal.unlink()

    def _put_back(self, edits: Iterable[Edit]) -> None:
        for edit in reversed(list(edits)):
            self.folder.write(edit.parts, edit.new, edit.old)

    async def recover(self) -> None:
        """End a write that a stop of HA cut."""
        await self._thread(self._recover)

    def _recover(self) -> None:
        folder = Path(self.folder.root, WORK)
        if not folder.is_dir():
            return
        for entry in list(os.scandir(folder)):
            if entry.name.startswith("check-"):
                shutil.rmtree(entry.path, ignore_errors=True)
        journal = _load(folder / JOURNAL)
        if not isinstance(journal, dict):
            return
        edits = [
            Edit(tuple(f["path"].split("/")), f["old"], f["new"])
            for f in journal["files"]
        ]
        now: list[tuple[Edit, str | None]] = []
        for edit in edits:
            try:
                now.append((edit, self.folder.read(edit.parts)))
            except RuleError:
                now.append((edit, "\0"))
        result = dict(journal["result"])
        if all(text == edit.new for edit, text in now):
            # HA loaded the whole change at this start.
            _LOGGER.warning("hagent: the write of config files was complete")
        elif all(text in (edit.old, edit.new) for edit, text in now):
            for edit, text in now:
                if text != edit.new:
                    self.folder.write(edit.parts, edit.old, edit.new)
            # HA started with a part of the change.
            result |= {"written_at_boot": self.boot, "reload": []}
            result["restart"] = [*result["restart"], "Home Assistant"]
            _LOGGER.warning("hagent wrote the rest of a change of config files")
        else:
            self._put_back(e for e, text in now if text == e.new != e.old)
            result = refused(
                RuleError(
                    "changed",
                    "Home Assistant stopped during the write, and another program "
                    "changed a file then. hagent put the old files back. Restart "
                    "Home Assistant",
                )
            )
            self.cut = [e.path for e in edits]
            _LOGGER.error("hagent put the files of a cut change back")
        self._keep(journal["id"], result)
        (folder / JOURNAL).unlink()


def refused(err: RuleError | OSError) -> dict[str, Any]:
    """The result of a write that changed nothing."""
    if isinstance(err, RuleError):
        return {"state": "refused", "code": err.code, "message": err.message}
    text = f"Home Assistant cannot write the file: {err.strerror}"
    return {"state": "refused", "code": "failed", "message": text}
