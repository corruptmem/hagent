"""The change tools of the ``manage`` group (task-31.2).

The change tools change agents, the rules and triggers of
any agent, knowledge stores and files, and the installation settings. They
use the same service code as the management API. The standard approval
flow (design section 8) decides which call needs approval first:
``approval.tools`` can name each change tool, ``manage.*`` or ``manage``.

Each tool has two steps:

1. ``authorize`` asks ``ManageWriter`` for a plan. The plan step only
   reads. It validates the arguments with the validation of the management
   API, merges the change into the current state and computes the diff
   (design section 8). The result is a ``ChangePlan``: frozen JSON text of
   the result that runs, a base token of the current state and the diff.
   The approval request stores the diff, so the approver sees the change
   that runs.
2. ``run`` gives the same plan to ``ManageWriter.apply``. The writer checks
   the base token again and makes the change. It records the acting agent
   and, for an approved call, the approver.

``Prepared.recheck`` runs after an accept. If the target changed during
the approval, the call fails with ``approval_stale``.

Terms:

- **Merge patch**: a JSON object that names only the changed fields
  (RFC 7386). A field set to ``null`` returns to its default.
- **Base token**: the part of the current state that the change depends
  on, for example the definition version.

There are no other limits. A change tool can change any agent, also the
agent that calls it, its approval settings and the installation settings.
The approval of ``manage.update_agent`` protects the approval list itself:
a call that removes an approval needs approval when the current definition
asks for it, because the executor checks the definition of the invocation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal, Protocol

from pydantic import Field, JsonValue, StringConstraints, model_validator

from hagent_app.settings.model import OPERATOR_ONLY_SETTINGS, PERSON_ONLY_SETTINGS
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.manage import GROUP, HexId, ShortText, Version
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.store_tools import (
    SPEC_CHECKS,
    PathArg,
    Text,
    require_current_kind,
)
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent

# ``schedule`` and ``subscription`` are the kinds before TASK-160: old
# ``manage_changes`` rows keep them, and a call with one fails with
# ``renamed``.
type TargetKind = Literal[
    "agent",
    "rule",
    "trigger",
    "schedule",
    "subscription",
    "store",
    "file",
    "settings",
]
type ItemKind = Literal["rule", "trigger", "schedule", "subscription"]

# The marker that ``fit`` adds to clipped text, and the placeholder that
# replaces a secret in a read result. A change must not write either back.
CUT_MARKER = re.compile(r" \[cut: \d+ more characters\]|\[redacted\]")


@dataclass(frozen=True, slots=True)
class ChangePlan:
    """A checked change, frozen as JSON text.

    ``action`` names the change, for example ``agent.update``.
    ``payload`` is the result that ``apply`` writes. ``base`` is the base
    token. ``diff`` is the change against the current state, for the
    approver. The fields are text, so nothing can change them after the
    plan step.
    """

    action: str
    target_kind: TargetKind
    target_id: str | None
    payload_json: str
    base_json: str
    diff_json: str
    target_path: str | None = None
    owner_id: str | None = None

    @property
    def payload(self) -> Any:
        """A fresh copy of the payload."""
        return json.loads(self.payload_json)

    @property
    def base(self) -> Any:
        """A fresh copy of the base token."""
        return json.loads(self.base_json)

    @property
    def diff(self) -> dict[str, Any]:
        """A fresh copy of the diff."""
        data: dict[str, Any] = json.loads(self.diff_json)
        return data


@dataclass(frozen=True, slots=True)
class ChangeRecord:
    """Who makes a change: for the change record (``manage_changes``)."""

    actor_agent_id: str
    tool: str
    invocation_id: str | None = None
    approval_id: str | None = None
    approved_by: str | None = None


class ManageWriter(Protocol):
    """The write path of the ``manage`` change tools.

    Only the tools of this module use it. The executor refuses each of
    them for a definition without the ``manage`` group, before
    ``authorize`` runs.

    A ``plan_*`` method only reads. It raises ``StoreError`` with the code
    and message of the management API for a validation error or a target
    that does not exist. ``apply`` writes a plan. ``stale`` returns why the
    target no longer matches the base token of a plan, or ``None``.
    """

    async def agent(self, agent_id: str) -> Agent:
        """The live agent, for the scope checks of item specs."""
        ...

    async def plan_create_agent(self, patch: Mapping[str, Any]) -> ChangePlan:
        """A new agent: the merge patch over the new-agent defaults."""
        ...

    async def plan_update_agent(
        self, agent_id: str, base_version: int, patch: Mapping[str, Any]
    ) -> ChangePlan:
        """A new definition version: the merge patch over the current one."""
        ...

    async def plan_copy_agent(self, agent_id: str, name: str | None) -> ChangePlan:
        """A copy of an agent."""
        ...

    async def plan_agent_enabled(self, agent_id: str, enabled: bool) -> ChangePlan:
        """Turn an agent on or off."""
        ...

    async def plan_delete_agent(
        self, agent_id: str, private_store: Literal["keep", "delete"]
    ) -> ChangePlan:
        """Delete an agent."""
        ...

    async def plan_create_item(
        self, agent: Agent, kind: ItemKind, spec: Mapping[str, Any]
    ) -> ChangePlan:
        """A new rule or trigger with a checked spec."""
        ...

    async def plan_update_item(
        self, agent: Agent, kind: ItemKind, item_id: str, spec: Mapping[str, Any]
    ) -> ChangePlan:
        """A new spec for a rule or trigger."""
        ...

    async def plan_item_enabled(
        self, agent: Agent, kind: ItemKind, item_id: str, enabled: bool
    ) -> ChangePlan:
        """Turn a rule or trigger on or off."""
        ...

    async def plan_rule_state(
        self, agent: Agent, rule_id: str, state: str
    ) -> ChangePlan:
        """Set a rule to active, shadow or off."""
        ...

    async def plan_delete_item(
        self, agent: Agent, kind: ItemKind, item_id: str
    ) -> ChangePlan:
        """Delete a rule or trigger."""
        ...

    async def plan_create_store(
        self, name: str, description: str, size_limit: int | None
    ) -> ChangePlan:
        """A new shared knowledge store."""
        ...

    async def plan_update_store(
        self,
        store_id: str,
        name: str | None,
        description: str | None,
        size_limit: int | None,
    ) -> ChangePlan:
        """A new name, description or size limit of a store."""
        ...

    async def plan_write_file(
        self, store_id: str, path: str, content: str, base_version: int | None
    ) -> ChangePlan:
        """The whole new text of a file in a store."""
        ...

    async def plan_settings(self, changes: Mapping[str, Any]) -> ChangePlan:
        """A change of the installation settings. API keys are not settings."""
        ...

    async def stale(self, plan: ChangePlan) -> str | None:
        """Why the target changed since the plan step, or ``None``."""
        ...

    async def apply(self, plan: ChangePlan, record: ChangeRecord) -> dict[str, Any]:
        """Make the change of the plan and record it."""
        ...


def _writer(env: ToolEnv) -> ManageWriter:
    if env.manage_writer is None:
        msg = "the management changes are not available"
        raise ToolUnavailableError(msg)
    return env.manage_writer


def _no_cut_text(value: Any, where: str) -> None:
    """Refuse a change that holds clipped text from a read tool."""
    if isinstance(value, str):
        if CUT_MARKER.search(value):
            raise StoreError(
                "clipped_text",
                f"{where} holds clipped or redacted text from a read tool; "
                "read the full text with manage.read_text and send the whole "
                "value without a [cut: ...] or [redacted] marker",
            )
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _no_cut_text(item, f"{where}.{key}")
    elif isinstance(value, list):
        for item in value:
            _no_cut_text(item, where)


# ------------------------------------------------------------------ base


class ManageChangeTool(Tool):
    """The base of the ``manage`` change tools.

    The group is the scope: the executor refuses the tool when the group
    is off, before ``authorize`` runs. ``plan`` makes the plan. ``run``
    applies the plan of ``authorize`` and never the raw arguments.
    """

    group: ClassVar[str] = GROUP
    writes: ClassVar[bool] = True
    audited: ClassVar[bool] = True

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        writer = _writer(env)
        plan = await self.plan(writer, ctx, env, args)
        diff = plan.diff
        if len(plan.diff_json) > MAX_DIFF_CHARS:
            # Never hide a part of a change from the approver.
            raise StoreError(
                "change_too_large",
                f"the change is larger than {MAX_DIFF_CHARS} characters; "
                "split it into smaller changes",
            )

        async def recheck() -> str | None:
            return await writer.stale(plan)

        request = {
            "action": plan.action,
            "target": diff.get("target"),
            "payload": plan.payload,
        }
        return Prepared(request, plan, diff=diff, recheck=recheck)

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        """Make the plan. Subclasses implement it."""
        raise NotImplementedError

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        plan: ChangePlan = prepared.payload
        record = ChangeRecord(
            actor_agent_id=ctx.agent.id,
            tool=self.name,
            invocation_id=ctx.invocation_id,
            approval_id=prepared.approval_id,
            approved_by=prepared.approved_by,
        )
        try:
            return await _writer(env).apply(plan, record)
        except StoreError as err:
            if err.code == "stale":
                # The target changed after the plan step.
                code = (
                    "approval_stale"
                    if prepared.approval_id is not None
                    else "version_conflict"
                )
                raise StoreError(code, err.message) from err
            raise


# The largest diff that an approval request holds.
MAX_DIFF_CHARS = 400_000

Patch = dict[str, JsonValue]
Spec = dict[str, JsonValue]
ItemId = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Description = Annotated[str, StringConstraints(max_length=2000)]


# ----------------------------------------------------------------- agents


# ---------------------------------------------------------- the core


def _own_core(ctx: ToolContext, agent_id: str) -> None:
    """Refuse a change of the calling agent's own core (ADR 2026-11-22).

    The definition is the core of an agent: the user owns it, and the agent
    cannot change it through any tool. An agent with the ``manage`` group
    can still change the core of other agents, with approval.
    """
    if agent_id == ctx.agent.id:
        raise ScopeDeniedError(
            "core_owned_by_user",
            "an agent cannot change or delete its own core (its definition); "
            "a person changes it in the management UI",
        )


def inherited_core_settings(definition: AgentDefinition) -> frozenset[str]:
    """The settings that would widen a guardrail of the agent's own core.

    The ADR rule is that the agent cannot widen a guardrail. The settings
    that set a limit of the agent are the installation budget, the sandbox
    ceiling, the price overrides (the cost that budgets count), the
    approval settings (who approves held calls), and the default agent
    budget when the definition sets no budget of its own. Other settings
    (prompts, cache, quotas) widen no limit, and a person approves each
    ``manage`` change by default.
    """
    names = {
        "installation_daily_budget_usd",
        "sandbox_limits",
        # Lower prices let every budget buy more; other approvers can let
        # held calls of the agent through.
        "price_overrides",
        "approvals",
    }
    if definition.budget.daily_usd is None:
        names.add("agent_daily_budget_usd")
    return frozenset(names)


class CreateAgentArgs(Args):
    """Arguments of ``manage.create_agent``."""

    definition: Patch


class CreateAgent(ManageChangeTool):
    """Create an agent."""

    name = "manage.create_agent"
    description = (
        "Create an agent. definition is a merge patch over the defaults of a "
        "new agent: give name, instructions, models and the fields that "
        "differ from the defaults. The result names the new agent ID."
    )
    args_model = CreateAgentArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        _no_cut_text(args.definition, "definition")
        return await writer.plan_create_agent(args.definition)


class UpdateAgentArgs(Args):
    """Arguments of ``manage.update_agent``."""

    agent_id: HexId
    base_version: Version
    changes: Patch


class UpdateAgent(ManageChangeTool):
    """Change the definition of an agent."""

    name = "manage.update_agent"
    description = (
        "Change the definition (the core) of another agent. changes is a "
        "merge patch over the current definition: name only the fields to "
        "change; null returns a field to its default; a list replaces the "
        "whole list. base_version is the version that you read. The change "
        "also covers the approval settings and tool scopes. You cannot "
        "change your own definition: a person owns it. "
        "Send whole text values: read long text with manage.read_text."
    )
    args_model = UpdateAgentArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        _own_core(ctx, args.agent_id)
        _no_cut_text(args.changes, "changes")
        return await writer.plan_update_agent(
            args.agent_id, args.base_version, args.changes
        )


class CopyAgentArgs(Args):
    """Arguments of ``manage.copy_agent``."""

    agent_id: HexId
    name: ShortText | None = None


class CopyAgent(ManageChangeTool):
    """Copy an agent."""

    name = "manage.copy_agent"
    description = (
        "Copy another agent with its definition. The copy gets its own "
        "private store. Without a name, the app picks a free name. You "
        "cannot copy yourself."
    )
    args_model = CopyAgentArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        # A copy of the caller is a twin outside the rule on its own core:
        # manage.update_agent could then widen the twin (task-51.4).
        _own_core(ctx, args.agent_id)
        return await writer.plan_copy_agent(args.agent_id, args.name)


class AgentEnabledArgs(Args):
    """Arguments of ``manage.set_agent_enabled``."""

    agent_id: HexId
    enabled: bool


class SetAgentEnabled(ManageChangeTool):
    """Turn an agent on or off."""

    name = "manage.set_agent_enabled"
    description = "Turn an agent on or off."
    args_model = AgentEnabledArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        return await writer.plan_agent_enabled(args.agent_id, args.enabled)


class DeleteAgentArgs(Args):
    """Arguments of ``manage.delete_agent``."""

    agent_id: HexId
    private_store: Literal["keep", "delete"]


class DeleteAgent(ManageChangeTool):
    """Delete an agent."""

    name = "manage.delete_agent"
    description = (
        "Delete an agent. private_store says whether to keep its private "
        "store as a shared store or to delete it."
    )
    args_model = DeleteAgentArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        _own_core(ctx, args.agent_id)
        return await writer.plan_delete_agent(args.agent_id, args.private_store)


# ----------------------------------------------- rules and triggers


async def _target(writer: ManageWriter, agent_id: str) -> tuple[Agent, ToolContext]:
    """The target agent and a context with its definition.

    The spec checks of the ``self`` tools read the scope of the context.
    A spec for agent X must pass the scope of X, not of the calling agent.
    """
    agent = await writer.agent(agent_id)
    return agent, ToolContext(agent=agent)


def _check_spec(
    tctx: ToolContext, env: ToolEnv, kind: ItemKind, spec: Spec
) -> dict[str, Any]:
    _no_cut_text(spec, "spec")
    require_current_kind(kind)
    check = SPEC_CHECKS.get(kind)
    if check is None:
        raise StoreError("not_supported", f"{kind} specs are not supported")
    return check(tctx, env, spec)


class CreateItemArgs(Args):
    """Arguments of ``manage.create_agent_item``."""

    agent_id: HexId
    kind: ItemKind
    spec: Spec


class CreateAgentItem(ManageChangeTool):
    """Create a rule or trigger for any agent."""

    name = "manage.create_agent_item"
    description = (
        "Create a rule or a trigger for an agent. The spec "
        "has the form of self.create, and it must pass the scope of that "
        "agent, not of the calling agent."
    )
    args_model = CreateItemArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        agent, tctx = await _target(writer, args.agent_id)
        spec = _check_spec(tctx, env, args.kind, args.spec)
        return await writer.plan_create_item(agent, args.kind, spec)


class UpdateItemArgs(Args):
    """Arguments of ``manage.update_agent_item``."""

    agent_id: HexId
    kind: ItemKind
    item_id: ItemId
    spec: Spec


class UpdateAgentItem(ManageChangeTool):
    """Change a rule or trigger of any agent."""

    name = "manage.update_agent_item"
    description = (
        "Replace the spec of a rule or a trigger of an "
        "agent. A rule gets a new version in the state draft. The spec must "
        "pass the scope of that agent."
    )
    args_model = UpdateItemArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        agent, tctx = await _target(writer, args.agent_id)
        spec = _check_spec(tctx, env, args.kind, args.spec)
        return await writer.plan_update_item(agent, args.kind, args.item_id, spec)


class ItemEnabledArgs(Args):
    """Arguments of ``manage.set_agent_item_enabled``.

    Give ``enabled``, or ``rule_state`` for a rule (task-42).
    """

    agent_id: HexId
    kind: ItemKind
    item_id: ItemId
    enabled: bool | None = None
    rule_state: Literal["active", "shadow", "off"] | None = None

    @model_validator(mode="after")
    def _one_change(self) -> ItemEnabledArgs:
        if (self.enabled is None) == (self.rule_state is None):
            msg = "give enabled, or rule_state for a rule"
            raise ValueError(msg)
        if self.rule_state is not None and self.kind != "rule":
            msg = "rule_state is for a rule only"
            raise ValueError(msg)
        return self


class SetAgentItemEnabled(ManageChangeTool):
    """Turn a rule or trigger of any agent on or off."""

    name = "manage.set_agent_item_enabled"
    description = (
        "Turn a rule or a trigger of an agent on or off. "
        "A rule that is turned on becomes active. For a rule, give "
        "rule_state instead of enabled to set active, shadow or off: a "
        "shadow rule runs next to the agent turn with no effect."
    )
    args_model = ItemEnabledArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        require_current_kind(args.kind)
        agent, _ = await _target(writer, args.agent_id)
        if args.rule_state is not None:
            return await writer.plan_rule_state(agent, args.item_id, args.rule_state)
        return await writer.plan_item_enabled(
            agent, args.kind, args.item_id, bool(args.enabled)
        )


class DeleteItemArgs(Args):
    """Arguments of ``manage.delete_agent_item``."""

    agent_id: HexId
    kind: ItemKind
    item_id: ItemId


class DeleteAgentItem(ManageChangeTool):
    """Delete a rule or trigger of any agent."""

    name = "manage.delete_agent_item"
    description = "Delete a rule or a trigger of an agent."
    args_model = DeleteItemArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        require_current_kind(args.kind)
        agent, _ = await _target(writer, args.agent_id)
        return await writer.plan_delete_item(agent, args.kind, args.item_id)


# -------------------------------------------------------------- knowledge

SizeLimit = Annotated[int, Field(ge=1, le=10**12)]


class CreateStoreArgs(Args):
    """Arguments of ``manage.create_store``."""

    name: ShortText
    description: Description = ""
    size_limit: SizeLimit | None = None


class CreateStore(ManageChangeTool):
    """Create a shared knowledge store."""

    name = "manage.create_store"
    description = (
        "Create a shared knowledge store. Attach it to an agent with "
        "manage.update_agent (definition field knowledge)."
    )
    args_model = CreateStoreArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        return await writer.plan_create_store(
            args.name, args.description, args.size_limit
        )


class UpdateStoreArgs(Args):
    """Arguments of ``manage.update_store``."""

    store_id: HexId
    name: ShortText | None = None
    description: Description | None = None
    size_limit: SizeLimit | None = None


class UpdateStore(ManageChangeTool):
    """Change a knowledge store."""

    name = "manage.update_store"
    description = "Change the name, the description or the size limit of a store."
    args_model = UpdateStoreArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        return await writer.plan_update_store(
            args.store_id, args.name, args.description, args.size_limit
        )


class WriteFileArgs(Args):
    """Arguments of ``manage.write_file``."""

    store_id: HexId
    path: PathArg
    content: Text
    base_version: Version | None = None


class WriteFile(ManageChangeTool):
    """Write the whole text of a file in any store."""

    name = "manage.write_file"
    description = (
        "Write the whole text of a file in a knowledge store. Without "
        "base_version the file must not exist. To change a file, give the "
        "version that you read and the whole new text (manage.read_text "
        "reads the full text). Documents cannot be changed."
    )
    args_model = WriteFileArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        _no_cut_text(args.content, "content")
        return await writer.plan_write_file(
            args.store_id, args.path, args.content, args.base_version
        )


# --------------------------------------------------------------- settings


class ChangeSettingsArgs(Args):
    """Arguments of ``manage.change_settings``."""

    changes: Annotated[Patch, Field(min_length=1)]


class ChangeSettings(ManageChangeTool):
    """Change the installation settings."""

    name = "manage.change_settings"
    description = (
        "Change the installation settings, as PATCH api/settings does. Name "
        "only the settings to change; null returns a setting to its "
        "default. The approval settings (approvers, notify services, time "
        "limit) are settings too. API keys are not: only a person can set "
        "them in the management UI. Only a person can change code_agents, "
        "installation_daily_budget_usd, approvals, sandbox_limits and "
        "allowed_models."
    )
    args_model = ChangeSettingsArgs

    async def plan(
        self, writer: ManageWriter, ctx: ToolContext, env: ToolEnv, args: Any
    ) -> ChangePlan:
        person_only = sorted(set(args.changes) & PERSON_ONLY_SETTINGS)
        if person_only:
            raise ScopeDeniedError(
                "person_only_setting",
                f"only a person can change these settings: {', '.join(person_only)}; "
                "a person changes them in the management UI",
            )
        backstop = sorted(set(args.changes) & OPERATOR_ONLY_SETTINGS)
        if backstop:
            raise ScopeDeniedError(
                "operator_only_setting",
                "these settings are backstops of the operator: "
                f"{', '.join(backstop)}; a person changes them in the management UI",
            )
        own = sorted(set(args.changes) & inherited_core_settings(ctx.definition))
        if own:
            raise ScopeDeniedError(
                "core_owned_by_user",
                f"these settings set a limit of your own core: {', '.join(own)}; "
                "a person changes them in the management UI",
            )
        _no_cut_text(args.changes, "changes")
        return await writer.plan_settings(args.changes)


MANAGE_CHANGE_TOOLS: tuple[Tool, ...] = (
    CreateAgent(),
    UpdateAgent(),
    CopyAgent(),
    SetAgentEnabled(),
    DeleteAgent(),
    CreateAgentItem(),
    UpdateAgentItem(),
    SetAgentItemEnabled(),
    DeleteAgentItem(),
    CreateStore(),
    UpdateStore(),
    WriteFile(),
    ChangeSettings(),
)
