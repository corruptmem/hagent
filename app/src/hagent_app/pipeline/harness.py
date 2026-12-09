"""The pipeline harness as the router sees it (ADR 2026-11-22, TASK-208.2).

The router hands each invocation of a pipeline agent to
``PipelineHarness``. The harness runs the handler stage (the rules of the
agent, ``pipeline/rules``) and, when no handler answers, the fallback turn
(``pipeline/turns``). It ends the invocation only through the
``HarnessRun`` of the router.

The harness reads the rule stage, the turns, the fallback notices, the
prompt settings and the HA outage view from the router (``PipelineHost``).
The app sets them on the router, so a test can replace each one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents.prompts import effective_prompt
from hagent_app.guardrails.runtime import guarded, under
from hagent_app.ha.state_cache import OUTAGE_CAUSES
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.harness.kinds import PIPELINE
from hagent_app.pipeline.turns.models import TurnInput
from hagent_app.router.models import NO_RULE_SOURCES, FallbackReason
from hagent_app.router.rules import HandlerStep, RuleOutcome, RuleRequest

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.agents.prompts import PromptSettings
    from hagent_app.ha.state_cache import OutageView
    from hagent_app.pipeline.turns.models import TurnResult
    from hagent_app.router.component import FallbackNotices, TurnsLike
    from hagent_app.router.models import InvocationRequest, InvocationResult
    from hagent_app.router.rules import RuleStage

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


class PipelineHost(Protocol):
    """What the pipeline harness reads from the router."""

    @property
    def rules(self) -> RuleStage: ...

    @property
    def turns(self) -> TurnsLike: ...

    @property
    def fallback_notices(self) -> FallbackNotices | None: ...

    @property
    def prompt_settings(self) -> PromptSettings | None: ...

    def outages(self) -> OutageView | None:
        """The HA outage view of the state cache, or ``None``."""
        ...

    async def end_review(self, agent_id: str, request: InvocationRequest) -> None:
        """End the pending instruction-change review of ``request``, if any."""
        ...


class PipelineHarness(BaseHarness):
    """The pipeline harness (ADR 2026-11-22): the handler stage, then the
    fallback turn."""

    descriptor = PIPELINE

    def __init__(self, host: Callable[[], PipelineHost]) -> None:
        self._host = host

    async def run(self, run: HarnessRun) -> InvocationResult:
        """Run an invocation of a pipeline agent: the handler stage, then
        the fallback turn."""
        host = self._host()
        agent = run.agent
        request = run.request
        parent_guard = run.parent_guard
        inputs, input_times = await run.inputs()

        outcome: RuleOutcome | None = None
        chain: tuple[dict[str, Any], ...] = ()
        if request.source not in NO_RULE_SOURCES:
            # The stage start, for the HA outage check (TASK-136).
            stage_start = datetime.now(UTC)
            outcome = await self._handler_stage(host, run, agent, inputs)
            chain = tuple(step.to_data() for step in outcome.chain)
            # The pipeline version that the stage read with the rules.
            run.record_chain(chain, outcome.rules_version)
            ended = await self._handler_end(host, run, outcome, stage_start)
            if ended is not None:
                return ended

        rule_id = outcome.rule_id if outcome else None
        rule_version = outcome.rule_version if outcome else None
        # Why the rule declined or failed, for the trace (design 10.4).
        rule_detail = outcome.detail if outcome else None
        data = self._turn_data(host, agent, request)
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
        notices = await self._notices(host, agent.id, run)
        if notices and host.fallback_notices is not None:
            pipeline[host.fallback_notices.key] = notices
        if pipeline:
            data[PIPELINE_KEY] = pipeline
        # The fallback turn of a sub-agent runs under the guards of its
        # ancestors, with no count.
        ancestors = None if parent_guard is None else parent_guard.checks_only()
        try:
            with under(ancestors):
                turn = await host.turns.run_turn(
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
            self._turn_finished(host, run, None)
            return await run.fallback(
                "runtime_unavailable",
                error=f"{type(err).__name__}: {err}",
                rule_id=rule_id,
                rule_version=rule_version,
                rule_detail=rule_detail,
            )
        run.record_turn(turn)
        self._turn_finished(host, run, turn)
        if turn.ok and notices:
            await self._notices_delivered(host, agent.id, notices, run.invocation_id)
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
        host: PipelineHost,
        run: HarnessRun,
        agent: Agent,
        inputs: dict[str, Any],
    ) -> RuleOutcome:
        """Run the handler stage of a pipeline agent."""
        try:
            # The guardrails of the core check each model call of the
            # handlers (task-51.4). The fallback turn runs without them.
            with guarded(agent.id, agent.definition):
                return await host.rules.try_rules(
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
        host: PipelineHost,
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
            return await self._handler_answered(host, run, outcome)
        states = host.outages()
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
        self, host: PipelineHost, run: HarnessRun, outcome: RuleOutcome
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
            await host.end_review(run.agent.id, run.request)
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

    async def _notices(
        self, host: PipelineHost, agent_id: str, run: HarnessRun
    ) -> list[dict[str, Any]]:
        """The pending notices for the fallback turn.

        None for a dry run, and none for a fork (task-58): the fork turn
        never enters the main history, so the main thread must get them.
        """
        notices = host.fallback_notices
        if notices is None or run.dry_run or run.fork:
            return []
        try:
            return await notices.pending(agent_id)
        except Exception:
            _LOG.exception("cannot read the fallback notices of %s", agent_id)
            return []

    async def _notices_delivered(
        self,
        host: PipelineHost,
        agent_id: str,
        notices: list[dict[str, Any]],
        invocation_id: str,
    ) -> None:
        source = host.fallback_notices
        assert source is not None  # noqa: S101 - notices came from it
        try:
            await source.delivered(agent_id, notices, invocation_id)
        except Exception:
            _LOG.exception("cannot mark the fallback notices of %s", agent_id)

    def _turn_finished(
        self, host: PipelineHost, run: HarnessRun, turn: TurnResult | None
    ) -> None:
        """Tell the rule stage that the agent turn ended (design 10.9).

        A stage with shadow rules starts them in its own tasks, so the
        delivery of the result never waits. A dry run and a failed turn
        start no shadow run.
        """
        hook = getattr(host.rules, "turn_finished", None)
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

    def _turn_data(
        self, host: PipelineHost, agent: Agent, request: InvocationRequest
    ) -> dict[str, Any]:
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
                agent.definition, "review_prompt", host.prompt_settings
            ).text
        return data
