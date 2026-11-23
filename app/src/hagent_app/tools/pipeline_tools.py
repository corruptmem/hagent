"""The ``self`` tools for the agent's own pipeline (ADR 2026-11-22).

The pipeline is the agent-owned configuration: the ordered handlers and
their settings, in versions with history and rollback. These tools read the
pipeline, compare versions, roll back, and change the settings. The rule
tools in ``tools/store_tools.py`` change the rule handlers, and each such
change records a pipeline version too.

Scope: each tool takes the agent ID from the invocation, never from the
model arguments, so an agent can only read and change its own pipeline. No
tool here changes the core (the definition). ``self.set_pipeline_settings``
checks each model against the model allowlist of the core in ``authorize``,
before any store call; the service checks it again against the live core
in the write transaction.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import ConfigDict, Field, StringConstraints

from hagent_app.agents.definition import AgentDefinition, DecisionModelRef
from hagent_app.agents.pipeline import PipelineSettings, settings_errors
from hagent_app.pipeline.store import MAX_REASON
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import PipelineStore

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
        "(each rule with its version and state), the settings (the decision "
        "model of your decision rules), your schedules and subscriptions, "
        "and your minimum wake-up. 'core' shows the parts of your core that "
        "limit the pipeline (read only): the model allowlist and the other "
        "guardrails. An invocation passes the handlers in order; the first "
        "that answers ends it; the rest goes to you. The app enforces the "
        "guardrails: it refuses a handler model call outside the allowlist "
        "or its limits, and pipeline changes past your daily limit. It rolls "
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
        "model (provider and model) of your decision rules, or null. It "
        "must be in the model allowlist of your core (self.get_pipeline "
        "shows core.guardrails.models). The change is a new pipeline version "
        "with your reason. It takes effect from the next invocation."
    )
    args_model = SettingsArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SettingsArgs
    ) -> Prepared:
        settings = PipelineSettings(decision_model=args.decision_model)
        errors = settings_errors(ctx.definition, settings)
        if errors:
            raise ScopeDeniedError("model_not_allowed", "; ".join(errors))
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


REMOVED_MESSAGE = (
    "{name} was removed with the flexible review (task-51.1). For a review "
    "at a time you choose, use self.create with a timer or cron schedule and "
    'review: true, for example {{"type": "timer", "delay_seconds": 3600, '
    '"review": true}}. The minimum wake-up of your core also invokes you '
    "when you had no invocation for its interval."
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


PIPELINE_TOOLS: tuple[Tool, ...] = (
    SelfGetPipeline(),
    SelfPipelineHistory(),
    SelfDiffPipeline(),
    SelfRollbackPipeline(),
    SelfSetPipelineSettings(),
    RemovedGetNextReview(),
    RemovedSetNextReview(),
)
