"""Shadow runs: rules that run next to the agent turn (design 10.9).

A rule in the state ``shadow`` never answers an invocation and never
writes. The runtime tests it on live invocations and compares its result
with the agent turn result, so that the agent can see how the rule would
behave before it activates it.

Order and interaction with active rules:

- The rule stage tests only active rules (first match answers). Shadow
  rules never stop or change that search.
- A shadow rule runs only when no active rule answered and an agent turn
  answered the invocation (``path`` ``agent_turn``, status ``ok``). Only
  then is there an agent result to compare. A dry-run invocation gets no
  shadow run.
- Each shadow rule runs on its own. Every shadow rule that matches gets a
  run, not only the first one.

Steps:

1. ``capture``: the rule stage found no answer. The runner keeps the
   shadow rules of the agent and a copy of the scoped state view of the
   invocation, so that the shadow rule later sees the same states as the
   agent turn did at the start.
2. ``start``: the agent turn answered. The runner starts one task for each
   shadow rule. The caller of the invocation never waits for it.
3. Each task runs the rule with the dry-run evaluator
   (``pipeline/backtest/evaluate.py``) on the captured view, the input values, the
   caller data, and the context and decision answers in the invocation
   record. ``now()`` is the time of the invocation. The evaluator never
   sends a write: it checks and records each write.
4. The evaluator compares the rule result with the turn result through the
   agreement template. A shadow run that matched writes one row in
   ``rule_shadow_runs``. A run with no match writes no row.

Cost and budget: a template rule costs nothing. A decision rule can send
one decision request for each run, a python rule starts one sandbox run,
and a model-call handler makes one model run (with its tool calls on a
dry-run context, so that no write happens). Before such a run, the
runner reads the budget. If the agent budget or the installation budget is
spent, the run ends with the status ``budget``.
The shadow run ID is the current invocation of its task, so that its
provider calls carry it and its cost is exact. One shadow run at a time
runs for each rule. A match during a run of the same rule gets no run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sqlite3
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from hagent_app.pipeline.backtest import store
from hagent_app.pipeline.backtest.evaluate import DryRunEvaluator, PastInvocation
from hagent_app.pipeline.backtest.store import Case
from hagent_app.pipeline.backtest.trials import BudgetReader
from hagent_app.pipeline.rules.spec import (
    DecisionAction,
    ModelAction,
    PythonAction,
    RuleSpec,
    SubAgentAction,
    TrialSpec,
)
from hagent_app.pipeline.rules.store import MAX_SHADOW_RULES, ActiveRule
from hagent_app.pipeline.rules.templates import ScopedStates
from hagent_app.pipeline.stage import RuleRequest
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import current_invocation
from hagent_app.router import store as invocations
from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The most invocations that wait for the end of their agent turn.
MAX_PENDING = 64
# The most python shadow runs at a time, for all agents. Each one starts a
# sandbox run (task-42 review L3).
MAX_PYTHON_RUNS = 2


@dataclass(frozen=True, slots=True)
class Capture:
    """What a shadow run needs from the start of one invocation."""

    request: RuleRequest
    rules: tuple[ActiveRule, ...]
    view: ScopedStates
    at: datetime


def _rate(spec: RuleSpec) -> float:
    """The sample rate of the shadow runs of a model-call handler.

    It is the trial sample rate of the rule (``trial.rate``), else the
    default trial rate.
    """
    return (spec.trial or TrialSpec()).rate


class ShadowRunner:
    """Starts and tracks shadow runs."""

    def __init__(
        self,
        db: Database,
        evaluator: DryRunEvaluator,
        meter: Callable[[], BudgetReader | None],
        *,
        sample: Callable[[], float] = random.random,
    ) -> None:
        self._db = db
        self._evaluator = evaluator
        self._meter = meter
        # A number from 0 to 1 for each shadow run of a model-call handler.
        self._sample = sample
        self._pending: OrderedDict[str, Capture] = OrderedDict()
        self._python = asyncio.Semaphore(MAX_PYTHON_RUNS)
        self._running: dict[str, asyncio.Task[None]] = {}

    @property
    def tasks(self) -> list[asyncio.Task[None]]:
        """The shadow runs that run now."""
        return list(self._running.values())

    def capture(
        self,
        request: RuleRequest,
        rules: list[ActiveRule],
        view: ScopedStates,
    ) -> None:
        """Keep what the shadow rules need until the agent turn ends."""
        if not rules:
            return
        self._pending[request.invocation_id] = Capture(
            request, tuple(rules[:MAX_SHADOW_RULES]), view, datetime.now(UTC)
        )
        while len(self._pending) > MAX_PENDING:
            self._pending.popitem(last=False)

    def finish(
        self, invocation_id: str, *, ok: bool, result: Any, turn_id: str | None
    ) -> int:
        """The agent turn ended. Start the shadow runs if it answered.

        Return the number of runs started. It never raises.
        """
        found = self._pending.pop(invocation_id, None)
        if found is None or not ok:
            return 0
        started = 0
        for rule in found.rules:
            if rule.id in self._running:
                continue
            try:
                spec = RuleSpec.model_validate(rule.spec)
            except ValidationError:
                continue
            if isinstance(spec.action, SubAgentAction):
                # A sub-agent call has effects of its own (task-51.5).
                continue
            if isinstance(spec.action, ModelAction) and self._sample() >= _rate(spec):
                # A model-call handler runs in shadow on a sample only: each
                # run costs a model call (task-51.3).
                continue
            task = asyncio.create_task(
                self._run(found, rule, spec, result, turn_id),
                name=f"shadow-{rule.id}",
            )
            self._running[rule.id] = task
            task.add_done_callback(self._done(rule.id))
            started += 1
        return started

    def _done(self, rule_id: str) -> Callable[[asyncio.Task[None]], None]:
        def done(_task: asyncio.Task[None]) -> None:
            self._running.pop(rule_id, None)

        return done

    async def stop(self) -> None:
        """Cancel every running shadow run and drop the captures."""
        self._pending.clear()
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(
        self,
        found: Capture,
        rule: ActiveRule,
        spec: RuleSpec,
        result: Any,
        turn_id: str | None,
    ) -> None:
        shadow_id = uuid.uuid4().hex
        # This task has its own copy of the context: the live invocation
        # keeps its ID, and the provider calls of the run carry this ID.
        current_invocation.set(shadow_id)
        request = found.request
        case = Case(request.invocation_id, found.at.isoformat(), "error")
        case.agent_result = result
        matched = False
        costly = isinstance(spec.action, (DecisionAction, PythonAction, ModelAction))

        async def after_match() -> str | None:
            # The match is free. The budget check runs only after a match,
            # so a case with no match records nothing (review M2).
            nonlocal matched
            matched = True
            return await self._spent(request.agent.id) if costly else None

        try:
            if not await self._still_shadow(request.agent.id, rule):
                return
            past = await self._past(found, result, turn_id)
            if isinstance(spec.action, PythonAction):
                async with self._python:
                    case = await self._evaluate(
                        found, spec, past, shadow_id, after_match
                    )
            else:
                case = await self._evaluate(found, spec, past, shadow_id, after_match)
        except asyncio.CancelledError:
            if matched:
                case.outcome, case.detail = "cancelled", "cancelled"
                await asyncio.shield(
                    self._record(shadow_id, found, rule, case, turn_id)
                )
            raise
        except BudgetExceededError as err:
            case.outcome, case.detail = "budget", str(err)
        except Exception as err:
            _LOG.exception("shadow run %s failed", shadow_id)
            case.outcome, case.detail = "error", f"{type(err).__name__}: {err}"
        if case.outcome == "no_match" or not matched:
            return
        await self._record(shadow_id, found, rule, case, turn_id)

    async def _evaluate(
        self,
        found: Capture,
        spec: RuleSpec,
        past: PastInvocation,
        shadow_id: str,
        after_match: Callable[[], Any],
    ) -> Case:
        return await self._evaluator.evaluate(
            found.request.agent,
            spec,
            past,
            run_id=shadow_id,
            live_decisions=True,
            view=found.view,
            after_match=after_match,
        )

    async def _still_shadow(self, agent_id: str, rule: ActiveRule) -> bool:
        """True if the rule is still in shadow with the same version.

        The capture is from the start of the invocation. The agent can
        change the rule during its turn (task-42 review L2).
        """

        def run(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT state, current_version FROM rules WHERE id = ?"
                " AND agent_id = ? AND deleted_at IS NULL",
                (rule.id, agent_id),
            ).fetchone()
            return (
                row is not None and row[0] == "shadow" and int(row[1]) == rule.version
            )

        return await self._db.run(run)

    async def _past(
        self, found: Capture, result: Any, turn_id: str | None
    ) -> PastInvocation:
        request = found.request
        invocation_id = request.invocation_id

        def run(conn: sqlite3.Connection) -> tuple[Any, Any]:
            row = conn.execute(
                "SELECT context, decisions FROM invocation_records"
                " WHERE invocation_id = ? AND agent_id = ?",
                (invocation_id, request.agent.id),
            ).fetchone()
            if row is None:
                return {}, {}
            return json.loads(row[0]), json.loads(row[1])

        context, decisions = await self._db.run(run)
        return PastInvocation(
            invocation_id=invocation_id,
            at=found.at,
            source=request.request.source,
            source_key=request.request.source_key,
            data=request.request.turn_data,
            inputs=dict(request.inputs),
            agent_result=result,
            turn_id=turn_id,
            context=context,
            decisions=decisions,
        )

    async def _spent(self, agent_id: str) -> str | None:
        """Why the budget stops the run, or ``None``."""
        meter = self._meter()
        if meter is None:
            return None
        if (await meter.budget_state(agent_id)).remaining_usd <= 0:
            return "the daily budget of the agent is spent"
        if (await meter.harness_state(agent_id)).remaining_usd <= 0:
            return "the daily budget of the harness is spent"
        return None

    async def _record(
        self,
        shadow_id: str,
        found: Capture,
        rule: ActiveRule,
        case: Case,
        turn_id: str | None,
    ) -> None:
        request = found.request

        def run(conn: sqlite3.Connection) -> None:
            store.insert_shadow_run(
                conn,
                shadow_id,
                agent_id=request.agent.id,
                rule_id=rule.id,
                version=rule.version,
                invocation_id=request.invocation_id,
                turn_id=turn_id,
                case=case,
                cost_pusd=invocations.cost_pusd(conn, shadow_id),
            )

        try:
            await self._db.run(run)
        except Exception:
            _LOG.exception("cannot record shadow run %s", shadow_id)
