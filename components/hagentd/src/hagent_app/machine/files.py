"""The attachments of machine chats (design-machine section 5.7.8).

An operator message and an agent message can carry files. The app stores
the content in its data folder (``machine-files/<agent ID>/<file ID>``)
and the reference in ``machine_files``. A message lists its files by ID.

Terms:

- **Unused file**: a file that no message lists yet
  (``machine_files.message_id`` is NULL). Only an unused file of the right
  origin can go on a message. The upkeep deletes an unused file after 24
  hours.
- **Reservation**: the bytes that a running upload may write. An upload
  reserves its room in small steps before it writes. The rows and the
  reservations together never pass a limit, also with many uploads at the
  same time.

``Files`` is the only code that deletes file content. ``prune`` deletes the
rows that no message needs, with their content. The pipeline retention
deletes the rows of a deleted agent, and ``prune`` then finds the content
with no row. So a deleted agent keeps its content while it has its rows.

Each method takes the agent ID of the channel or of the route, so a file
of another agent is ``not_found``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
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

from hagent_app.json_media import image_size
from hagent_app.machine.inbox import iso, item_for_agent
from hagent_app.machine.messages import file_json
from hagent_app.outputs import images
from hagent_app.storage.database import Database, transaction
from hagent_app.storage.retention import record_run

_LOG = logging.getLogger(__name__)

MAX_NAME = 255
UNUSED_FOR = timedelta(hours=24)
_CONTENT_TYPE = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,127}/[A-Za-z0-9!#$&^_.+-]{1,127}")
_FILE_ID = re.compile(r"file-([0-9a-f]{32})")
_CHUNK = 64 * 1024
# The room that an upload reserves at a time.
_RESERVE_STEP = 1024 * 1024
_CONTENT_NAME = re.compile(r"[0-9a-f]{32}")
DEFAULT_TYPE = "application/octet-stream"
# The types that the UI shows as a picture (section 5.7.8). Never SVG or HTML.
PICTURE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# A browser needs 4 bytes of memory for each pixel, also when the file is small.
MAX_PIXELS = 50_000_000
# The part of a file that the app reads for the type and the size of a picture.
_HEAD = 1024 * 1024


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


def stored_type(path: Path, given: str) -> str:
    """The type of a written file. Only its content makes it a picture, never the
    word of the uploader."""
    with path.open("rb") as file:
        head = file.read(_HEAD)
    picture = images.content_type(head)
    size = image_size(head, picture) if picture else None
    if picture and size and size[0] * size[1] <= MAX_PIXELS:
        return picture
    return DEFAULT_TYPE if given in PICTURE_TYPES else given


def parse_file_id(value: str) -> str | None:
    found = _FILE_ID.fullmatch(value)
    return None if found is None else found[1]


@dataclass(frozen=True, slots=True)
class Stored:
    """One stored file: its reference row and its path."""

    ref: dict[str, Any]
    path: Path


def _copy_with(conn: sqlite3.Connection, agent_id: str, ident: str) -> str | None:
    """The ID of the oldest item that repeats a message with this file."""
    rows = conn.execute(
        "SELECT id, data FROM machine_inbox WHERE agent_id = ?"
        " AND resent_from IS NOT NULL ORDER BY id",
        (agent_id,),
    )
    for row in rows:
        listed = json.loads(row["data"]).get("attachments") or []
        if any(
            (a.get("id") if isinstance(a, dict) else a) == f"file-{ident}"
            for a in listed
        ):
            return f"inbox-{row['id']}"
    return None


class Files:
    """The file store of the machine chats."""

    def __init__(self, db: Database, root: Path, limits: Limits | None = None) -> None:
        self._db = db
        self._root = root
        self.limits = limits or Limits()
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._uploads: dict[str, deque[float]] = {}
        # The reserved bytes of each running upload, by agent ID and file
        # ID. The entry goes after the row is in the database.
        self._writing: dict[tuple[str, str], int] = {}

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
        ident = uuid.uuid4().hex
        key = (agent_id, ident)
        self._writing[key] = 0
        path = self._path(agent_id, ident)
        try:
            try:
                size, digest = await self._write(key, path, chunks)
                kind = await asyncio.to_thread(stored_type, path, kind)
                return await self._insert(key, origin, clean, kind, size, digest)
            except Exception:
                await asyncio.to_thread(path.unlink, missing_ok=True)
                raise
            # A cancelled upload can leave content: ``prune`` deletes it.
        finally:
            del self._writing[key]

    async def _write(
        self, key: tuple[str, str], path: Path, chunks: AsyncIterator[bytes]
    ) -> tuple[int, str]:
        """Write the content. Return its size and its SHA-256."""
        await self._reserve(key)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        handle = await asyncio.to_thread(lambda: path.open("wb"))
        try:
            async for chunk in chunks:
                size += len(chunk)
                while size > self._writing[key]:
                    await self._reserve(key)
                digest.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
        finally:
            await asyncio.to_thread(handle.close)
        return size, digest.hexdigest()

    async def _reserve(self, key: tuple[str, str]) -> None:
        """Reserve the next step of room for an upload. Raise ``FileError``
        ``too_large`` with no room.

        The rows come from the database at each step. An upload that ends
        keeps its reservation until its row is in. So each stored byte is in
        the rows or in the reservations."""
        agent_id = key[0]
        agent_used, all_used = await self._db.run(lambda c: _used(c, agent_id))
        # No await from here: the check and the reservation are one step.
        agent_used += sum(n for (a, _), n in self._writing.items() if a == agent_id)
        all_used += sum(self._writing.values())
        limits = self.limits
        own = limits.file_bytes - self._writing[key]
        if own <= 0:
            msg = "the file is too large"
            raise FileError("too_large", msg)
        room = min(limits.agent_bytes - agent_used, limits.install_bytes - all_used)
        if room <= 0:
            msg = "the stored files are at their limit"
            raise FileError("too_large", msg)
        self._writing[key] += min(_RESERVE_STEP, own, room)

    async def _insert(  # noqa: PLR0913, PLR0917 - one value for each column
        self,
        key: tuple[str, str],
        origin: str,
        name: str,
        kind: str,
        size: int,
        digest: str,
    ) -> dict[str, Any]:
        """Add the row of a written file."""
        agent_id, ident = key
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
                        name,
                        size,
                        kind,
                        digest,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM machine_files WHERE id = ?", (ident,)
                ).fetchone()
                return file_json(row)

        return await self._db.run(run)

    async def get(
        self,
        agent_id: str,
        file_ref: str,
        *,
        item: str | None = None,
        for_agent: bool = False,
    ) -> Stored:
        """A file of the agent. With ``item``, only a file that this inbox
        item lists. ``for_agent`` is for a call of the agent: a file of the
        operator exists only when the agent got the item of its message.
        Raise ``FileError`` ``not_found``."""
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
                found = item_for_agent(conn, agent_id, item)
                listed = [] if found is None else found.data.get("attachments") or []
                ids = {a.get("id") if isinstance(a, dict) else a for a in listed}
                if file_ref not in ids:
                    return None
            if (
                for_agent
                and row["origin"] == "operator"
                and item_for_agent(conn, agent_id, row["message_id"]) is None
            ):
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
        """Delete the unused files older than ``UNUSED_FOR``, the files
        whose message is gone, and the content with no row. A file of a message
        that the operator sent again goes to the copy (TASK-293.7). Return the
        count."""
        before = iso(self.now() - UNUSED_FOR)

        def run(conn: sqlite3.Connection) -> list[tuple[str, str]]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT id, agent_id FROM machine_files WHERE"
                    " (message_id IS NULL AND created_at <= ?)"
                    " OR (message_id LIKE 'post-%' AND NOT EXISTS (SELECT 1"
                    " FROM machine_messages m WHERE 'post-' || m.id = message_id))"
                    " OR (message_id LIKE 'inbox-%' AND NOT EXISTS (SELECT 1"
                    " FROM machine_inbox i WHERE 'inbox-' || i.id = message_id))",
                    (before,),
                ).fetchall()
                gone = []
                for ident, agent_id in rows:
                    copy = _copy_with(conn, agent_id, ident)
                    if copy is not None:
                        conn.execute(
                            "UPDATE machine_files SET message_id = ? WHERE id = ?",
                            (copy, ident),
                        )
                        continue
                    conn.execute("DELETE FROM machine_files WHERE id = ?", (ident,))
                    gone.append((agent_id, ident))
                return gone

        gone = await self._db.run(run)
        for agent_id, ident in gone:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(os.unlink, self._path(agent_id, ident))
        orphans = await self._sweep()
        await record_run(
            self._db, "files", {"machine_files": len(gone), "orphan_files": orphans}
        )
        return len(gone) + orphans

    async def _sweep(self) -> int:
        """Delete the content with no row: the rows of a deleted agent went,
        or the app stopped between the content and the row."""
        stored = await asyncio.to_thread(self._contents)
        # The order matters. An upload is in ``_writing`` before its content
        # exists and until its row is in. So content that is not in
        # ``_writing`` here has its row in the read below, or never gets one.
        writing = set(self._writing)
        rows = await self._db.run(
            lambda c: {
                (str(r[0]), str(r[1]))
                for r in c.execute("SELECT agent_id, id FROM machine_files")
            }
        )
        orphans = [key for key in stored if key not in writing and key not in rows]
        for agent_id, ident in orphans:
            path = self._path(agent_id, ident)
            with contextlib.suppress(OSError):
                await asyncio.to_thread(path.unlink)
        return len(orphans)

    def _contents(self) -> list[tuple[str, str]]:
        """The agent ID and the file ID of each content on the disk."""
        if not self._root.is_dir():
            return []
        return [
            (folder.name, path.name)
            for folder in self._root.iterdir()
            if folder.is_dir()
            for path in folder.iterdir()
            if _CONTENT_NAME.fullmatch(path.name)
        ]


def _used(conn: sqlite3.Connection, agent_id: str) -> tuple[int, int]:
    agent = conn.execute(
        "SELECT COALESCE(SUM(size), 0) FROM machine_files WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()[0]
    total = conn.execute("SELECT COALESCE(SUM(size), 0) FROM machine_files").fetchone()[
        0
    ]
    return int(agent), int(total)
