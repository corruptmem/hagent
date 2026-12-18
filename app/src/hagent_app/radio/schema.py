"""The schema of the radio store file (TASK-254.2).

The radio store is a separate SQLite file, not a part of the app database.
The app database has one worker thread that every agent uses, and the radio
records arrive at about 500 a second. So the store has its own file, its
own writer thread and its own schema setup. ``PRAGMA user_version`` holds
the schema version of the file. The app migrations do not apply to it.

Terms:

- **Seq**: the store number of one raw record. It grows by one for each
  record in the order of the writes. A reader resumes after a seq.
- **Minute row**: the aggregate of one scanner and one device in one
  minute: the sum, count, minimum and maximum of the RSSI, and the last
  payload.
- **Payload**: the advert content of a record without the RSSI and the
  time. The store keeps each distinct payload once (by a hash).
- **Mark**: the first seq of one write and its time. A reader finds the
  seq for a time through the marks.

Layout choices (TASK-254.2):

- The raw table has only its seq as a key, and no other index. Each index
  by device would touch one page for each active device at each write.
  A raw read by device or scanner reads the seq range of its time range
  (through the marks) and filters it.
- The minute rows are clustered by device and minute, so that the history
  of one device over the long window is one range of the table. The index
  on scanner and minute serves the history of one scanner and the
  retention. The writer writes the minute rows once each minute.
- **Session**: one run of the store, from its start to its stop. The time
  between two sessions is a gap: the store got no records then.
- **Gap row**: a time inside a session when the store lost records: the
  link was down (``link_down``), the write buffer was full (``dropped``)
  or a write failed (``write_failed``). A gap row with no end is open.
- The device and payload IDs use ``AUTOINCREMENT``: SQLite never gives
  the ID of a deleted row again, so a stale ID can never point to a new
  device or payload.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1
WAL_LIMIT_BYTES = 64 * 1024 * 1024

# auto_vacuum works only when the file has no table yet: set it first.
_PRAGMAS_CREATE = ("PRAGMA auto_vacuum = INCREMENTAL",)

_SCHEMA = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE scanners (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    name TEXT,
    device_id TEXT,
    area_id TEXT,
    connectable INTEGER NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    address TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    identity_id TEXT,
    identity_name TEXT,
    name TEXT,
    manufacturers TEXT NOT NULL DEFAULT ''
);
CREATE INDEX devices_last_seen ON devices (last_seen);
CREATE INDEX devices_identity ON devices (identity_id, last_seen)
    WHERE identity_id IS NOT NULL;
CREATE TABLE pairs (
    device INTEGER NOT NULL,
    scanner INTEGER NOT NULL,
    last_seen REAL NOT NULL,
    rssi INTEGER NOT NULL,
    PRIMARY KEY (device, scanner)
) WITHOUT ROWID;
CREATE TABLE payloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash INTEGER NOT NULL UNIQUE,
    last_used REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX payloads_last_used ON payloads (last_used);
CREATE TABLE raw (
    seq INTEGER PRIMARY KEY,
    t REAL NOT NULL,
    scanner INTEGER NOT NULL,
    device INTEGER NOT NULL,
    rssi INTEGER NOT NULL,
    payload INTEGER
);
CREATE TABLE minutes (
    scanner INTEGER NOT NULL,
    minute INTEGER NOT NULL,
    device INTEGER NOT NULL,
    rssi_sum INTEGER NOT NULL,
    n INTEGER NOT NULL,
    rssi_min INTEGER NOT NULL,
    rssi_max INTEGER NOT NULL,
    payload INTEGER,
    PRIMARY KEY (device, minute, scanner)
) WITHOUT ROWID;
CREATE INDEX minutes_scanner ON minutes (scanner, minute);
CREATE TABLE marks (
    at REAL PRIMARY KEY,
    seq INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY,
    started_at REAL NOT NULL,
    last_write_at REAL,
    stopped_at REAL
);
CREATE TABLE gaps (
    id INTEGER PRIMARY KEY,
    started_at REAL NOT NULL,
    ended_at REAL,
    reason TEXT NOT NULL
);
"""


class RadioSchemaError(Exception):
    """The store file has a schema that this app does not know."""


def connect(
    path: Path, *, cache_kib: int, read_only: bool = False
) -> sqlite3.Connection:
    """Open a connection to the store file.

    ``cache_kib`` bounds the page cache of the connection: it counts toward
    the memory cap. Memory maps stay off, so the page cache is the only
    large buffer.
    """
    if read_only:
        conn = sqlite3.connect(
            f"file:{path}?mode=ro", uri=True, autocommit=True, check_same_thread=False
        )
        conn.execute("PRAGMA query_only = ON")
    else:
        conn = sqlite3.connect(path, autocommit=True, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute(f"PRAGMA cache_size = -{max(64, int(cache_kib))}")
    conn.execute("PRAGMA mmap_size = 0")
    conn.execute("PRAGMA temp_store = FILE")
    return conn


def open_writer(path: Path, *, cache_kib: int) -> sqlite3.Connection:
    """Open the write connection. Create or check the schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path, cache_kib=cache_kib)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        for pragma in _PRAGMAS_CREATE:
            conn.execute(pragma)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            conn.close()
            raise
    elif version != SCHEMA_VERSION:
        conn.close()
        msg = (
            f"radio store {path} has schema {version}, this app knows {SCHEMA_VERSION}"
        )
        raise RadioSchemaError(msg)
    conn.execute("PRAGMA journal_mode = WAL")
    # NORMAL: a power cut can lose the last writes, never the file.
    conn.execute("PRAGMA synchronous = NORMAL")
    # The WAL file goes back to this size after each checkpoint. The disk
    # cap does not count the WAL file: this limit bounds it.
    conn.execute(f"PRAGMA journal_size_limit = {WAL_LIMIT_BYTES}")
    return conn
