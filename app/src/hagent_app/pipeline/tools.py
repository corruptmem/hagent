"""The pipeline tools of the pipeline harness (ADR 2026-11-22, TASK-208.5).

The pipeline is the agent-owned configuration: the ordered handlers and
their settings, in versions with history and rollback. The ``self``
pipeline tools read the pipeline, compare versions, roll back, change the
settings, and change the handlers (``self.change_pipeline``: several
changes as one version). The rule tools change one handler at a time:
the order, a rollback, a backtest, the state and a template test. Each
such change records a pipeline version too. ``self.create``,
``self.update`` and the other state tools of ``tools/store_tools.py``
create and change the rules through the rule checks of the harness
(``PipelineRuleChecks``).

Scope: each tool takes the agent ID from the invocation, never from the
model arguments, so an agent can only read and change its own pipeline. No
tool here changes the core (the definition).

``app.py`` gives ``PIPELINE_TOOLS`` to the tools component. ``ALL_TOOLS``
is the full tool set of the app, in the order of the model tool list.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from hagent_app.agents.definition import (
    DecisionModelRef,
)
from hagent_app.pipeline.store import MAX_REASON
from hagent_app.scheduler.specs import Spec
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.executor import tools_with
from hagent_app.tools.model_check import check_known_model
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.store_tools import (
    ItemId,
    _agent_state,
    _check_owner,
    _require_supported,
    check_spec_skills,
)
from hagent_app.tools.stores import (
    PipelineStore,
)


class ReorderRulesArgs(Args):
    """Arguments of ``self.reorder_rules``."""

    rule_ids: Annotated[list[ItemId], Field(min_length=1, max_length=500)]


class SelfReorderRules(Tool):
    """Set the order in which the router tests the agent's rules."""

    name = "self.reorder_rules"
    group = "self"
    description = (
        "Set the order of your rules. Name each of your rules exactly once. "
        "The router tests rules in this order."
    )
    args_model = ReorderRulesArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ReorderRulesArgs
    ) -> Prepared:
        for rule_id in dict.fromkeys(args.rule_ids):
            await _check_owner(ctx, env, "rule", rule_id)
        return Prepared(args.model_dump(), tuple(args.rule_ids))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        order = await _agent_state(env).reorder_rules(ctx.agent.id, prepared.payload)
        return {"rule_ids": order}


class RollbackRuleArgs(Args):
    """Arguments of ``self.rollback_rule``."""

    rule_id: ItemId
    version: Annotated[int, Field(ge=1)]


class SelfRollbackRule(Tool):
    """Make an older version of one of the agent's rules the current one."""

    name = "self.rollback_rule"
    group = "self"
    description = (
        "Roll one of your rules back to an older version. The state of the "
        "rule does not change. Read the versions with memory.rule_stats."
    )
    args_model = RollbackRuleArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: RollbackRuleArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: RollbackRuleArgs = prepared.payload
        return await _agent_state(env).rollback_rule(
            ctx.agent.id, args.rule_id, args.version
        )


class BacktestRuleArgs(Args):
    """Arguments of ``self.backtest_rule``."""

    rule_id: ItemId
    version: Annotated[int, Field(ge=1)] | None = None
    days: Annotated[int, Field(ge=1, le=30)] | None = None
    limit: Annotated[int, Field(ge=1, le=1000)] | None = None
    live: bool = True


class SelfBacktestRule(Tool):
    """Test one version of one of the agent's rules against its history.

    The backtest writes nothing (design section 10.7). It replays the past
    invocations that an agent turn answered, and compares the rule result
    with the turn result through the agreement template of the rule. A rule
    with a decision action can cost one decision request for each matched
    invocation: ``limit`` sets the most matched invocations. The tool is
    marked as a write, because it costs money and changes the statistics:
    a test invocation records it but does not run it.
    """

    name = "self.backtest_rule"
    group = "self"
    description = (
        "Backtest one of your rules: run a rule version (default: the "
        "current one) against your past invocations of the last 'days' "
        "days (default 7), without writes, and compare each rule result "
        "with your past result through the rule's agreement template. "
        "Returns the agreement rate, the cost, the coverage (cases "
        "considered, matched, answered, declined, and matched/considered), "
        "notable cases, and up to 5 unmatched_samples with the values the "
        "match template saw. A decision "
        "rule can cost one decision request per matched invocation; set "
        "'limit' to cap them, or live=false to replay recorded answers only. "
        "A model-call handler makes one live model run per matched "
        "invocation: it samples at most 'limit' of them (default 20, at most "
        "50), refuses with budget_too_low when your remaining budget cannot "
        "pay them, and reports 'sampled' and 'case_limit'."
    )
    args_model = BacktestRuleArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: BacktestRuleArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: BacktestRuleArgs = prepared.payload
        result = await _agent_state(env).backtest_rule(
            ctx.agent,
            args.rule_id,
            args.model_dump(exclude={"rule_id"}, exclude_none=True),
        )
        return _backtest_summary(result)


class SetRuleStateArgs(Args):
    """Arguments of ``self.set_rule_state``."""

    rule_id: ItemId
    state: Literal["active", "shadow", "off"]


class SelfSetRuleState(Tool):
    """Set the state of one of the agent's rules (design section 10.9).

    ``shadow`` runs the rule on live invocations next to the agent turn,
    with no effect: it never answers and never writes. ``active`` promotes
    the rule: it answers invocations. ``off`` stops it.
    """

    name = "self.set_rule_state"
    group = "self"
    description = (
        "Set the state of one of your rules. 'shadow': the rule runs on "
        "each live invocation that an agent turn answers, but never answers "
        "and never writes; the runtime compares its result with your turn "
        "result through the agreement template (read the figures with "
        "memory.rule_stats). Decision, python and model-call shadow runs count "
        "towards your budget (a model-call handler runs in shadow on the trial "
        "sample rate only); template runs cost nothing. 'active': the rule "
        "answers invocations (promote a shadow rule when it agrees). "
        "'off': the rule stops. self.update returns the rule to draft: "
        "set the new version to shadow again to keep the comparison."
    )
    args_model = SetRuleStateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SetRuleStateArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SetRuleStateArgs = prepared.payload
        return await _agent_state(env).set_rule_state(
            ctx.agent.id, args.rule_id, args.state
        )


TemplateKind = Literal["match", "action", "result", "agreement"]
# The length limit of a rule template (``rules.templates.MAX_TEMPLATE``).
TemplateText = Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
_TEMPLATE_VARIABLES = frozenset(
    {"source", "inputs", "data", "context", "output", "answers", "result"}
    | {"rule_result", "agent_result"}
)


def _known_variables(value: dict[str, JsonValue] | None) -> dict[str, JsonValue] | None:
    if value is None:
        return None
    unknown = sorted(set(value) - _TEMPLATE_VARIABLES)
    if unknown:
        msg = f"unknown variables: {', '.join(unknown)}"
        raise ValueError(msg)
    return value


class TestTemplateArgs(Args):
    """Arguments of ``self.test_template``."""

    kind: TemplateKind = "match"
    template: TemplateText | None = None
    rule_id: ItemId | None = None
    version: Annotated[int, Field(ge=1)] | None = None
    invocation_id: ItemId | None = None
    variables: Annotated[
        dict[str, JsonValue] | None, AfterValidator(_known_variables)
    ] = None

    @model_validator(mode="after")
    def _check_source(self) -> TestTemplateArgs:
        if self.template is None and self.rule_id is None:
            msg = "give a template, or a rule_id to test one of its templates"
            raise ValueError(msg)
        return self


class SelfTestTemplate(Tool):
    """Render one rule template in the rule template sandbox (design 10.9).

    It writes nothing and calls no other tool. It reads states through the
    agent's scope, as a live rule does, and is bounded in size and time.
    """

    __test__ = False  # not a pytest test class

    name = "self.test_template"
    group = "self"
    description = (
        "Test a rule template (kind: match, action, result or agreement) in "
        "the rule template sandbox, without any effect. Give 'template', or "
        "'rule_id' (and 'version') to test that part of one of your rules. "
        "By default it renders against the current states and input values; "
        "give 'invocation_id' to render against one of your past invocations "
        "as a backtest replays it (recorded inputs, data, context and "
        "agent_result, now() at that time). 'variables' sets or replaces "
        "variables such as output or rule_result. Returns the rendered text "
        "and value (or the error), the variables used and the states of the "
        "entities that the template names."
    )
    args_model = TestTemplateArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: TestTemplateArgs
    ) -> Prepared:
        state = _agent_state(env)
        if args.rule_id is not None:
            await _check_owner(ctx, env, "rule", args.rule_id)
        if args.invocation_id is not None:
            owner = await state.invocation_owner(args.invocation_id)
            if owner != ctx.agent.id:
                raise ScopeDeniedError(
                    "not_owner", "the invocation does not belong to the agent"
                )
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: TestTemplateArgs = prepared.payload
        return await _agent_state(env).test_template(
            ctx.agent, args.model_dump(exclude_none=True)
        )


def _backtest_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """The backtest for the model: totals, coverage and notable cases.

    - ``coverage``: the cases considered, matched, answered and declined,
      and ``rate`` (matched / considered).
    - ``notable_cases``: at most 20 disagreed, error and skipped cases.
    - ``unmatched_samples``: at most 5 cases with no match, with the values
      that the match template saw (``seen``: source, inputs, data, context
      and the states of the entities that the template names).
    """
    summary = {k: v for k, v in result.items() if k != "cases"}
    all_cases = result.get("cases") or []
    summary["coverage"] = {
        "considered": result.get("candidates", 0),
        "matched": result.get("matched", 0),
        "answered": result.get("answered", 0),
        "declined": result.get("declined", 0),
        "rate": result.get("coverage"),
    }
    cases = [
        {k: v for k, v in c.items() if k != "seen"}
        for c in all_cases
        if c.get("outcome") in {"disagreed", "error", "skipped"}
    ]
    summary["notable_cases"] = cases[:20]
    unmatched = [
        {
            "invocation_id": c.get("invocation_id"),
            "invocation_at": c.get("invocation_at"),
            "seen": c.get("seen"),
        }
        for c in all_cases
        if c.get("outcome") == "no_match" and c.get("seen") is not None
    ]
    summary["unmatched_samples"] = unmatched[:5]
    if result.get("candidates") and not result.get("matched"):
        summary["note"] = (
            "the match template matched no case; read unmatched_samples to "
            "see the values it saw, and test it with self.test_template"
        )
    return summary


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
        "model of your decision rules) and your triggers. 'core' "
        "shows the parts of your core that "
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
            check_known_model(
                env,
                ref.provider,
                ref.model,
                decision=True,
                kind=ctx.agent.definition.kind,
            )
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


PIPELINE_TOOLS: tuple[Tool, ...] = (
    SelfReorderRules(),
    SelfRollbackRule(),
    SelfBacktestRule(),
    SelfSetRuleState(),
    SelfTestTemplate(),
    SelfGetPipeline(),
    SelfPipelineHistory(),
    SelfDiffPipeline(),
    SelfRollbackPipeline(),
    SelfSetPipelineSettings(),
    SelfChangePipeline(),
)
# Every tool of the app, with the pipeline tools in their place.
ALL_TOOLS: tuple[Tool, ...] = tools_with(PIPELINE_TOOLS)
