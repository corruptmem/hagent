"""The records of the changes of the guarded paths (TASK-109): table
``code_guarded_changes``. ``code/guard_service.py`` writes them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hagent_app.storage import Database

MAX_LIST = 200

__all__ = ["MAX_LIST", "guarded_changes"]


async def guarded_changes(
    db: Database, agent_id: str, *, limit: int = MAX_LIST
) -> list[dict[str, Any]]:
    """The records of ``agent_id``, newest first. A change with a flag
    (``reach``, ``core``, ``operator_section``, ``judge``, ``goal``) keeps
    the flags, so the UI shows it first. ``operator_sha``: the hash of the
    operator section after the decision. ``operator_changed``: the hash
    differs from the hash of the record before it (both known)."""

    def select(conn: Any) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT id, path, source, verdict, flags, reason, answers, diff, "
            "turn_id, created_at, applied, operator_sha FROM code_guarded_changes "
            "WHERE agent_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        # The record before each one is the next row (newest first).
        before = [*(r[11] for r in rows[1:]), None]
        return [
            {
                "id": r[0],
                "path": r[1],
                "source": r[2],
                "verdict": r[3],
                "flags": json.loads(r[4]),
                "reason": r[5],
                "answers": json.loads(r[6]),
                "diff": r[7],
                "turn_id": r[8],
                "created_at": r[9],
                "applied": r[10],
                "operator_sha": r[11],
                "operator_changed": r[11] is not None
                and prev is not None
                and r[11] != prev,
            }
            for r, prev in zip(rows, before, strict=True)
        ]

    return list(await db.run(select))
