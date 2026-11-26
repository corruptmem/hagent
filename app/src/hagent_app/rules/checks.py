"""Scope checks of rule specs (design sections 8, 10.1 and 10.5).

``check_rule_spec`` is the ``SPEC_CHECKS`` entry for the kind ``rule``. The
``self.create`` and ``self.update`` tools call it before they reach the
store. The rule stage calls ``check_writes`` again before each run, and
runs every context item and write through the tool executor, so a scope
that shrank after the rule was written takes effect at once.

Checks at create time:

- The spec validates against ``RuleSpec``. Unknown keys fail.
- Each template is in the supported subset (``check_template``).
- A decision action needs a decision model: its own ``model`` or the
  decision model of the pipeline settings. The model must be in the model
  allowlist of the core (``model_not_allowed``).
- A model action (model-call handler) needs a chat model that the core
  allows (``AgentDefinition.allows_model``), and each tool that it
  names must exist (``unknown_tool``) and be on in the core (``tool_off``).
  ``check_handler_skills`` checks that each skill reference resolves for
  the agent (``skill_not_found``). The stage checks the model and the
  tools again before each run.
- A python action needs ``tools.sandbox`` in the definition
  (``sandbox_off``) and a sandbox that works (``sandbox_unavailable``).
- A ``history`` item names entities in the read scope.
- An ``action_response`` item names a service that only returns data, and
  the call passes ``check_service_call`` and needs no approval.
- A ``store_file`` item names an attached store and a safe path.
- Each write passes ``check_service_call`` with placeholder data values,
  and needs no approval. Rules cannot wait for approval.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from hagent_app.rules.python import sandbox_problem
from hagent_app.rules.spec import (
    ALL_AGENT_TOOLS,
    ActionResponseItem,
    DecisionAction,
    HistoryItem,
    ModelAction,
    OutputWriteSpec,
    PythonAction,
    RuleSpec,
    StoreFileItem,
    WriteSpec,
)
from hagent_app.rules.templates import TemplateError, check_template
from hagent_app.tools.base import Prepared, ToolContext, ToolEnv
from hagent_app.tools.executor import ALL_TOOLS, needs_approval
from hagent_app.tools.ha_tools import (
    CallService,
    group_members,
    require_states,
    scope_of,
    snapshot_or_none,
)
from hagent_app.tools.output_tools import OutputSet
from hagent_app.tools.registry import RegistryUnavailableError
from hagent_app.tools.scope import (
    ScopeDeniedError,
    admin_entities,
    check_read,
    check_service_call,
)

_CALL_SERVICE = CallService()
_OUTPUT_SET = OutputSet()


def parse_spec(spec: Any) -> RuleSpec:
    """Validate a spec. Raise ``ScopeDeniedError`` with ``invalid_spec``."""
    try:
        return RuleSpec.model_validate(spec)
    except ValidationError as err:
        parts = []
        for item in err.errors(include_url=False, include_context=False)[:5]:
            loc = ".".join(str(p) for p in item["loc"]) or "spec"
            parts.append(f"spec.{loc}: {item['msg']}")
        raise ScopeDeniedError("invalid_spec", "; ".join(parts)) from err


def check_rule_spec(ctx: ToolContext, env: ToolEnv, spec: Any) -> dict[str, Any]:
    """Check a rule spec for ``self.create`` and ``self.update``."""
    rule = parse_spec(spec)
    for place, source in rule.templates():
        try:
            check_template(source)
        except TemplateError as err:
            raise ScopeDeniedError("invalid_template", f"{place}: {err}") from err
    if isinstance(rule.action, DecisionAction):
        check_decision_model(ctx, rule.action)
    if isinstance(rule.action, ModelAction):
        check_model_action(ctx, rule.action)
    if isinstance(rule.action, PythonAction):
        problem = sandbox_problem(ctx.definition, env)
        if problem is not None:
            raise ScopeDeniedError(*problem)
    for item in rule.context:
        if isinstance(item, HistoryItem):
            check_read(scope_of(ctx, env), item.entity_ids)
        elif isinstance(item, ActionResponseItem):
            check_action_response(ctx, env, item)
        elif isinstance(item, StoreFileItem):
            _check_store(ctx, item)
    check_writes(ctx, env, rule)
    return rule.to_data()


def check_decision_model(ctx: ToolContext, action: DecisionAction) -> None:
    """Check the decision model of a decision-model handler."""
    ref = action.model or ctx.agent.pipeline.settings.decision_model
    if ref is None:
        raise ScopeDeniedError(
            "no_decision_model",
            "a decision action needs a decision model: set action.model, or the "
            "decision model of the pipeline settings (self.set_pipeline_settings)",
        )
    if not ctx.definition.allows_model(ref.provider, ref.model):
        raise ScopeDeniedError(
            "model_not_allowed",
            f"the decision model {ref.provider}/{ref.model} is not in the model "
            "allowlist of the core (guardrails.models)",
        )


_TOOLS = {tool.name: tool for tool in ALL_TOOLS}


def check_model_action(ctx: ToolContext, action: ModelAction) -> None:
    """Check the model and the tools of a model-call handler."""
    ref = action.model
    if not ctx.definition.allows_model(ref.provider, ref.model):
        raise ScopeDeniedError(
            "model_not_allowed",
            f"{ref.provider}/{ref.model} is not the fallback model, the summary "
            "model or in the model allowlist of the core (guardrails.models)",
        )
    for name in action.tools:
        if name == ALL_AGENT_TOOLS:
            continue
        tool = _TOOLS.get(name)
        if tool is None:
            raise ScopeDeniedError("unknown_tool", f"no tool named {name!r}")
        if not tool.available(ctx.definition):
            raise ScopeDeniedError(
                "tool_off", f"the core of the agent does not turn on {name}"
            )


async def check_handler_sub_agent(ctx: ToolContext, env: ToolEnv, spec: Any) -> None:
    """Check that a sub-agent handler names a live sub-agent of the agent.

    ``spec`` is a spec that ``check_rule_spec`` returned. Raise
    ``ScopeDeniedError`` with ``not_a_sub_agent`` (task-51.5). The rule stage
    checks it again at each run.
    """
    action = spec.get("action") if isinstance(spec, dict) else None
    if not isinstance(action, dict) or action.get("type") != "sub_agent":
        return
    ref = action.get("sub_agent")
    if env.sub_agents is None:
        raise ScopeDeniedError("not_a_sub_agent", "the sub-agents are not available")
    children = await env.sub_agents.children(ctx.agent.id)
    if not any(ref in {a.id, a.name} for a in children):
        raise ScopeDeniedError(
            "not_a_sub_agent", f"{ref!r} is not a live sub-agent of this agent"
        )


async def check_handler_skills(ctx: ToolContext, env: ToolEnv, spec: Any) -> None:
    """Check that each skill of a model-call handler resolves for the agent.

    ``spec`` is a spec that ``check_rule_spec`` returned. The skill library
    shows only the skills in the owner chain of the agent. Raise
    ``ScopeDeniedError`` with ``skill_not_found``.
    """
    action = spec.get("action") if isinstance(spec, dict) else None
    if not isinstance(action, dict) or action.get("type") != "model":
        return
    refs = action.get("skills") or []
    if not refs:
        return
    if env.skills is None:
        raise ScopeDeniedError("skill_not_found", "the skill library is not available")
    for ref in refs:
        found = await env.skills.resolve(ctx.agent.id, ref["name"])
        version = (
            None
            if found is None
            else await env.skills.read_version(found.skill.id, ref.get("version"))
        )
        if version is None:
            label = ref["name"]
            if ref.get("version") is not None:
                label += f" version {ref['version']}"
            raise ScopeDeniedError(
                "skill_not_found", f"the agent cannot see the skill {label}"
            )


def _check_store(ctx: ToolContext, item: StoreFileItem) -> None:
    # Imported here: store_tools loads this module lazily (import cycle).
    from hagent_app.tools.store_tools import _attachment, _safe_path  # noqa: PLC0415

    if not ctx.definition.tools.enabled("knowledge"):
        raise ScopeDeniedError("tool_off", "the knowledge tools are off")
    _attachment(ctx, item.store_id)
    try:
        _safe_path(item.path)
    except ValueError as err:
        raise ScopeDeniedError("invalid_spec", str(err)) from err


def _prepared(  # noqa: PLR0913 - mirrors check_service_call
    ctx: ToolContext,
    env: ToolEnv,
    service: str,
    *,
    data: dict[str, Any] | None,
    target: dict[str, Any] | None,
    return_response: bool = False,
) -> Prepared:
    """Run the service call check and build the request for the approval
    check, as ``ha.call_service`` does."""
    if not _CALL_SERVICE.available(ctx.definition):
        raise ScopeDeniedError("level", "the agent cannot call HA services")
    scope = scope_of(ctx, env)
    require_states(env)
    reg = snapshot_or_none(env)
    known = frozenset(s.entity_id for s in env.states)
    members = group_members(env)
    domain, name = service.split(".", 1)
    try:
        call = check_service_call(
            scope,
            reg,
            known,
            domain,
            name,
            data=data,
            target=target,
            return_response=return_response,
            group_members=members,
        )
    except RegistryUnavailableError as err:
        raise ScopeDeniedError("registry_unavailable", str(err)) from err
    entities = call.entities | call.data_entities
    approval_required = False
    if call.path == "admin":
        found = admin_entities(reg, known, data, target, members)
        entities = found.entities
        approval_required = not found.complete and bool(
            ctx.definition.approval.entities
        )
    return Prepared(
        call.request(),
        call,
        services=frozenset({call.service_name}),
        entities=entities,
        approval_required=approval_required,
        read_only=call.path == "read",
    )


def _deny_approval(ctx: ToolContext, prepared: Prepared, what: str) -> None:
    if needs_approval(ctx.definition, _CALL_SERVICE, prepared):
        raise ScopeDeniedError(
            "approval_required",
            f"{what} needs approval, and rules cannot wait for approval",
        )


def check_action_response(
    ctx: ToolContext, env: ToolEnv, item: ActionResponseItem
) -> Prepared:
    """Check an ``action_response`` context item."""
    domain, name = item.service.split(".", 1)
    reg = snapshot_or_none(env)
    if reg is None:
        raise ScopeDeniedError(
            "registry_unavailable", "the HA registry data is not current"
        )
    info = reg.info(domain, name)
    if info is None or not info.response_only:
        raise ScopeDeniedError(
            "not_response_only",
            f"{item.service} is not an action that only returns data",
        )
    prepared = _prepared(
        ctx,
        env,
        item.service,
        data=None if item.data is None else dict(item.data),
        target=None if item.target is None else dict(item.target),
        return_response=True,
    )
    _deny_approval(ctx, prepared, f"context item {item.name}")
    return prepared


def check_write(ctx: ToolContext, env: ToolEnv, write: WriteSpec) -> Prepared:
    """Check one write with placeholder data values.

    The data values are templates, and the service call check denies
    template text. The check therefore uses ``None`` for each value. The
    rule stage checks the rendered values again through the executor.
    """
    prepared = _prepared(
        ctx,
        env,
        write.service,
        data=dict.fromkeys(write.data),
        target={"entity_id": [write.entity_id]},
    )
    _deny_approval(ctx, prepared, f"the write to {write.entity_id}")
    return prepared


def check_output_write(ctx: ToolContext, write: OutputWriteSpec) -> Prepared:
    """Check one managed output write (task-64) without the store.

    The value is a template, so the value check runs at each write, in
    ``output.set``. ``check_output_keys`` checks the key when the agent
    writes the rule. Rules cannot wait for approval.
    """
    if not _OUTPUT_SET.available(ctx.definition):
        raise ScopeDeniedError(
            "tool_off", f"the write to output {write.output} needs the self tools"
        )
    prepared = Prepared({"values": {write.output: None}}, None)
    if needs_approval(ctx.definition, _OUTPUT_SET, prepared):
        raise ScopeDeniedError(
            "approval_required",
            f"the write to output {write.output} needs approval, and rules "
            "cannot wait for approval",
        )
    return prepared


def check_writes(ctx: ToolContext, env: ToolEnv, rule: RuleSpec) -> None:
    """Check every write of the rule."""
    for write in rule.writes:
        if isinstance(write, OutputWriteSpec):
            check_output_write(ctx, write)
        else:
            check_write(ctx, env, write)


async def check_output_keys(ctx: ToolContext, env: ToolEnv, spec: Any) -> None:
    """Check that each output write names an output of the agent.

    ``spec`` is a spec that ``check_rule_spec`` returned. The lookup takes
    the agent ID of the invocation, so a key of another agent is unknown.
    Raise ``ScopeDeniedError`` with ``unknown_output``.
    """
    keys = [
        w["output"]
        for w in spec.get("writes") or ()
        if isinstance(w, dict) and "output" in w
    ]
    if not keys:
        return
    if env.outputs is None:
        raise ScopeDeniedError("unknown_output", "managed outputs are not available")
    own = await env.outputs.output_specs(ctx.agent.id)
    for key in keys:
        if key not in own:
            raise ScopeDeniedError(
                "unknown_output",
                f"you have no output {key!r}; create it with self.create "
                "(kind output) first",
            )
