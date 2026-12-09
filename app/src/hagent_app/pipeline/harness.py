"""The pipeline harness as the router sees it (ADR 2026-11-22, TASK-208.2).

The router hands each invocation of a pipeline agent to
``PipelineHarness``. The harness runs the handler stage (the rules of the
agent, ``pipeline/rules``) and, when no handler answers, the fallback turn
(``pipeline/turns``). It ends the invocation only through the
``HarnessRun`` of the router.

The harness holds the rule stage, the turns, the fallback notices, the
prompt settings and the review clear. The app sets them on the harness, so
a test can replace each one. It reads the HA outage view and the
invocation rows from the router (``PipelineHost``). It also owns the forks
(``pipeline/forks.py``, TASK-208.5): it runs the body of a handler fork,
ends the review that a handler fork answered, and adds the marker of an
ended fork to the main history.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents.prompts import effective_prompt
from hagent_app.common.reviews import review_epoch
from hagent_app.guardrails.runtime import guarded, under
from hagent_app.ha.state_cache import OUTAGE_CAUSES
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.harness.kinds import PIPELINE
from hagent_app.pipeline.forks import (
    ForkBody,
    ForkRouter,
    PipelineForks,
    fork_block,
    marker_text,
)
from hagent_app.pipeline.stage import HandlerStep, NoRules, RuleOutcome, RuleRequest
from hagent_app.pipeline.turns.models import TurnInput
from hagent_app.router.models import (
    NO_RULE_SOURCES,
    FallbackReason,
    InvocationRequest,
)

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.agents.prompts import PromptSettings
    from hagent_app.ha.state_cache import OutageView
    from hagent_app.pipeline.stage import RuleStage
    from hagent_app.pipeline.turns.models import TurnRecord, TurnResult
    from hagent_app.router.models import InvocationResult
    from hagent_app.tools import StateView

_LOG = logging.getLogger(__name__)

# The reserved key of the turn data for the handler chain (task-51.1).
PIPELINE_KEY = "_pipeline"

# Stop reasons of an agent turn -> fallback reasons (design section 9.7).
_REASONS: dict[str, FallbackReason] = {
    "budget": "budget",
    "provider_error": "provider_unreachable",
    "tool_call_limit": "tool_call_limit",
    "token_limit": "token_limit",
    "request_limit": "request_limit",
    "invalid_result": "invalid_result",
    "error": "turn_failed",
}


class FallbackNotices(Protocol):
    """Notices that the app gives the next fallback turn of an agent.

    The harness puts ``pending`` into the turn data under ``_pipeline.<key>``
    (a reserved key that a caller cannot set). After a
    turn that ran (not a dry run, not failed), it calls ``delivered``.
    """

    key: str

    async def pending(self, agent_id: str) -> list[dict[str, Any]]:
        """The notices that wait for the agent."""
        ...

    async def delivered(
        self, agent_id: str, notices: list[dict[str, Any]], invocation_id: str
    ) -> None:
        """Record that the fallback turn of ``invocation_id`` got them."""
        ...


class _History(Protocol):
    async def get(self, turn_id: str) -> TurnRecord | None: ...


class TurnsLike(Protocol):
    """What the pipeline harness needs from ``TurnsComponent``."""

    @property
    def history(self) -> _History: ...

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult: ...


class PipelineHost(ForkRouter, Protocol):
    """What the pipeline harness reads from the router."""

    def outages(self) -> OutageView | None:
        """The HA outage view of the state cache, or ``None``."""
        ...

    async def get(self, invocation_id: str) -> dict[str, Any] | None:
        """One invocation record, or ``None``."""
        ...


class PipelineHarness(BaseHarness):
    """The pipeline harness (ADR 2026-11-22): the handler stage, then the
    fallback turn.

    The app binds it to the router (TASK-208.5). ``turns`` runs the agent
    turns, ``rules`` the handler stage (``NoRules`` when none is set).
    """

    descriptor = PIPELINE

    def __init__(
        self,
        router: PipelineHost,
        turns: TurnsLike,
        *,
        rules: RuleStage | None = None,
    ) -> None:
        self._router = router
        self.turns = turns
        self.rules: RuleStage = rules or NoRules()
        # The stored prompt texts of the settings (task-26), or None.
        self.prompt_settings: PromptSettings | None = None
        # The notices for the next fallback turn (task-51.4: the automatic
        # pipeline rollback), or None.
        self.fallback_notices: FallbackNotices | None = None
        # Ends the pending review of a history epoch (task-59): a handler
        # can answer the review after a change of instructions. Set by the
        # app (``TurnHistory.clear_review``), or None.
        self.clear_review: Callable[[str, int], Awaitable[None]] | None = None
        # Starts the forks of the self.fork tool and of fork handlers.
        self.forks = PipelineForks(router)

    def outages(self) -> OutageView | None:
        """The HA outage view of the state cache, or ``None``."""
        return self._router.outages()

    async def run(self, run: HarnessRun) -> InvocationResult:
        """Run an invocation of a pipeline agent: the handler stage, then
        the fallback turn. A handler fork runs its body."""
        if run.fork_body is not None:
            return await self._run_fork_body(run, run.fork_body)
        agent = run.agent
        request = run.request
        parent_guard = run.parent_guard
        inputs, input_times = await run.inputs()

        outcome: RuleOutcome | None = None
        chain: tuple[dict[str, Any], ...] = ()
        if request.source not in NO_RULE_SOURCES:
            # The stage start, for the HA outage check (TASK-136).
            stage_start = datetime.now(UTC)
            outcome = await self._handler_stage(run, agent, inputs)
            chain = tuple(step.to_data() for step in outcome.chain)
            # The pipeline version that the stage read with the rules.
            run.record_chain(chain, outcome.rules_version)
            ended = await self._handler_end(run, outcome, stage_start)
            if ended is not None:
                return ended

        rule_id = outcome.rule_id if outcome else None
        rule_version = outcome.rule_version if outcome else None
        # Why the rule declined or failed, for the trace (design 10.4).
        rule_detail = outcome.detail if outcome else None
        data = self._turn_data(agent, request)
        # The fallback receives the reason of each handler that declined or
        # failed (ADR 2026-11-22), under the reserved key ``_pipeline``. A
        # caller cannot supply that key. A reason can quote rule output, so
        # it passes the approval-secret redaction first.
        from hagent_app.scheduler.redact import redact  # noqa: PLC0415 - cycle

        data.pop(PIPELINE_KEY, None)
        unanswered = [
            redact(step)
            for step in chain
            if step["outcome"] in {"declined", "failed", "skipped"}
        ]
        pipeline: dict[str, Any] = {}
        if unanswered:
            pipeline["handlers"] = unanswered
        # Pending automatic rollbacks of the pipeline (task-51.4).
        notices = await self._notices(agent.id, run)
        if notices and self.fallback_notices is not None:
            pipeline[self.fallback_notices.key] = notices
        if pipeline:
            data[PIPELINE_KEY] = pipeline
        # The fallback turn of a sub-agent runs under the guards of its
        # ancestors, with no count.
        ancestors = None if parent_guard is None else parent_guard.checks_only()
        try:
            with under(ancestors):
                turn = await self.turns.run_turn(
                    agent,
                    TurnInput(
                        source=request.source,
                        inputs=inputs,
                        input_times=input_times,
                        data=data,
                        invocation_id=run.invocation_id,
                        conversation_id=request.conversation_id,
                        result_schema=request.result_schema,
                        dry_run=run.dry_run,
                        attachments=request.attachments,
                        fork=run.fork,
                    ),
                    states=run.states,
                )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.exception(
                "cannot run an agent turn for invocation %s", run.invocation_id
            )
            self._turn_finished(run, None)
            return await run.fallback(
                "runtime_unavailable",
                error=f"{type(err).__name__}: {err}",
                rule_id=rule_id,
                rule_version=rule_version,
                rule_detail=rule_detail,
            )
        run.record_turn(turn.turn_id, turn.follow_ups)
        if run.dry_run:
            record = await self.turns.history.get(turn.turn_id)
            run.keep_test(turn=turn, record=record)
        self._turn_finished(run, turn)
        if turn.ok and notices:
            await self._notices_delivered(agent.id, notices, run.invocation_id)
        if turn.ok:
            return await run.finish(
                "ok",
                path="agent_turn",
                result=turn.result,
                turn_id=turn.turn_id,
                rule_id=rule_id,
                rule_version=rule_version,
                rule_detail=rule_detail,
            )
        reason = _REASONS.get(turn.stop_reason or "error", "turn_failed")
        return await run.fallback(
            reason,
            error=turn.error,
            turn_id=turn.turn_id,
            rule_id=rule_id,
            rule_version=rule_version,
            rule_detail=rule_detail,
        )

    async def _handler_stage(
        self,
        run: HarnessRun,
        agent: Agent,
        inputs: dict[str, Any],
    ) -> RuleOutcome:
        """Run the handler stage of a pipeline agent."""
        try:
            # The guardrails of the core check each model call of the
            # handlers (task-51.4). The fallback turn runs without them.
            with guarded(agent.id, agent.definition):
                return await self.rules.try_rules(
                    RuleRequest(run.invocation_id, agent, run.request, inputs)
                )
        except Exception as err:
            _LOG.exception("the rule stage failed for invocation %s", run.invocation_id)
            # One failed step, so that the trace, the fallback and the
            # automatic rollback (task-51.4) see the handler-stage error.
            return RuleOutcome(
                answered=False,
                reason="rule_error",
                chain=(
                    HandlerStep(
                        "handler_stage",
                        None,
                        "failed",
                        f"the handler stage failed ({type(err).__name__})",
                        type="stage",
                    ),
                ),
            )

    async def _handler_end(
        self,
        run: HarnessRun,
        outcome: RuleOutcome,
        stage_start: datetime,
    ) -> InvocationResult | None:
        """The result of the handler stage of a pipeline agent, or ``None``
        when the fallback turn runs.

        A handler that failed because of an HA outage (TASK-136) ends the
        invocation with the fallback reason ``ha_unavailable``: the outage
        is no cause for a paid fallback turn. That is so when a step failed
        and the handler stage touched an outage (``outage_overlaps``), and
        either the cache is not current now or a failed step names an
        outage cause (``OUTAGE_CAUSES``). In the grace time, with HA up, a
        failure for another cause still gets the fallback turn.
        """
        if outcome.answered or outcome.final:
            return await self._handler_answered(run, outcome)
        states = self.outages()
        failed = [step for step in outcome.chain if step.outcome == "failed"]
        if (
            states is not None
            and not run.dry_run
            and failed
            and states.outage_overlaps(stage_start, datetime.now(UTC))
            and (
                not states.current
                or any(
                    part in (step.reason or "")
                    for step in failed
                    for part in OUTAGE_CAUSES
                )
            )
        ):
            return await run.fallback(
                "ha_unavailable", error="a handler failed during an HA outage"
            )
        return None

    async def _handler_answered(
        self, run: HarnessRun, outcome: RuleOutcome
    ) -> InvocationResult:
        """Finish an invocation that a handler answered.

        A review after a change of instructions goes through the handlers
        (task-59). When a handler answers it, the review is done, as after
        a review turn: the pending review of the epoch ends. Else each later
        turn would queue it again. A fork handler answers at once, but the
        review ends only when its fork answers (the router,
        ``_run_fork_body``).

        A handler can also end the invocation with no answer
        (``outcome.final``): see ``_handler_final``.
        """
        if not outcome.answered:
            return await self._handler_final(run, outcome)
        if not run.dry_run and not outcome.forked:
            await self.end_review(run.agent.id, run.request)
        return await run.finish(
            "ok",
            path="rule",
            result=outcome.result,
            rule_id=outcome.rule_id,
            rule_version=outcome.rule_version,
        )

    async def _handler_final(
        self, run: HarnessRun, outcome: RuleOutcome
    ) -> InvocationResult:
        """Finish an invocation that a handler ended with no fallback.

        A rule write past the managed-output write-rate bound ends the
        invocation with the error ``rate_limited`` (review R1). The result
        has no ``path``, so the automatic rollback (task-51.4) does not
        count it: the cause is the load of a sensor, not the pipeline
        version. The rule statistics record the error.
        """
        return await run.finish(
            "error",
            error_code=outcome.reason or "rule_error",
            error=outcome.detail,
            rule_id=outcome.rule_id,
            rule_version=outcome.rule_version,
        )

    async def _notices(self, agent_id: str, run: HarnessRun) -> list[dict[str, Any]]:
        """The pending notices for the fallback turn.

        None for a dry run, and none for a fork (task-58): the fork turn
        never enters the main history, so the main thread must get them.
        """
        notices = self.fallback_notices
        if notices is None or run.dry_run or run.fork:
            return []
        try:
            return await notices.pending(agent_id)
        except Exception:
            _LOG.exception("cannot read the fallback notices of %s", agent_id)
            return []

    async def _notices_delivered(
        self,
        agent_id: str,
        notices: list[dict[str, Any]],
        invocation_id: str,
    ) -> None:
        source = self.fallback_notices
        assert source is not None  # noqa: S101 - notices came from it
        try:
            await source.delivered(agent_id, notices, invocation_id)
        except Exception:
            _LOG.exception("cannot mark the fallback notices of %s", agent_id)

    def _turn_finished(self, run: HarnessRun, turn: TurnResult | None) -> None:
        """Tell the rule stage that the agent turn ended (design 10.9).

        A stage with shadow rules starts them in its own tasks, so the
        delivery of the result never waits. A dry run and a failed turn
        start no shadow run.
        """
        hook = getattr(self.rules, "turn_finished", None)
        if hook is None:
            return
        ok = turn is not None and turn.ok and not run.dry_run
        try:
            hook(
                run.invocation_id,
                ok=ok,
                result=None if turn is None else turn.result,
                turn_id=None if turn is None else turn.turn_id,
            )
        except Exception:
            _LOG.exception(
                "the rule stage failed after the turn of %s", run.invocation_id
            )

    def _turn_data(self, agent: Agent, request: InvocationRequest) -> dict[str, Any]:
        """The caller data of the turn.

        A review invocation (``InvocationRequest.review``) with no text gets
        the effective wake-up note of the agent as its request text (design
        section 14). This covers a conversation trigger without instructions
        (TASK-160), the manual review and the review after a change of
        instructions. The trigger data and the reason stay in the data.
        """
        data = request.turn_data
        if request.review is not None and request.text is None:
            data["text"] = effective_prompt(
                agent.definition, "review_prompt", self.prompt_settings
            ).text
        return data

    # ------------------------------------------------------------ reviews

    async def end_review(self, agent_id: str, request: InvocationRequest) -> None:
        """End the pending instruction-change review of ``request``, if any."""
        epoch = None if request.review is None else review_epoch(request.data)
        if epoch is None or self.clear_review is None:
            return
        try:
            await self.clear_review(agent_id, epoch)
        except Exception:
            _LOG.exception("cannot end the pending review of %s", agent_id)

    # ------------------------------------------------------------ forks

    async def _run_fork_body(self, run: HarnessRun, body: ForkBody) -> InvocationResult:
        """Run the body of a handler fork under the guardrails of the core."""
        agent = run.agent
        handler = fork_block(run.request).get("handler") or {}
        rule_id = handler.get("id") if isinstance(handler, Mapping) else None
        rule_version = handler.get("version") if isinstance(handler, Mapping) else None
        parent_guard = run.parent_guard
        ancestors = None if parent_guard is None else parent_guard.checks_only()
        try:
            with under(ancestors), guarded(agent.id, agent.definition):
                outcome = await body(agent, run.invocation_id)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            code = getattr(err, "code", None) or type(err).__name__
            message = getattr(err, "message", None) or str(err)
            return await run.finish(
                "error",
                error_code="fork_failed",
                error=f"{code}: {message}",
                turn_id=getattr(err, "turn_id", None),
                rule_id=rule_id,
                rule_version=rule_version,
            )
        if not outcome.answered:
            return await run.finish(
                "error",
                error_code="fork_declined",
                error=outcome.reason,
                turn_id=outcome.turn_id,
                rule_id=rule_id,
                rule_version=rule_version,
            )
        await self._fork_answered(agent.id, run.request)
        return await run.finish(
            "ok",
            path="rule",
            result=outcome.result,
            turn_id=outcome.turn_id,
            rule_id=rule_id,
            rule_version=rule_version,
        )

    async def _fork_answered(self, agent_id: str, request: InvocationRequest) -> None:
        """End the review that a handler fork answered (task-59 L1).

        A fork that fails, declines or is lost leaves the review pending,
        so a later turn queues it again.
        """
        started_by = fork_block(request).get("started_by")
        if not isinstance(started_by, str):
            return
        row = await self._router.get(started_by)
        if row is None or row.get("dry_run"):
            return
        try:
            started = InvocationRequest.from_json(json.dumps(row["request"]))
        except KeyError, TypeError, ValueError:
            return
        await self.end_review(agent_id, started)

    async def fork_ended(
        self, request: InvocationRequest, result: InvocationResult
    ) -> None:
        """Add the marker of an ended fork to the main history. Never raises.

        A handler fork adds no marker (task-58 review M4): a handler on a
        frequent event would fill the main history. Its outcome goes to the
        rule statistics and the handler chain of the invocation that started
        it (``pipeline/rules/stage.py``).
        """
        add = getattr(self.turns, "add_fork_marker", None)
        if add is None or fork_block(request).get("origin") == "handler":
            return
        fork_id = result.invocation_id
        try:
            text = marker_text(fork_id, fork_block(request), result)
            await add(request.agent_id, text, result.turn_id)
        except Exception:
            _LOG.exception("cannot add the marker of fork %s", fork_id)
