"""The bounds of a sub-agent core (ADR 2026-11-22, task-51.5).

A **sub-agent** is an agent that another agent (its **parent**) creates
and controls. The parent and its own parents are the **ancestors** of the
sub-agent. The core of a sub-agent must stay inside the core of each
ancestor: a sub-agent never gets a tool, a scope, a model or a limit that
an ancestor does not have.

``bound_errors`` compares one sub-agent core with the core of one ancestor.
The agents store runs it for each ancestor in the transaction of every
definition write of a sub-agent (``agents/store.py``). The router runs it
again when an invocation of a sub-agent starts, because the user can
narrow the core of an ancestor later.

The rules, for an ancestor at distance ``d`` (1 for the parent):

- Tool groups: a group can be on only when it is on for the ancestor.
  Assist is always off. The ``peer`` group is always off, and the peer
  lists are empty: only its parent talks to a sub-agent (task-55).
- HA (TASK-248): the ``read`` scope names only targets that the
  ancestor's ``read`` or ``control`` scope names; the ``control`` scope
  names only targets that the ancestor's ``control`` scope names (an
  entity can also be in a domain of the ancestor). The services permit
  only what the ancestor's services permit. ``admin`` needs an ``admin``
  ancestor.
- Inputs: a part of what the ancestor can read.
- Models: no bound (TASK-157). The core has no model allowlist: each
  agent can call each model that the app knows and that the installation
  setting ``allowed_models`` allows. The budget bounds the cost.
- Limits: the guardrail limits and the daily budget are not higher.
  ``guardrails.sub_agent_depth`` is at most the ancestor's depth minus
  ``d``: an ancestor with depth 0 cannot have a sub-agent there.

Each error has the API error form (``loc``, ``msg``, ``type``) with the
type ``exceeds_parent``.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from hagent_app.agents.definition import (
    INDIRECT_DOMAINS,
    READ_ALLOWLIST,
    TOOL_GROUPS,
    AgentDefinition,
    HAScope,
    HATools,
)

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent

ERROR_TYPE = "exceeds_parent"
# The most live sub-agents of one parent, and the most live sub-agents in
# the whole tree below a top agent. A guard against a loop that creates
# sub-agents; the budget is the main limit.
MAX_SUB_AGENTS = 20
MAX_TREE_SUB_AGENTS = 50
# Tool groups that a sub-agent can have when its ancestor has them.
_INHERITED_GROUPS = tuple(g for g in TOOL_GROUPS if g not in {"ha", "peer"})


def _error(loc: Iterable[Any], msg: str) -> dict[str, Any]:
    return {"loc": list(loc), "msg": msg, "type": ERROR_TYPE}


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _names(scope: HAScope, entity_id: str) -> bool:
    return (
        scope.all or entity_id in scope.entities or _domain(entity_id) in scope.domains
    )


def _ha_reads(ha: HATools, entity_id: str) -> bool:
    """True if the read or the control scope names the entity (by ID or by
    domain)."""
    return ha.admin or _names(ha.read, entity_id) or _names(ha.control, entity_id)


def _check_tools(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for group in _INHERITED_GROUPS:
        if child.tools.enabled(group) and not parent.tools.enabled(group):
            key = "self" if group == "self" else group
            errors.append(
                _error(["tools", key], f"the tool group {group!r} is off for {name}")
            )
    if child.assist.enabled:
        errors.append(_error(["assist", "enabled"], "a sub-agent never has Assist"))
    if child.tools.peer:
        errors.append(_error(["tools", "peer"], "a sub-agent never has the peer group"))
    errors += [
        _error(["peers", key], "a sub-agent never talks to peer agents")
        for key in ("send_to", "accept_from")
        if getattr(child.peers, key)
    ]
    errors += _check_ha(child.tools.ha, parent.tools.ha, name)
    # Compare the rules themselves. Membership of a label or device can change.
    mine, top = child.tools.ha, parent.tools.ha

    # Require Control exceptions on Read only when the child relies on
    # the parent's Control for a read target or input.
    def input_targets(agent: AgentDefinition) -> HAScope:
        return HAScope.model_construct(
            entities=agent.inputs.entities, devices=agent.inputs.devices
        )

    independent = (top.read, input_targets(parent))
    from_control = not top.control.except_.empty and bool(
        _scope_errors(mine.read, independent, "read", name)
        or _scope_errors(input_targets(child), independent, "read", name)
    )
    for key, scope in (("read", mine.read), ("control", mine.control)):
        inputs = key == "read" and (child.inputs.entities or child.inputs.devices)
        if scope.empty and not inputs:
            continue
        for field in ("entities", "devices", "labels", "domains"):
            required = set(getattr(top.read.except_, field))
            if key == "control" or (from_control and not top.control.empty):
                required.update(getattr(top.control.except_, field))
            kept = set(getattr(mine.read.except_, field))
            if key == "control":
                kept.update(getattr(scope.except_, field))
            if required - kept:
                errors.append(
                    _error(
                        ["tools", "ha", key, "except", field],
                        f"keep the HA exceptions of {name}",
                    )
                )
    return errors


def _scope_errors(
    child: HAScope, tops: tuple[HAScope, ...], key: str, name: str
) -> list[dict[str, Any]]:
    """The targets of the child scope ``key`` (``read`` or ``control``)
    that none of the parent scopes ``tops`` names."""
    if any(top.all for top in tops):
        return []
    loc = ["tools", "ha", key]
    what = "HA read or control scope" if key == "read" else "HA control scope"
    errors: list[dict[str, Any]] = []
    if child.all:
        errors.append(
            _error([*loc, "all"], f"the {what} of {name} does not cover all entities")
        )
    for i, entity_id in enumerate(child.entities):
        if not any(_names(top, entity_id) for top in tops):
            errors.append(
                _error(
                    [*loc, "entities", i],
                    f"{entity_id} is not in the {what} of {name}",
                )
            )
    for target in ("devices", "areas", "floors", "labels", "domains"):
        theirs = {v for top in tops for v in getattr(top, target)}
        for i, value in enumerate(getattr(child, target)):
            if value not in theirs:
                errors.append(
                    _error(
                        [*loc, target, i],
                        f"{value} is not in the {what} {target} of {name}",
                    )
                )
    return errors


def _check_ha(child: HATools, parent: HATools, name: str) -> list[dict[str, Any]]:
    """The child reads within the parent's read and control scopes,
    controls within the parent's control scope, and its services permit
    only what the parent's permit. ``admin`` needs an ``admin`` parent."""
    if parent.admin:
        return []
    if child.admin:
        return [_error(["tools", "ha", "admin"], f"{name} does not have admin access")]
    errors = _scope_errors(child.read, (parent.read, parent.control), "read", name)
    errors += _scope_errors(child.control, (parent.control,), "control", name)
    errors += _check_services(child, parent, name)
    return errors + _check_automations(child, parent, name)


def _check_automations(
    child: HATools, parent: HATools, name: str
) -> list[dict[str, Any]]:
    """The child has only rights on the automations that the parent has
    (TASK-290)."""
    mine, theirs = child.automations, parent.automations
    loc: list[Any] = ["tools", "ha", "automations"]
    errors = [
        _error([*loc, right], f"{name} does not have the right {right!r}")
        for right in ("view", "propose", "change")
        if getattr(mine, right) and not getattr(theirs, right)
    ]
    if mine.run.all and not theirs.run.all:
        errors.append(
            _error([*loc, "run", "all"], f"{name} cannot run each automation")
        )
    return errors + [
        _error([*loc, "run", "entities", i], f"{name} cannot run {entity_id}")
        for i, entity_id in enumerate(mine.run.entities)
        if not theirs.run.covers(entity_id)
    ]


def _parent_permits(parent: HATools, service: str) -> bool:
    """True if the parent's services permit the child entry of ``allow``
    (``tools/scope.py``, ``service_permitted``).

    - ``<domain>.*`` needs ``any`` or ``<domain>.*`` in the parent's
      ``allow``. It is never permitted for an indirect domain.
    - An exact name of an indirect service needs the exact name in the
      parent's ``allow``.
    - An exact name of a direct service passes when the parent's ``allow``
      names it or the parent has ``any``. The exact name also lifts the
      rules for calls with no target and for calls on another domain. The
      parent with ``any`` can make such calls on its control targets with
      other services, so this keeps stored sub-agents of the old model
      working (TASK-248.1).
    - A name in ``READ_ALLOWLIST`` passes when the parent has the read
      path for it: a read or control target, and, with a control target,
      services that permit it.
    """
    domain, _, rest = service.partition(".")
    allow = parent.services.allow
    if rest == "*":
        if domain in INDIRECT_DOMAINS:
            return False
        return parent.services.any_ or service in allow
    if service in allow or domain in INDIRECT_DOMAINS:
        return service in allow
    if parent.services.any_ or service not in READ_ALLOWLIST:
        return parent.services.any_
    if parent.control.empty:
        return not parent.read.empty
    # ``any`` is off and ``allow`` does not name it: only the wildcard of
    # its domain can permit it.
    return f"{domain}.*" in allow


def _check_services(child: HATools, parent: HATools, name: str) -> list[dict[str, Any]]:
    """The child's services permit only what the parent's services permit.
    ``any`` needs ``any`` in the parent."""
    errors: list[dict[str, Any]] = []
    loc = ["tools", "ha", "services"]
    if child.services.any_ and not parent.services.any_:
        errors.append(
            _error(
                [*loc, "any"],
                f"{name} permits only the services in its allow list",
            )
        )
    for i, service in enumerate(child.services.allow):
        if not _parent_permits(parent, service):
            errors.append(
                _error(
                    [*loc, "allow", i],
                    f"the service {service} is not permitted for {name}",
                )
            )
    return errors


def _check_io(child: AgentDefinition, parent: AgentDefinition, name: str) -> list[Any]:
    errors: list[dict[str, Any]] = []
    for i, entity_id in enumerate(child.inputs.entities):
        if entity_id not in parent.inputs.entities and not _ha_reads(
            parent.tools.ha, entity_id
        ):
            errors.append(
                _error(
                    ["inputs", "entities", i],
                    f"{name} cannot read the input {entity_id}",
                )
            )
    ha = parent.tools.ha
    for i, device_id in enumerate(child.inputs.devices):
        readable = ha.admin or any(
            scope.all or device_id in scope.devices for scope in (ha.read, ha.control)
        )
        if device_id not in parent.inputs.devices and not readable:
            errors.append(
                _error(
                    ["inputs", "devices", i],
                    f"{name} cannot read the input device {device_id}",
                )
            )
    return errors


def _not_above(
    loc: list[Any], value: float | None, limit: float | None, name: str
) -> list[dict[str, Any]]:
    """An error if ``value`` passes ``limit``. ``None`` limits nothing."""
    if limit is None:
        return []
    if value is None or value > limit:
        return [_error(loc, f"the value must be at most {limit}, the limit of {name}")]
    return []


def _check_limits(
    child: AgentDefinition, parent: AgentDefinition, name: str, distance: int
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    own, top = child.guardrails, parent.guardrails
    for key in (
        "max_chain_depth",
        "max_model_calls",
        "max_ha_changes",
        "max_outputs",
    ):
        errors += _not_above(
            ["guardrails", key], getattr(own, key), getattr(top, key), name
        )
    room = top.sub_agent_depth - distance
    if room < 0:
        errors.append(
            _error(
                ["guardrails", "sub_agent_depth"],
                f"{name} allows sub-agents to depth {top.sub_agent_depth} only; "
                f"this sub-agent is at depth {distance}",
            )
        )
    elif own.sub_agent_depth > room:
        errors.append(
            _error(
                ["guardrails", "sub_agent_depth"],
                f"the value must be at most {room} (the depth of {name} "
                f"minus {distance})",
            )
        )
    errors += _not_above(
        ["budget", "daily_usd"], child.budget.daily_usd, parent.budget.daily_usd, name
    )
    return errors + _check_runs(child, parent, name)


def _check_runs(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    """Concurrency: no more runs than the parent. (The minimum wake-up
    bound went with TASK-160.)"""
    errors: list[dict[str, Any]] = []
    if child.concurrency.mode == "parallel" and parent.concurrency.mode != "parallel":
        errors.append(
            _error(
                ["concurrency", "mode"],
                f"{name} does not run in parallel; choose another mode",
            )
        )
    errors += _not_above(
        ["concurrency", "queue_size"],
        child.concurrency.queue_size,
        parent.concurrency.queue_size,
        name,
    )
    return errors


# Optional limits that a sub-agent takes from its parent when it leaves them
# empty: ``None`` would mean "no limit" or the setting (task-52).
INHERITED_LIMITS: tuple[tuple[str, ...], ...] = (
    ("guardrails", "max_model_calls"),
    ("guardrails", "max_ha_changes"),
    ("budget", "daily_usd"),
)


def inherit_limits(data: dict[str, Any], parent: AgentDefinition) -> dict[str, Any]:
    """Fill each empty bounded limit of sub-agent data with the parent's.

    A ``null`` or missing value of an ``INHERITED_LIMITS`` field takes the
    value of the parent, so a core patch cannot remove a limit (``null``
    in a merge patch removes the key). Return ``data``.
    """
    top = parent.to_data()
    for section, key in INHERITED_LIMITS:
        value = top.get(section, {}).get(key)
        part = data.setdefault(section, {})
        if isinstance(part, dict) and part.get(key) is None and value is not None:
            part[key] = value
    return data


def bound_errors(
    child: AgentDefinition,
    parent: AgentDefinition,
    *,
    name: str = "the parent",
    distance: int = 1,
) -> list[dict[str, Any]]:
    """The parts of ``child`` that pass the core of one ancestor.

    ``parent`` is the core of the ancestor at ``distance`` (1: the parent).
    ``name`` names it in the messages. An empty list means that the child
    stays inside.
    """
    return (
        _check_tools(child, parent, name)
        + _check_io(child, parent, name)
        + _check_limits(child, parent, name, distance)
    )


def ancestor_errors(
    chain: list[Agent], definition: AgentDefinition
) -> list[dict[str, Any]]:
    """The bounds errors of a sub-agent core against each of its ancestors.

    ``chain`` lists the ancestors, the parent first (``ancestors``).
    """
    errors: list[dict[str, Any]] = []
    for distance, ancestor in enumerate(chain, start=1):
        name = "the parent" if distance == 1 else f"the ancestor {ancestor.name!r}"
        errors += bound_errors(
            definition,
            ancestor.definition,
            name=name,
            distance=distance,
        )
    return errors


def merge_core(target: Any, patch: Any) -> Any:
    """Apply a JSON merge patch (RFC 7386) to definition data.

    A ``null`` value removes the key, so the field takes its default.
    Return a new value.
    """
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_core(result.get(key), value)
    return result
