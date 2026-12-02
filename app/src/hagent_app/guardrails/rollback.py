"""The automatic pipeline rollback (ADR 2026-11-22, task-51.4).

An agent changes its own pipeline. A bad change can make handlers fail,
cost more, or pass more invocations to the fallback. The app watches each
change by the agent and reverts it when one of these rises past a limit of
the core (``guardrails.rollback``, ``agents/definition.py``).

Terms:

- **Watched version**: a pipeline version that the agent wrote through its
  ``self`` tools (author ``agent``), after the newest version of the user,
  the app, the migration or a ``manage`` change (``agent:<ID>``, which a
  person approved). An agent version is settled, and no longer watched,
  when it is older than ``window_seconds`` and had ``min_invocations``
  invocations inside its window; a low-traffic version stays watched. At most
  ``VERSION_LIMIT`` versions are read; when the limit runs out, the oldest
  version read counts as good.
- **Last good version**: the newest version before the first watched
  version that failed, that is not watched or that passed its check. A
  watched version with too few invocations for a check is not good: a
  rollback after it goes back past it too.
- **After set** of a watched version ``k``: the invocations of version
  ``k`` only, so that a later bad change is not diluted by the good
  invocations of earlier versions.
- **Baseline** of ``k``: the newest invocations of the versions before
  ``k``, at most ``BASELINE_LIMIT`` and at most ``BASELINE_DAYS`` older
  than ``k``. Invocations of a run that the app already rolled back do not
  count.

The app checks the watched versions from the oldest to the newest. A
version is checked when it is at least a quarter of the window old and
both sets hold ``min_invocations``. Each set counts only invocations that
pass the handler stage and whose outcome the pipeline caused:

- no dry run, and no source of ``NO_RULE_SOURCES`` (chat, Assist, the
  wake-up with the source ``review``, test, fork): a wake-up always goes
  to the fallback;
- the reviews of task-59 count in the failure rate and the fallback rate.
  The mean cost leaves out the reviews that the agent cannot choose: the
  review after a change of instructions and the manual review (source
  ``system``). Such a review is expensive and comes at irregular times, so
  one more or less in a set of about 30 invocations would cause a false
  cost rollback. A schedule with ``review: true`` counts fully: the agent
  chooses its cadence, so it cannot hide a broken handler or its cost;
- no invocation that did not run (refused, busy, cancelled);
- no invocation whose fallback reason is a spent budget, an unreachable
  provider, an unavailable runtime, an app stop or restart, or an HA
  outage (``ha_unavailable``, TASK-136).

A **failure** is a handler step that failed, except when its reason names
a budget, provider or database error, or an HA outage. A rate counts as
risen only when the lower confidence bound of the rise (one-sided 95 %,
two proportions) is above the limit, so normal variance in small samples
never rolls back.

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
import math
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hagent_app.agents.models import Agent
from hagent_app.agents.pipeline import PipelineConfig, allowed_config, config_errors
from hagent_app.agents.store import find_agent
from hagent_app.pipeline import store as pipeline
from hagent_app.pipeline.store import PipelineError
from hagent_app.router.models import NO_RULE_SOURCES
from hagent_app.storage import transaction

# The only author whose versions the app watches: the agent itself through
# its self tools. A person approved each manage change (agent:<ID>).
WATCHED_AUTHOR = "agent"
# The most invocations of the baseline, and their oldest age.
BASELINE_LIMIT = 200
BASELINE_DAYS = 14
# The most invocations of an after set.
AFTER_LIMIT = 2000
# The most versions that one evaluation reads.
VERSION_LIMIT = 500
# The one-sided 95 % quantile of the normal distribution.
Z = 1.645
PUSD = 10**12

# Fallback reasons that the pipeline does not cause: such invocations do
# not count.
NOT_PIPELINE = frozenset(
    {
        "budget",
        "provider_unreachable",
        "runtime_unavailable",
        "app_restart",
        "app_stopped",
        # An HA outage (TASK-136).
        "ha_unavailable",
    }
)
# Parts of a handler step reason that name a cause outside the pipeline.
OUTSIDE_CAUSES = (
    "budget",
    "BudgetExceeded",
    "price_unknown",
    # Codes of ModelCallError (pipeline/models.py) for an outside cause.
    "provider_error:",
    "timeout:",
    "unavailable:",
    "ProviderHTTPError",
    "ProviderResponseError",
    "MissingKeyError",
    "PriceUnknownError",
    "ModelHTTPError",
    "ModelAPIError",
    "ModelRateLimitError",
    "ModelUnavailableError",
    "ModelServerError",
    "ModelConnectionError",
    "ModelRequestTimeout",
    "TimeoutError",
    "ConnectionError",
    "OperationalError",
    "DatabaseError",
    # An HA outage (TASK-136): the state or registry data was not current,
    # or HA was not connected. Not ``ha_error``: that is also a service
    # call that HA refused while it was up.
    "states_unavailable",
    "registry_unavailable",
    "ha_unavailable",
    "HAConnectionError",
)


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


@dataclass(frozen=True, slots=True)
class Watched:
    """The watched versions, oldest first, and the version before them."""

    before: int
    versions: tuple[tuple[int, datetime], ...]
    current: int


def watched_versions(
    conn: sqlite3.Connection,
    agent_id: str,
    window: timedelta,
    now: datetime,
    min_invocations: int,
) -> Watched | None:
    """The watched versions of the agent, or ``None`` if there are none.

    The walk from the newest version stops at a version that is not the
    agent's own (``user``, ``app``, ``migration``, or ``agent:<ID>``: a
    person approved each ``manage`` change), and at an agent version that
    is older than the window and had ``min_invocations`` invocations inside
    the window. An older version with fewer invocations stays watched, so a
    low-traffic agent is still checked.
    """
    rows = conn.execute(
        "SELECT version, author, created_at FROM pipeline_versions"
        " WHERE agent_id = ? ORDER BY version DESC LIMIT ?",
        (agent_id, VERSION_LIMIT),
    ).fetchall()
    if not rows or rows[0][1] != WATCHED_AUTHOR:
        return None
    watched: list[tuple[int, datetime]] = []
    before: int | None = None
    for version, author, created_at in rows:
        made = _parse(created_at)
        settled = (
            now - made >= window
            and _count_in_window(conn, agent_id, int(version), made + window)
            >= min_invocations
        )
        if author != WATCHED_AUTHOR or settled:
            before = int(version)
            break
        watched.append((int(version), made))
    if before is None:
        # Every version is an agent version (the empty pipeline, version 0,
        # is good), or the row limit ran out (the oldest row read is good).
        before = 0 if watched[-1][0] == 1 else watched.pop()[0]
    if not watched:
        return None
    return Watched(before, tuple(reversed(watched)), int(rows[0][0]))


def _count_in_window(
    conn: sqlite3.Connection, agent_id: str, version: int, until: datetime
) -> int:
    """The counted invocations of a version that came inside its window.

    Only these settle a version: a version that reaches ``min_invocations``
    later is still checked before it counts as good.
    """
    rows = conn.execute(
        f"{_SELECT} AND pipeline_version = ? AND created_at < ?",
        (agent_id, json.dumps(sorted(NO_RULE_SOURCES)), version, until.isoformat()),
    ).fetchall()
    return sum(_counts(r) for r in rows)


def _counts(row: sqlite3.Row) -> bool:
    """True if the invocation counts (see the module docstring)."""
    return row["path"] is not None and row["fallback_reason"] not in NOT_PIPELINE


def _failed(chain_text: str | None) -> bool:
    for step in json.loads(chain_text or "[]"):
        if step.get("outcome") != "failed":
            continue
        reason = str(step.get("reason") or "")
        if not any(part in reason for part in OUTSIDE_CAUSES):
            return True
    return False


def _fork_cost(chain_text: str | None) -> int:
    """The cost of the forks of the fork handlers of one chain (task-58).

    A fork handler answers at once; its model calls run in a fork, whose
    cost the step records when the fork ends.
    """
    total = 0
    for step in json.loads(chain_text or "[]"):
        fork = step.get("fork")
        if isinstance(fork, dict) and isinstance(fork.get("cost_pusd"), int):
            total += fork["cost_pusd"]
    return total


def _rates(rows: Iterable[sqlite3.Row]) -> Rates:
    kept = [r for r in rows if _counts(r)]
    count = len(kept)
    if count == 0:
        return Rates(0, 0.0, 0.0, 0.0)
    failed = sum(_failed(r["handler_chain"]) for r in kept)
    fallback = sum(r["path"] in {"agent_turn", "fallback"} for r in kept)
    # The cost mean leaves out the reviews that the agent cannot choose
    # (task-59): see the module text.
    priced = [r for r in kept if not r["app_review"]]
    cost = sum(int(r["cost_pusd"]) + _fork_cost(r["handler_chain"]) for r in priced)
    mean = cost / len(priced) / PUSD if priced else 0.0
    return Rates(count, failed / count, fallback / count, mean)


_SELECT = (
    "SELECT path, fallback_reason, handler_chain, cost_pusd, pipeline_version,"
    # A review that the app made for a reason that the agent cannot choose
    # (task-59): a change of instructions or a manual review. Only the app
    # makes the source ``system``.
    " (source = 'system' AND json_extract(request, '$.data.review.reason')"
    " IN ('instructions_changed', 'manual')) AS app_review"
    " FROM invocations"
    " WHERE agent_id = ? AND dry_run = 0"
    " AND status IN ('ok', 'fallback', 'error')"
    " AND source NOT IN (SELECT value FROM json_each(?))"
)
# The baseline leaves out the invocations of a run that the app already
# rolled back: they were bad, and would hide the rise of a new bad change.
_NOT_ROLLED_BACK = (
    " AND NOT EXISTS (SELECT 1 FROM pipeline_rollbacks r"
    " WHERE r.agent_id = invocations.agent_id AND r.outcome = 'rolled_back'"
    " AND invocations.pipeline_version"
    " BETWEEN r.first_version AND r.watched_version)"
)


def compare(
    conn: sqlite3.Connection, agent_id: str, first: int, since: datetime
) -> tuple[Rates, Rates]:
    """The rates of the baseline and of the after set of version ``first``.

    ``since`` is the oldest creation time of a baseline invocation.
    """
    sources = json.dumps(sorted(NO_RULE_SOURCES))
    after = _rates(
        conn.execute(
            f"{_SELECT} AND pipeline_version = ? ORDER BY created_at DESC LIMIT ?",
            (agent_id, sources, first, AFTER_LIMIT),
        ).fetchall()
    )
    before = _rates(
        conn.execute(
            f"{_SELECT} AND pipeline_version < ? AND created_at >= ?"
            f"{_NOT_ROLLED_BACK} ORDER BY created_at DESC LIMIT ?",
            (agent_id, sources, first, since.isoformat(), BASELINE_LIMIT),
        ).fetchall()
    )
    return before, after


def _risen(
    before: float, n_before: int, after: float, n_after: int, limit: float
) -> bool:
    """True if the lower confidence bound of the rise is above ``limit``."""
    spread = math.sqrt(after * (1 - after) / n_after + before * (1 - before) / n_before)
    return after - before - Z * spread > limit


def rises(agent: Agent, before: Rates, after: Rates) -> list[str]:
    """The limits that the after set passes. Empty if none."""
    limits = agent.definition.guardrails.rollback
    found: list[str] = []
    n_before, n_after = before.invocations, after.invocations
    if _risen(
        before.failure_rate,
        n_before,
        after.failure_rate,
        n_after,
        limits.max_failure_rate_increase,
    ):
        found.append(
            f"the failure rate rose from {before.failure_rate:.0%} to "
            f"{after.failure_rate:.0%} (limit +{limits.max_failure_rate_increase:.0%})"
        )
    if _risen(
        before.fallback_rate,
        n_before,
        after.fallback_rate,
        n_after,
        limits.max_fallback_rate_increase,
    ):
        found.append(
            f"the share of invocations that went to the fallback rose from "
            f"{before.fallback_rate:.0%} to {after.fallback_rate:.0%} "
            f"(limit +{limits.max_fallback_rate_increase:.0%})"
        )
    increase = after.mean_cost_usd - before.mean_cost_usd
    if before.mean_cost_usd == 0:
        # No cost before (for example a rule-only agent): a ratio says
        # nothing, so an absolute limit applies instead.
        if increase > max(limits.min_cost_increase_usd, limits.max_new_cost_usd):
            found.append(
                f"the mean cost per invocation rose from 0 to "
                f"{after.mean_cost_usd:.6f} USD (limit {limits.max_new_cost_usd:g} "
                "USD from a zero cost)"
            )
    elif (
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
    """Check the watched versions of the agent. Roll back the first bad one.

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
        window = timedelta(seconds=limits.window_seconds)
        watched = watched_versions(conn, agent_id, window, now, limits.min_invocations)
        if watched is None:
            return None
        current = watched.current
        seen = conn.execute(
            "SELECT 1 FROM pipeline_rollbacks WHERE agent_id = ?"
            " AND watched_version = ?",
            (agent_id, current),
        ).fetchone()
        if seen is not None:
            return None
        good = watched.before
        for version, made in watched.versions:
            if now - made < window / 4:
                break  # this version and the newer ones are too young
            before, after = compare(
                conn, agent_id, version, made - timedelta(days=BASELINE_DAYS)
            )
            if min(before.invocations, after.invocations) < limits.min_invocations:
                continue  # not checked: not good either
            found = rises(agent, before, after)
            if not found:
                good = version
                continue
            if _already_good(conn, agent, good):
                return None
            # The rollback reverts every version after the last good one.
            return _roll_back(
                conn,
                agent,
                (good, good + 1, current),
                found=[f"in version {version} {text}" for text in found],
                before=before,
                after=after,
                now=now,
            )
        return None


def _already_good(conn: sqlite3.Connection, agent: Agent, good: int) -> bool:
    """True if the current content is the content that a rollback would give.

    For example, the agent rolled its bad change back itself. Its own
    rollback is an agent version, so the watched versions still hold the
    bad invocations, but there is nothing to change.
    """
    target = _allowed_target(conn, agent, good)
    if target is None:
        return False
    _number, now = pipeline.current(conn, agent.id)
    return now == target[0]


def _allowed_target(
    conn: sqlite3.Connection, agent: Agent, good: int
) -> tuple[PipelineConfig, list[str]] | None:
    """The last good version without what the current core forbids."""
    target = pipeline.config_of(conn, agent.id, good)
    if target is None:
        return None
    models = pipeline.handler_models(conn, target)
    return allowed_config(agent.definition, target, models)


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
    target = _allowed_target(conn, agent, good)
    if target is not None:
        adjusted, removed = target
        if removed:
            notes.append(
                "the rollback left out what the current core forbids: "
                + "; ".join(removed)
            )
        models = pipeline.handler_models(conn, adjusted)
        rest = config_errors(agent.definition, adjusted, models)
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
                adjusted=target[0],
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
