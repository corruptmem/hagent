"""The ``self`` tools for sub-agents (ADR 2026-11-22, task-51.5).

A **sub-agent** is an agent that this agent (its parent) creates and
controls. It has its own core, pipeline, history and private store, under
the guardrails of the parent: its core stays inside the parent's core, its
spend counts toward the parent's budget, and its model calls pass the
parent's guard.

The tools:

- ``self.list_sub_agents``, ``self.create_sub_agent``,
  ``self.update_sub_agent`` and ``self.delete_sub_agent`` manage the
  sub-agents and set their fallback instructions, model and skills, and
  other core fields inside the parent's core.
- ``self.message_sub_agent`` sends a message (an invocation with the source
  ``parent``) and can wait for the result.
- ``self.sub_agent_result`` and ``self.sub_agent_trace`` read the result
  and the trace of an invocation of a sub-agent.

The tools are in the ``self`` group. They are available only when the core
allows sub-agents (``guardrails.sub_agent_depth`` of 1 or more).

Scope: each tool takes the parent from the invocation, never from the model
arguments. ``authorize`` reads the live sub-agents of the parent (a read of
the agent tree) and refuses any other target with ``not_a_sub_agent``. It
builds the new core and refuses one that passes the parent's core with
``exceeds_parent``. It never acts: only ``run`` reaches the sub-agent
service (``ToolEnv.sub_agents``), and the agents store checks the bounds
against every ancestor again in the write transaction.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

from hagent_app.agents.bounds import (
    bound_errors,
    child_definition_data,
    inherit_limits,
    merge_core,
)
from hagent_app.agents.definition import (
    MAX_SKILL_REFS,
    AgentDefinition,
    ModelRef,
    SkillRef,
)
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import SubAgentAccess

MAX_MESSAGE_CHARS = 20_000
MAX_WAIT_SECONDS = 600

Ref = Annotated[str, StringConstraints(min_length=1, max_length=64)]
InvocationId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
Instructions = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]
Skills = Annotated[list[SkillRef], Field(max_length=MAX_SKILL_REFS)]


def _access(env: ToolEnv) -> SubAgentAccess:
    if env.sub_agents is None:
        msg = "the sub-agents are not available yet"
        raise ToolUnavailableError(msg)
    return env.sub_agents


async def _child(ctx: ToolContext, env: ToolEnv, ref: str) -> Any:
    """The live sub-agent of the invocation agent with this ID or name."""
    for agent in await _access(env).children(ctx.agent.id):
        if ref in {agent.id, agent.name}:
            return agent
    raise ScopeDeniedError(
        "not_a_sub_agent", f"{ref!r} is not a live sub-agent of this agent"
    )


async def _own_invocation(ctx: ToolContext, env: ToolEnv, invocation_id: str) -> None:
    """Refuse an invocation that is not of a live sub-agent of this agent."""
    access = _access(env)
    owner = await access.invocation_agent(invocation_id)
    children = {a.id for a in await access.children(ctx.agent.id)}
    if owner is None or owner not in children:
        raise ScopeDeniedError(
            "not_a_sub_agent",
            f"{invocation_id!r} is not an invocation of a sub-agent of this agent",
        )


def _definition(data: dict[str, Any]) -> AgentDefinition:
    try:
        return AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        parts = [
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
            for e in err.errors(include_url=False)[:10]
        ]
        raise ScopeDeniedError(
            "invalid_arguments", "the sub-agent core is not valid: " + "; ".join(parts)
        ) from err


def _check_bounds(
    child: AgentDefinition, ctx: ToolContext, own_store: str | None
) -> None:
    errors = bound_errors(child, ctx.definition, own_store_id=own_store)
    if errors:
        parts = [
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:10]
        ]
        raise ScopeDeniedError(
            "exceeds_parent",
            "the sub-agent core passes your core: " + "; ".join(parts),
        )


def _with_fields(  # noqa: PLR0913 - the fields of the tool arguments
    data: dict[str, Any],
    *,
    name: str | None,
    instructions: str | None,
    model: ModelRef | None,
    skills: list[SkillRef] | None,
    core: dict[str, Any] | None,
) -> dict[str, Any]:
    """Apply the core patch, then the named fields."""
    if core:
        data = merge_core(data, core)
    if name is not None:
        data["name"] = name
    if instructions is not None:
        data["instructions"] = instructions
    if model is not None:
        data.setdefault("models", {})["chat"] = model.model_dump(mode="json")
    if skills is not None:
        data["skills"] = [s.model_dump(mode="json") for s in skills]
    return data


def summary(agent: Any) -> dict[str, Any]:
    """The JSON form of a sub-agent for its parent."""
    definition = agent.definition
    return {
        "id": agent.id,
        "name": agent.name,
        "enabled": agent.enabled,
        "version": agent.version,
        "pipeline_version": agent.pipeline_version,
        "model": definition.models.chat.model_dump(mode="json"),
        "skills": [s.model_dump(mode="json") for s in definition.skills],
        "sub_agent_depth": definition.guardrails.sub_agent_depth,
    }


class SubAgentTool(Tool):
    """A sub-agent tool: in the ``self`` group, when sub-agents are allowed."""

    group = "self"

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.self_ and definition.guardrails.sub_agent_depth >= 1


# ------------------------------------------------------------------ manage


class NoArgs(Args):
    """No arguments."""


class SelfListSubAgents(SubAgentTool):
    """List the agent's sub-agents."""

    name = "self.list_sub_agents"
    description = (
        "List your sub-agents: agents that you created and control. Each has "
        "its own core, pipeline and history, under your guardrails: its core "
        "stays inside yours, its spend counts toward your budget, and its "
        "model calls count toward your limits."
    )
    args_model = NoArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: NoArgs) -> Prepared:
        _access(env)
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        children = await _access(env).children(ctx.agent.id)
        return {"sub_agents": [summary(a) for a in children]}


class CreateArgs(Args):
    """Arguments of ``self.create_sub_agent``."""

    name: Name
    instructions: Instructions
    model: ModelRef | None = None
    skills: Skills = Field(default_factory=list)
    core: dict[str, JsonValue] | None = None


CORE_HELP = (
    "'core' is an optional JSON merge patch of other core fields (the agent "
    "definition format: tools, inputs, outputs, knowledge, guardrails, "
    "budget, approval, result, concurrency, on_failure, scheduling, "
    "wake_up, ...). A value of null removes a field, so it takes its "
    "default; a limit that you set (max_model_calls, budget.daily_usd, "
    "workspace.quota_mb, the sandbox limits) then takes your value. The core "
    "must stay inside yours: the app refuses a tool "
    "group, a scope, a store, a model or a limit that you do not have "
    "(exceeds_parent). The manage group and Assist are always off."
)


class SelfCreateSubAgent(SubAgentTool):
    """Create a sub-agent."""

    name = "self.create_sub_agent"
    description = (
        "Create a sub-agent with its fallback instructions, model and skills. "
        "Without 'model', it uses your fallback model. It starts with a copy "
        "of your core, narrowed: no manage group, no Assist, no inputs, no "
        "outputs, no wake-up, your private store not attached (it gets its "
        "own), and a nesting depth one less than yours. "
        + CORE_HELP
        + " Talk to it with self.message_sub_agent, or call it from a "
        "handler with a sub_agent action."
    )
    args_model = CreateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: CreateArgs
    ) -> Prepared:
        _access(env)
        store = ctx.agent.private_store
        data = child_definition_data(ctx.definition, store.id if store else None)
        data = _with_fields(
            data,
            name=args.name,
            instructions=args.instructions,
            model=args.model,
            skills=args.skills,
            core=dict(args.core) if args.core else None,
        )
        definition = _definition(inherit_limits(data, ctx.definition))
        _check_bounds(definition, ctx, None)
        request = {
            "name": definition.name,
            "model": definition.models.chat.model_dump(mode="json"),
            "skills": [s.name for s in definition.skills],
            "core": sorted(args.core or {}),
        }
        return Prepared(request, definition)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        agent = await _access(env).create(ctx.agent, prepared.payload)
        return summary(agent)


class UpdateArgs(Args):
    """Arguments of ``self.update_sub_agent``."""

    sub_agent: Ref
    name: Name | None = None
    instructions: Instructions | None = None
    model: ModelRef | None = None
    skills: Skills | None = None
    core: dict[str, JsonValue] | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def _some(self) -> UpdateArgs:
        fields = (
            self.name,
            self.instructions,
            self.model,
            self.skills,
            self.core,
            self.enabled,
        )
        if all(f is None for f in fields):
            msg = "name at least one change"
            raise ValueError(msg)
        return self


class SelfUpdateSubAgent(SubAgentTool):
    """Change a sub-agent."""

    name = "self.update_sub_agent"
    description = (
        "Change a sub-agent (by ID or name): its name, fallback instructions, "
        "model, skills, other core fields, or turn it on or off ('enabled'). "
        + CORE_HELP
        + " The sub-agent owns its pipeline; this tool does not change it."
    )
    args_model = UpdateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: UpdateArgs
    ) -> Prepared:
        child = await _child(ctx, env, args.sub_agent)
        definition: AgentDefinition | None = None
        if any(
            v is not None
            for v in (args.name, args.instructions, args.model, args.skills, args.core)
        ):
            data = _with_fields(
                child.definition.to_data(),
                name=args.name,
                instructions=args.instructions,
                model=args.model,
                skills=args.skills,
                core=dict(args.core) if args.core else None,
            )
            definition = _definition(inherit_limits(data, ctx.definition))
            store = child.private_store
            _check_bounds(definition, ctx, store.id if store else None)
        request = {
            "sub_agent": child.id,
            "fields": sorted(
                k
                for k in ("name", "instructions", "model", "skills", "core", "enabled")
                if getattr(args, k) is not None
            ),
        }
        return Prepared(request, (child, definition, args.enabled))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        child, definition, enabled = prepared.payload
        agent = await _access(env).update(ctx.agent, child, definition, enabled)
        return summary(agent)


class DeleteArgs(Args):
    """Arguments of ``self.delete_sub_agent``."""

    sub_agent: Ref
    private_store: Literal["keep", "delete"] = "keep"


class SelfDeleteSubAgent(SubAgentTool):
    """Delete a sub-agent."""

    name = "self.delete_sub_agent"
    description = (
        "Delete a sub-agent (by ID or name) and its own sub-agents. Its "
        "history stays. 'private_store': keep (default; the store becomes a "
        "shared store that the user can delete) or delete."
    )
    args_model = DeleteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DeleteArgs
    ) -> Prepared:
        child = await _child(ctx, env, args.sub_agent)
        request = {"sub_agent": child.id, "private_store": args.private_store}
        return Prepared(request, (child, args.private_store))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        child, private_store = prepared.payload
        deleted = await _access(env).delete(ctx.agent, child, private_store)
        return {"deleted": deleted}


# ---------------------------------------------------------------- messages


class MessageArgs(Args):
    """Arguments of ``self.message_sub_agent``."""

    sub_agent: Ref
    text: Annotated[str, StringConstraints(max_length=MAX_MESSAGE_CHARS)] | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict)
    wait: bool = True
    timeout_seconds: Annotated[int, Field(ge=1, le=MAX_WAIT_SECONDS)] = 120

    @model_validator(mode="after")
    def _check(self) -> MessageArgs:
        if self.text is None and not self.data:
            msg = "give a text or data"
            raise ValueError(msg)
        if len(json.dumps(self.data, ensure_ascii=False)) > MAX_MESSAGE_CHARS:
            msg = f"data must be at most {MAX_MESSAGE_CHARS} characters of JSON"
            raise ValueError(msg)
        if "text" in self.data:
            msg = "put the text in 'text', not in data"
            raise ValueError(msg)
        return self


class SelfMessageSubAgent(SubAgentTool):
    """Send a message to a sub-agent."""

    name = "self.message_sub_agent"
    description = (
        "Send a message to a sub-agent (by ID or name): an invocation with "
        "source 'parent', with 'text' and 'data'. Its handlers, then its "
        "fallback, answer it. With wait (default), wait up to "
        "timeout_seconds and get the result; a message that still runs "
        "returns its invocation_id with status 'running'. Read it later with "
        "self.sub_agent_result, and see what happened with "
        "self.sub_agent_trace. The cost counts toward your budget."
    )
    args_model = MessageArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: MessageArgs
    ) -> Prepared:
        child = await _child(ctx, env, args.sub_agent)
        request = {
            "sub_agent": child.id,
            "text_chars": len(args.text or ""),
            "data_keys": sorted(args.data),
            "wait": args.wait,
        }
        return Prepared(request, (child, args))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        child, args = prepared.payload
        return await _access(env).message(
            ctx.agent,
            child,
            text=args.text,
            data=dict(args.data),
            parent_invocation=ctx.invocation_id,
            wait_seconds=float(args.timeout_seconds) if args.wait else None,
        )


class InvocationArgs(Args):
    """An invocation of a sub-agent."""

    invocation_id: InvocationId


class SelfSubAgentResult(SubAgentTool):
    """Read the result of a sub-agent invocation."""

    name = "self.sub_agent_result"
    description = (
        "Read the status and result of an invocation of one of your "
        "sub-agents (from self.message_sub_agent or a sub_agent handler)."
    )
    args_model = InvocationArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: InvocationArgs
    ) -> Prepared:
        await _own_invocation(ctx, env, args.invocation_id)
        return Prepared({"invocation_id": args.invocation_id}, args.invocation_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _access(env).result(ctx.agent, prepared.payload)


class SelfSubAgentTrace(SubAgentTool):
    """Read the trace of a sub-agent invocation."""

    name = "self.sub_agent_trace"
    description = (
        "Read the trace of an invocation of one of your sub-agents: the "
        "handler chain with the reason of each handler that declined or "
        "failed, its turns with their tool calls, and the invocations that "
        "it sent to its own sub-agents."
    )
    args_model = InvocationArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: InvocationArgs
    ) -> Prepared:
        await _own_invocation(ctx, env, args.invocation_id)
        return Prepared({"invocation_id": args.invocation_id}, args.invocation_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _access(env).trace(ctx.agent, prepared.payload)


SUB_AGENT_TOOLS: tuple[Tool, ...] = (
    SelfListSubAgents(),
    SelfCreateSubAgent(),
    SelfUpdateSubAgent(),
    SelfDeleteSubAgent(),
    SelfMessageSubAgent(),
    SelfSubAgentResult(),
    SelfSubAgentTrace(),
)
