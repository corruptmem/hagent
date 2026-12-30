"""Keep the last completed run of each scheduled database cleanup."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, get_args

if TYPE_CHECKING:
    from hagent_app.storage.database import Database

Job = Literal[
    "agent_retention",
    "record_retention",
    "files",
    "traces",
    "scheduler",
    "proposals",
    "versions",
]


async def record_run(db: Database, job: Job, deleted: Mapping[str, int]) -> None:
    """Replace the previous counts even if this run deleted nothing."""
    values = (job, datetime.now(UTC).isoformat(), json.dumps(dict(deleted)))
    try:
        await db.run(
            lambda c: c.execute(
                "INSERT INTO retention_runs(job, finished_at, deleted) VALUES (?, ?, ?)"
                " ON CONFLICT(job) DO UPDATE SET finished_at=excluded.finished_at,"
                " deleted=excluded.deleted",
                values,
            )
        )
    except sqlite3.Error:
        # Diagnostics must not prevent startup or the next cleanup.
        logging.getLogger(__name__).exception("cannot record the %s cleanup", job)


def last_runs(conn: sqlite3.Connection) -> dict[str, Any]:
    """A missing run differs from a run with no deletions."""
    runs: dict[str, Any] = dict.fromkeys(get_args(Job))
    for job, finished, deleted in conn.execute(
        "SELECT job, finished_at, deleted FROM retention_runs"
    ):
        runs[job] = {"finished_at": finished, "deleted": json.loads(deleted)}
    return runs
