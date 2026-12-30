"""The sessions of the people who signed in (TASK-267.1).

Terms:

- **Session value**: 256 random bits in the cookie of the browser. The app
  stores only its SHA-256, so a copy of the database opens no session.
- **Session ID**: a random name of the session for the API (TASK-293.14). It tells
  nothing about the session value.
- **Open request**: a request of a session whose handler still runs, for
  example a stream, a WebSocket or a terminal.

The app keeps the sessions in memory, and writes each change to the table
``login_sessions``. So the check of a request needs no database call, and no
``await`` comes between the check and ``hold``.

The end of a session closes the connection of each open request of it. It
also cancels the handlers of the GET requests: a quiet stream does not see
that its connection closed. A handler that changes data runs to its end.

A session ends ``IDLE_SECONDS`` after its last use and ``MAX_SECONDS`` after
the login. A session with an open request is in use.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from aiohttp import web

from hagent_app.common.people import Person, clean_name

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.storage import Database

DAY: Final = 86_400.0
IDLE_SECONDS: Final = 30 * DAY
MAX_SECONDS: Final = 180 * DAY
# The table gets a new ``seen_at`` only when it is this much newer.
SEEN_SECONDS: Final = 3600.0
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(eq=False, slots=True)
class _Open:
    request: web.BaseRequest
    task: asyncio.Task[object] | None


@dataclass(eq=False, slots=True)
class Session:
    key: str
    person: Person
    created_at: float
    seen_at: float
    # The ``seen_at`` of the table.
    stored_at: float
    id: str
    # The browser and the system at the login. ``None``: the app did not keep it yet.
    device: str | None
    open: set[_Open] = field(default_factory=set)

    def expired(self, now: float) -> bool:
        return (
            now >= self.seen_at + IDLE_SECONDS or now >= self.created_at + MAX_SECONDS
        )


def key_of(value: str) -> str:
    """The stored form of a cookie value."""
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


class Sessions:
    """The sessions of the installation."""

    def __init__(self, db: Database, clock: Callable[[], float] = time.time) -> None:
        self._db = db
        self._clock = clock
        self._by_key: dict[str, Session] = {}

    def __len__(self) -> int:
        return len(self._by_key)

    async def load(self) -> None:
        """Read the sessions of the table. An older release makes rows with no ID after
        a rollback: give them one."""

        def read(conn: sqlite3.Connection) -> list[sqlite3.Row]:
            conn.execute(
                "UPDATE login_sessions SET id = lower(hex(randomblob(8)))"
                " WHERE id IS NULL"
            )
            return conn.execute("SELECT * FROM login_sessions").fetchall()

        rows = await self._db.run(read)
        self._by_key = {
            row["token_hash"]: Session(
                row["token_hash"],
                Person(row["user_id"], clean_name(row["name"], row["user_id"])),
                row["created_at"],
                row["seen_at"],
                row["seen_at"],
                row["id"],
                row["device"],
            )
            for row in rows
        }

    async def create(self, person: Person, device: str | None = None) -> str:
        """Start a session. Return the value for the cookie."""
        value = secrets.token_urlsafe(32)
        now = self._clock()
        ident = secrets.token_hex(8)
        session = Session(key_of(value), person, now, now, now, ident, device)
        row = (session.key, person.id, person.name, now, now, ident, device)
        await self._db.run(
            lambda c: c.execute(
                "INSERT INTO login_sessions"
                " (token_hash, user_id, name, created_at, seen_at, id, device)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                row,
            )
        )
        self._by_key[session.key] = session
        return value

    def find(self, value: str) -> Session | None:
        """The live session of a cookie value."""
        session = self._by_key.get(key_of(value))
        if session is None or session.expired(self._clock()):
            return None
        return session

    def live(self) -> list[Session]:
        """Each live session, the last login first. A session with an open request is
        in use now."""
        now = self._clock()
        found = [s for s in self._by_key.values() if not s.expired(now)]
        for session in found:
            if session.open:
                session.seen_at = now
        return sorted(found, key=lambda s: s.created_at, reverse=True)

    def person(self, key: str) -> Person | None:
        """The person of a stored session, or ``None`` when it ended."""
        session = self._by_key.get(key)
        if session is None or session.expired(self._clock()):
            return None
        return session.person

    def people(self) -> list[Person]:
        """Each person with a live session, once, sorted by name. The newest
        session gives the name."""
        now = self._clock()
        live = [s for s in self._by_key.values() if not s.expired(now)]
        live.sort(key=lambda s: s.created_at)
        found = {s.person.id: s.person for s in live}
        return sorted(found.values(), key=lambda p: (p.name.casefold(), p.id))

    @contextmanager
    def hold(self, session: Session, request: web.BaseRequest) -> Iterator[None]:
        """Count ``request`` as an open request of the session. Call it with no
        ``await`` after ``find``."""
        safe = request.method in _SAFE_METHODS
        entry = _Open(request, asyncio.current_task() if safe else None)
        session.seen_at = self._clock()
        session.open.add(entry)
        try:
            yield
        finally:
            session.open.discard(entry)

    async def end(
        self, sessions: Iterable[Session], keep: web.BaseRequest | None = None
    ) -> None:
        """End the sessions and their open requests, but not the request
        ``keep``. The sessions are gone at once, also when the write fails."""
        ended = list(sessions)
        for session in ended:
            self._by_key.pop(session.key, None)
            for entry in list(session.open):
                if entry.request is not keep:
                    _close(entry)
        keys = [(session.key,) for session in ended]
        if keys:
            await self._db.run(
                lambda c: c.executemany(
                    "DELETE FROM login_sessions WHERE token_hash = ?", keys
                )
            )

    def now(self) -> float:
        return self._clock()

    async def match_users(self, names: Mapping[str, str], asked_at: float) -> int:
        """Compare the sessions with the active users of HA (name by ID). End
        the sessions of each other user. A session that started after
        ``asked_at`` is newer than the list, so it stays. Return the number of
        the ended sessions."""
        gone = []
        renamed = []
        for session in self._by_key.values():
            found = names.get(session.person.id)
            name = None if found is None else clean_name(found, session.person.id)
            if name is None:
                if session.created_at < asked_at:
                    gone.append(session)
            elif name != session.person.name:
                session.person = Person(session.person.id, name)
                renamed.append((name, session.key))
        await self.end(gone)
        if renamed:
            await self._db.run(
                lambda c: c.executemany(
                    "UPDATE login_sessions SET name = ? WHERE token_hash = ?", renamed
                )
            )
        return len(gone)

    async def sweep(self) -> None:
        """End the sessions that are too old. Store the last use of the
        others."""
        now = self._clock()
        for session in self._by_key.values():
            if session.open and not session.expired(now):
                session.seen_at = now
        await self.end([s for s in self._by_key.values() if s.expired(now)])
        await self.store_seen(SEEN_SECONDS)

    async def store_seen(self, older: float = 0.0) -> None:
        """Write each ``seen_at`` that is more than ``older`` seconds newer
        than the table."""
        changed = [s for s in self._by_key.values() if s.seen_at - s.stored_at > older]
        rows = [(s.seen_at, s.key) for s in changed]
        if not rows:
            return
        await self._db.run(lambda c: _write_seen(c, rows))
        for session, (seen_at, _key) in zip(changed, rows, strict=True):
            session.stored_at = seen_at


def _write_seen(conn: sqlite3.Connection, rows: list[tuple[float, str]]) -> None:
    conn.executemany("UPDATE login_sessions SET seen_at = ? WHERE token_hash = ?", rows)


def _close(entry: _Open) -> None:
    transport = entry.request.transport
    if transport is not None:
        transport.abort()
    if entry.task is not None:
        entry.task.cancel()
