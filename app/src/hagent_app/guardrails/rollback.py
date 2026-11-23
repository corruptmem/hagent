"""The automatic pipeline rollback (ADR 2026-11-22, task-51.4).

An agent changes its own pipeline. A bad change can make handlers fail,
cost more, or pass more invocations to the fallback. The app watches each
change by an agent and reverts it when one of these rises past a limit of
the core (``guardrails.rollback``, ``agents/definition.py``).

Terms:

- **Watched run**: the newest pipeline versions that agents wrote (author
  ``agent`` or ``agent:<ID>``), back to the last good version. A version is
  in the run if the next version came before the end of its watch window.
- **Last good version**: the newest version before the watched run. It is
  a version of the user, the app or the migration, or an agent version
  that passed its whole watch window.
- **After set**: the invocations of the watched run (``pipeline_version``
  at or after the first version of the run).
- **Baseline**: the newest invocations before the watched run, at most
  ``BASELINE_LIMIT``. Invocations of a run that the app already rolled
  back do not count.

Both sets count only invocations that pass the handler stage: no dry run,
and no source of ``NO_RULE_SOURCES`` (chat, Assist, review and wake-up,
test). A wake-up always goes to the fallback and would hide the real rate.

``evaluate`` runs in one transaction. It reads the current version again,
so two evaluations never roll back twice. A rollback writes a new version
(author ``app``) and a ``pipeline_rollbacks`` row: the audit record and the
notice that the next fallback turn gets (``pending`` and
``mark_notified``). The rollback never restores a model that the current
core forbids: it leaves out such settings, or records a blocked rollback if
the version still breaks the core.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hagent_app.agents.models import Agent
from hagent_app.agents.pipeline import allowed_settings, config_errors
from hagent_app.agents.store import find_agent
from hagent_app.pipeline import store as pipeline
from hagent_app.pipeline.store import PipelineError, is_agent_author
from hagent_app.router.models import NO_RULE_SOURCES
from hagent_app.storage import transaction

# The most invocations of the baseline.
BASELINE_LIMIT = 200
# The most versions that one evaluation reads.
VERSION_LIMIT = 500
PUSD = 10**12


@dataclass(frozen=True, slots=True)
class Rates:
    """The rates of one set of invocations."""

    invocations: int
    failure_rate: float
    fallback_rate: float
    mean_cost_usd: float

    def to_data(self) -> dict[str, Any]:
        """The JSON-compatible data."""
        return {
            "invocations": self.invocations,
            "failure_rate": round(self.failure_rate, 4),
            "fallback_rate": round(self.fallback_rate, 4),
            "mean_cost_usd": round(self.mean_cost_usd, 6),
        }


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


def watched_run(
    conn: sqlite3.Connection, agent_id: str, window: timedelta, now: datetime
) -> tuple[int, int, int] | None:
    """The watched run: (last good version, first version, current version).

    ``None`` if there is nothing to watch: the current version is not an
    agent version, its watch window is over, or no good version is known.
    """
    rows = conn.execute(
        "SELECT version, author, created_at FROM pipeline_versions"
        " WHERE agent_id = ? ORDER BY version DESC LIMIT ?",
        (agent_id, VERSION_LIMIT),
    ).fetchall()
    if not rows or not is_agent_author(rows[0][1]):
        return None
    current = int(rows[0][0])
    if now - _parse(rows[0][2]) >= window:
        return None
    first = current
    following = _parse(rows[0][2])
    for version, author, created_at in rows[1:]:
        made = _parse(created_at)
        if not is_agent_author(author) or following - made >= window:
            return int(version), first, current
        first = int(version)
        following = made
    if first == 1:
        # Every version is an agent version: the empty pipeline is the last
        # good version.
        return 0, first, current
    return None


_FILTER = (
    " FROM invocations WHERE agent_id = ? AND dry_run = 0"
    " AND status IN ('ok', 'fallback', 'error')"
    " AND source NOT IN (SELECT value FROM json_each(?))"
)
_FAILED = (
    "(status = 'error' OR path = 'fallback' OR EXISTS ("
    "SELECT 1 FROM json_each(COALESCE(handler_chain, '[]'))"
    " WHERE json_extract(value, '$.outcome') = 'failed'))"
)
_FALLBACK = "(path IN ('agent_turn', 'fallback'))"
# The baseline leaves out the invocations of a run that the app already
# rolled back: they were bad, and would hide the rise of a new bad change.
_NOT_ROLLED_BACK = (
    " AND NOT EXISTS (SELECT 1 FROM pipeline_rollbacks r"
    " WHERE r.agent_id = invocations.agent_id AND r.outcome = 'rolled_back'"
    " AND invocations.pipeline_version"
    " BETWEEN r.first_version AND r.watched_version)"
)


def _rates(conn: sqlite3.Connection, query: str, params: tuple[Any, ...]) -> Rates:
    row = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM({_FAILED}), 0),"  # noqa: S608 - constant SQL
        f" COALESCE(SUM({_FALLBACK}), 0), COALESCE(SUM(cost_pusd), 0)"
        f" FROM ({query})",
        params,
    ).fetchone()
    count = int(row[0])
    if count == 0:
        return Rates(0, 0.0, 0.0, 0.0)
    return Rates(
        count,
        int(row[1]) / count,
        int(row[2]) / count,
        int(row[3]) / count / PUSD,
    )


def compare(conn: sqlite3.Connection, agent_id: str, first: int) -> tuple[Rates, Rates]:
    """The rates of the baseline and of the after set."""
    sources = json.dumps(sorted(NO_RULE_SOURCES))
    columns = "SELECT status, path, handler_chain, cost_pusd"
    after = _rates(
        conn,
        f"{columns}{_FILTER} AND pipeline_version >= ?",
        (agent_id, sources, first),
    )
    before = _rates(
        conn,
        f"{columns}{_FILTER} AND pipeline_version < ?{_NOT_ROLLED_BACK}"
        " ORDER BY created_at DESC LIMIT ?",
        (agent_id, sources, first, BASELINE_LIMIT),
    )
    return before, after


def rises(agent: Agent, before: Rates, after: Rates) -> list[str]:
    """The limits that the after set passes. Empty if none."""
    limits = agent.definition.guardrails.rollback
    found: list[str] = []
    rise = after.failure_rate - before.failure_rate
    if rise > limits.max_failure_rate_increase:
        found.append(
            f"the failure rate rose from {before.failure_rate:.0%} to "
            f"{after.failure_rate:.0%} (limit +{limits.max_failure_rate_increase:.0%})"
        )
    rise = after.fallback_rate - before.fallback_rate
    if rise > limits.max_fallback_rate_increase:
        found.append(
            f"the share of invocations that went to the fallback rose from "
            f"{before.fallback_rate:.0%} to {after.fallback_rate:.0%} "
            f"(limit +{limits.max_fallback_rate_increase:.0%})"
        )
    increase = after.mean_cost_usd - before.mean_cost_usd
    if (
        after.mean_cost_usd > before.mean_cost_usd * limits.max_cost_ratio
        and increase > limits.min_cost_increase_usd
    ):
        found.append(
            f"the mean cost per invocation rose from {before.mean_cost_usd:.6f} "
            f"to {after.mean_cost_usd:.6f} USD (limit x{limits.max_cost_ratio:g})"
        )
    return found


def evaluate(  # noqa: PLR0911 - one exit for each reason to stop
    conn: sqlite3.Connection, agent_id: str, now: datetime | None = None
) -> dict[str, Any] | None:
    """Check the watched run of the agent. Roll back if a rate rose too far.

    Return the new audit record, or ``None``. Run it outside a transaction:
    it opens its own.
    """
    now = now or datetime.now(UTC)
    with transaction(conn):
        agent = find_agent(conn, agent_id)
        if agent is None:
            return None
        limits = agent.definition.guardrails.rollback
        if not limits.enabled:
            return None
        run = watched_run(conn, agent_id, timedelta(seconds=limits.window_seconds), now)
        if run is None:
            return None
        good, first, current = run
        seen = conn.execute(
            "SELECT 1 FROM pipeline_rollbacks WHERE agent_id = ?"
            " AND watched_version = ?",
            (agent_id, current),
        ).fetchone()
        if seen is not None:
            return None
        before, after = compare(conn, agent_id, first)
        if min(before.invocations, after.invocations) < limits.min_invocations:
            return None
        found = rises(agent, before, after)
        if not found or _already_good(conn, agent, good):
            return None
        return _roll_back(
            conn,
            agent,
            (good, first, current),
            found=found,
            before=before,
            after=after,
            now=now,
        )


def _already_good(conn: sqlite3.Connection, agent: Agent, good: int) -> bool:
    """True if the current content is the content that a rollback would give.

    For example, the agent rolled its bad change back itself. Its own
    rollback is an agent version, so the watched run still holds the bad
    invocations, but there is nothing to change.
    """
    target = pipeline.config_of(conn, agent.id, good)
    if target is None:
        return False
    settings, _removed = allowed_settings(agent.definition, target.settings)
    _number, now = pipeline.current(conn, agent.id)
    return now == target.model_copy(update={"settings": settings})


def _roll_back(  # noqa: PLR0913
    conn: sqlite3.Connection,
    agent: Agent,
    run: tuple[int, int, int],
    *,
    found: list[str],
    before: Rates,
    after: Rates,
    now: datetime,
) -> dict[str, Any]:
    good, first, current = run
    changes = (
        f"version {first}" if first == current else f"versions {first} to {current}"
    )
    reason = (
        f"automatic rollback of pipeline {changes} to version {good}: "
        + "; ".join(found)
    )
    new_version: int | None = None
    outcome = "rolled_back"
    notes: list[str] = []
    target = pipeline.config_of(conn, agent.id, good)
    settings = None
    if target is not None:
        settings, removed = allowed_settings(agent.definition, target.settings)
        if removed:
            notes.append(
                "the rollback left out settings that the current core forbids: "
                + "; ".join(removed)
            )
        rest = config_errors(
            agent.definition, target.model_copy(update={"settings": settings})
        )
        if rest:
            target = None
            notes.append(f"the current core forbids version {good}: " + "; ".join(rest))
    if target is None:
        outcome = "blocked"
    else:
        try:
            result = pipeline.rollback(
                conn,
                agent.id,
                good,
                reason=reason,
                author="app",
                settings=settings,
            )
            new_version = int(result["version"])
        except PipelineError as err:
            outcome = "blocked"
            notes.append(f"{err.code}: {err.message}")
    if outcome == "blocked":
        reason = reason.replace("automatic rollback", "blocked automatic rollback", 1)
    if notes:
        reason += ". " + ". ".join(notes)
    metrics = {"before": before.to_data(), "after": after.to_data()}
    cur = conn.execute(
        "INSERT INTO pipeline_rollbacks (agent_id, watched_version, first_version,"
        " target_version, new_version, outcome, reason, metrics, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent.id,
            current,
            first,
            good,
            new_version,
            outcome,
            reason,
            json.dumps(metrics, sort_keys=True),
            now.isoformat(),
        ),
    )
    return {
        "id": cur.lastrowid,
        "agent_id": agent.id,
        "watched_version": current,
        "first_version": first,
        "target_version": good,
        "new_version": new_version,
        "outcome": outcome,
        "reason": reason,
        "metrics": metrics,
        "created_at": now.isoformat(),
        "notified_at": None,
        "notified_invocation": None,
    }


def _row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["metrics"] = json.loads(data["metrics"])
    return data


def list_rollbacks(
    conn: sqlite3.Connection, agent_id: str, limit: int = 100
) -> list[dict[str, Any]]:
    """The automatic rollbacks of the agent, newest first."""
    rows = conn.execute(
        "SELECT * FROM pipeline_rollbacks WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    return [_row(r) for r in rows]


def pending(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """The notices that no fallback turn got yet, oldest first."""
    rows = conn.execute(
        "SELECT * FROM pipeline_rollbacks WHERE agent_id = ?"
        " AND notified_at IS NULL ORDER BY id LIMIT 20",
        (agent_id,),
    ).fetchall()
    return [_row(r) for r in rows]


def mark_notified(
    conn: sqlite3.Connection, agent_id: str, ids: list[int], invocation_id: str
) -> None:
    """Record that the fallback turn of ``invocation_id`` got the notices."""
    now = datetime.now(UTC).isoformat()
    conn.executemany(
        "UPDATE pipeline_rollbacks SET notified_at = ?, notified_invocation = ?"
        " WHERE id = ? AND agent_id = ? AND notified_at IS NULL",
        [(now, invocation_id, i, agent_id) for i in ids],
    )
