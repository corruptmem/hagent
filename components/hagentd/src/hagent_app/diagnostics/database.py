"""The size of the database (TASK-219, ``docs/api.md`` "Diagnostics").

Terms:

- **File size**: the size of the database file on the disk.
- **WAL size**: the size of the write-ahead log file (``<file>-wal``).
  SQLite writes each change to it first, and copies it into the file at a
  checkpoint.
- **Free size**: the pages of the file that hold no data. A delete frees
  pages; SQLite uses them again for new rows, but the file does not get
  smaller without a ``VACUUM``.
- **Used size**: the file size less the free size. The repair issue of a
  large database compares the used size with the setting
  ``database_warning_mb``, so the issue clears after a prune, also when the
  file keeps its size.

The read is cheap: three ``PRAGMA`` values from the file header and two
``stat`` calls. It reads no table.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

MIB = 1024 * 1024


def database_size(conn: sqlite3.Connection) -> dict[str, Any]:
    """The size of the main database of ``conn``, in bytes. ``file_bytes``
    and ``wal_bytes`` are ``None`` for a database in memory."""
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    pages = int(conn.execute("PRAGMA page_count").fetchone()[0])
    free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    path = ""
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            path = str(row[2] or "")
    file_bytes: int | None = None
    wal_bytes: int | None = None
    if path:
        file_bytes = _size(Path(path))
        wal_bytes = _size(Path(f"{path}-wal")) or 0
    return {
        "file_bytes": file_bytes,
        "wal_bytes": wal_bytes,
        "used_bytes": (pages - free) * page_size,
        "free_bytes": free * page_size,
        "page_size": page_size,
    }


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def database_state(size: dict[str, Any] | None, threshold_mb: int) -> dict[str, Any]:
    """The ``database`` object of the link (revision 13): ``large`` is true
    while the used size is above the threshold. 0 turns the warning off.
    ``large`` is ``None`` before the first read."""
    if size is None:
        return {"large": None, "used_mb": None, "file_mb": None, "threshold_mb": None}
    used_mb = round(int(size["used_bytes"]) / MIB, 1)
    file_bytes = size.get("file_bytes")
    file_mb = None if file_bytes is None else round(int(file_bytes) / MIB, 1)
    return {
        "large": threshold_mb > 0 and used_mb > threshold_mb,
        "used_mb": used_mb,
        "file_mb": file_mb,
        "threshold_mb": threshold_mb,
    }
