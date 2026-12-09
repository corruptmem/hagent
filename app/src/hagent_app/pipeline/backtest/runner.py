"""The backtest runner (design section 10.7).

``Backtester.run`` tests one rule version against the agent's history:

1. Select the past invocations of the agent in the window (7 days by
   default) that have an agent result: an agent turn that answered, or a
   trial turn next to a rule. Rules do not answer wake-up (source
   ``review``), Assist, chat, test and fork invocations, so these sources
   do not count. Since task-59, the other reviews (sources ``system`` and
   ``schedule``) pass the handlers and count. The newest come first.
2. For each one, run the rule with the dry-run evaluator
   (``pipeline/backtest/evaluate.py``). It writes nothing.
3. Compare the rule result with the agent result with the agreement
   template.
4. Store the counters, the agreement rate, the cost and each case.

``limit`` sets the most invocations that the rule matches and runs its
action for. A rule with a decision action has a default limit
(``backtest.decision_cases``), because each such invocation can cost one
decision request. Live decision requests count towards the budget of the
agent. When the budget is spent, the backtest stops with the status
``budget``.

A rule with a python action starts one sandbox run for each matched
invocation (design section 10.8). Its default limit is the
``rule_backtest_cases`` setting (50), and the whole backtest has a time
budget, the ``rule_backtest_seconds`` setting (120 s). At the budget the
backtest stops the running case and ends with the status ``time_limit``.
These runs do not count towards ``runs_per_turn`` of a turn that starts
the backtest: they never touch the workspace, and the case limit and the
time budget bound them instead.

The cost of the backtest is the sum of its provider calls: the runner sets
the backtest ID as the current invocation of its own task.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from hagent_app.agents import Agent
from hagent_app.pipeline.backtest import store
from hagent_app.pipeline.backtest.config import BacktestConfig
from hagent_app.pipeline.backtest.evaluate import DryRunEvaluator, PastInvocation
from hagent_app.pipeline.backtest.store import Case, Totals
from hagent_app.pipeline.rules.spec import (
    DecisionAction,
    ModelAction,
    PythonAction,
    RuleSpec,
    SubAgentAction,
)
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import current_invocation
from hagent_app.providers.prices import from_pusd
from hagent_app.router import store as invocations
from hagent_app.router.models import NO_RULE_SOURCES, InvocationRequest
from hagent_app.settings.model import (
    DEFAULT_RULE_BACKTEST_CASES,
    DEFAULT_RULE_BACKTEST_SECONDS,
)
from hagent_app.storage import Database
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.pipeline.backtest.trials import BudgetReader

_LOG = logging.getLogger(__name__)

# The most cases with no match for which a backtest records what the match
# template saw (``Case.seen``).
MAX_EXPLAINED = 10


class BacktestError(StoreError):
    """A backtest cannot start. ``code`` is stable.

    It is a ``StoreError``, so the tool executor returns the code to the
    model.
    """


@dataclass(frozen=True, slots=True)
class BacktestOptions:
    """The options of one backtest.

    - ``version``: the rule version. ``None`` means the current version.
    - ``days``: the window. ``None`` means ``backtest.default_days``.
    - ``limit``: the most matched invocations. ``None`` means the default.
    - ``live``: false replays recorded decision answers only. An invocation
      with no recorded answer is then skipped.
    """

    version: int | None = None
    days: int | None = None
    limit: int | None = None
    live: bool = True


def _parse_time(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


_PAST_COLUMNS = (
    "SELECT i.id, i.created_at, i.started_at, i.source, i.source_key,"
    " i.request, i.result, i.path, i.status, i.turn_id,"
    " r.created_at AS recorded_at, r.inputs, r.states, r.context,"
    " r.decisions, tu.input AS turn_input,"
    " (SELECT t.turn_id FROM rule_trials t WHERE t.invocation_id = i.id"
    "  AND t.status IN ('agreed', 'disagreed') LIMIT 1) AS trial_turn,"
    " (SELECT t.agent_result FROM rule_trials t WHERE t.invocation_id = i.id"
    "  AND t.status IN ('agreed', 'disagreed') LIMIT 1) AS trial_result"
    " FROM invocations i"
    " LEFT JOIN invocation_records r ON r.invocation_id = i.id"
    " LEFT JOIN turns tu ON tu.id = i.turn_id"
)


def _candidates(
    conn: sqlite3.Connection, agent_id: str, since: str, until: str, limit: int
) -> list[PastInvocation]:
    sources = json.dumps(sorted(NO_RULE_SOURCES))
    rows = conn.execute(
        _PAST_COLUMNS  # noqa: S608 - fixed text
        + " WHERE i.agent_id = ? AND i.dry_run = 0"
        " AND i.created_at >= ? AND i.created_at <= ?"
        " AND i.source NOT IN (SELECT value FROM json_each(?))"
        " AND ((i.path = 'agent_turn' AND i.status = 'ok')"
        "  OR EXISTS (SELECT 1 FROM rule_trials t WHERE t.invocation_id = i.id"
        "  AND t.status IN ('agreed', 'disagreed')))"
        " ORDER BY i.created_at DESC, i.rowid DESC LIMIT ?",
        (agent_id, since, until, sources, limit),
    ).fetchall()
    return [_past(row) for row in rows]


def past_invocation(
    conn: sqlite3.Connection, agent_id: str, invocation_id: str
) -> PastInvocation | None:
    """One past invocation of the agent with its record, or ``None``.

    ``agent_result`` is ``None`` when no agent turn or trial answered it.
    """
    row = conn.execute(
        _PAST_COLUMNS + " WHERE i.id = ? AND i.agent_id = ?",
        (invocation_id, agent_id),
    ).fetchone()
    return None if row is None else _past(row)


def invocation_owner(conn: sqlite3.Connection, invocation_id: str) -> str | None:
    """The agent of an invocation, or ``None``."""
    row = conn.execute(
        "SELECT agent_id FROM invocations WHERE id = ?", (invocation_id,)
    ).fetchone()
    return None if row is None else str(row[0])


def _past(row: sqlite3.Row) -> PastInvocation:
    request = InvocationRequest.from_json(row["request"])
    turn_input = json.loads(row["turn_input"]) if row["turn_input"] else {}
    if row["inputs"] is not None:
        inputs = json.loads(row["inputs"])
    else:
        inputs = turn_input.get("inputs") or {}
    if row["path"] == "agent_turn" and row["status"] == "ok":
        result = None if row["result"] is None else json.loads(row["result"])
        turn_id = row["turn_id"]
    else:
        raw = row["trial_result"]
        result = None if raw is None else json.loads(raw)
        turn_id = row["trial_turn"]
    at = row["recorded_at"] or row["started_at"] or row["created_at"]
    return PastInvocation(
        invocation_id=row["id"],
        at=_parse_time(at),
        source=request.source,
        source_key=request.source_key,
        data=request.turn_data,
        inputs=inputs,
        agent_result=result,
        turn_id=turn_id,
        states=json.loads(row["states"]) if row["states"] else {},
        context=json.loads(row["context"]) if row["context"] else {},
        decisions=json.loads(row["decisions"]) if row["decisions"] else {},
    )


def _run_cost(conn: sqlite3.Connection, rule_id: str) -> tuple[int, int]:
    """The runs (matched, not cache hits) and their cost over all versions."""
    row = conn.execute(
        "SELECT COALESCE(SUM(matched - cache_hits), 0), COALESCE(SUM(cost_pusd), 0)"
        " FROM rule_stats WHERE rule_id = ?",
        (rule_id,),
    ).fetchone()
    return int(row[0]), int(row[1])


def _current_version(
    conn: sqlite3.Connection, agent_id: str, rule_id: str
) -> int | None:
    row = conn.execute(
        "SELECT current_version FROM rules WHERE id = ? AND agent_id = ?"
        " AND deleted_at IS NULL",
        (rule_id, agent_id),
    ).fetchone()
    return None if row is None else int(row[0])


def _spec(conn: sqlite3.Connection, agent_id: str, rule_id: str, version: int) -> Any:
    row = conn.execute(
        "SELECT v.spec FROM rule_versions v JOIN rules r ON r.id = v.rule_id"
        " WHERE r.agent_id = ? AND r.deleted_at IS NULL AND v.rule_id = ?"
        " AND v.version = ?",
        (agent_id, rule_id, version),
    ).fetchone()
    return None if row is None else json.loads(row[0])


class Backtester:
    """Runs backtests. One backtest at a time for each rule."""

    def __init__(
        self,
        db: Database,
        evaluator: DryRunEvaluator,
        config: BacktestConfig | None = None,
        *,
        script_limits: Callable[[], tuple[int, int]] | None = None,
    ) -> None:
        self._db = db
        self._evaluator = evaluator
        self.config = config or BacktestConfig()
        # The case limit and the time budget of a python rule backtest
        # (the settings). Without it the built-in defaults apply.
        self.script_limits = script_limits or (
            lambda: (DEFAULT_RULE_BACKTEST_CASES, DEFAULT_RULE_BACKTEST_SECONDS)
        )
        self._running: set[str] = set()
        # The budget reader of the model-call backtest check (task-51.3).
        self.budget: Callable[[], BudgetReader | None] | None = None

    async def run(
        self, agent: Agent, rule_id: str, options: BacktestOptions | None = None
    ) -> dict[str, Any]:
        """Run one backtest and return it with its cases.

        Raise ``BacktestError`` with ``rule_not_found``,
        ``version_not_found``, ``invalid_rule`` or ``backtest_running``.
        """
        options = options or BacktestOptions()
        version = options.version or await self._db.run(
            lambda c: _current_version(c, agent.id, rule_id)
        )
        if version is None:
            msg = "the agent has no rule with this ID"
            raise BacktestError("rule_not_found", msg)
        raw = await self._db.run(lambda c: _spec(c, agent.id, rule_id, version))
        if raw is None:
            msg = f"the rule has no version {version}"
            raise BacktestError("version_not_found", msg)
        try:
            spec = RuleSpec.model_validate(raw)
        except ValidationError as err:
            msg = f"the rule version is not valid: {err.error_count()} errors"
            raise BacktestError("invalid_rule", msg) from err
        if isinstance(spec.action, SubAgentAction):
            # A sub-agent call has effects of its own and no record to
            # replay (task-51.5).
            msg = "a sub-agent handler cannot run in a backtest"
            raise BacktestError("not_supported", msg)
        config = self.config
        days = min(max(options.days or config.default_days, 1), config.max_days)
        seconds: float | None = None
        ceiling = config.max_cases
        if isinstance(spec.action, ModelAction):
            # Each matched case costs one live model run (task-51.3): a
            # small default, a hard maximum, and a budget check first.
            default = config.model_cases
            ceiling = min(config.max_model_cases, config.max_cases)
        elif isinstance(spec.action, DecisionAction):
            # Each matched case can cost one decision request.
            default = config.decision_cases
        elif isinstance(spec.action, PythonAction):
            default, budget = self.script_limits()
            seconds = float(budget)
        else:
            default = config.max_cases
        limit = min(max(options.limit or default, 1), ceiling)
        if isinstance(spec.action, ModelAction) and options.live:
            until = datetime.now(UTC)
            since = (until - timedelta(days=days)).isoformat()
            found = await self._db.run(
                lambda c: _candidates(c, agent.id, since, until.isoformat(), limit)
            )
            # At most one model run for each past invocation in the window.
            await self._check_budget(agent, rule_id, min(limit, len(found)))
        if rule_id in self._running:
            msg = "a backtest of this rule runs already"
            raise BacktestError("backtest_running", msg)
        self._running.add(rule_id)
        try:
            # Its own task: the backtest ID is the current invocation there,
            # so its provider calls carry it, and the caller's value stays.
            result = await asyncio.create_task(
                self._run(
                    agent,
                    rule_id=rule_id,
                    version=version,
                    spec=spec,
                    days=days,
                    limit=limit,
                    live=options.live,
                    seconds=seconds,
                )
            )
            if isinstance(spec.action, ModelAction):
                # How many past invocations the model-call handler ran on,
                # and the cap that applied (task-51.3).
                result["sampled"] = int(result.get("live_decisions") or 0)
                result["case_limit"] = limit
            return result
        finally:
            self._running.discard(rule_id)

    async def _check_budget(self, agent: Agent, rule_id: str, limit: int) -> None:
        """Refuse a model-call backtest that the remaining budget cannot pay.

        ``limit`` is the most model runs: the case limit, or fewer past
        invocations. The estimate is ``limit`` times the mean cost of one earlier run of
        the handler (any version), or ``model_case_estimate_usd`` without
        one. Raise ``BacktestError`` with ``budget_too_low``.
        """
        reader = self.budget() if self.budget is not None else None
        if reader is None or limit == 0:
            return
        state = await reader.budget_state(agent.id)
        runs, cost = await self._db.run(lambda c: _run_cost(c, rule_id))
        each = (
            from_pusd(cost) / runs
            if runs and cost
            else Decimal(str(self.config.model_case_estimate_usd))
        )
        need = each * limit
        if state.remaining_usd < need:
            msg = (
                f"the backtest can make {limit} model runs of about "
                f"{float(each):.4f} USD each ({float(need):.4f} USD), but the "
                f"agent budget has {float(state.remaining_usd):.4f} USD left; "
                "set a lower 'limit' or wait for the next budget day"
            )
            raise BacktestError("budget_too_low", msg)

    async def _run(  # noqa: PLR0913
        self,
        agent: Agent,
        *,
        rule_id: str,
        version: int,
        spec: RuleSpec,
        days: int,
        limit: int,
        live: bool,
        seconds: float | None = None,
    ) -> dict[str, Any]:
        backtest_id = uuid.uuid4().hex
        current_invocation.set(backtest_id)
        until = datetime.now(UTC)
        since = until - timedelta(days=days)
        await self._db.run(
            lambda c: store.insert_backtest(
                c,
                backtest_id,
                agent_id=agent.id,
                rule_id=rule_id,
                version=version,
                agent_version=agent.version,
                since=since.isoformat(),
                until=until.isoformat(),
                max_cases=limit,
            )
        )
        totals = Totals()
        cases: list[Case] = []
        status, error = "ok", None
        try:
            past = await self._db.run(
                lambda c: _candidates(
                    c,
                    agent.id,
                    since.isoformat(),
                    until.isoformat(),
                    self.config.max_cases,
                )
            )
            async with asyncio.timeout(seconds):
                for item in past:
                    case = await self._evaluator.evaluate(
                        agent,
                        spec,
                        item,
                        run_id=backtest_id,
                        live_decisions=live,
                        explain=totals.no_match < MAX_EXPLAINED,
                    )
                    cases.append(case)
                    totals.add(case)
                    if totals.matched >= limit:
                        break
        except TimeoutError:
            # Only the budget of a script backtest raises it here; evaluate()
            # catches every other error (review-38 NEW-2).
            if seconds is None:
                raise
            status = "time_limit"
            error = f"the backtest reached its time budget of {seconds:g} s"
        except asyncio.CancelledError:
            status, error = "cancelled", "the backtest was cancelled"
            await asyncio.shield(
                self._finish(backtest_id, status, totals, cases, error)
            )
            raise
        except BudgetExceededError as err:
            status, error = "budget", str(err)
        except Exception as err:
            _LOG.exception("backtest %s failed", backtest_id)
            status, error = "failed", f"{type(err).__name__}: {err}"
        return await self._finish(backtest_id, status, totals, cases, error)

    async def _finish(
        self,
        backtest_id: str,
        status: str,
        totals: Totals,
        cases: list[Case],
        error: str | None,
    ) -> dict[str, Any]:
        cost = await self._db.run(lambda c: invocations.cost_pusd(c, backtest_id))

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            store.finish_backtest(
                conn,
                backtest_id,
                status=status,
                totals=totals,
                cases=cases,
                cost_pusd=cost,
                error=error,
            )
            row = conn.execute(
                "SELECT agent_id FROM rule_backtests WHERE id = ?", (backtest_id,)
            ).fetchone()
            return store.get_backtest(conn, row[0], backtest_id)

        found = await self._db.run(run)
        assert found is not None  # noqa: S101 - written above
        return found
