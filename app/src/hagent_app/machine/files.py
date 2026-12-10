"""The attachments of machine chats (design-machine section 5.7.8).

An operator message and an agent message can carry files. The app stores
the content in its data folder (``machine-files/<agent ID>/<file ID>``)
and the reference in ``machine_files``. A message lists its files by ID.

Terms:

- **Unused file**: a file that no message lists yet
  (``machine_files.message_id`` is NULL). Only an unused file of the right
  origin can go on a message. The upkeep deletes an unused file after 24
  hours.

Each method takes the agent ID of the channel or of the route, so a file
of another agent is ``not_found``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import sqlite3
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hagent_app.machine.inbox import get_item, iso
from hagent_app.machine.messages import file_json
from hagent_app.storage.database import Database, transaction

_LOG = logging.getLogger(__name__)

MAX_NAME = 255
UNUSED_FOR = timedelta(hours=24)
_CONTENT_TYPE = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,127}/[A-Za-z0-9!#$&^_.+-]{1,127}")
_FILE_ID = re.compile(r"file-([0-9a-f]{32})")
_CHUNK = 64 * 1024
DEFAULT_TYPE = "application/octet-stream"
# The types that the UI shows inline (section 5.7.8). Never SVG or HTML.
PREVIEW_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class FileError(Exception):
    """A refused file call, with a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Limits:
    """The limits of section 5.7.8 (``machine`` options)."""

    file_bytes: int = 25 * 1024 * 1024
    agent_bytes: int = 1024**3
    install_bytes: int = 10 * 1024**3
    agent_uploads_per_hour: int = 120


def clean_name(name: Any) -> str:
    """The name without path parts and control characters."""
    if not isinstance(name, str):
        msg = "name must be text"
        raise FileError("bad_request", msg)
    text = name.replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    if not 1 <= len(text) <= MAX_NAME:
        msg = f"the name must have 1 to {MAX_NAME} characters"
        raise FileError("bad_request", msg)
    return text


def clean_type(value: str | None) -> str:
    if not value:
        return DEFAULT_TYPE
    main = value.split(";", 1)[0].strip()
    if not _CONTENT_TYPE.fullmatch(main):
        msg = "the content type must have the form type/subtype"
        raise FileError("bad_request", msg)
    return main.lower()


def parse_file_id(value: str) -> str | None:
    found = _FILE_ID.fullmatch(value)
    return None if found is None else found[1]


@dataclass(frozen=True, slots=True)
class Stored:
    """One stored file: its reference row and its path."""

    ref: dict[str, Any]
    path: Path


class Files:
    """The file store of the machine chats."""

    def __init__(self, db: Database, root: Path, limits: Limits | None = None) -> None:
        self._db = db
        self._root = root
        self.limits = limits or Limits()
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._uploads: dict[str, deque[float]] = {}

    def _path(self, agent_id: str, ident: str) -> Path:
        return self._root / agent_id / ident

    def _count_upload(self, agent_id: str) -> None:
        stamp = self.now().timestamp()
        times = self._uploads.setdefault(agent_id, deque())
        while times and stamp - times[0] >= 3600:  # noqa: PLR2004 - one hour
            times.popleft()
        if len(times) >= self.limits.agent_uploads_per_hour:
            msg = f"{self.limits.agent_uploads_per_hour} uploads in one hour, the limit"
            raise FileError("rate_limited", msg)
        times.append(stamp)

    async def store(
        self,
        agent_id: str,
        origin: str,
        name: Any,
        content_type: str | None,
        chunks: AsyncIterator[bytes],
    ) -> dict[str, Any]:
        """Store one upload. Raise ``FileError``: ``bad_request``,
        ``too_large`` (the file or a total is past its limit; nothing is
        stored) or ``rate_limited`` (agent uploads)."""
        clean = clean_name(name)
        kind = clean_type(content_type)
        if origin == "agent":
            self._count_upload(agent_id)
        agent_used, all_used = await self._db.run(lambda c: _used(c, agent_id))
        limits = self.limits
        room = min(
            limits.file_bytes,
            limits.agent_bytes - agent_used,
            limits.install_bytes - all_used,
        )
        if room <= 0:
            msg = "the stored files are at their limit"
            raise FileError("too_large", msg)
        ident = uuid.uuid4().hex
        path = self._path(agent_id, ident)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("wb") as handle:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > room:
                        msg = (
                            "the file is too large"
                            if room == limits.file_bytes
                            else "the stored files would pass their limit"
                        )
                        raise FileError("too_large", msg)  # noqa: TRY301 - the cleanup below
                    digest.update(chunk)
                    handle.write(chunk)
        except BaseException:
            with contextlib.suppress(OSError):
                path.unlink()
            raise
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO machine_files (id, agent_id, origin, name, size,"
                    " content_type, sha256, message_id, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                    (
                        ident,
                        agent_id,
                        origin,
                        clean,
                        size,
                        kind,
                        digest.hexdigest(),
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM machine_files WHERE id = ?", (ident,)
                ).fetchone()
                return file_json(row)

        return await self._db.run(run)

    async def get(
        self, agent_id: str, file_ref: str, *, item: str | None = None
    ) -> Stored:
        """A file of the agent. With ``item``, only a file that this inbox
        item lists. Without it, only a file on a message (or an unused file
        of the agent). Raise ``FileError`` ``not_found``."""
        ident = parse_file_id(file_ref)
        if ident is None:
            raise FileError("not_found", f"no file {file_ref!r}")

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT * FROM machine_files WHERE id = ? AND agent_id = ?",
                (ident, agent_id),
            ).fetchone()
            if row is None:
                return None
            if item is not None:
                found = get_item(conn, agent_id, item)
                listed = [] if found is None else found.data.get("attachments") or []
                ids = {a.get("id") if isinstance(a, dict) else a for a in listed}
                if file_ref not in ids:
                    return None
            return file_json(row)

        ref = await self._db.run(run)
        if ref is None:
            raise FileError("not_found", f"no file {file_ref!r}")
        path = self._path(agent_id, ident)
        if not await asyncio.to_thread(path.is_file):
            raise FileError("not_found", f"the content of {file_ref} is gone")
        return Stored(ref, path)

    async def prune(self) -> int:
        """Delete the unused files older than ``UNUSED_FOR``, the files of
        deleted agents, and the files whose message is gone."""
        before = iso(self.now() - UNUSED_FOR)

        def run(conn: sqlite3.Connection) -> list[tuple[str, str]]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT id, agent_id FROM machine_files WHERE"
                    " (message_id IS NULL AND created_at <= ?)"
                    " OR agent_id IN (SELECT id FROM agents"
                    " WHERE deleted_at IS NOT NULL)"
                    " OR (message_id LIKE 'post-%' AND NOT EXISTS (SELECT 1"
                    " FROM machine_messages m WHERE 'post-' || m.id = message_id))"
                    " OR (message_id LIKE 'inbox-%' AND NOT EXISTS (SELECT 1"
                    " FROM machine_inbox i WHERE 'inbox-' || i.id = message_id))",
                    (before,),
                ).fetchall()
                for row in rows:
                    conn.execute("DELETE FROM machine_files WHERE id = ?", (row[0],))
                return [(r[1], r[0]) for r in rows]

        gone = await self._db.run(run)
        for agent_id, ident in gone:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(os.unlink, self._path(agent_id, ident))
        return len(gone)


def _used(conn: sqlite3.Connection, agent_id: str) -> tuple[int, int]:
    agent = conn.execute(
        "SELECT COALESCE(SUM(size), 0) FROM machine_files WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()[0]
    total = conn.execute("SELECT COALESCE(SUM(size), 0) FROM machine_files").fetchone()[
        0
    ]
    return int(agent), int(total)
