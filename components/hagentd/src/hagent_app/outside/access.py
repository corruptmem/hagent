"""The programs that a person connected, and their secrets (TASK-274).

Terms:

- **Connected program**: a program outside hagent, for example a coding agent
  on a laptop, that a person gave access.
- **Access**: what one connected program can do: the agents, and the
  permissions ``message``, ``read`` and ``propose``. It names the person who
  gave it.
- **Secret**: 256 random bits that the program sends. The app stores only the
  SHA-256, so a copy of the database gives no access.

An access is not a session. It never gives the rights of the operator, and no
code makes a ``Person`` of a request from it: only the parts in this package
look at it.

The app keeps each access in memory and writes each change to the database. So
a check needs no ``await``, and an end works at once. When a write fails, the next
``sweep`` tries it again, so an ended access does not come back after a restart.

**OAuth.** The access token lives one hour. A refresh token works once and gives
the next pair. Two processes of one program can use the same refresh token at
the same time, so a second use in the first ``GRACE_SECONDS`` also works. A later
one means that somebody copied the token: the app ends the access. A copy that
somebody uses inside this time does not show. The person sees the last use and can
end the access.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from hagent_app.common.people import Person, clean_name
from hagent_app.login.sessions import DAY, key_of
from hagent_app.storage import transaction

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

MESSAGE: Final = "message"
READ: Final = "read"
PROPOSE: Final = "propose"
PERMISSIONS: Final = (MESSAGE, READ, PROPOSE)

ACCESS_SECONDS: Final = 3600.0
# An OAuth access ends after this time with no use, and after this whole time.
IDLE_SECONDS: Final = 30 * DAY
MAX_SECONDS: Final = 180 * DAY
GRACE_SECONDS: Final = 60.0
# The table gets a new ``used_at`` only when it is this much newer.
USED_SECONDS: Final = 3600.0
MAX_ACCESSES: Final = 200
# A runaway limit: a normal program needs one new pair in an hour.
MAX_PAIRS: Final = 60
PAIR_SECONDS: Final = 3600.0

type Kind = Literal["oauth", "token"]
type SecretKind = Literal["access", "refresh", "token"]
# The start of each secret value. It shows a person and a secret scanner what
# the text is.
PREFIX: Final[Mapping[SecretKind, str]] = {
    "access": "hagent_at_",
    "refresh": "hagent_rt_",
    "token": "hagent_pat_",
}


@dataclass(frozen=True, slots=True)
class Access:
    """What one connected program can do. ``origin`` is ``None`` for a token:
    it works at each ``https`` origin of the UI."""

    id: str
    kind: Kind
    person: Person
    program: str
    client_id: str | None
    origin: str | None
    agents: frozenset[str]
    permissions: frozenset[str]
    created_at: float
    expires_at: float | None
    used_at: float | None = None

    def ended(self, now: float) -> bool:
        if self.expires_at is not None and now >= self.expires_at:
            return True
        last = self.created_at if self.used_at is None else self.used_at
        return self.kind == "oauth" and now >= last + IDLE_SECONDS


@dataclass(frozen=True, slots=True)
class Tokens:
    """The answer of the token endpoint."""

    access: Access
    access_token: str
    refresh_token: str


@dataclass(slots=True)
class _Secret:
    access_id: str
    kind: SecretKind
    expires_at: float | None
    used_at: float | None = None


class TooManyError(Exception):
    """The installation has ``MAX_ACCESSES`` connected programs."""


class TooFastError(Exception):
    """An access got ``MAX_PAIRS`` pairs of tokens in ``PAIR_SECONDS``."""


async def _nothing() -> None:
    pass


class Accesses:
    """The connected programs of the installation. ``changed`` runs after each
    change that the UI shows. ``on_less`` runs after an access ended or
    changed, and with each ``sweep``."""

    def __init__(
        self,
        db: Database,
        changed: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = db
        self._changed = changed
        self._clock = clock
        self._by_id: dict[str, Access] = {}
        self._secrets: dict[str, _Secret] = {}
        self._stored_use: dict[str, float] = {}
        # The accesses that ended or changed only in the memory: the write to the
        # table failed, and ``sweep`` tries it again.
        self._ending: set[str] = set()
        self._unsaved: set[str] = set()
        self._pairs: dict[str, deque[float]] = {}
        self.on_less: Callable[[], Awaitable[None]] = _nothing
        # One use of a refresh token at a time.
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._by_id)

    def now(self) -> float:
        return self._clock()

    async def load(self) -> None:
        """Read the tables."""

        def read(conn: sqlite3.Connection) -> tuple[list[Any], list[Any]]:
            return (
                conn.execute("SELECT * FROM outside_access").fetchall(),
                conn.execute("SELECT * FROM outside_tokens").fetchall(),
            )

        rows, secret_rows = await self._db.run(read)
        self._by_id = {row["id"]: _access(row) for row in rows}
        self._stored_use = {
            a.id: a.used_at for a in self._by_id.values() if a.used_at is not None
        }
        self._secrets = {
            row["token_hash"]: _Secret(
                row["access_id"], row["kind"], row["expires_at"], row["used_at"]
            )
            for row in secret_rows
        }

    # ------------------------------------------------------------ the check

    def find(self, value: str, origin: str) -> Access | None:
        """The access of a secret that a program sent to ``origin``. A refresh
        token is no such secret."""
        secret = self._secrets.get(key_of(value))
        now = self._clock()
        if secret is None or secret.kind == "refresh":
            return None
        if secret.expires_at is not None and now >= secret.expires_at:
            return None
        access = self.live(secret.access_id)
        if access is None or access.origin not in {None, origin}:
            return None
        access = replace(access, used_at=now)
        self._by_id[access.id] = access
        return access

    def live(self, access_id: str) -> Access | None:
        """The access as it is now. ``None`` when it ended. A step that waited
        calls it again: a person can change or end the access meanwhile."""
        access = self._by_id.get(access_id)
        if access is None or access.ended(self._clock()):
            return None
        return access

    def all(self) -> list[Access]:
        """Each live access, newest first."""
        now = self._clock()
        found = [a for a in self._by_id.values() if not a.ended(now)]
        return sorted(found, key=lambda a: a.created_at, reverse=True)

    # ------------------------------------------------------------ the changes

    async def connect(  # noqa: PLR0913 - one value for each column
        self,
        person: Person,
        program: str,
        *,
        client_id: str,
        origin: str,
        agents: Collection[str],
        permissions: Collection[str],
    ) -> Tokens:
        """Give a program access with OAuth."""
        now = self._clock()
        access = self._new(
            "oauth", person, program, agents, permissions, now + MAX_SECONDS
        )
        access = replace(access, client_id=client_id, origin=origin)
        async with self._lock:
            return await self._pair(access, new=True)

    async def make_token(
        self,
        person: Person,
        program: str,
        *,
        agents: Collection[str],
        permissions: Collection[str],
        expires_at: float | None,
    ) -> tuple[Access, str]:
        """Make a token for an unattended program. The value is not stored."""
        access = self._new("token", person, program, agents, permissions, expires_at)
        value, key = _value("token")
        await self._store(access, {key: _Secret(access.id, "token", expires_at)}, True)
        self._changed()
        return access, value

    def _new(  # noqa: PLR0913, PLR0917 - one value for each column
        self,
        kind: Kind,
        person: Person,
        program: str,
        agents: Collection[str],
        permissions: Collection[str],
        expires_at: float | None,
    ) -> Access:
        if len(self.all()) >= MAX_ACCESSES:
            msg = f"the installation has {MAX_ACCESSES} connected programs, the limit"
            raise TooManyError(msg)
        return Access(
            id=uuid.uuid4().hex,
            kind=kind,
            person=person,
            program=clean_name(program, "A program"),
            client_id=None,
            origin=None,
            agents=frozenset(agents),
            permissions=frozenset(permissions) & set(PERMISSIONS),
            created_at=self._clock(),
            expires_at=expires_at,
        )

    async def refresh(self, value: str, client_id: str) -> Tokens | None:
        """Use up a refresh token. ``None``: the program must ask again."""
        async with self._lock:
            key = key_of(value)
            secret = self._secrets.get(key)
            now = self._clock()
            if secret is None or secret.kind != "refresh":
                return None
            access = self.live(secret.access_id)
            if access is None or access.client_id != client_id:
                return None
            if secret.used_at is not None and now >= secret.used_at + GRACE_SECONDS:
                _LOG.warning(
                    "a refresh token of the connected program %s came a second "
                    "time: its access ends",
                    access.id,
                )
                await self.end([access.id])
                return None
            self._count(access.id)
            if secret.used_at is None:
                # In the table before the answer: a restart must not make the
                # token new again.
                secret.used_at = now
                await self._db.run(
                    lambda c: c.execute(
                        "UPDATE outside_tokens SET used_at = ? WHERE token_hash = ?",
                        (now, key),
                    )
                )
                access = self.live(access.id)
                if access is None:
                    return None
            access = replace(access, used_at=now)
            self._by_id[access.id] = access
            return await self._pair(access, new=False)

    def _count(self, access_id: str) -> None:
        now = self._clock()
        made = self._pairs.setdefault(access_id, deque())
        while made and made[0] <= now - PAIR_SECONDS:
            made.popleft()
        if len(made) >= MAX_PAIRS:
            raise TooFastError
        made.append(now)

    async def _pair(self, access: Access, *, new: bool) -> Tokens:
        now = self._clock()
        first, first_key = _value("access")
        second, second_key = _value("refresh")
        await self._store(
            access,
            {
                first_key: _Secret(access.id, "access", now + ACCESS_SECONDS),
                second_key: _Secret(access.id, "refresh", access.expires_at),
            },
            new,
        )
        if new:
            self._changed()
        return Tokens(self._by_id.get(access.id, access), first, second)

    async def _store(
        self, access: Access, found: Mapping[str, _Secret], new: bool
    ) -> None:
        def write(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                if new:
                    conn.execute(
                        "INSERT INTO outside_access (id, kind, user_id, user_name,"
                        " program, client_id, origin, agents, permissions,"
                        " created_at, expires_at, used_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        _row(access),
                    )
                elif not conn.execute(
                    "SELECT 1 FROM outside_access WHERE id = ?", (access.id,)
                ).fetchone():
                    # The person ended the access during this call.
                    return
                conn.executemany(
                    "INSERT INTO outside_tokens"
                    " (token_hash, access_id, kind, expires_at) VALUES (?, ?, ?, ?)",
                    [(k, s.access_id, s.kind, s.expires_at) for k, s in found.items()],
                )

        await self._db.run(write)
        if new or access.id in self._by_id:
            self._secrets.update(found)
            if new:
                self._by_id[access.id] = access

    async def change(
        self, access_id: str, agents: Collection[str], permissions: Collection[str]
    ) -> Access | None:
        """Replace the agents and the permissions of an access."""
        access = self.live(access_id)
        if access is None:
            return None
        access = replace(
            access,
            agents=frozenset(agents),
            permissions=frozenset(permissions) & set(PERMISSIONS),
        )
        # Less access works at once, more access too: both are the wish of a
        # person.
        self._by_id[access_id] = access
        self._unsaved.add(access_id)
        await self._save_changes()
        self._changed()
        await self.on_less()
        return access

    async def _save_changes(self) -> None:
        found = {i: a for i in self._unsaved if (a := self._by_id.get(i)) is not None}
        self._unsaved &= set(found)
        if not found:
            return
        rows = [(_list(a.agents), _list(a.permissions), i) for i, a in found.items()]
        await self._db.run(
            lambda c: c.executemany(
                "UPDATE outside_access SET agents = ?, permissions = ? WHERE id = ?",
                rows,
            )
        )
        for ident, saved in found.items():
            now = self._by_id.get(ident)
            if now is None or (now.agents, now.permissions) == (
                saved.agents,
                saved.permissions,
            ):
                self._unsaved.discard(ident)

    async def end(self, access_ids: Iterable[str]) -> int:
        """End accesses. Return the number of the ones that existed. They stop at
        once. When the write to the table fails, the next call for the same ID or
        the next ``sweep`` tries it again."""
        ended = set()
        for ident in access_ids:
            if self._by_id.pop(ident, None) is not None or ident in self._ending:
                ended.add(ident)
        if not ended:
            return 0
        self._ending |= ended
        for key in [k for k, s in self._secrets.items() if s.access_id in ended]:
            del self._secrets[key]
        for access_id in ended:
            self._stored_use.pop(access_id, None)
            self._pairs.pop(access_id, None)
        rows = [(i,) for i in ended]

        def delete(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.executemany("DELETE FROM outside_tokens WHERE access_id = ?", rows)
                conn.executemany("DELETE FROM outside_access WHERE id = ?", rows)

        await self._db.run(delete)
        self._ending -= ended
        self._changed()
        await self.on_less()
        return len(ended)

    async def end_secret(self, value: str) -> bool:
        """End the access of a secret (RFC 7009)."""
        secret = self._secrets.get(key_of(value))
        return secret is not None and await self.end([secret.access_id]) > 0

    # ------------------------------------------------------------ the watch

    async def match_users(self, names: Mapping[str, str], asked_at: float) -> int:
        """End each access of a person who is no active user of HA. ``names``
        gives the name of each active user. See ``Sessions.match_users``."""
        gone = [
            a.id
            for a in self._by_id.values()
            if a.person.id not in names and a.created_at < asked_at
        ]
        renamed = []
        for access in list(self._by_id.values()):
            found = names.get(access.person.id)
            if found is None:
                continue
            name = clean_name(found, access.person.id)
            if name != access.person.name:
                person = Person(access.person.id, name)
                self._by_id[access.id] = replace(access, person=person)
                renamed.append((name, access.id))
        ended = await self.end(gone)
        if renamed:
            await self._db.run(
                lambda c: c.executemany(
                    "UPDATE outside_access SET user_name = ? WHERE id = ?", renamed
                )
            )
        return ended

    async def sweep(self) -> None:
        """End the accesses that are too old, and forget their old secrets."""
        now = self._clock()
        await self.end(
            {a.id for a in self._by_id.values() if a.ended(now)} | self._ending
        )
        await self._save_changes()
        old = [
            k
            for k, s in self._secrets.items()
            if s.expires_at is not None and now >= s.expires_at
        ]
        for key in old:
            del self._secrets[key]
        if old:
            rows = [(k,) for k in old]
            await self._db.run(
                lambda c: c.executemany(
                    "DELETE FROM outside_tokens WHERE token_hash = ?", rows
                )
            )
        await self.store_used(USED_SECONDS)
        await self.on_less()

    async def store_used(self, older: float = 0.0) -> None:
        """Write each ``used_at`` that is more than ``older`` seconds newer
        than the table."""
        rows = [
            (a.used_at, a.id)
            for a in self._by_id.values()
            if a.used_at is not None
            and a.used_at - self._stored_use.get(a.id, 0.0) > older
        ]
        if not rows:
            return
        await self._db.run(
            lambda c: c.executemany(
                "UPDATE outside_access SET used_at = ? WHERE id = ?", rows
            )
        )
        self._stored_use.update({access_id: used for used, access_id in rows})


def _value(kind: SecretKind) -> tuple[str, str]:
    """A new secret value and its stored form."""
    value = PREFIX[kind] + secrets.token_urlsafe(32)
    return value, key_of(value)


def _list(values: Iterable[str]) -> str:
    return json.dumps(sorted(values))


def _row(access: Access) -> tuple[Any, ...]:
    return (
        access.id,
        access.kind,
        access.person.id,
        access.person.name,
        access.program,
        access.client_id,
        access.origin,
        _list(access.agents),
        _list(access.permissions),
        access.created_at,
        access.expires_at,
        access.used_at,
    )


def _access(row: Any) -> Access:
    return Access(
        id=row["id"],
        kind=row["kind"],
        person=Person(row["user_id"], clean_name(row["user_name"], row["user_id"])),
        program=row["program"],
        client_id=row["client_id"],
        origin=row["origin"],
        agents=frozenset(json.loads(row["agents"])),
        permissions=frozenset(json.loads(row["permissions"])) & set(PERMISSIONS),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        used_at=row["used_at"],
    )
