"""The invocation records of code agents (table ``code_invocations``).

Design-code-first 14: each code invocation has a record with the kind, the
mode, the commit SHA and the dirty flag of the run tree, the times, the CPU
time, the output (cut at the limit), the checked result, and the failure
with its fingerprint. The row of ``invocations`` keeps the router outcome.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from hagent_app import json_text

type Status = Literal["ok", "invalid", "failed"]
# ``outputs`` goes with the status ``ok``: the result was valid, but the app
# could not set its outputs. ``missing_output`` goes with the status ``ok``
# too: the invocation did not write a required output (TASK-108). TASK-126
# removed that check; old records keep the value.
type Failure = Literal[
    "exception",
    "limit",
    "invalid_result",
    "start",
    "cancelled",
    "outputs",
    "missing_output",
    # The handler failed while the HA state data was not current, or in the
    # grace time after (TASK-136): an HA outage, not an agent error.
    "ha_unavailable",
]


@dataclass(slots=True)
class CodeRecord:
    """One row of ``code_invocations``."""

    invocation_id: str
    agent_id: str
    kind: str
    mode: str
    started_at: str
    ended_at: str
    wall_ms: float
    status: Status
    commit_sha: str | None = None
    dirty: bool | None = None
    build: str | None = None
    worker_id: str | None = None
    cpu_ms: float | None = None
    failure: Failure | None = None
    limit_name: str | None = None
    fingerprint: str | None = None
    error: str | None = None
    validation_errors: list[dict[str, Any]] | None = None
    result: Any = None
    outputs: dict[str, Any] | None = None
    attention: str | None = None
    log: Any = None
    # The warnings that the code logged (TASK-82.4): one item for each
    # source and place, with a count and the newest text.
    warnings: list[dict[str, Any]] | None = None
    stdout: str = ""
    stderr: str = ""
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    output_cut: bool = False

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "invocation_id": self.invocation_id,
            "agent_id": self.agent_id,
            "kind": self.kind,
            "mode": self.mode,
            "commit": {"sha": self.commit_sha, "dirty": self.dirty},
            "build": self.build,
            "worker_id": self.worker_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "wall_ms": self.wall_ms,
            "cpu_ms": self.cpu_ms,
            "status": self.status,
            "failure": self.failure,
            "limit": self.limit_name,
            "fingerprint": self.fingerprint,
            "error": self.error,
            "validation_errors": self.validation_errors,
            "result": self.result,
            "outputs": self.outputs,
            "attention": self.attention,
            "log": self.log,
            "warnings": self.warnings,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stdout_bytes": self.stdout_bytes,
            "stderr_bytes": self.stderr_bytes,
            "output_cut": self.output_cut,
        }


_COLUMNS = (
    "invocation_id",
    "agent_id",
    "kind",
    "mode",
    "commit_sha",
    "dirty",
    "build",
    "worker_id",
    "started_at",
    "ended_at",
    "wall_ms",
    "cpu_ms",
    "status",
    "failure",
    "limit_name",
    "fingerprint",
    "error",
    "validation_errors",
    "result",
    "outputs",
    "attention",
    "log",
    "warnings",
    "stdout",
    "stderr",
    "stdout_bytes",
    "stderr_bytes",
    "output_cut",
)
_JSON = frozenset({"validation_errors", "result", "outputs", "log", "warnings"})


def _encode(name: str, value: Any) -> Any:
    if name in _JSON:
        return None if value is None else json_text.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return int(value)
    return value


def insert(conn: sqlite3.Connection, record: CodeRecord) -> None:
    """Store one record. A second record of the same invocation replaces it."""
    values = [_encode(name, getattr(record, name)) for name in _COLUMNS]
    conn.execute(
        f"INSERT OR REPLACE INTO code_invocations ({', '.join(_COLUMNS)}) "  # noqa: S608 - fixed names
        f"VALUES ({', '.join('?' for _ in _COLUMNS)})",
        values,
    )


def _decode(row: sqlite3.Row | tuple[Any, ...]) -> CodeRecord:
    data = dict(zip(_COLUMNS, row, strict=True))
    for name in _JSON:
        if data[name] is not None:
            data[name] = json.loads(data[name])
    data["dirty"] = None if data["dirty"] is None else bool(data["dirty"])
    data["output_cut"] = bool(data["output_cut"])
    return CodeRecord(**data)


def get(conn: sqlite3.Connection, invocation_id: str) -> CodeRecord | None:
    """The record of one invocation, or ``None``."""
    row = conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM code_invocations "  # noqa: S608 - fixed names
        "WHERE invocation_id = ?",
        (invocation_id,),
    ).fetchone()
    return None if row is None else _decode(row)


def list_for(
    conn: sqlite3.Connection, agent_id: str, limit: int = 100
) -> list[CodeRecord]:
    """The newest records of one agent, newest first."""
    rows = conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM code_invocations "  # noqa: S608 - fixed names
        "WHERE agent_id = ? ORDER BY started_at DESC, rowid DESC LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    return [_decode(r) for r in rows]


def insert_event(
    conn: sqlite3.Connection,
    agent_id: str,
    kind: str,
    path: str | None,
    detail: dict[str, Any],
) -> None:
    """Store one repository event (table ``code_repo_events``), for example
    ``import_failed`` after a reload whose import failed."""
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            agent_id,
            kind,
            path,
            json.dumps(detail, ensure_ascii=False),
            datetime.now(UTC).isoformat(),
        ),
    )


def recent_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with code invocations, the most recently invoked first."""
    rows = conn.execute(
        "SELECT agent_id, MAX(started_at) AS last FROM code_invocations "
        "GROUP BY agent_id ORDER BY last DESC"
    ).fetchall()
    return [r[0] for r in rows]
