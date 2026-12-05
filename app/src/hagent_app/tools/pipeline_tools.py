"""The ``self`` tools for the agent's own pipeline (ADR 2026-11-22).

The pipeline is the agent-owned configuration: the ordered handlers and
their settings, in versions with history and rollback. These tools read the
pipeline, compare versions, roll back, change the settings, and change the
handlers (``self.change_pipeline``: several changes as one version). The
rule tools in ``tools/store_tools.py`` change one handler at a time, and
each such change records a pipeline version too.

``self.ask_model`` and ``self.decide`` let the fallback use other models:
one question to a chat model, or one decision request. The providers
component checks the model before any request (TASK-157): the app must
know it, and the setting ``allowed_models`` must allow it. Both tools
spend budget, so they count as writes: a dry run stops them.
``self.list_models`` lists the models that the app knows. It reads only.

Scope: each tool takes the agent ID from the invocation, never from the
model arguments, so an agent can only read and change its own pipeline. No
tool here changes the core (the definition). The core has no model
allowlist (TASK-157): the providers component checks each model call.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, JsonValue, StringConstraints, model_validator

from hagent_app.agents.definition import AgentDefinition, DecisionModelRef, ModelRef
from hagent_app.guardrails.runtime import GuardrailError, guarded
from hagent_app.pipeline.models import ModelCallError
from hagent_app.pipeline.store import MAX_REASON
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
)
from hagent_app.providers.decisions import DecisionModel, DecisionRequest
from hagent_app.rules.spec import MAX_QUESTIONS, QuestionSpec
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.model_check import check_known_model
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.store_tools import (
    ItemId,
    Spec,
    _agent_state,
    _check_owner,
    _require_supported,
    check_spec_skills,
)
from hagent_app.tools.stores import ModelCaller, PipelineStore, StoreError

Reason = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REASON)]
Version = Annotated[int, Field(ge=0, le=10**9)]


def _pipeline(env: ToolEnv) -> PipelineStore:
    if env.pipeline is None:
        msg = "the pipeline is not available yet"
        raise ToolUnavailableError(msg)
    return env.pipeline


class NoArgs(Args):
    """No arguments."""


class SelfGetPipeline(Tool):
    """Read the agent's current pipeline."""

    name = "self.get_pipeline"
    group = "self"
    description = (
        "Read your pipeline: the current version, its handlers in order "
        "(each with its version and state; 'handlers' adds the type: rule, "
        "decision or model, the name and the model), the settings (the decision "
        "model of your decision rules), your schedules and subscriptions, "
        "and your minimum wake-up. 'core' shows the parts of your core that "
        "limit the pipeline (read only): the guardrails. An invocation "
        "passes the handlers in order; the first that answers ends it; the "
        "rest goes to you. The app enforces the guardrails: it refuses a "
        "handler model call past the call limit, a model that the app does "
        "not know or allow, and pipeline changes past your daily limit. It rolls "
        "back a change that raises failures, cost or fallback invocations; "
        "your next turn then gets the reason in _pipeline.rollbacks."
    )
    args_model = NoArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: NoArgs) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        data = await _pipeline(env).get(ctx.agent.id)
        core = ctx.definition
        data["core"] = {
            "guardrails": core.guardrails.model_dump(mode="json"),
            "wake_up": core.wake_up.model_dump(mode="json"),
            "skills": [s.model_dump(mode="json") for s in core.skills],
        }
        return data


class HistoryArgs(Args):
    """Arguments of ``self.pipeline_history``."""

    limit: Annotated[int, Field(ge=1, le=200)] = 20


class SelfPipelineHistory(Tool):
    """List the versions of the agent's pipeline."""

    name = "self.pipeline_history"
    group = "self"
    description = (
        "List the versions of your pipeline, newest first, with the reason "
        "and the author of each change. Compare two versions with "
        "self.diff_pipeline."
    )
    args_model = HistoryArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: HistoryArgs
    ) -> Prepared:
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: HistoryArgs = prepared.payload
        return {"versions": await _pipeline(env).history(ctx.agent.id, args.limit)}


class DiffArgs(Args):
    """Arguments of ``self.diff_pipeline``."""

    from_version: Version
    to_version: Version | None = None


class SelfDiffPipeline(Tool):
    """Compare two versions of the agent's pipeline."""

    name = "self.diff_pipeline"
    group = "self"
    description = (
        "Compare two versions of your pipeline: the handlers that were "
        "added, removed or changed, the order, and the settings. Without "
        "to_version, compare with the current version."
    )
    args_model = DiffArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DiffArgs
    ) -> Prepared:
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: DiffArgs = prepared.payload
        return await _pipeline(env).diff(
            ctx.agent.id, args.from_version, args.to_version
        )


class RollbackArgs(Args):
    """Arguments of ``self.rollback_pipeline``."""

    version: Annotated[int, Field(ge=1, le=10**9)]
    reason: Reason


class SelfRollbackPipeline(Tool):
    """Roll the agent's pipeline back to an older version."""

    name = "self.rollback_pipeline"
    group = "self"
    description = (
        "Roll your pipeline back to an older version: each rule gets back "
        "its order, version and state, and the settings come back. A rule "
        "that the old version did not have is deleted (a later rollback can "
        "bring it back). The rollback is a new version with your reason."
    )
    args_model = RollbackArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: RollbackArgs
    ) -> Prepared:
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: RollbackArgs = prepared.payload
        return await _pipeline(env).rollback(
            ctx.agent.id, args.version, reason=args.reason, author="agent"
        )


class SettingsArgs(Args):
    """Arguments of ``self.set_pipeline_settings``.

    ``decision_model`` null clears the decision model.
    """

    decision_model: DecisionModelRef | None
    reason: Reason


class SelfSetPipelineSettings(Tool):
    """Change the settings of the agent's pipeline."""

    name = "self.set_pipeline_settings"
    group = "self"
    description = (
        "Set the settings of your pipeline: decision_model is the decision "
        "model (provider and model) of your decision rules, or null. The "
        "change is a new pipeline version with your reason. It takes effect "
        "from the next invocation. A model that the app does not know fails "
        "with model_unknown (self.list_models lists the known models)."
    )
    args_model = SettingsArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SettingsArgs
    ) -> Prepared:
        ref = args.decision_model
        if ref is not None:
            check_known_model(env, ref.provider, ref.model, decision=True)
        return Prepared(args.model_dump(mode="json"), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SettingsArgs = prepared.payload
        changes = {
            "decision_model": None
            if args.decision_model is None
            else args.decision_model.model_dump(mode="json")
        }
        return await _pipeline(env).set_settings(
            ctx.agent.id, changes, reason=args.reason, author="agent"
        )


# ------------------------------------------------------------ handler changes

MAX_CHANGES = 20
Position = Annotated[int, Field(ge=0, le=500)]


class AddChange(Args):
    """Add a handler. It starts as a draft (never runs)."""

    op: Literal["add"]
    spec: Spec
    position: Position | None = None


class EditChange(Args):
    """Give a handler a new version. It returns to draft."""

    op: Literal["edit"]
    handler_id: ItemId
    spec: Spec


class StateChange(Args):
    """Set the state of a handler."""

    op: Literal["set_state"]
    handler_id: ItemId
    state: Literal["active", "shadow", "off"]


class RemoveChange(Args):
    """Remove a handler. A pipeline rollback can bring it back."""

    op: Literal["remove"]
    handler_id: ItemId


class ReorderChange(Args):
    """Set the order of the handlers. Name each handler exactly once."""

    op: Literal["reorder"]
    handler_ids: Annotated[list[ItemId], Field(min_length=1, max_length=500)]


Change = Annotated[
    AddChange | EditChange | StateChange | RemoveChange | ReorderChange,
    Field(discriminator="op"),
]


class ChangePipelineArgs(Args):
    """Arguments of ``self.change_pipeline``."""

    changes: Annotated[list[Change], Field(min_length=1, max_length=MAX_CHANGES)]
    reason: Reason


class SelfChangePipeline(Tool):
    """Change the handlers of the agent's pipeline as one version.

    Each ``add`` and ``edit`` spec passes the same checks as ``self.create``
    (scope, tools, skills). Each named handler must belong
    to the agent. The store applies all changes in one transaction: if one
    fails, none applies.
    """

    name = "self.change_pipeline"
    group = "self"
    description = (
        "Change the handlers of your pipeline in one step, as one new "
        "pipeline version with your reason. 'changes' is a list of: add "
        "(spec, optional position; 0 is first), edit (handler_id, spec: a "
        "new version), set_state (handler_id, state: active, shadow or off), "
        "remove (handler_id) and reorder (handler_ids, each handler once). A "
        "spec is a rule spec as in self.create. Its action type sets the "
        "handler type: template or python (rule), decision (decision-model "
        "handler, optional action.model), or model (model-call handler: "
        "action.model (self.list_models lists the models), instructions, "
        "skills, tools; the "
        "model answers or declines). An added or edited handler is a draft: "
        "backtest it (self.backtest_rule), set it to shadow, then active. "
        "All changes apply, or none."
    )
    args_model = ChangePipelineArgs
    writes = True
    # Each change is a change of one of these tools: their approval rules
    # apply to this tool too, so it cannot bypass them.
    approval_refs = (
        "self.create",
        "self.update",
        "self.delete",
        "self.set_rule_state",
        "self.reorder_rules",
    )

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ChangePipelineArgs
    ) -> Prepared:
        check = _require_supported("rule")
        changes: list[dict[str, Any]] = []
        for change in args.changes:
            data = change.model_dump(mode="json", exclude_none=True)
            if isinstance(change, (EditChange, StateChange, RemoveChange)):
                await _check_owner(ctx, env, "rule", change.handler_id)
            if isinstance(change, ReorderChange):
                for handler_id in dict.fromkeys(change.handler_ids):
                    await _check_owner(ctx, env, "rule", handler_id)
            if isinstance(change, (AddChange, EditChange)):
                data["spec"] = check(ctx, env, change.spec)
                await check_spec_skills(ctx, env, "rule", data["spec"])
            changes.append(data)
        return Prepared({"changes": changes, "reason": args.reason}, changes)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _agent_state(env).apply_changes(
            ctx.agent.id, prepared.payload, reason=str(prepared.request["reason"])
        )


# ------------------------------------------------------------ model tools


def _models(env: ToolEnv) -> ModelCaller:
    if env.models is None:
        msg = "the model calls are not available yet"
        raise ToolUnavailableError(msg)
    return env.models


class AskModelArgs(Args):
    """Arguments of ``self.ask_model``."""

    model: ModelRef
    question: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    instructions: Annotated[str, StringConstraints(max_length=4000)] | None = None
    max_output_tokens: Annotated[int, Field(ge=1, le=16_000)] = 1000


class SelfAskModel(Tool):
    """Ask another chat model one question."""

    name = "self.ask_model"
    group = "self"
    description = (
        "Ask a chat model one question and get its text answer. The model "
        "can be any model that the app knows and that the installation "
        "setting allowed_models allows (self.list_models lists them, with "
        "prices). It gets no tools and no history: put what it needs in "
        "'question'. The call counts towards your budget."
    )
    args_model = AskModelArgs
    writes = True

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A model call changes nothing outside the app. A dry run skips it
        # for its cost; shadow mode runs it, under the budget
        # (design-code-first 16).
        return "run"

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AskModelArgs
    ) -> Prepared:
        ref = args.model
        _models(env)
        request = {
            "model": ref.model_dump(mode="json"),
            "question_chars": len(args.question),
            "max_output_tokens": args.max_output_tokens,
        }
        return Prepared(request, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: AskModelArgs = prepared.payload
        try:
            # The guard of the invocation: the call counts toward
            # max_model_calls (task-51.4).
            with guarded(ctx.agent.id, ctx.definition):
                return await _models(env).ask(
                    ctx.agent,
                    args.model,
                    question=args.question,
                    instructions=args.instructions,
                    max_output_tokens=args.max_output_tokens,
                )
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err


MAX_VALUES_CHARS = 20_000


class DecideArgs(Args):
    """Arguments of ``self.decide``.

    Without ``model``, the decision model of the pipeline settings applies.
    """

    model: DecisionModelRef | None = None
    values: dict[str, JsonValue]
    questions: Annotated[
        list[QuestionSpec], Field(min_length=1, max_length=MAX_QUESTIONS)
    ]

    @model_validator(mode="after")
    def _check(self) -> DecideArgs:
        names = [q.name for q in self.questions]
        if len(set(names)) != len(names):
            msg = "question names must be unique"
            raise ValueError(msg)
        if len(json.dumps(self.values, ensure_ascii=False)) > MAX_VALUES_CHARS:
            msg = f"values must be at most {MAX_VALUES_CHARS} characters of JSON"
            raise ValueError(msg)
        return self


class SelfDecide(Tool):
    """Send one decision request to a decision model."""

    name = "self.decide"
    group = "self"
    description = (
        "Ask a decision model typed questions (yes_no, choice, score) about "
        "'values', in one request. Each answer has probabilities. The model "
        "is a decision model that the app knows; without 'model', the "
        "decision model of your pipeline settings applies. The questions "
        "use the format of a decision action. The call counts towards your "
        "budget."
    )
    args_model = DecideArgs
    writes = True

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A model call changes nothing outside the app. A dry run skips it
        # for its cost; shadow mode runs it, under the budget
        # (design-code-first 16).
        return "run"

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DecideArgs
    ) -> Prepared:
        # Imported here: the rule stage imports the tools (import cycle).
        from hagent_app.rules.stage import _question  # noqa: PLC0415

        ref = args.model or ctx.agent.pipeline.settings.decision_model
        if ref is None:
            raise ScopeDeniedError(
                "no_decision_model",
                "name a decision model, or set the decision model of your "
                "pipeline settings (self.set_pipeline_settings)",
            )
        _models(env)
        request = DecisionRequest(
            model=DecisionModel(ref.provider, ref.model),
            values=dict(args.values),
            questions=[_question(q) for q in args.questions],
        )
        try:
            request.validate()
        except ValueError as err:
            raise ScopeDeniedError("invalid_arguments", str(err)) from err
        audit = {
            "model": ref.model_dump(mode="json"),
            "questions": [q.name for q in args.questions],
        }
        return Prepared(audit, (request, [q.name for q in args.questions]))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        # Imported here: the rule stage imports the tools (import cycle).
        from hagent_app.rules.stage import answer_data  # noqa: PLC0415

        request, names = prepared.payload
        try:
            with guarded(ctx.agent.id, ctx.definition):
                result = await _models(env).decide(ctx.agent.id, request)
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err
        except GuardrailError as err:
            raise StoreError("guardrail", f"{err.code}: {err.message}") from err
        except ModelUnknownError as err:
            raise StoreError("model_unknown", str(err)) from err
        except ModelNotAllowedError as err:
            raise StoreError("model_not_allowed", str(err)) from err
        return {
            "model": f"{request.model.provider}/{request.model.model}",
            "answers": {n: answer_data(result.answers.get(n)) for n in names},
        }


class LlmAsk(SelfAskModel):
    """``llm.ask``: ``self.ask_model`` for the code of a code agent.

    The client library calls it as ``hagent.llm.ask`` (design-code-first
    10.3). The scope check, the guard and the budget are the same as for
    ``self.ask_model``. The approval rules of ``self.ask_model`` also apply.
    It is on for each code agent, and off for each pipeline agent.
    """

    name = "llm.ask"
    group = "llm"
    # The rules of the self group and of self.ask_model apply.
    approval_refs = ("self", "self.ask_model")

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"


class LlmDecide(SelfDecide):
    """``llm.decide``: ``self.decide`` for the code of a code agent.

    The same rules as ``LlmAsk``, with the approval rules of
    ``self.decide``.
    """

    name = "llm.decide"
    group = "llm"
    # The words of a judgement, so that a tool search finds this tool for
    # each yes or no question, choice, rating or score (TASK-124).
    description = (
        "Judge with a decision model: a yes or no question, a choice of one "
        "option, a rating or a score. Use it for each judgement, decision, "
        "classification or estimate. Each answer has a probability. Send "
        "typed questions (yes_no, choice, score) about 'values' in one "
        "request, in the format of a decision action. The model is a "
        "decision model that the app knows; without 'model', the decision "
        "model of your pipeline settings applies. The call counts towards "
        "your budget."
    )
    approval_refs = ("self", "self.decide")

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"


REMOVED_MESSAGE = (
    "{name} was removed with the flexible review (task-51.1). For a review "
    "at a time you choose, use self.create with a timer or cron schedule and "
    'review: true, for example {{"type": "timer", "delay_seconds": 3600, '
    '"review": true}}. The invocation has the source schedule and '
    "data.review; your handlers see it first. The minimum wake-up of your "
    "core also invokes you when you had no invocation for its interval."
)


class AnyArgs(Args):
    """Any arguments: a removed tool refuses each call with its message."""

    model_config = ConfigDict(extra="allow", frozen=True)


class RemovedTool(Tool):
    """A tool that the app removed, kept as a clear error.

    It is only in the tool list of an agent whose instructions still name
    it, so that such an agent learns what to use instead. Every call fails
    with ``tool_removed`` before any store call.
    """

    group = "self"
    args_model = AnyArgs

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.self_ and self.name in definition.instructions

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        raise ScopeDeniedError("tool_removed", REMOVED_MESSAGE.format(name=self.name))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        raise ScopeDeniedError("tool_removed", REMOVED_MESSAGE.format(name=self.name))


class RemovedGetNextReview(RemovedTool):
    """``self.get_next_review``: removed (task-51.1)."""

    name = "self.get_next_review"
    description = "Removed. " + REMOVED_MESSAGE.format(name=name)


class RemovedSetNextReview(RemovedTool):
    """``self.set_next_review``: removed (task-51.1)."""

    name = "self.set_next_review"
    description = "Removed. " + REMOVED_MESSAGE.format(name=name)


MAX_LIST_LIMIT = 200
DEFAULT_LIST_LIMIT = 50


class ListModelsArgs(Args):
    """Arguments of ``self.list_models``."""

    provider: Literal["openai", "openrouter"] | None = None
    text: Annotated[str, StringConstraints(max_length=200)] | None = None
    reasoning: bool | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIST_LIMIT)] = DEFAULT_LIST_LIMIT


class SelfListModels(Tool):
    """List the models that the app knows (TASK-157). Read only."""

    name = "self.list_models"
    group = "self"
    description = (
        "List the chat models that the app knows, for self.ask_model, a "
        "model handler or a job model: provider, model ID, context window, "
        "prices in USD per million tokens (input, output, cache read, cache "
        "write, or null), 'price_known' (false: a call usually fails with "
        "provider_error PriceUnknownError), reasoning support and efforts, "
        "the first-seen time, and 'allowed' (false: the installation setting "
        "allowed_models refuses calls to it). Optional filters: provider "
        "(openai or openrouter), text (matches the ID or the name), "
        "reasoning (true: only models that take a reasoning effort), and "
        f"limit (1 to {MAX_LIST_LIMIT}, default {DEFAULT_LIST_LIMIT}). "
        "'total' counts the matches before the limit; 'sources' gives the "
        "refresh time of each source. Read only: no model call, no cost."
    )
    args_model = ListModelsArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ListModelsArgs
    ) -> Prepared:
        # Read only: the catalogue holds no data of an agent or of HA.
        return Prepared(args.model_dump(mode="json"), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: ListModelsArgs = prepared.payload
        try:
            return _models(env).list_models(
                provider=args.provider,
                text=args.text,
                reasoning=args.reasoning,
                limit=args.limit,
            )
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err


class LlmListModels(SelfListModels):
    """``llm.list_models``: ``self.list_models`` for the code of a code
    agent (``hagent.llm.list_models``)."""

    name = "llm.list_models"
    group = "llm"
    approval_refs = ("self", "self.list_models")

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"


PIPELINE_TOOLS: tuple[Tool, ...] = (
    SelfGetPipeline(),
    SelfPipelineHistory(),
    SelfDiffPipeline(),
    SelfRollbackPipeline(),
    SelfSetPipelineSettings(),
    SelfChangePipeline(),
    SelfAskModel(),
    SelfDecide(),
    LlmAsk(),
    LlmDecide(),
    SelfListModels(),
    LlmListModels(),
    RemovedGetNextReview(),
    RemovedSetNextReview(),
)
