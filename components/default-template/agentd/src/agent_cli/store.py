"""The sessions and the inboxes of the agent, as folders.

A **session** is one history with its turns::

    sessions/NAME/           only root can open it
      session.json           the facts: the times, the tokens, the cost, the origin
      context.json           the history that the next model call gets
      context.base.json.gz   the start of a fork before the next finished turn: the
                             chat of an older program
      lock                   the lock of the process that uses the session
      turns/2026-12/0001-1f2e3d4c/
        input.json           the inbox item or the prompt, as it came
        inputs/              the uploaded files, and a long text of the prompt
        turn.jsonl           the steps, never shortened
        outputs/             the large results of the tools
        context.json.gz      the history after the turn, for a fork
        end.json             the last file of the turn: its state. A turn without it
                             runs, or its process died

    inboxes/NAME/            what the agent knows about the items of an inbox, and
                             the lock of its one reader

The kernel holds a lock (``flock``) for a process, so a crash leaves it free. A folder
that starts with a dot is no session: it is one in the making, or one that keeps
nothing (``ephemeral``).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import gzip
import json
import logging
import math
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Self

from agent_cli.delivery import DELIVERED, NOWHERE, Deliveries, Delivery
from agent_cli.edit import BadContextError, parse
from agent_cli.history import (
    EndedItems,
    History,
    closed,
    dump,
    line_of,
    open_turn,
    read_json,
    try_write,
    write_file,
)
from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

MAIN = "main"
DEFAULT_INBOX = "default"
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_TURN = re.compile(r"(\d{4,})-([0-9a-f]{8})")
_PRIVATE = 0o700

MIB = 1024 * 1024
# One uploaded file. The app takes no larger one.
MAX_INPUT = 25 * MIB
# One result of a tool. Of a larger one, the start and the end stay.
MAX_OUTPUT = 10 * MIB
# The results of one turn, and the files of all turns of all sessions.
MAX_TURN_OUTPUTS = 200 * MIB
MAX_STORE = 1024 * MIB
# The time between two looks at the size of the store. Other processes write there too.
SIZE_SECONDS = 60.0
# A session that nobody used for this time goes, but never ``main``.
UNUSED_SECONDS = 30 * 86400.0
# A process makes such a folder and locks it at once. After this time, a free one is
# left from a crash.
HIDDEN_SECONDS = 3600.0
MAX_FILE_NAME = 100
COPY = 1024 * 1024

# The files of the program from before the sessions, below the state folder.
OLD_SESSION = {
    "threads/chat.lost": "context.lost",
    "threads/chat.bad": "context.bad",
    "threads/chat.json": "context.json",
    "brief.json": "brief.json",
    "room-reads.json": "room-reads.json",
}


# The places of an answer that the older program knows.
OLD_PLACES = frozenset({"operator", "room"})
SNAPSHOT = "context.json.gz"
BASE = "context.base.json.gz"
# The states of ``end.json``. A turn with one of ``WHOLE`` can be the start of a fork.
FINISHED, TURN_FAILED = "finished", "failed"
INTERRUPTED, INCOMPLETE = "interrupted", "incomplete"
WHOLE = frozenset({FINISHED, TURN_FAILED})
CUT_REASON = "the process ended before the turn"


class StoreError(Exception):
    """A session or an inbox that this process cannot use. The text is for the person
    or the program that gave the command."""


def checked_name(name: str, what: str = "session") -> str:
    """``name``, when it is the name of a session or an inbox. No such name leaves its
    folder."""
    if _NAME.fullmatch(name):
        return name
    msg = (
        f"{name!r} is no name of a {what}: use 1 to 64 characters of a-z, 0-9, _ and -."
        " The first one is a letter or a digit"
    )
    raise StoreError(msg)


def safe_name(name: str) -> str:
    """A file name for a ``name`` from outside. It has no path, no control character
    and no dot at its start, and it is short."""
    last = re.split(r"[/\\]", name)[-1]
    plain = re.sub(r"[^\w.+=@-]+", "_", last).lstrip(".-")
    stem, dot, end = plain.rpartition(".")
    if not dot or len(end.encode()) > 10:  # noqa: PLR2004 - the length of an ending
        stem, end = plain, ""
    room = MAX_FILE_NAME - len(end.encode()) - 1
    stem = stem.encode()[:room].decode(errors="ignore")
    return f"{stem}{dot if end else ''}{end}" or "file"


def _now() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"


def _make(folder: Path) -> Path:
    """Make ``folder`` and its parents. ``mkdir`` gives the mode only to the last
    one."""
    if not folder.is_dir():
        _make(folder.parent)
        folder.mkdir(mode=_PRIVATE, exist_ok=True)
    return folder


class Lock:
    """The lock of a folder. The end of the process frees it. A command of the agent
    never gets the file, because Python opens it with no inheritance."""

    def __init__(self, file: IO[str]) -> None:
        self._file = file

    @classmethod
    def take(cls, folder: Path, what: str) -> Self:
        """Raise ``StoreError`` when another process holds the lock."""
        path = folder / "lock"
        while True:
            try:
                number = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            except OSError as err:
                msg = f"cannot lock {what}: {err.strerror or err}"
                raise StoreError(msg) from err
            file = os.fdopen(number, "r+")
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                owner = file.read(20).strip()
                file.close()
                by = f" by the process {owner}" if owner.isdigit() else ""
                msg = f"{what} is in use{by}"
                raise StoreError(msg) from None
            # Another process can have deleted the folder before this lock.
            with contextlib.suppress(FileNotFoundError):
                if os.path.samestat(os.fstat(file.fileno()), path.stat()):
                    break
            file.close()
        # The number is only for the text above, so a full disk does no harm.
        with contextlib.suppress(OSError):
            file.truncate(0)
            file.write(f"{os.getpid()}\n")
            file.flush()
        return cls(file)

    def free(self) -> None:
        self._file.close()


# ------------------------------------------------------------------------ turns


class TurnFolder:
    """The folder of one turn. A failure of the disk never stops the turn: the folder
    then holds less. ``path`` is ``None`` when it could not be made at all."""

    def __init__(
        self, path: Path | None, room: Callable[[int], bool] | None = None
    ) -> None:
        self.path = path
        # Tells if the store has room for some more bytes.
        self._room = room or (lambda _size: True)
        self.name = path.name if path else ""
        self._steps: IO[bytes] | None = None
        self._failed = path is None
        self._kept = 0
        self._numbers: dict[str, int] = {}

    @classmethod
    def make(
        cls,
        turns: Path,
        number: int,
        data: Mapping[str, Any],
        room: Callable[[int], bool] | None = None,
    ) -> Self:
        """The folder of a new turn with its input ``data``."""
        month = f"{datetime.now(UTC):%Y-%m}"
        path = turns / month / f"{number:04d}-{secrets.token_hex(4)}"
        try:
            _make(path.parent)
            path.mkdir(mode=_PRIVATE)
            text = json.dumps(data, ensure_ascii=False, indent=1, default=str)
            write_file(path / "input.json", text.encode(errors="replace"))
        except OSError as err:
            log.warning(
                "no complete folder for the turn %s: %s", path.name, log_cause(err)
            )
            if not path.is_dir():
                return cls(None)
        return cls(path, room)

    def write(self, step: Mapping[str, Any]) -> None:
        """Add one step to ``turn.jsonl``."""
        if self.path is None or self._failed:
            return
        line = json.dumps(step, ensure_ascii=False, default=str).encode()
        try:
            if self._steps is None:
                self._steps = _create(self.path / "turn.jsonl")
            self._steps.write(line + b"\n")
            self._steps.flush()
        except OSError as err:
            self._failed = True
            log.warning(
                "the steps of the turn %s are not complete: %s",
                self.name,
                log_cause(err),
            )

    def place(self, kind: str, name: str, size: int = 0) -> Path:
        """A free path for the file ``name`` of ``size`` bytes in ``inputs`` or
        ``outputs``."""
        if self.path is None:
            raise OSError(errno.ENOSPC, "the turn has no folder")
        if not self._room(size):
            raise OSError(errno.ENOSPC, "no room in the store of the sessions")
        folder = _make(self.path / kind)
        number = self._numbers[kind] = self._numbers.get(kind, 0) + 1
        return folder / f"{number}-{safe_name(name)}"

    def keep_text(self, name: str, text: str) -> Path | None:
        """Save a long text of the prompt."""
        data = text.encode(errors="replace")
        try:
            path = self.place("inputs", name, len(data))
            with _create(path) as file:
                file.write(data)
        except OSError as err:
            log.warning(
                "cannot keep a text of the turn %s: %s", self.name, log_cause(err)
            )
            return None
        return path

    def keep_output(self, name: str, data: bytes | Path) -> Path | None:
        """Save the result of a tool, also from a log file. ``None``: not saved."""
        path = None
        try:
            size = data.stat().st_size if isinstance(data, Path) else len(data)
            if self._kept + min(size, MAX_OUTPUT) > MAX_TURN_OUTPUTS:
                log.warning("the turn %s has too many large results", self.name)
                return None
            path = self.place("outputs", name, min(size, MAX_OUTPUT))
            with _create(path) as file:
                if isinstance(data, Path):
                    with data.open("rb") as source:
                        _copy_ends(source, size, file)
                else:
                    _write_ends(data, file)
                self._kept += file.tell()
        except OSError as err:
            log.warning(
                "cannot keep a result of the turn %s: %s", self.name, log_cause(err)
            )
            if path is not None:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
            return None
        return path

    def close(self, state: str, context: Path | None = None) -> None:
        """The turn ended with ``state``. ``context`` is the history after it. The
        mark of the end comes last: with it, the other files are complete."""
        if self.path is None:
            return
        try:
            if self._steps is not None:
                with self._steps as file:
                    os.fsync(file.fileno())
            if context is not None and context.exists():
                write_file(self.path / SNAPSHOT, _packed(context.read_bytes()))
        except OSError as err:
            self._failed = True
            log.warning("the turn %s is not complete: %s", self.name, log_cause(err))
        _mark(self.path, INCOMPLETE if self._failed else state)
        self._steps, self._failed = None, True

    def delete(self) -> None:
        """Nothing of the turn stays."""
        if self.path is not None:
            self._steps, self._failed = None, True
            shutil.rmtree(self.path, ignore_errors=True)


def _packed(data: bytes) -> bytes:
    return gzip.compress(data, 5, mtime=0)


def _mark(turn: Path, state: str) -> None:
    try_write(turn / "end.json", {"state": state, "at": _now()})


def _state(turn: Path) -> str | None:
    """How the turn ended. ``None``: it did not end."""
    path = turn / "end.json"
    found = read_json(path) if path.exists() else None
    return str(found.get("state")) if isinstance(found, dict) else None


def _interrupted(turn: Path) -> None:
    """End a turn whose process died. Its valid steps stay."""
    steps = turn / "turn.jsonl"
    kept: list[bytes] = []
    try:
        for line in steps.read_bytes().splitlines(keepends=True):
            json.loads(line)
            if not line.endswith(b"\n"):
                break
            kept.append(line)
    except FileNotFoundError:
        pass
    except ValueError:
        log.info("the last step of the turn %s is not complete", turn.name)
    end = {"type": "turn_failed", "turn": turn.name, "at": _now(), "reason": CUT_REASON}
    try:
        write_file(steps, b"".join([*kept, json.dumps(end).encode() + b"\n"]))
    except OSError as err:
        log.warning("cannot end the turn %s: %s", turn.name, log_cause(err))
    _mark(turn, INTERRUPTED)


def _create(path: Path) -> IO[bytes]:
    """A new private file. It never follows a link and never replaces a file."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.fdopen(os.open(path, flags, 0o600), "wb")


def _gap(size: int) -> bytes:
    return (
        f"\n[... {size - MAX_OUTPUT} bytes of the middle are not kept ...]\n".encode()
    )


def _write_ends(data: bytes, file: IO[bytes]) -> None:
    if len(data) <= MAX_OUTPUT:
        file.write(data)
        return
    half = MAX_OUTPUT // 2
    file.write(data[:half] + _gap(len(data)) + data[-half:])


def _copy_ends(source: IO[bytes], size: int, file: IO[bytes]) -> None:
    """Copy ``size`` bytes at most: a command can still write into its log."""
    if size <= MAX_OUTPUT:
        _copy(source, size, file)
        return
    half = MAX_OUTPUT // 2
    _copy(source, half, file)
    file.write(_gap(size))
    source.seek(size - half)
    _copy(source, half, file)


def _copy(source: IO[bytes], size: int, file: IO[bytes]) -> None:
    while size > 0 and (part := source.read(min(size, COPY))):
        file.write(part)
        size -= len(part)


def turn_folders(session: Path) -> list[Path]:
    """The turns of a session, the oldest first."""
    found = [
        (int(match[1]), path)
        for path in (session / "turns").glob("*/*")
        if (match := _TURN.fullmatch(path.name))
    ]
    return [path for _, path in sorted(found)]


# --------------------------------------------------------------------- sessions


class Session:
    """An open session. ``facts`` is the content of ``session.json``."""

    def __init__(
        self, folder: Path, lock: Lock | None = None, store: Store | None = None
    ) -> None:
        self.folder = folder
        self._store = store
        self.name = folder.name
        self.ephemeral = folder.name.startswith(".")
        self._lock = lock
        self._path = folder / "session.json"
        self._saves = threading.Lock()
        found = read_json(self._path)
        self.facts: dict[str, Any] = found if isinstance(found, dict) else {}
        self.history = History(folder)
        # All sessions share it: another session can get the item of a result.
        self.deliveries = Deliveries(
            folder.parent.parent / "deliveries", store.room if store else None
        )
        # The number of the newest turn. It also counts the deleted turns.
        turns = turn_folders(folder)
        last = int(turns[-1].name.partition("-")[0]) if turns else 0
        known = self.facts.get("turns")
        self.last = max(last, known if isinstance(known, int) else 0)

    def begin(self, data: Mapping[str, Any]) -> TurnFolder:
        """The folder of a new turn. Turns can run at the same time."""
        self.last += 1
        self.facts["turns"] = self.last
        room = self._store.room if self._store else None
        return TurnFolder.make(self.folder / "turns", self.last, data, room)

    def save(self) -> bool:
        """Write the facts. Its time is the last use of the session. Turns that run
        at the same time also save at the same time. False when the disk refused."""
        with self._saves:
            self.facts["used_at"] = _now()
            # The program can change the facts in the meantime.
            return try_write(self._path, dict(self.facts))

    def end(self, turn: TurnFolder, state: str, context: Path | None) -> None:
        """Close the folder of a turn, and hold the limits of the store."""
        turn.close(state, context)
        self.save()
        if self._store is not None:
            self._store.tidy()

    def close(self) -> None:
        """Free the session. One that keeps nothing goes."""
        if self.ephemeral:
            shutil.rmtree(self.folder, ignore_errors=True)
        if self._lock is not None:
            self._lock.free()
            self._lock = None


@dataclass(frozen=True, slots=True)
class Fork:
    """The start of a new session: the session ``old`` at its last finished turn, or
    at the turn ``turn`` (its number, its ID or both)."""

    old: str
    turn: str | None = None


class InboxFiles:
    """What the agent knows about the items of one inbox. It is apart from the
    sessions: an item that ended must not run again in another session."""

    def __init__(self, folder: Path, lock: Lock | None = None) -> None:
        self.name = folder.name
        self.ended = EndedItems(folder)
        self._lock = lock

    def close(self) -> None:
        if self._lock is not None:
            self._lock.free()
            self._lock = None


class Store:
    """All sessions and inboxes below the state folder ``root``."""

    def __init__(self, root: Path) -> None:
        self._root = root.absolute()
        self.sessions = self._root / "sessions"
        self.inboxes = self._root / "inboxes"
        # The size of the store at the last look, with the files of this process since
        # then, and the time of the look.
        self._size: tuple[int, float] | None = None
        self._looks = threading.Lock()

    def _prepare(self) -> None:
        """Make the folders. Only root can open them, also after a change of the
        rights by hand."""
        try:
            for folder in (self.sessions, self.inboxes):
                _make(folder)
                if folder.stat().st_mode & 0o077:
                    folder.chmod(_PRIVATE)
        except OSError as err:
            msg = f"cannot use {self._root}: {err.strerror or err}"
            raise StoreError(msg) from err

    def new(self, name: str | None = None, fork: Fork | None = None) -> Session:
        """A new session, with a made name when ``name`` is ``None``."""
        if name is not None:
            return self._new(checked_name(name), fork)
        while True:
            made = f"s-{datetime.now(UTC):%Y%m%d}-{secrets.token_hex(3)}"
            if not (self.sessions / made).exists():
                return self._new(made, fork)

    def ephemeral(self, fork: Fork | None = None) -> Session:
        """A session that leaves nothing. Its files are there while it runs, because
        the model opens them."""
        self._prepare()
        return self._build(f".ephemeral-{secrets.token_hex(8)}", None, fork)

    def _new(self, name: str, fork: Fork | None) -> Session:
        self._prepare()
        if (self.sessions / name).exists():
            msg = f"the session {name} exists. Use --continue {name}"
            raise StoreError(msg)
        return self._build(f".new-{secrets.token_hex(8)}", name, fork)

    def _build(self, hidden: str, name: str | None, fork: Fork | None) -> Session:
        """Make the session in a hidden folder. Its name comes last, so a session
        with a name is always complete."""
        folder = self.sessions / hidden
        folder.mkdir(mode=_PRIVATE)
        lock = Lock.take(folder, hidden)
        try:
            facts: dict[str, Any] = {"version": 1, "created_at": _now()}
            if fork is not None:
                facts |= self._fork(fork, folder, name or hidden)
            facts["used_at"] = facts["created_at"]
            write_file(folder / "session.json", json.dumps(facts).encode())
            if name is not None:
                # It fails when another process made the session in the meantime.
                folder = folder.rename(self.sessions / name)
        except BaseException as err:
            shutil.rmtree(folder, ignore_errors=True)
            lock.free()
            if isinstance(err, OSError):
                if err.errno in {errno.ENOTEMPTY, errno.EEXIST}:
                    msg = f"the session {name} exists. Use --continue {name}"
                    raise StoreError(msg) from None
                msg = f"cannot make the session: {err.strerror or err}"
                raise StoreError(msg) from err
            raise
        return Session(folder, lock, self)

    def existing(self, name: str) -> Session:
        """A session that is there."""
        folder = self.sessions / checked_name(name)
        self._prepare()
        if not folder.is_dir():
            msg = f"there is no session {name}"
            raise StoreError(msg)
        lock = Lock.take(folder, f"the session {name}")
        # This process is the only one that uses the session.
        for turn in turn_folders(folder):
            if _state(turn) is None:
                _interrupted(turn)
        if name == MAIN:
            self._adopt_chat(folder)
        return Session(folder, lock, self)

    def _adopt_chat(self, folder: Path) -> None:
        """Take the files of the older program. Its chat is no turn of this session, so
        a fork needs it in a file of its own. That comes first: after a stop at any
        place, the next start does the same again."""
        old = self._root / "threads/chat.json"
        new = folder / "context.json"
        if old.exists() and _newer(old, new) and not _same(old, new):
            session = Session(folder)
            write_file(folder / BASE, _packed(old.read_bytes()))
            session.facts["base"] = session.last
            session.save()
        self._adopt({self._root / k: folder / v for k, v in OLD_SESSION.items()})

    def session(self, name: str) -> Session:
        """The session ``name``. Make it when it is not there."""
        checked_name(name)
        self._prepare()
        if not (self.sessions / name).is_dir():
            try:
                self._new(name, None).close()
            except StoreError:
                if not (self.sessions / name).is_dir():
                    raise
        return self.existing(name)

    def inbox(self, name: str) -> InboxFiles:
        """The files of an inbox. Raise ``StoreError`` when another process of this
        computer reads it: each item goes to one reader."""
        folder = self.inboxes / checked_name(name, "inbox")
        self._prepare()
        _make(folder)
        lock = Lock.take(folder, f"the inbox {name}")
        if name == DEFAULT_INBOX:
            self._adopt_items(folder)
        return InboxFiles(folder, lock)

    def _adopt_items(self, folder: Path) -> None:
        """Take what the older program knew about the items. The IDs decide, so it does
        not matter which program ran last. A file goes only when its content is safe."""
        ended, ready = EndedItems(folder), Deliveries(self._root / "deliveries")
        old = self._root / "ended-items.json"
        found = read_json(old)
        if isinstance(found, list) and ended.add(
            *(str(i) for i in found if str(i) not in ended)
        ):
            _aside(old, folder / old.name)
        old = self._root / "ready-answers.json"
        found = read_json(old)
        for ident, text in found.items() if isinstance(found, dict) else ():
            if ident not in ended and ready.get(ident) is None:
                ready.save(Delivery(ident, None, str(text), item=ident))
        # The older program finished what this one left.
        for ident in [d.id for d in ready.all() if d.item and d.item in ended]:
            ready.remove(ident)
        if old.exists() and ready.safe:
            _aside(old, folder / old.name)

    def give_back(self) -> list[Path]:
        """Write the files of the older program from the present state, and return
        them. Raise ``StoreError`` while a process uses the session ``main`` or the
        inbox ``default``."""
        session = self.existing(MAIN)
        try:
            inbox = self.inbox(DEFAULT_INBOX)
            try:
                return self._give_back(session.folder, inbox)
            finally:
                inbox.close()
        finally:
            session.close()

    def _give_back(self, folder: Path, inbox: InboxFiles) -> list[Path]:
        ready, arrived = {}, []
        for result in Deliveries(self._root / "deliveries").all():
            if not result.item:
                continue
            if result.state == DELIVERED or result.place == NOWHERE:
                arrived.append(result.item)
            elif (result.place or "operator").partition(":")[0] in OLD_PLACES:
                ready[result.item] = result.text
        # The end of an item comes first: its answer must not go out again.
        inbox.ended.add(*(i for i in arrived if i not in inbox.ended))
        files = {
            "ended-items.json": json.dumps(inbox.ended.all()).encode(),
            "ready-answers.json": json.dumps(ready).encode(),
        }
        for old, new in OLD_SESSION.items():
            with contextlib.suppress(FileNotFoundError):
                files[old] = (folder / new).read_bytes()
        chat = "threads/chat.json"
        if chat in files:
            files[chat] = _with_end(files[chat])
        _make(self._root / "threads")
        for name, data in files.items():
            write_file(self._root / name, data)
        return [self._root / name for name in files]

    @staticmethod
    def _adopt(moves: Mapping[Path, Path]) -> None:
        """Move the files of the older program. Each move is one rename, so after a
        stop at any place the next start does the rest. When the new file is there
        too, the older program ran again in between: the newer file counts, and the
        other one stays beside it."""
        for old, new in moves.items():
            if not old.exists():
                continue
            if new.exists():
                if _same(old, new):
                    # The way back wrote it, and the older program did no work.
                    old.unlink()
                    continue
                if not _newer(old, new):
                    _aside(old, new)
                    continue
                _aside(new, new)
            old.replace(new)
            log.info("moved %s to %s", old, new)

    # ------------------------------------------------------------------- fork

    def _fork(self, fork: Fork, folder: Path, name: str) -> dict[str, Any]:
        """Fill ``folder`` with the history and the turns of another session, which
        can be in use. The files are hard links, so the end of one session never takes
        a file of the other one."""
        old = self.sessions / checked_name(fork.old)
        if not old.is_dir():
            msg = f"there is no session {fork.old}"
            raise StoreError(msg)
        turns = [t for t in turn_folders(old) if _state(t) in WHOLE]
        last, data = _start(old, turns, fork)
        turns = turns[: turns.index(last) + 1] if last else []
        for turn in turns:
            _link(turn, folder / "turns" / turn.parent.name / turn.name)
        linked = {f"{turn.parent.name}/{turn.name}" for turn in turns}
        moved = _moved(data, self.sessions, name, linked)
        write_file(folder / "context.json", moved)
        facts: dict[str, Any] = {
            "forked_from": {"session": fork.old, "turn": last.name if last else None}
        }
        if last is None or not (folder / "turns" / _place(last) / SNAPSHOT).exists():
            # The start of a fork of this fork.
            write_file(folder / BASE, _packed(moved))
            facts["base"] = _number(last) if last else 0
        return facts

    # --------------------------------------------------------------- clean-up

    def tidy(self) -> None:
        """Delete the sessions that nobody used for a long time, and hold the limit of
        the whole store. A failure is no reason to stop the agent."""
        try:
            self._delete_unused()
            Deliveries(self._root / "deliveries").tidy(UNUSED_SECONDS)
            self.room(0)
        except OSError as err:
            log.warning("the clean-up of the sessions stopped: %s", log_cause(err))

    def _unused_inboxes(self) -> None:
        """Delete what the agent knows about the items of an unused inbox. The app does
        not give an item again after this time."""
        for folder in self.inboxes.glob("*"):
            if folder.name == DEFAULT_INBOX or not folder.is_dir():
                continue
            with contextlib.suppress(FileNotFoundError, StoreError):
                times = [p.stat().st_mtime for p in (folder, *folder.glob("*"))]
                if time.time() - max(times) < UNUSED_SECONDS:
                    continue
                lock = Lock.take(folder, folder.name)
                shutil.rmtree(folder, ignore_errors=True)
                lock.free()
                log.info("deleted the unused inbox %s", folder.name)

    def _folders(self) -> Iterator[Path]:
        yield from sorted(p for p in self.sessions.glob("*") if p.is_dir())

    def _delete_unused(self) -> None:
        self._unused_inboxes()
        now = time.time()
        for folder in self._folders():
            hidden = folder.name.startswith(".")
            facts = folder if hidden else folder / "session.json"
            with contextlib.suppress(FileNotFoundError):
                age = now - facts.stat().st_mtime
                limit = HIDDEN_SECONDS if hidden else UNUSED_SECONDS
                if folder.name == MAIN or age < limit:
                    continue
                with contextlib.suppress(StoreError):
                    lock = Lock.take(folder, folder.name)
                    gone = self.sessions / f".gone-{secrets.token_hex(8)}"
                    folder.rename(gone)
                    shutil.rmtree(gone, ignore_errors=True)
                    lock.free()
                    log.info("deleted the unused session %s", folder.name)

    def room(self, size: int) -> bool:
        """True when the store has room for ``size`` more bytes. Old turns make it."""
        with self._looks:
            used, at = self._size or (0, -math.inf)
            if used + size > MAX_STORE or time.monotonic() - at > SIZE_SECONDS:
                try:
                    used, at = self._shrink(size), time.monotonic()
                except OSError as err:
                    log.warning(
                        "cannot measure the store of the sessions: %s", log_cause(err)
                    )
            fits = used + size <= MAX_STORE
            self._size = used + size if fits else used, at
            return fits

    def _shrink(self, more: int = 0) -> int:
        """Delete the oldest files of the turns until the store has room for ``more``
        bytes: first the results and the saved histories of all sessions, with the
        texts of the long replies that arrived, then whole turns with their inputs. The
        running turns stay, and the newest turn of ``main``, and each reply that did not
        arrive. Return the size after it."""
        links = _Links()
        links.add(self._root / "deliveries")
        old: list[tuple[float, Path]] = []
        for text in Deliveries(self._root / "deliveries").old_texts():
            with contextlib.suppress(FileNotFoundError):
                old.append((text.stat().st_mtime, text))
        for folder in self._folders():
            turns = turn_folders(folder)
            for turn in turns:
                links.add(turn)
            for turn in _closed(folder, turns):
                if folder.name == MAIN and turn == turns[-1]:
                    continue
                # The time of the folder changes with each file in it.
                with contextlib.suppress(FileNotFoundError):
                    old.append(((turn / "input.json").stat().st_mtime, turn))
        if links.size + more <= MAX_STORE:
            return links.size
        old.sort()
        steps: tuple[Callable[[Path], list[Path]], ...] = (
            lambda turn: (
                [turn / "outputs", turn / SNAPSHOT] if turn.is_dir() else [turn]
            ),
            lambda turn: [turn],
        )
        for step in steps:
            for _, turn in old:
                for path in step(turn):
                    links.delete(path)
                with contextlib.suppress(OSError):
                    # The folder of a month with no more turns.
                    turn.parent.rmdir()
                if links.size + more <= MAX_STORE:
                    log.info("deleted old files of the turns, up to %s", turn.name)
                    return links.size
        return links.size


def _closed(session: Path, turns: list[Path]) -> list[Path]:
    """The turns that do not run. Without its process, no turn runs."""
    if all(_state(turn) for turn in turns):
        return turns
    try:
        Lock.take(session, session.name).free()
    except StoreError:
        return [turn for turn in turns if _state(turn)]
    return turns


class _Links:
    """The size of some files. A file with links in two sessions counts once, and its
    space is free after the last link."""

    def __init__(self) -> None:
        self.size = 0
        self._count: dict[tuple[int, int], int] = {}

    @staticmethod
    def _files(path: Path) -> Iterator[os.stat_result]:
        for file in [path] if path.is_file() else path.rglob("*"):
            with contextlib.suppress(FileNotFoundError):
                facts = file.lstat()
                if not file.is_dir():
                    yield facts

    def add(self, path: Path) -> None:
        for facts in self._files(path):
            key = facts.st_dev, facts.st_ino
            if key not in self._count:
                self.size += facts.st_size
            self._count[key] = self._count.get(key, 0) + 1

    def delete(self, path: Path) -> None:
        for facts in list(self._files(path)):
            key = facts.st_dev, facts.st_ino
            self._count[key] = self._count.get(key, 1) - 1
            if self._count[key] == 0:
                self.size -= facts.st_size
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def _with_end(data: bytes) -> bytes:
    """The history ``data`` for an older program, which does not know a turn that its
    process did not end. It keeps a history that does not parse as ``chat.bad``."""
    try:
        messages = parse(data)
    except BadContextError:
        return data
    if open_turn(messages) is None:
        return data
    return dump([line_of(m) for m in closed(messages)])


def _aside(path: Path, name: Path) -> None:
    """Keep ``path`` as a copy beside ``name``, with the time in its name."""
    now = f"{datetime.now(UTC):%Y%m%dT%H%M%S%f}Z"
    path.replace(name.with_name(f"{name.name}.{now}.old"))


def _same(one: Path, other: Path) -> bool:
    return other.exists() and one.read_bytes() == other.read_bytes()


def _newer(one: Path, other: Path) -> bool:
    return not other.exists() or one.stat().st_mtime > other.stat().st_mtime


def _number(turn: Path) -> int:
    return int(turn.name.partition("-")[0])


def _place(turn: Path) -> Path:
    """The folder of ``turn`` below ``turns``."""
    return Path(turn.parent.name) / turn.name


def _start(old: Path, turns: list[Path], fork: Fork) -> tuple[Path | None, bytes]:
    """The last turn of a fork, with the history after it. ``turns`` are the finished
    ones. The file ``context.json`` can have a part of a turn that still runs."""
    if fork.turn is not None:
        last = _named(turns, fork.turn, fork.old)
        try:
            return last, gzip.decompress((last / SNAPSHOT).read_bytes())
        except FileNotFoundError:
            msg = f"the turn {last.name} has no saved history"
            raise StoreError(msg) from None
    facts = read_json(old / "session.json")
    base = facts.get("base") if isinstance(facts, dict) else None
    first = base if isinstance(base, int) else 0
    for turn in reversed([t for t in turns if _number(t) > first]):
        # The turn of an invocation has no history of the chat.
        with contextlib.suppress(FileNotFoundError):
            return turn, gzip.decompress((turn / SNAPSHOT).read_bytes())
    before = [t for t in turns if _number(t) <= first]
    with contextlib.suppress(FileNotFoundError):
        data = gzip.decompress((old / BASE).read_bytes())
        return before[-1] if before else None, data
    if not (old / "context.json").exists() or History(old).first_turn_runs():
        return None, b"[]"
    msg = f"the session {fork.old} has no finished turn with a saved history"
    raise StoreError(msg)


def _named(turns: list[Path], wanted: str, session: str) -> Path:
    """The finished turn with the number, the ID or the whole name ``wanted``."""
    for turn in turns:
        number, _, ident = turn.name.partition("-")
        same = wanted.isdigit() and int(wanted) == int(number)
        if same or wanted in {turn.name, ident}:
            return turn
    msg = f"the session {session} has no finished turn {wanted}"
    raise StoreError(msg)


def _link(turn: Path, target: Path) -> None:
    """Link each file of ``turn`` below ``target``. The clean-up of another process
    can delete files of an old turn at the same time."""
    _make(target)
    for path in sorted(turn.rglob("*")):
        new = target / path.relative_to(turn)
        with contextlib.suppress(FileNotFoundError):
            if path.is_dir():
                _make(new)
            elif path.is_file() and not path.is_symlink():
                try:
                    os.link(path, new, follow_symlinks=False)
                except FileNotFoundError:
                    raise
                except OSError:
                    # No link: another file system, or too many links.
                    shutil.copyfile(path, new)


def _moved(data: bytes, sessions: Path, name: str, linked: set[str]) -> bytes:
    """The history ``data`` with the paths of the new session ``name``: the old one can
    go. The text of the reasoning stays, because its provider signed it."""
    place = re.escape(str(sessions))
    form = re.compile(place + r"/[^/\s]+/turns/(\d{4}-\d\d/[0-9a-f-]+)")

    def path(match: re.Match[str]) -> str:
        if match[1] not in linked:
            return match[0]
        return f"{sessions}/{name}/turns/{match[1]}"

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return form.sub(path, value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict) and value.get("part_kind") != "thinking":
            return {k: walk(v) for k, v in value.items()}
        return value

    try:
        return json.dumps(walk(json.loads(data)), ensure_ascii=False).encode()
    except ValueError:
        # The first turn tells about a history that does not parse.
        return data
