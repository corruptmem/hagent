"""The tables of the wake reasons and the turns of code agents (migration
1450): ``code_wakes``, ``code_turns`` and ``code_fingerprints``, and the
last stale-outputs warning of each agent (``code_stale_outputs``, TASK-126).

Each function takes a connection and runs inside ``Database.run``.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hagent_app import json_text
from hagent_app.code import turn_rows
from hagent_app.code.wakes import PastTurn, Seen, Wake, attention_key

# The most rows of ``code_fingerprints`` for one agent. The rows with a
# repair issue (``blocked_at``) and the rows with an open fix attempt stay;
# the oldest other rows go first.
MAX_FINGERPRINT_ROWS = 200
# The most rows that ``fingerprints`` returns besides the rows with a repair
# issue.
MAX_SHOWN_FINGERPRINTS = 100


@dataclass(slots=True)
class WakeRow:
    """The row of ``code_wakes`` of one agent."""

    wake: Wake
    dirty_since: str | None
    schedule_checked_at: str | None


@dataclass(slots=True)
class FingerprintRow:
    """The row of ``code_fingerprints`` of one fingerprint.

    A row starts at the first delivery of the fingerprint to an issues turn
    (TASK-82.4). ``shown_count`` and ``shown_at`` are the deliveries for the
    backoff. ``failed_attempts`` counts the issues turns that took the
    fingerprint and after which it failed again: the turns that did not fix
    it. ``failed_turn`` is the last turn that ``failed_attempts`` counted,
    so each turn counts once. ``blocked_at`` is set when the app raised
    the HA repair issue for it (the name stays from the old blocks), and
    ``blocked_count`` counts the failures since then.
    """

    agent_id: str
    fingerprint: str
    failed_attempts: int = 0
    attempt_at: str | None = None
    attempt_turn: int | None = None
    adopted_at: str | None = None
    failed_turn: int | None = None
    blocked_at: str | None = None
    blocked_count: int = 0
    last_at: str = ""
    attempt_code: str | None = None
    failed_code: str | None = None
    shown_count: int = 0
    shown_at: str | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "fingerprint": self.fingerprint,
            "failed_attempts": self.failed_attempts,
            "attempt_at": self.attempt_at,
            "attempt_turn": self.attempt_turn,
            "adopted_at": self.adopted_at,
            "blocked_at": self.blocked_at,
            "blocked_count": self.blocked_count,
            "last_at": self.last_at,
            "attempt_code": self.attempt_code,
            "failed_code": self.failed_code,
            "shown_count": self.shown_count,
            "shown_at": self.shown_at,
        }


def _dumps(value: Any) -> str:
    return json_text.dumps(value, ensure_ascii=False)


# ------------------------------------------------------------------ wakes


def load(conn: sqlite3.Connection, agent_id: str) -> WakeRow:
    """The wake row of an agent. An agent with no row has an empty wake."""
    row = conn.execute(
        "SELECT pending, dirty_since, schedule_checked_at FROM code_wakes "
        "WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return WakeRow(Wake(), None, None)
    return WakeRow(Wake.from_data(json.loads(row[0])), row[1], row[2])


def save(conn: sqlite3.Connection, agent_id: str, row: WakeRow, now: str) -> None:
    """Store the wake row of an agent."""
    conn.execute(
        "INSERT INTO code_wakes "
        "(agent_id, pending, dirty_since, schedule_checked_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (agent_id) DO UPDATE SET "
        "pending = excluded.pending, dirty_since = excluded.dirty_since, "
        "schedule_checked_at = excluded.schedule_checked_at, "
        "updated_at = excluded.updated_at",
        (
            agent_id,
            _dumps(row.wake.to_data()),
            row.dirty_since,
            row.schedule_checked_at,
            now,
        ),
    )


@dataclass(slots=True)
class StaleRow:
    """The row of ``code_stale_outputs``: the last stale-outputs warning of
    an agent (TASK-126)."""

    agent_id: str
    fingerprint: str
    keys: list[str]
    reported_at: str
    cleared_at: str | None = None
    recheck_attempt: str | None = None


def get_stale(conn: sqlite3.Connection, agent_id: str) -> StaleRow | None:
    """The last stale-outputs warning of an agent, or ``None``."""
    row = conn.execute(
        "SELECT fingerprint, keys, reported_at, cleared_at, recheck_attempt"
        " FROM code_stale_outputs WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return None
    return StaleRow(agent_id, row[0], list(json.loads(row[1])), *row[2:])


def put_stale(conn: sqlite3.Connection, row: StaleRow) -> None:
    """Store the last stale-outputs warning of an agent."""
    conn.execute(
        "INSERT INTO code_stale_outputs (agent_id, fingerprint, keys,"
        " reported_at, cleared_at, recheck_attempt) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id) DO UPDATE SET fingerprint = excluded.fingerprint,"
        " keys = excluded.keys, reported_at = excluded.reported_at,"
        " cleared_at = excluded.cleared_at,"
        " recheck_attempt = excluded.recheck_attempt",
        (
            row.agent_id,
            row.fingerprint,
            _dumps(sorted(row.keys)),
            row.reported_at,
            row.cleared_at,
            row.recheck_attempt,
        ),
    )


def pending_agents(conn: sqlite3.Connection) -> list[str]:
    """The agents with a pending wake."""
    rows = conn.execute(
        "SELECT agent_id FROM code_wakes WHERE pending != '{}' ORDER BY updated_at"
    ).fetchall()
    return [r[0] for r in rows]


# The error prefix of a turn that the daily budget stopped (TASK-68).
BUDGET_PREFIX = "budget: "
# The error prefix of a turn that a spent provider quota or a provider rate
# limit stopped (TASK-169).
PROVIDER_PREFIX = "provider: "

# ------------------------------------------------------------------ turns


def start_turn(
    conn: sqlite3.Connection,
    agent_id: str,
    started_at: str,
    wake: Wake,
) -> int:
    """Store a new running turn and its invocation row (TASK-71). Return
    its ID. The turn gets the next per-agent number (TASK-119) in the same
    statement."""
    reasons = wake.kinds()
    cur = conn.execute(
        "INSERT INTO code_turns (agent_id, started_at, reasons, wake, status, "
        "number) SELECT ?, ?, ?, ?, 'running', COALESCE(MAX(number), 0) + 1 "
        "FROM code_turns WHERE agent_id = ?",
        (agent_id, started_at, _dumps(reasons), _dumps(wake.to_data()), agent_id),
    )
    assert cur.lastrowid is not None  # noqa: S101 - an INSERT sets it
    turn_rows.insert(
        conn,
        agent_id,
        turn_id=cur.lastrowid,
        started_at=started_at,
        reasons=reasons,
        chat=wake.chat,
    )
    return cur.lastrowid


def extend_turn(conn: sqlite3.Connection, turn_id: int, wake: Wake) -> None:
    """Store the wake of a running turn after more reasons joined it
    (TASK-80.3): the reasons, the wake, the source of the invocation row and
    the links of the chat messages."""
    row = conn.execute(
        "SELECT agent_id FROM code_turns WHERE id = ?", (turn_id,)
    ).fetchone()
    if row is None:
        return
    reasons = wake.kinds()
    conn.execute(
        "UPDATE code_turns SET reasons = ?, wake = ? WHERE id = ?",
        (_dumps(reasons), _dumps(wake.to_data()), turn_id),
    )
    turn_rows.extend(
        conn, str(row[0]), turn_id=turn_id, reasons=reasons, chat=wake.chat
    )


def end_turn(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    turn_id: int,
    ended_at: str,
    status: str,
    *,
    reloaded: bool,
    error: str | None = None,
    reply: str | None = None,
    request_id: str | None = None,
) -> None:
    """Store the end of a turn and of its invocation row (TASK-71).
    ``reply``: the final text of a turn that ended ok, for its chat
    messages. ``request_id``: the provider request ID of the provider error
    that ended the turn (TASK-91)."""
    conn.execute(
        "UPDATE code_turns SET ended_at = ?, status = ?, reloaded = ?, error = ?, "
        "reply = ?, request_id = ? WHERE id = ?",
        (ended_at, status, int(reloaded), error, reply, request_id, turn_id),
    )
    row = conn.execute(
        "SELECT agent_id FROM code_turns WHERE id = ?", (turn_id,)
    ).fetchone()
    if row is not None:
        turn_rows.end(
            conn,
            str(row[0]),
            turn_id,
            ended_at=ended_at,
            status=status,
            error=error,
            reply=reply,
            budget=(error or "").startswith(BUDGET_PREFIX),
            request_id=request_id,
        )


def answered_chat(
    conn: sqlite3.Connection, agent_id: str, invocation_id: str
) -> tuple[int, str | None] | None:
    """The ID and the reply of the newest turn of an agent that ended ok
    and held the chat message ``invocation_id``, or ``None``."""
    row = conn.execute(
        "SELECT t.id, t.reply FROM code_turn_chats l "
        "JOIN code_turns t ON t.id = l.turn_id "
        "WHERE l.chat_invocation_id = ? AND t.agent_id = ? AND t.status = 'ok' "
        "ORDER BY t.id DESC LIMIT 1",
        (invocation_id, agent_id),
    ).fetchone()
    return None if row is None else (int(row[0]), row[1])


def interrupt_running(
    conn: sqlite3.Connection, now: str
) -> list[tuple[str, int, Wake]]:
    """Mark each running turn as interrupted (the app stopped during it).
    Return the agent, the turn ID and the wake of each such turn, oldest
    first."""
    rows = conn.execute(
        "SELECT agent_id, wake, id FROM code_turns WHERE status = 'running' "
        "ORDER BY started_at, id"
    ).fetchall()
    conn.execute(
        "UPDATE code_turns SET status = 'interrupted', ended_at = ? "
        "WHERE status = 'running'",
        (now,),
    )
    for r in rows:
        turn_rows.end(
            conn,
            str(r[0]),
            int(r[2]),
            ended_at=now,
            status="interrupted",
            error=None,
            reply=None,
        )
    return [(r[0], int(r[2]), Wake.from_data(json.loads(r[1]))) for r in rows]


def failed_streak(conn: sqlite3.Connection, agent_id: str, limit: int) -> int:
    """The count of ended turns of an agent with chat messages, newest
    first, that failed or were interrupted, up to the first such turn that
    ended ``ok``. Turns of other reasons do not count, and
    neither do turns that the daily budget stopped (their error starts with
    ``BUDGET_PREFIX``) or that a provider quota or rate limit stopped
    (``PROVIDER_PREFIX``, TASK-169). At most ``limit``."""
    rows = conn.execute(
        "SELECT status, error FROM code_turns WHERE agent_id = ? "
        "AND status != 'running' "
        "AND EXISTS (SELECT 1 FROM json_each(reasons) "
        "WHERE value = 'chat') "
        "ORDER BY started_at DESC, id DESC LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    count = 0
    for status, error in rows:
        if status == "ok":
            break
        if not (error or "").startswith((BUDGET_PREFIX, PROVIDER_PREFIX)):
            count += 1
    return count


def recent_turns(
    conn: sqlite3.Connection, agent_id: str, since: datetime
) -> list[PastTurn]:
    """The turns of an agent that started after ``since``."""
    rows = conn.execute(
        "SELECT started_at, reasons FROM code_turns "
        "WHERE agent_id = ? AND started_at > ? ORDER BY started_at",
        (agent_id, since.isoformat()),
    ).fetchall()
    return [
        PastTurn(datetime.fromisoformat(r[0]), frozenset(json.loads(r[1])))
        for r in rows
    ]


def turn_at(conn: sqlite3.Connection, agent_id: str, at: str) -> int | None:
    """The ID of the turn of an agent that ran at ``at``: the newest turn
    that started at or before ``at``. ``None`` when there is none."""
    row = conn.execute(
        "SELECT id FROM code_turns WHERE agent_id = ? AND started_at <= ? "
        "ORDER BY started_at DESC, id DESC LIMIT 1",
        (agent_id, at),
    ).fetchone()
    return None if row is None else int(row[0])


def last_turn_at(conn: sqlite3.Connection, agent_id: str) -> str | None:
    """The start time of the newest turn of an agent, or ``None``."""
    row = conn.execute(
        "SELECT MAX(started_at) FROM code_turns WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return None if row is None else row[0]


def list_turns(
    conn: sqlite3.Connection, agent_id: str, limit: int = 20
) -> list[dict[str, Any]]:
    """The newest turns of an agent, newest first, without their wakes."""
    rows = conn.execute(
        "SELECT id, started_at, ended_at, reasons, status, reloaded, error, "
        "number FROM code_turns WHERE agent_id = ? ORDER BY started_at DESC, id DESC "
        "LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    return [_turn_data(r) for r in rows]


def get_turn(
    conn: sqlite3.Connection, agent_id: str, turn_id: int
) -> dict[str, Any] | None:
    """One turn of an agent with its wake, or ``None``."""
    row = conn.execute(
        "SELECT id, started_at, ended_at, reasons, status, reloaded, error, "
        "number, wake FROM code_turns WHERE agent_id = ? AND id = ?",
        (agent_id, turn_id),
    ).fetchone()
    if row is None:
        return None
    return _turn_data(row) | {"wake": json.loads(row[8])}


def _turn_data(r: Any) -> dict[str, Any]:
    return {
        "id": r[0],
        "started_at": r[1],
        "ended_at": r[2],
        "reasons": json.loads(r[3]),
        "status": r[4],
        "reloaded": bool(r[5]),
        "error": r[6],
        "number": r[7],
    }


# ----------------------------------------------------------- fingerprints

_FP_COLUMNS = (
    "agent_id, fingerprint, failed_attempts, attempt_at, attempt_turn, "
    "adopted_at, failed_turn, blocked_at, blocked_count, last_at, "
    "attempt_code, failed_code, shown_count, shown_at"
)


def get_fingerprint(
    conn: sqlite3.Connection, agent_id: str, fingerprint: str
) -> FingerprintRow | None:
    """The fix-attempt row of a fingerprint, or ``None``."""
    row = conn.execute(
        f"SELECT {_FP_COLUMNS} FROM code_fingerprints "  # noqa: S608 - fixed names
        "WHERE agent_id = ? AND fingerprint = ?",
        (agent_id, fingerprint),
    ).fetchone()
    return None if row is None else FingerprintRow(*row)


def put_fingerprint(conn: sqlite3.Connection, row: FingerprintRow) -> None:
    """Store the fix-attempt row of a fingerprint."""
    conn.execute(
        f"INSERT OR REPLACE INTO code_fingerprints ({_FP_COLUMNS}) "  # noqa: S608 - fixed names
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row.agent_id,
            row.fingerprint,
            row.failed_attempts,
            row.attempt_at,
            row.attempt_turn,
            row.adopted_at,
            row.failed_turn,
            row.blocked_at,
            row.blocked_count,
            row.last_at,
            row.attempt_code,
            row.failed_code,
            row.shown_count,
            row.shown_at,
        ),
    )


def seen(conn: sqlite3.Connection, agent_id: str, wake: Wake) -> dict[str, Seen]:
    """The deliveries of the failures and the attention texts of ``wake``,
    by fingerprint (``attention_key`` for a text)."""
    keys = [*wake.failures, *(attention_key(t) for t in wake.attention)]
    found: dict[str, Seen] = {}
    for key in keys:
        row = conn.execute(
            "SELECT shown_count, shown_at FROM code_fingerprints "
            "WHERE agent_id = ? AND fingerprint = ? AND shown_at IS NOT NULL",
            (agent_id, key),
        ).fetchone()
        if row is not None:
            found[key] = Seen(int(row[0]), datetime.fromisoformat(row[1]))
    return found


def mark_shown(conn: sqlite3.Connection, agent_id: str, wake: Wake, at: str) -> None:
    """Count one delivery of each failure and attention text of the wake of
    an issues turn that starts (or that they join) at ``at``."""
    items = [(f, e.last_at) for f, e in wake.failures.items()]
    items += [(attention_key(t), e.last_at) for t, e in wake.attention.items()]
    for key, last_at in items:
        row = get_fingerprint(conn, agent_id, key)
        if row is None:
            row = FingerprintRow(agent_id, key, last_at=last_at)
        row.last_at = max(row.last_at, last_at)
        row.shown_count += 1
        row.shown_at = at
        put_fingerprint(conn, row)
    if items:
        prune_fingerprints(conn, agent_id)


def fingerprints(
    conn: sqlite3.Connection, agent_id: str, *, blocked_only: bool = False
) -> list[FingerprintRow]:
    """The fingerprint rows of an agent: each row with a repair issue, and
    (without ``blocked_only``) the ``MAX_SHOWN_FINGERPRINTS`` newest other
    rows."""
    rows = conn.execute(
        f"SELECT {_FP_COLUMNS} FROM code_fingerprints "  # noqa: S608 - fixed names
        "WHERE agent_id = ? AND blocked_at IS NOT NULL ORDER BY fingerprint",
        (agent_id,),
    ).fetchall()
    if not blocked_only:
        rows += conn.execute(
            f"SELECT {_FP_COLUMNS} FROM code_fingerprints "  # noqa: S608 - fixed names
            "WHERE agent_id = ? AND blocked_at IS NULL "
            "ORDER BY last_at DESC, fingerprint LIMIT ?",
            (agent_id, MAX_SHOWN_FINGERPRINTS),
        ).fetchall()
    return [FingerprintRow(*r) for r in rows]


def delete_fingerprint(
    conn: sqlite3.Connection, agent_id: str, fingerprint: str
) -> None:
    """Remove the fix-attempt row of a fingerprint."""
    conn.execute(
        "DELETE FROM code_fingerprints WHERE agent_id = ? AND fingerprint = ?",
        (agent_id, fingerprint),
    )


def adopt(conn: sqlite3.Connection, agent_id: str, at: str) -> int:
    """Set ``adopted_at`` of each open fix attempt of an agent that started
    before ``at`` and has none. Return the count."""
    cur = conn.execute(
        "UPDATE code_fingerprints SET adopted_at = ? WHERE agent_id = ? "
        "AND attempt_at IS NOT NULL AND attempt_at <= ? "
        "AND adopted_at IS NULL",
        (at, agent_id, at),
    )
    return cur.rowcount


def close_quiet(conn: sqlite3.Connection, agent_id: str, before: str) -> int:
    """Remove each row of an agent that had no failure since ``before``: an
    open fix attempt whose new worker took over before ``before`` (the
    attempt ended as a success), and a row with no open attempt whose last
    failure came before ``before``. A row with a repair issue goes too, so
    the issue clears (TASK-82.4). Return the count."""
    cur = conn.execute(
        "DELETE FROM code_fingerprints WHERE agent_id = ? "
        "AND ((attempt_at IS NOT NULL AND adopted_at IS NOT NULL "
        "AND adopted_at <= ? AND last_at <= ?) "
        "OR (attempt_at IS NULL AND last_at <= ?))",
        (agent_id, before, before, before),
    )
    return cur.rowcount


def prune_fingerprints(
    conn: sqlite3.Connection, agent_id: str, keep: int = MAX_FINGERPRINT_ROWS
) -> int:
    """Keep at most ``keep`` rows of an agent. The blocked rows and the open
    attempts stay; the other rows with the oldest ``last_at`` go. Return the
    count of removed rows."""
    cur = conn.execute(
        "DELETE FROM code_fingerprints WHERE agent_id = ? AND blocked_at IS NULL "
        "AND attempt_at IS NULL AND fingerprint NOT IN ("
        "SELECT fingerprint FROM code_fingerprints WHERE agent_id = ? "
        "ORDER BY (blocked_at IS NULL AND attempt_at IS NULL), last_at DESC "
        "LIMIT ?)",
        (agent_id, agent_id, keep),
    )
    return cur.rowcount


def blocked_agents(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """The fingerprints with a repair issue of each agent that has one."""
    rows = conn.execute(
        "SELECT agent_id, fingerprint FROM code_fingerprints "
        "WHERE blocked_at IS NOT NULL ORDER BY agent_id, fingerprint"
    ).fetchall()
    found: dict[str, list[str]] = {}
    for agent_id, fingerprint in rows:
        found.setdefault(agent_id, []).append(fingerprint)
    return found


def unblock(conn: sqlite3.Connection, agent_id: str, fingerprint: str) -> bool:
    """Clear the repair issue and the fix attempts of a fingerprint (the
    operator). Return True if the fingerprint had one. ``failed_turn``
    stays, so the turn that the count already holds does not count again."""
    cur = conn.execute(
        "UPDATE code_fingerprints SET blocked_at = NULL, blocked_count = 0, "
        "failed_attempts = 0, attempt_at = NULL, attempt_turn = NULL, "
        "adopted_at = NULL "
        "WHERE agent_id = ? AND fingerprint = ? AND blocked_at IS NOT NULL",
        (agent_id, fingerprint),
    )
    return cur.rowcount > 0
