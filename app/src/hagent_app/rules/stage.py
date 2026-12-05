"""The rule stage of the router (design sections 9.4 and 10).

``RuleEngine.try_rules`` runs for each invocation that a rule can answer:

1. Read the active rules of the agent once, in order.
2. Build the scoped state view once: every template of the invocation sees
   the same states (design section 13.2).
3. Render the match template of each rule handler in order. A rule whose
   match is true runs. If it answers, the chain ends. If it declines or
   fails, the next rule handler gets the invocation (ADR 2026-11-22). The
   outcome records each step of the chain.
4. If the rule has a cache and a fresh entry for the same key values, return
   the cached result. The action and the writes do not run.
5. Collect the context items (``rules/context.py``).
6. Run the action: render the template, send one decision request, run
   the script in the code sandbox (``rules/python.py``), or run the model
   call of a model-call handler (``pipeline/models.py``). The action type
   is the handler type (``rules/spec.py``, ``handler_type``).
7. Render the result template. ``decline`` passes the invocation to the
   next handler, and at the end to the fallback (an agent turn).
8. Check every write again, then make each write through the tool executor,
   with no approval gate.
9. Record the outcome in the statistics of the rule version.

A rule that fails records an error, and the next handler or the fallback
gets the invocation (design section 18). A decision call that fails after
the retries makes the rule decline. A script that fails makes the rule
decline too. A model-call handler declines when its model calls the
output tool ``decline``, and fails when the model call fails (limits,
budget, provider error, timeout). The decline reason goes to the statistics
of the rule version and to the invocation record (``RuleOutcome.detail``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from pydantic import ValidationError

from hagent_app import json_text
from hagent_app.agents import Agent
from hagent_app.agents.pipeline import PipelineSettings
from hagent_app.guardrails.runtime import GuardrailError, InvocationGuard, current_guard
from hagent_app.pipeline.models import HandlerRun, ModelAccess, ModelCallError
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
)
from hagent_app.providers.decisions import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionClient,
    DecisionModel,
    DecisionRequest,
    Level,
    Question,
    Refusal,
    ScoreAnswer,
    ScoreQuestion,
    YesNoAnswer,
    YesNoQuestion,
)
from hagent_app.providers.retry import RetryPolicy, retryable
from hagent_app.router import store as invocations
from hagent_app.router.forks import ForkBody, ForkOrigin, ForkOutcome
from hagent_app.router.models import InvocationResult
from hagent_app.router.rules import (
    NO_RULE_MATCHED,
    HandlerStep,
    RuleOutcome,
    RuleRequest,
    StepOutcome,
)
from hagent_app.rules.checks import check_writes
from hagent_app.rules.context import ContextCollector, RuleFailure
from hagent_app.rules.python import ScriptDeclined, run_script, script_input
from hagent_app.rules.spec import (
    ChoiceSpec,
    DecisionAction,
    HandlerType,
    Include,
    ModelAction,
    OutputWriteSpec,
    PythonAction,
    RuleSpec,
    ScoreSpec,
    SubAgentAction,
    TemplateAction,
    YesNoSpec,
    handler_type,
    handler_type_of,
)
from hagent_app.rules.store import ActiveRule, RuleRun, RuleStore
from hagent_app.rules.templates import (
    DECLINE,
    ScopedStates,
    TemplateClock,
    TemplateEngine,
    TemplateError,
    is_true,
    parse_result,
)
from hagent_app.storage import Database, transaction
from hagent_app.tools.base import StateView, ToolContext
from hagent_app.tools.executor import ToolExecutor
from hagent_app.tools.registry import RegistrySnapshot, RegistryUnavailableError
from hagent_app.tools.scope import ResolvedScope, ScopeDeniedError, agent_scope
from hagent_app.tools.stores import StoreError

_LOG = logging.getLogger(__name__)
# How long ``_mark_fork_step`` waits for the starting invocation to end:
# at most 100 waits of 0.1 seconds.
_SETTLE_WAITS = 100
_SETTLE_DELAY = 0.1

type Sleep = Callable[[float], Awaitable[None]]


def visible_entities(
    agent: Agent, reg: RegistrySnapshot | None
) -> Callable[[str], bool]:
    """The entities that the agent's templates can read (design 10.2).

    - ``admin``: every entity.
    - ``none``: the input entities only.
    - ``read`` and ``control``: the read scope (the scope plus the inputs
      and the outputs), as the HA read tools use it.

    ``reg`` is the last known registry snapshot, so that rules keep working
    while HA restarts. Without a snapshot, a scope that uses devices, areas,
    floors or labels shrinks to its listed entities and domains.
    """
    definition = agent.definition
    level = definition.tools.ha.level
    if level == "admin":
        return lambda _entity_id: True
    inputs = set(definition.inputs.entities)
    if definition.inputs.devices and reg is not None:
        inputs |= reg.entities_of_devices(definition.inputs.devices)
    if level == "none":
        frozen = frozenset(inputs)
        return frozen.__contains__
    try:
        read = agent_scope(definition, reg).read
    except RegistryUnavailableError:
        scope = definition.tools.ha.scope
        read = ResolvedScope(
            all=scope.all,
            entities=frozenset(scope.entities)
            | frozenset(definition.outputs)
            | frozenset(inputs),
            domains=frozenset(scope.domains),
        )
    return read.contains


def _select(values: Mapping[str, Any], selection: bool | list[str]) -> dict[str, Any]:
    if selection is True:
        return dict(values)
    if selection is False:
        return {}
    return {k: values[k] for k in selection if k in values}


def _question(spec: YesNoSpec | ChoiceSpec | ScoreSpec) -> Question:
    if isinstance(spec, YesNoSpec):
        return YesNoQuestion(spec.name, spec.text, spec.yes, spec.no)
    if isinstance(spec, ChoiceSpec):
        return ChoiceQuestion(spec.name, spec.text, dict(spec.options))
    return ScoreQuestion(
        spec.name, spec.text, [Level(lv.label, lv.description) for lv in spec.levels]
    )


def answer_data(answer: Any) -> dict[str, Any]:
    """The template form of one decision answer."""
    if isinstance(answer, Refusal):
        return {"refused": True}
    if isinstance(answer, YesNoAnswer):
        return {"refused": False, "probability": answer.probability}
    if isinstance(answer, ChoiceAnswer):
        return {
            "refused": False,
            "choice": answer.choice,
            "probabilities": dict(answer.probabilities),
            "confidence": answer.confidence,
        }
    if isinstance(answer, ScoreAnswer):
        return {
            "refused": False,
            "score": answer.score,
            "probabilities": dict(answer.probabilities),
            "confidence": answer.confidence,
        }
    return {"refused": True}


def decision_values(
    include: Include,
    inputs: Mapping[str, Any],
    data: Mapping[str, Any],
    context: Mapping[str, Any],
) -> dict[str, Any]:
    """The values that every question of the decision request sees."""
    values: dict[str, Any] = {}
    if include.inputs is not False:
        values["inputs"] = _select(inputs, include.inputs)
    if include.data is not False:
        values["data"] = _select(data, include.data)
    if include.context is not False:
        values["context"] = _select(context, include.context)
    return values


class _Declined(Exception):  # noqa: N818 - a rule outcome
    """The rule declined."""


def decision_model_of(
    agent: Agent, settings: PipelineSettings, action: DecisionAction
) -> DecisionModel:
    """The decision model of a decision-model handler. Raise ``RuleFailure``.

    The handler's own model wins over the decision model of the pipeline
    settings. The providers component checks the model at the call
    (TASK-157).
    """
    ref = action.model or settings.decision_model
    if ref is None:
        msg = (
            "the handler names no decision model and the pipeline has none "
            "(settings.decision_model)"
        )
        raise RuleFailure(msg)
    return DecisionModel(ref.provider, ref.model)


def model_values(action: ModelAction, variables: Mapping[str, Any]) -> dict[str, Any]:
    """The invocation values that a model-call handler includes."""
    return decision_values(
        action.include, variables["inputs"], variables["data"], variables["context"]
    )


@dataclass(slots=True)
class _Trace:
    """What one handler run leaves for the chain step."""

    turn_id: str | None = None
    # The sub-agent invocation of a sub-agent handler (task-51.5).
    invocation_id: str | None = None
    # A fork handler started a fork (task-58): the fork records the run.
    forked: bool = False


class SubAgentRunner(Protocol):
    """Runs the invocation of a sub-agent handler (``SubAgentService``)."""

    async def call(  # noqa: PLR0913 - one call, described by its parts
        self,
        parent: Agent,
        ref: str,
        *,
        text: str | None,
        data: Mapping[str, Any],
        parent_invocation: str | None,
        timeout_seconds: float,
        guard: InvocationGuard | None,
    ) -> InvocationResult:
        """Run one invocation of a live sub-agent of ``parent``. Raise
        ``StoreError`` (a ``SubAgentError``)."""
        ...

    async def ha_writes(self, invocation_id: str) -> list[str]:
        """The HA write tools that the invocation and its sub-agent
        invocations called."""
        ...


class ForkStarter(Protocol):
    """Starts the forks of fork handlers (task-58): ``RouterComponent``."""

    async def fork(  # noqa: PLR0913 - one fork, described by its parts
        self,
        agent_id: str,
        task: str,
        *,
        origin: ForkOrigin = "tool",
        started_by: str | None = None,
        handler: Mapping[str, Any] | None = None,
        source: str | None = None,
        body: ForkBody | None = None,
    ) -> Any:
        """Start a fork and return its handle at once. Raise ``ForkError``."""
        ...


class PartialWriteError(RuleFailure):
    """A write failed after the rule made other writes.

    The handler chain ends at once: the next handler must not write again
    on top of a part of this answer. The fallback gets the invocation with
    the names of the writes that the rule made.
    """

    def __init__(self, written: list[str], error: str) -> None:
        self.written = list(written)
        super().__init__(
            f"{error}; the rule already wrote {', '.join(written)}, so the "
            "handler chain stopped"
        )


class RateLimitedWrite(RuleFailure):
    """A managed output write of the rule passed the write-rate bound.

    The invocation ends at once with the error ``rate_limited`` (review R1).
    The next handler and the fallback do not run: their own writes would
    get the same answer, and a fallback turn costs a model call each time.
    """

    def __init__(self, written: list[str], error: str) -> None:
        self.written = list(written)
        if written:
            error = f"{error}; the rule already wrote {', '.join(written)}"
        super().__init__(error)


@dataclass(frozen=True, slots=True)
class _Run:
    """What one rule run uses."""

    request: RuleRequest
    engine: TemplateEngine
    ctx: ToolContext
    executor: ToolExecutor
    trace: _Trace
    rule: ActiveRule
    # The pipeline settings of the version that the stage read.
    settings: PipelineSettings


@dataclass(frozen=True, slots=True)
class _Answer:
    result: Any
    cache_hit: bool = False


class RuleEngine:
    """The ``RuleStage`` of the router (task-13)."""

    def __init__(  # noqa: PLR0913
        self,
        store: RuleStore,
        db: Database,
        executor: Callable[[], ToolExecutor],
        decisions: Callable[[], DecisionClient],
        *,
        clock: Callable[[], TemplateClock] = TemplateClock,
        retry: RetryPolicy | None = None,
        render_seconds: float = 1.0,
        cache_entries: int = 1000,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        models: ModelAccess | None = None,
    ) -> None:
        self._store = store
        self.models = models or ModelAccess()
        self._db = db
        self._executor = executor
        self._decisions = decisions
        self._clock = clock
        self._retry = retry or RetryPolicy()
        self._render_seconds = render_seconds
        self._sleep = sleep
        self._monotonic = monotonic
        self._max_cache = cache_entries
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        # Runs the sub-agent handlers (task-51.5). Set by the app.
        self.sub_agents: SubAgentRunner | None = None
        # Starts the forks of fork handlers (task-58). Set by the app.
        self.forks: ForkStarter | None = None
        self.context = ContextCollector(db, max_entries=cache_entries, clock=monotonic)

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        """Run the handler chain: the active rules in order, until one answers.

        A rule that does not match, declines or fails passes the invocation
        to the next rule. The outcome holds each step. If no rule answers,
        its ``rule_id``, ``reason`` and ``detail`` are those of the last
        rule that declined or failed.
        """
        agent = request.agent
        active = await self._store.active_set(agent.id)
        rules = active.rules
        if not rules:
            return replace(NO_RULE_MATCHED, rules_version=active.pipeline_version)
        executor = self._executor().without_approval()
        env = executor.env
        view = self.scoped_states(agent, env.states, env.registry.last())
        engine = TemplateEngine(
            view, self._clock(), self._render_seconds, owner=agent.id
        )
        # The source ``handler`` marks the calls of the handler stage: the
        # fork tool refuses them (task-58).
        ctx = ToolContext(agent, invocation_id=request.invocation_id, source="handler")
        variables: dict[str, Any] = {
            "source": request.request.source,
            "inputs": dict(request.inputs),
            "data": request.request.turn_data,
            "context": {},
        }
        chain: list[HandlerStep] = []
        last: RuleOutcome | None = None
        depth = agent.definition.guardrails.max_chain_depth
        guard = _own_guard(agent.id)
        for rule in rules:
            kind = handler_type_of(rule.spec)
            if sum(step.outcome != "no_match" for step in chain) >= depth:
                chain.append(_depth_step(rule, depth, kind))
                break
            if guard is not None and (room := guard.chain_room())[0] <= 0:
                # A parent invocation used its chain depth (task-51.5).
                chain.append(_parent_depth_step(rule, room[1], kind))
                break
            try:
                spec = RuleSpec.model_validate(rule.spec)
                matched = is_true(await engine.render_value(spec.match, variables))
            except (ValidationError, TemplateError) as err:
                _note_handler(guard)
                last = await self._failed(
                    rule, f"match: {err}", matched=False, kind=kind
                )
                chain.append(_step(last))
                continue
            if not matched:
                chain.append(HandlerStep(rule.id, rule.version, "no_match", type=kind))
                continue
            # The handler counts before it runs, so that a sub-agent that it
            # calls sees the room that is left (task-51.5).
            _note_handler(guard)
            run = _Run(request, engine, ctx, executor, _Trace(), rule, active.settings)
            outcome = await self._run(rule, spec, run)
            chain.append(_step(outcome))
            if outcome.answered or outcome.stop:
                # A rule that wrote a part of its answer ends the chain.
                return replace(
                    outcome,
                    chain=tuple(chain),
                    rules_version=active.pipeline_version,
                )
            last = outcome
        return replace(
            last or NO_RULE_MATCHED,
            chain=tuple(chain),
            rules_version=active.pipeline_version,
        )

    @staticmethod
    def scoped_states(
        agent: Agent, states: StateView, reg: RegistrySnapshot | None
    ) -> ScopedStates:
        """The state view of the agent's templates."""
        return ScopedStates.build(states, visible_entities(agent, reg))

    async def _failed(  # noqa: PLR0913
        self,
        rule: ActiveRule,
        error: str,
        *,
        matched: bool = True,
        cost: int = 0,
        kind: HandlerType = "rule",
        turn_id: str | None = None,
        invocation_id: str | None = None,
    ) -> RuleOutcome:
        _LOG.info("rule %s v%d failed: %s", rule.id, rule.version, error)
        await self._store.record(
            rule.id, rule.version, RuleRun(matched=matched, error=error, cost_pusd=cost)
        )
        return RuleOutcome(
            answered=False,
            rule_id=rule.id,
            rule_version=rule.version,
            reason="rule_error",
            detail=error,
            handler_type=kind,
            turn_id=turn_id,
            invocation_id=invocation_id,
        )

    async def _cost(self, invocation_id: str) -> int:
        # The cost of the sub-agent invocations of a sub-agent handler
        # counts toward the handler (task-51.5).
        return await self._db.run(
            lambda c: invocations.tree_cost_pusd(c, invocation_id)
        )

    async def _run(self, rule: ActiveRule, spec: RuleSpec, run: _Run) -> RuleOutcome:
        request = run.request
        kind = handler_type(spec.action)
        before = await self._cost(request.invocation_id)
        try:
            answer = await self._answer(rule, spec, run)
        except asyncio.CancelledError:
            raise
        except _Declined as err:
            cost = await self._cost(request.invocation_id) - before
            await self._store.record(
                rule.id,
                rule.version,
                RuleRun(
                    matched=True,
                    declined=True,
                    decline_reason=str(err),
                    cost_pusd=cost,
                ),
            )
            _LOG.debug("rule %s v%d declined: %s", rule.id, rule.version, err)
            return RuleOutcome(
                answered=False,
                rule_id=rule.id,
                rule_version=rule.version,
                reason="declined",
                detail=str(err),
                handler_type=kind,
                turn_id=run.trace.turn_id,
                invocation_id=run.trace.invocation_id,
            )
        except (RuleFailure, TemplateError, ScopeDeniedError, ModelCallError) as err:
            cost = await self._cost(request.invocation_id) - before
            message = getattr(err, "message", None) or str(err)
            code = getattr(err, "code", None)
            failed = await self._failed(
                rule,
                f"{code}: {message}" if code else message,
                cost=cost,
                kind=kind,
                turn_id=run.trace.turn_id,
                invocation_id=run.trace.invocation_id,
            )
            if isinstance(err, RateLimitedWrite):
                # The invocation ends here, with no fallback (review R1).
                return replace(failed, stop=True, final=True, reason="rate_limited")
            if isinstance(err, PartialWriteError):
                return replace(failed, stop=True)
            return failed
        except Exception as err:
            _LOG.exception("rule %s v%d failed", rule.id, rule.version)
            cost = await self._cost(request.invocation_id) - before
            # The detail stays in the log: the record and the statistics
            # get a generic text.
            return await self._failed(
                rule,
                internal_error(err),
                cost=cost,
                kind=kind,
                turn_id=run.trace.turn_id,
                invocation_id=run.trace.invocation_id,
            )
        cost = await self._cost(request.invocation_id) - before
        if not run.trace.forked:
            # A fork handler records its run when the fork ends (task-58).
            await self._store.record(
                rule.id,
                rule.version,
                RuleRun(
                    matched=True,
                    answered=True,
                    cache_hit=answer.cache_hit,
                    cost_pusd=cost,
                ),
            )
        return RuleOutcome(
            answered=True,
            result=answer.result,
            rule_id=rule.id,
            rule_version=rule.version,
            handler_type=kind,
            turn_id=run.trace.turn_id,
            invocation_id=run.trace.invocation_id,
            forked=run.trace.forked,
        )

    # ------------------------------------------------------------- one rule

    def _cache_key(
        self, rule: ActiveRule, spec: RuleSpec, request: RuleRequest, scope: str
    ) -> str:
        assert spec.cache is not None  # noqa: S101 - checked by the caller
        data = request.request.turn_data
        values = []
        for key in spec.cache.keys:
            if key.startswith("data."):
                values.append(data.get(key.removeprefix("data.")))
            else:
                values.append(request.inputs.get(key))
        return json.dumps(
            [
                rule.id,
                rule.version,
                # A new definition version (scope, approval) starts empty.
                request.agent.version,
                # The visible entities. A registry change that moves an
                # entity out of the scope starts empty too.
                scope,
                # The source, not the conversation: the agent has one
                # history (design section 13.1). Templates see the source,
                # so two sources never share a cached result.
                request.request.source,
                values,
            ],
            sort_keys=True,
            default=str,
        )

    async def _answer(self, rule: ActiveRule, spec: RuleSpec, run: _Run) -> _Answer:
        request, engine, ctx, executor = run.request, run.engine, run.ctx, run.executor
        # A rule whose writes now need approval, or left the scope, fails
        # before any part of it runs, also on a cache hit.
        check_writes(ctx, executor.env, spec)

        key = None
        if spec.cache is not None:
            key = self._cache_key(rule, spec, request, engine.view.fingerprint())
            cached = self._cache.get(key)
            if cached is not None and cached[0] > self._monotonic():
                return _Answer(cached[1], cache_hit=True)

        context = await self.context.collect(ctx, executor, spec.context)
        variables: dict[str, Any] = {
            "source": request.request.source,
            "inputs": dict(request.inputs),
            "data": request.request.turn_data,
            "context": context,
        }
        output = await self._action(spec, run, variables)
        variables["output"] = output

        if spec.result is not None:
            text = await engine.render(spec.result, variables)
            if text == DECLINE:
                msg = "the result declined"
                raise _Declined(msg)
            result = parse_result(text)
        else:
            result = output
        result = _json_value(result)

        variables["result"] = result
        await self._writes(spec, run, variables)

        if key is not None and spec.cache is not None:
            self._cache[key] = (self._monotonic() + spec.cache.seconds, result)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)
        return _Answer(result)

    async def _writes(
        self, spec: RuleSpec, run: _Run, variables: dict[str, Any]
    ) -> None:
        """Make each write of the rule. Raise ``PartialWriteError`` when a
        write fails after another write of the rule went through."""
        engine, ctx, executor = run.engine, run.ctx, run.executor
        written: list[str] = []
        for write in spec.writes:
            target = (
                f"output {write.output}"
                if isinstance(write, OutputWriteSpec)
                else write.entity_id
            )
            try:
                if isinstance(write, OutputWriteSpec):
                    # A managed output (task-64): the same tool and checks
                    # as an output.set call of the agent.
                    value = _json_value(
                        await engine.render_value(write.value, variables)
                    )
                    outcome = await executor.execute(
                        ctx, "output.set", {"values": {write.output: value}}
                    )
                else:
                    data = {
                        k: _json_value(await engine.render_value(v, variables))
                        for k, v in write.data.items()
                    }
                    domain, service = write.service.split(".", 1)
                    outcome = await executor.execute(
                        ctx,
                        "ha.call_service",
                        {
                            "domain": domain,
                            "service": service,
                            "target": {"entity_id": [write.entity_id]},
                            "data": data,
                        },
                    )
            except asyncio.CancelledError:
                raise
            except Exception as err:
                if not written:
                    raise
                raise PartialWriteError(written, internal_error(err)) from err
            if not outcome.ok:
                msg = f"write to {target}: {outcome.error_code}: {outcome.error}"
                if outcome.error_code == "rate_limited":
                    raise RateLimitedWrite(written, msg)
                if written:
                    raise PartialWriteError(written, msg)
                raise RuleFailure(msg)
            written.append(target)

    async def _action(
        self, spec: RuleSpec, run: _Run, variables: dict[str, Any]
    ) -> Any:
        """Run the action and return its output. Raise ``_Declined``."""
        request, engine = run.request, run.engine
        if isinstance(spec.action, TemplateAction):
            text = await engine.render(spec.action.template, variables)
            if text == DECLINE:
                msg = "the action declined"
                raise _Declined(msg)
            return parse_result(text)
        if isinstance(spec.action, PythonAction):
            try:
                document = script_input(
                    source=request.request.source,
                    inputs=variables["inputs"],
                    data=variables["data"],
                    context=variables["context"],
                    now=engine.clock.now(),
                )
                return await run_script(
                    request.agent.id,
                    request.agent.definition,
                    run.executor.env,
                    spec.action,
                    document,
                )
            except ScriptDeclined as err:
                msg = f"python: {err}"
                raise _Declined(msg) from err
        if isinstance(spec.action, ModelAction):
            return await self._model_call(spec.action, run, variables)
        if isinstance(spec.action, SubAgentAction):
            return await self._sub_agent_call(spec.action, run, variables)
        answers = await self._decide(
            request.agent, run.settings, spec.action, variables
        )
        variables["answers"] = answers
        return answers

    async def _sub_agent_call(
        self, action: SubAgentAction, run: _Run, variables: Mapping[str, Any]
    ) -> Any:
        """Run a sub-agent handler (task-51.5). Raise ``RuleFailure``.

        The sub-agent invocation gets the live guard of this invocation, so
        its handler model calls count toward this invocation and pass the
        guardrails of this agent. A status other than ``ok`` fails the
        handler. When the sub-agent made HA writes before it failed, the
        chain stops (``PartialWriteError``).
        """
        runner = self.sub_agents
        if runner is None:
            msg = "the sub-agents are not available"
            raise RuleFailure(msg)
        request = run.request
        text = None
        if action.text is not None:
            text = await run.engine.render(action.text, variables)
        values = decision_values(
            action.include, variables["inputs"], variables["data"], variables["context"]
        )
        try:
            result = await runner.call(
                request.agent,
                action.sub_agent,
                text=text,
                data=_json_value(values),
                parent_invocation=request.invocation_id,
                timeout_seconds=float(action.timeout_seconds),
                guard=_own_guard(request.agent.id),
            )
        except StoreError as err:
            msg = f"sub-agent {action.sub_agent}: {err.code}: {err.message}"
            started = getattr(err, "invocation_id", None)
            if isinstance(started, str):
                # A timeout: the app cancelled a sub-agent invocation that
                # can have written already.
                run.trace.invocation_id = started
                written = await runner.ha_writes(started)
                if written:
                    raise PartialWriteError(written, msg) from err
            raise RuleFailure(msg) from err
        run.trace.invocation_id = result.invocation_id
        if result.status == "ok":
            return result.result
        reason = result.fallback_reason or result.error_code or result.status
        msg = f"sub-agent {action.sub_agent}: {result.status} ({reason})"
        if result.error:
            msg += f": {result.error}"
        written = await runner.ha_writes(result.invocation_id)
        if written:
            raise PartialWriteError(written, msg)
        raise RuleFailure(msg)

    async def _model_call(
        self, action: ModelAction, run: _Run, variables: Mapping[str, Any]
    ) -> Any:
        """Run a model-call handler. Raise ``_Declined`` or ``ModelCallError``.

        A handler that made a write and then declines or fails raises
        ``PartialWriteError``: the chain stops, and the fallback gets the
        names of the writing tools in the reason.

        A handler with ``fork: true`` starts a fork and answers at once with
        the fork ID (task-58). A dry run runs it inline.
        """
        if action.fork and not run.ctx.dry_run:
            return await self._fork_model(action, run, variables)
        try:
            result = await self._run_model(action, run, variables)
        except ModelCallError as err:
            run.trace.turn_id = err.turn_id
            if err.written:
                # It wrote, then failed: the chain stops, so that no later
                # handler writes on top of a part of an answer.
                raise PartialWriteError(
                    list(err.written), f"{err.code}: {err.message}"
                ) from err
            raise
        run.trace.turn_id = result.turn_id
        if result.outcome == "declined":
            if result.written:
                raise PartialWriteError(
                    list(result.written), f"the model declined: {result.reason}"
                )
            msg = f"model: {result.reason}"
            raise _Declined(msg)
        return result.result

    async def _fork_model(
        self, action: ModelAction, run: _Run, variables: Mapping[str, Any]
    ) -> Any:
        """Start a fork that runs the model-call handler (task-58).

        The fork runs the handler as the handler stage does: the same
        model, instructions, skills, tools and limits, the scope of the
        agent, and an executor with no approval gate. It starts from the
        agent snapshot of the fork, so a change of the core between the
        start and the run applies. Decline if the fork cannot start (the
        limit of forks) or if the caller needs a structured result.
        """
        starter = self.forks
        if starter is None:
            msg = "forks are not available"
            raise RuleFailure(msg)
        request, rule = run.request, run.rule
        agent = request.agent
        if (
            request.request.result_schema is not None
            or agent.definition.result.type == "structured"
        ):
            msg = (
                "fork: the caller needs a structured result, and a fork "
                "handler answers at once with the fork ID"
            )
            raise _Declined(msg)
        values = model_values(action, variables)
        now = run.engine.clock.now()
        source = request.request.source
        handler = {"id": rule.id, "version": rule.version}
        name = rule.spec.get("name") if isinstance(rule.spec, Mapping) else None
        task = f"Run the model-call handler {name or rule.id!r} (v{rule.version})."

        started_by = request.invocation_id

        async def body(fork_agent: Agent, fork_id: str) -> ForkOutcome:
            executor = self._executor().without_approval()
            ctx = ToolContext(fork_agent, invocation_id=fork_id, source="fork")
            try:
                result = await self.models.run_handler(
                    agent=fork_agent,
                    action=action,
                    executor=executor,
                    ctx=ctx,
                    values=values,
                    now=now,
                    source=source,
                    handler=handler,
                    record=True,
                )
            except asyncio.CancelledError:
                raise
            except Exception as err:
                code = getattr(err, "code", None) or type(err).__name__
                message = getattr(err, "message", None) or str(err)
                await self._fork_settled(
                    rule, started_by, fork_id, error=f"{code}: {message}"
                )
                raise
            declined = result.reason if result.outcome == "declined" else None
            await self._fork_settled(rule, started_by, fork_id, declined=declined)
            return ForkOutcome(
                answered=result.outcome == "answered",
                result=result.result,
                reason=result.reason,
                turn_id=result.turn_id,
            )

        try:
            handle = await starter.fork(
                agent.id,
                task,
                origin="handler",
                started_by=request.invocation_id,
                handler=handler,
                source=source,
                body=body,
            )
        except Exception as err:
            code = getattr(err, "code", None)
            if not isinstance(code, str):
                raise
            msg = f"fork: {code}: {getattr(err, 'message', str(err))}"
            raise _Declined(msg) from err
        run.trace.invocation_id = handle.invocation_id
        run.trace.forked = True
        return {"fork_id": handle.invocation_id, "status": "started"}

    async def _fork_settled(
        self,
        rule: ActiveRule,
        started_by: str,
        fork_id: str,
        *,
        error: str | None = None,
        declined: str | None = None,
    ) -> None:
        """Record the end of a handler fork (task-58 review L1). Never raises.

        The rule statistics get the run with the cost of the fork. The step
        of the handler in the chain of the invocation that started the fork
        gets ``fork`` (the fork ID, its outcome and its cost); a failed fork
        turns the step into ``failed``, so that the automatic rollback sees
        it.
        """
        try:
            cost = await self._db.run(lambda c: invocations.cost_pusd(c, fork_id))
            await self._store.record(
                rule.id,
                rule.version,
                RuleRun(
                    matched=True,
                    answered=error is None and declined is None,
                    declined=declined is not None,
                    decline_reason=declined,
                    error=error,
                    cost_pusd=cost,
                ),
            )
            outcome = "failed" if error else ("declined" if declined else "answered")
            await self._mark_fork_step(rule, started_by, fork_id, outcome, cost, error)
        except Exception:
            _LOG.exception("cannot record the end of fork %s", fork_id)

    async def _mark_fork_step(  # noqa: PLR0913, PLR0917 - one step, described by its parts
        self,
        rule: ActiveRule,
        started_by: str,
        fork_id: str,
        outcome: str,
        cost: int,
        error: str | None,
    ) -> None:
        """Write the fork outcome into the chain of the starting invocation.

        The starting invocation answers at once, but its row can still run
        for a moment. Wait until it ended, so that its own chain write never
        replaces this one.
        """
        for _ in range(_SETTLE_WAITS):
            row = await self._db.run(lambda c: invocations.get(c, started_by))
            if row is None:
                return
            if row["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(_SETTLE_DELAY)

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                found = conn.execute(
                    "SELECT handler_chain FROM invocations WHERE id = ?",
                    (started_by,),
                ).fetchone()
                if found is None or found[0] is None:
                    return
                chain = json.loads(found[0])
                for step in chain:
                    if (
                        step.get("handler_id") == rule.id
                        and step.get("version") == rule.version
                    ):
                        step["fork"] = {
                            "invocation_id": fork_id,
                            "outcome": outcome,
                            "cost_pusd": cost,
                        }
                        if error is not None:
                            step["outcome"] = "failed"
                            step["reason"] = f"fork failed: {error}"[:2000]
                conn.execute(
                    "UPDATE invocations SET handler_chain = ? WHERE id = ?",
                    (json_text.dumps(chain, default=str), started_by),
                )

        await self._db.run(run)

    async def _run_model(
        self, action: ModelAction, run: _Run, variables: Mapping[str, Any]
    ) -> HandlerRun:
        request, rule = run.request, run.rule
        return await self.models.run_handler(
            agent=request.agent,
            action=action,
            executor=run.executor,
            ctx=run.ctx,
            values=model_values(action, variables),
            now=run.engine.clock.now(),
            source=request.request.source,
            handler={"id": rule.id, "version": rule.version},
            record=not run.ctx.dry_run,
        )

    async def _decide(
        self,
        agent: Agent,
        settings: PipelineSettings,
        action: DecisionAction,
        variables: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Send one decision request. Decline if it fails after the retries.

        ``settings`` are those of the pipeline version that the stage read
        with the rules, so the rules and the decision model always match.
        """
        request = DecisionRequest(
            model=decision_model_of(agent, settings, action),
            values=decision_values(
                action.include,
                variables["inputs"],
                variables["data"],
                variables["context"],
            ),
            questions=[_question(q) for q in action.questions],
        )
        try:
            request.validate()
        except ValueError as err:
            raise RuleFailure(str(err)) from err
        attempt = 1
        while True:
            try:
                result = await self._decisions().decide(request, agent_id=agent.id)
                break
            except asyncio.CancelledError:
                raise
            except GuardrailError as err:
                # A guardrail of the core refused the call: a rule failure
                # with the reason, not a decline (task-51.4).
                raise RuleFailure(str(err)) from err
            except ModelUnknownError as err:
                # The app does not know the model (TASK-157). The message
                # starts with the code.
                raise RuleFailure(str(err)) from err
            except ModelNotAllowedError as err:
                reason = f"model_not_allowed: {err}"
                raise RuleFailure(reason) from err
            except Exception as err:
                if attempt < self._retry.attempts and retryable(err):
                    await self._sleep(self._retry.delay(attempt))
                    attempt += 1
                    continue
                _LOG.warning("decision request failed: %s", type(err).__name__)
                msg = f"the decision request failed: {type(err).__name__}"
                raise _Declined(msg) from err
        return {
            q.name: answer_data(result.answers.get(q.name)) for q in action.questions
        }


def _own_guard(agent_id: str) -> InvocationGuard | None:
    """The current guard, when it is the guard of this agent."""
    guard = current_guard.get()
    return guard if guard is not None and guard.agent_id == agent_id else None


def _note_handler(guard: InvocationGuard | None) -> None:
    if guard is not None:
        guard.note_handler()


def _parent_depth_step(rule: ActiveRule, distance: int, kind: str) -> HandlerStep:
    """The step of the first handler that the chain depth of an ancestor
    invocation skips (task-51.5)."""
    whose = "this agent" if distance == 0 else "a parent agent invocation"
    return HandlerStep(
        rule.id,
        rule.version,
        "skipped",
        f"guardrail max_chain_depth: the handlers of {whose} and its "
        "sub-agents used the chain depth; this handler and the next ones "
        "did not run",
        type=kind,
    )


def _depth_step(rule: ActiveRule, depth: int, kind: str) -> HandlerStep:
    """The step of the first handler that the chain depth limit skips."""
    return HandlerStep(
        rule.id,
        rule.version,
        "skipped",
        f"guardrail max_chain_depth: {depth} handlers ran; this handler and "
        "the next ones did not run",
        type=kind,
    )


def _step(outcome: RuleOutcome) -> HandlerStep:
    """The chain step of the outcome of one rule that ran."""
    assert outcome.rule_id is not None  # noqa: S101 - set for each rule run
    kind: StepOutcome
    if outcome.answered:
        kind = "answered"
    elif outcome.reason == "declined":
        kind = "declined"
    else:
        kind = "failed"
    return HandlerStep(
        outcome.rule_id,
        outcome.rule_version,
        kind,
        outcome.detail,
        type=outcome.handler_type,
        turn_id=outcome.turn_id,
        invocation_id=outcome.invocation_id,
    )


def internal_error(err: BaseException) -> str:
    """The generic text of an unexpected error. The log has the detail."""
    return f"internal error ({type(err).__name__}); the app log has the detail"


def _json_value(value: Any) -> Any:
    """A JSON-compatible copy (tuples become lists, others become text)."""
    return json.loads(json.dumps(value, default=str))
