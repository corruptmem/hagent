"""Do the app, the database and the export belong together (TASK-293.20)?

The export reads the database in the data folder, and asks the app on the control
socket for the rest. Two installs on one host can have the same agents, for example
after a restore. So the export names its database in each request, and the app
refuses the name of another one. The name has two parts:

- the device and the inode of the database file: two copies of one install have the
  same installation ID, and never the same file;
- the installation ID.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hagent_app.storage import Database

REFUSED = (
    "the app on the control socket uses another data folder than the export."
    " Set HAGENT_DATA_DIR and HAGENT_CONTROL_SOCKET of the same app"
)
_QUERY = "SELECT value FROM app_info WHERE key = 'installation_id'"


@dataclass(frozen=True, slots=True)
class Identity:
    device: int
    inode: int
    installation: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _installation(conn: sqlite3.Connection) -> str:
    row = conn.execute(_QUERY).fetchone()
    return "" if row is None else str(row[0])


def read_identity(database: Path, content: Path | None = None) -> Identity:
    """The identity of the file ``database``. The installation ID comes from its copy
    ``content`` when there is one. Raise ``OSError`` or ``sqlite3.Error``."""
    found = database.stat()
    conn = sqlite3.connect(content or database)
    try:
        return Identity(found.st_dev, found.st_ino, _installation(conn))
    finally:
        conn.close()


async def refusal(db: Database, claim: Any) -> str | None:
    """Why the running app refuses a request with this ``claim``, or ``None``."""
    if db.file is None:
        return REFUSED
    own = Identity(*db.file, await db.run(_installation))
    return None if own.installation and claim == own.to_json() else REFUSED
