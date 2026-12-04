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

- Tool groups: a group can be on only when it is on for the ancestor. The
  ``manage`` group is always off: a sub-agent never manages the
  installation. Assist is always off. The ``peer`` group is always off,
  and the peer lists are empty: only its parent talks to a sub-agent
  (task-55).
- HA: the level is at most the ancestor's level. A ``read`` or
  ``control`` scope names only targets that the ancestor's scope names
  (an entity can also be in a domain of the ancestor). The services are a
  part of the ancestor's services.
- Inputs and outputs: a part of what the ancestor can read and write.
- Knowledge: each attached store is attached to the ancestor, with at
  least the same access. The private store of the sub-agent is its own.
- Models: the fallback model, the summary model and each allowlist entry
  must be allowed for the ancestor. When the ancestor's allowlist entry has
  a price limit, the sub-agent entry needs a limit that is not higher.
- Limits: the guardrail limits, the turn limits of the budget, the daily
  budget, the sandbox limits and the schedule limits are not higher.
  ``guardrails.sub_agent_depth`` is at most the ancestor's depth minus
  ``d``: an ancestor with depth 0 cannot have a sub-agent there.
- Approvals: each approval rule of the ancestor that can apply to the
  sub-agent also applies to it.

Each error has the API error form (``loc``, ``msg``, ``type``) with the
type ``exceeds_parent``.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from hagent_app.agents.definition import (
    INDIRECT_DOMAINS,
    TOOL_GROUPS,
    AgentDefinition,
    AllowedModel,
    HATools,
    ModelRef,
)

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent

ERROR_TYPE = "exceeds_parent"
# The most live sub-agents of one parent, and the most live sub-agents in
# the whole tree below a top agent. A guard against a loop that creates
# sub-agents; the budget and the approvals are the main limits.
MAX_SUB_AGENTS = 20
MAX_TREE_SUB_AGENTS = 50
_LEVELS = {"none": 0, "read": 1, "control": 2, "admin": 3}
# Tool groups that a sub-agent can have when its ancestor has them.
_INHERITED_GROUPS = tuple(g for g in TOOL_GROUPS if g not in {"ha", "manage", "peer"})


def _error(loc: Iterable[Any], msg: str) -> dict[str, Any]:
    return {"loc": list(loc), "msg": msg, "type": ERROR_TYPE}


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _ha_reads(ha: HATools, entity_id: str) -> bool:
    """True if the ``ha`` scope names the entity (by ID or by domain)."""
    if ha.level == "admin":
        return True
    if ha.level == "none":
        return False
    scope = ha.scope
    return (
        scope.all or entity_id in scope.entities or _domain(entity_id) in scope.domains
    )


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
    if child.tools.manage:
        errors.append(
            _error(["tools", "manage"], "a sub-agent never has the manage group")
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
    return errors


def _check_ha(child: HATools, parent: HATools, name: str) -> list[dict[str, Any]]:
    if _LEVELS[child.level] > _LEVELS[parent.level]:
        return [
            _error(
                ["tools", "ha", "level"],
                f"the HA level {child.level!r} is above the level "
                f"{parent.level!r} of {name}",
            )
        ]
    if child.level in {"none", "admin"} or parent.level == "admin":
        return []
    errors: list[dict[str, Any]] = []
    scope, top = child.scope, parent.scope
    if not top.all:
        if scope.all:
            errors.append(
                _error(
                    ["tools", "ha", "scope", "all"],
                    f"the HA scope of {name} does not cover all entities",
                )
            )
        for i, entity_id in enumerate(scope.entities):
            if entity_id not in top.entities and _domain(entity_id) not in top.domains:
                errors.append(
                    _error(
                        ["tools", "ha", "scope", "entities", i],
                        f"{entity_id} is not in the HA scope of {name}",
                    )
                )
        for key in ("devices", "areas", "floors", "labels", "domains"):
            own = getattr(scope, key)
            theirs = set(getattr(top, key))
            for i, value in enumerate(own):
                if value not in theirs:
                    errors.append(
                        _error(
                            ["tools", "ha", "scope", key, i],
                            f"{value} is not in the HA scope {key} of {name}",
                        )
                    )
    return errors + _check_services(child, parent, name)


def _parent_permits(parent: HATools, service: str) -> bool:
    """True if every service that the child entry names is permitted for
    the parent (``tools/scope.py``, ``service_permitted``).

    At ``control``, an empty parent list permits every service that is not
    indirect; ``<domain>.*`` permits the domain (not indirect domains); an
    exact name permits itself. At ``read``, the list names exact extra
    response-only services.
    """
    domain, _, rest = service.partition(".")
    indirect = domain in INDIRECT_DOMAINS
    listed = parent.services
    if parent.level == "read":
        return rest != "*" and service in listed
    if rest == "*":
        return not indirect and (not listed or service in listed)
    if indirect:
        return service in listed
    return not listed or service in listed or f"{domain}.*" in listed


def _check_services(child: HATools, parent: HATools, name: str) -> list[dict[str, Any]]:
    """The services list of the child permits only what the parent's does.

    At ``control``, an empty child list permits every service that is not
    indirect, so it is refused when the parent's control list is not
    empty. A ``read`` child uses the built-in response-only services, which
    a parent at ``control`` with a services list does not have: that pair is
    refused too.
    """
    errors: list[dict[str, Any]] = []
    loc = ["tools", "ha", "services"]
    if parent.level == "control" and parent.services:
        if child.level == "read":
            errors.append(
                _error(
                    ["tools", "ha", "level"],
                    f"{name} has a control services list; a sub-agent needs "
                    "level control with a services list, or no HA access",
                )
            )
            return errors
        if not child.services:
            errors.append(
                _error(
                    loc,
                    f"an empty list permits every service; {name} permits "
                    "only its services list",
                )
            )
    for i, service in enumerate(child.services):
        if not _parent_permits(parent, service):
            errors.append(
                _error(
                    [*loc, i],
                    f"the service {service} is not permitted for {name}",
                )
            )
    return errors


def _check_io(child: AgentDefinition, parent: AgentDefinition, name: str) -> list[Any]:
    errors: list[dict[str, Any]] = []
    for i, entity_id in enumerate(child.outputs):
        if entity_id not in parent.outputs:
            errors.append(
                _error(["outputs", i], f"{entity_id} is not an output of {name}")
            )
    for i, entity_id in enumerate(child.inputs.entities):
        if (
            entity_id not in parent.inputs.entities
            and entity_id not in parent.outputs
            and not _ha_reads(parent.tools.ha, entity_id)
        ):
            errors.append(
                _error(
                    ["inputs", "entities", i],
                    f"{name} cannot read the input {entity_id}",
                )
            )
    ha = parent.tools.ha
    for i, device_id in enumerate(child.inputs.devices):
        readable = ha.level == "admin" or (
            ha.level != "none" and (ha.scope.all or device_id in ha.scope.devices)
        )
        if device_id not in parent.inputs.devices and not readable:
            errors.append(
                _error(
                    ["inputs", "devices", i],
                    f"{name} cannot read the input device {device_id}",
                )
            )
    return errors


def _check_knowledge(
    child: AgentDefinition,
    parent: AgentDefinition,
    name: str,
    own_store_id: str | None,
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    theirs = {a.store_id: a.access for a in parent.knowledge}
    for i, attachment in enumerate(child.knowledge):
        if attachment.store_id == own_store_id:
            continue
        access = theirs.get(attachment.store_id)
        if access is None:
            errors.append(
                _error(
                    ["knowledge", i, "store_id"],
                    f"the store {attachment.store_id} is not attached to {name}",
                )
            )
        elif attachment.access == "read_write" and access != "read_write":
            errors.append(
                _error(
                    ["knowledge", i, "access"],
                    f"{name} has read access only to the store {attachment.store_id}",
                )
            )
    return errors


def _entry(
    definition: AgentDefinition, provider: str, model: str
) -> AllowedModel | None:
    for entry in definition.guardrails.models:
        if entry.provider == provider and entry.model == model:
            return entry
    return None


def _check_models(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    own: list[tuple[list[Any], ModelRef | AllowedModel]] = [
        (["models", "chat"], child.models.chat)
    ]
    if child.models.summary is not None:
        own.append((["models", "summary"], child.models.summary))
    own += [(["models", "jobs", job], ref) for job, ref in child.models.jobs.items()]
    own += [
        (["guardrails", "models", i], entry)
        for i, entry in enumerate(child.guardrails.models)
    ]
    for loc, ref in own:
        if not parent.allows_model(ref.provider, ref.model):
            errors.append(
                _error(loc, f"{ref.provider}/{ref.model} is not allowed for {name}")
            )
    for i, entry in enumerate(child.guardrails.models):
        top = _entry(parent, entry.provider, entry.model)
        if top is None:
            continue
        for key in ("max_input_usd_per_mtok", "max_output_usd_per_mtok"):
            limit = getattr(top, key)
            value = getattr(entry, key)
            if limit is not None and (value is None or value > limit):
                errors.append(
                    _error(
                        ["guardrails", "models", i, key],
                        f"{name} limits {entry.provider}/{entry.model} to {limit} "
                        f"USD ({key}); set a limit that is not higher",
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
        "max_pipeline_changes_per_day",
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
    for key in ("max_tool_calls", "max_tokens"):
        errors += _not_above(
            ["budget", key],
            getattr(child.budget, key),
            getattr(parent.budget, key),
            name,
        )
    for key in type(parent.sandbox).model_fields:
        errors += _not_above(
            ["sandbox", key],
            getattr(child.sandbox, key),
            getattr(parent.sandbox, key),
            name,
        )
    errors += _not_above(
        ["scheduling", "max_schedules"],
        child.scheduling.max_schedules,
        parent.scheduling.max_schedules,
        name,
    )
    for key in ("min_interval_seconds", "debounce_seconds"):
        errors += _not_below(
            ["scheduling", key],
            getattr(child.scheduling, key),
            getattr(parent.scheduling, key),
            name,
        )
    return (
        errors
        + _check_workspace(child, parent, name)
        + _check_rollback(child, parent, name)
        + _check_runs(child, parent, name)
    )


def _not_below(
    loc: list[Any], value: float | None, limit: float | None, name: str
) -> list[dict[str, Any]]:
    """An error if ``value`` is below ``limit``. ``None`` limits nothing."""
    if limit is None:
        return []
    if value is None or value < limit:
        return [_error(loc, f"the value must be at least {limit}, the value of {name}")]
    return []


def _check_workspace(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    """The workspace quota. ``None`` uses the quota of the settings, so a
    parent without a quota of its own allows only ``None``."""
    own, top = child.workspace.quota_mb, parent.workspace.quota_mb
    if top is None:
        if own is None:
            return []
        return [
            _error(
                ["workspace", "quota_mb"],
                f"{name} uses the quota of the settings; leave it empty",
            )
        ]
    return _not_above(["workspace", "quota_mb"], own, top, name)


# Rollback limits where a higher value is looser, and where a lower one is.
_ROLLBACK_MAX = (
    "max_failure_rate_increase",
    "max_fallback_rate_increase",
    "max_cost_ratio",
    "min_cost_increase_usd",
    "max_new_cost_usd",
    "min_invocations",
)


def _check_rollback(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    """The automatic rollback: on when the parent's is on, and its limits
    not looser. ``window_seconds`` is free: it sets how long the app
    watches, not how much it allows."""
    own, top = child.guardrails.rollback, parent.guardrails.rollback
    loc = ["guardrails", "rollback"]
    if not top.enabled:
        return []
    if not own.enabled:
        return [_error([*loc, "enabled"], f"the automatic rollback of {name} is on")]
    errors: list[dict[str, Any]] = []
    for key in _ROLLBACK_MAX:
        errors += _not_above([*loc, key], getattr(own, key), getattr(top, key), name)
    return errors


def _check_runs(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    """Concurrency and the minimum wake-up: no more runs than the parent."""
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
    own, top = child.wake_up.min_interval_seconds, parent.wake_up.min_interval_seconds
    if own is not None:
        if top is None:
            errors.append(
                _error(
                    ["wake_up", "min_interval_seconds"],
                    f"the minimum wake-up of {name} is off; leave it off",
                )
            )
        else:
            errors += _not_below(["wake_up", "min_interval_seconds"], own, top, name)
    return errors


# Optional limits that a sub-agent takes from its parent when it leaves them
# empty: ``None`` would mean "no limit" or the setting (task-52).
INHERITED_LIMITS: tuple[tuple[str, ...], ...] = (
    ("guardrails", "max_model_calls"),
    ("budget", "daily_usd"),
    ("workspace", "quota_mb"),
    *(
        ("sandbox", key)
        for key in (
            "cpu_seconds",
            "wall_seconds",
            "memory_mb",
            "processes",
            "run_memory_mb",
            "output_kb",
            "runs_per_turn",
        )
    ),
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


def required_approvals(
    child: AgentDefinition, parent: AgentDefinition
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The approval rules of ``parent`` that can apply to ``child``.

    Tool references count when the child has their tool group on. Services
    and entities count when the child can call services or has outputs.
    """
    tools = tuple(
        ref for ref in parent.approval.tools if child.tools.enabled(ref.split(".")[0])
    )
    ha_calls = child.tools.ha.level != "none" or bool(child.outputs)
    services = parent.approval.services if ha_calls else ()
    entities = parent.approval.entities if ha_calls else ()
    return tools, services, entities


def _check_approvals(
    child: AgentDefinition, parent: AgentDefinition, name: str
) -> list[dict[str, Any]]:
    tools, services, entities = required_approvals(child, parent)
    errors: list[dict[str, Any]] = []
    for key, needed, own in (
        ("tools", tools, child.approval.tools),
        ("services", services, child.approval.services),
        ("entities", entities, child.approval.entities),
    ):
        missing = [value for value in needed if value not in own]
        if missing:
            errors.append(
                _error(
                    ["approval", key],
                    f"{name} needs approval for {', '.join(missing)}; the "
                    "sub-agent must need it too",
                )
            )
    return errors


def bound_errors(
    child: AgentDefinition,
    parent: AgentDefinition,
    *,
    name: str = "the parent",
    distance: int = 1,
    own_store_id: str | None = None,
) -> list[dict[str, Any]]:
    """The parts of ``child`` that pass the core of one ancestor.

    ``parent`` is the core of the ancestor at ``distance`` (1: the parent).
    ``name`` names it in the messages. ``own_store_id`` is the private
    store of the sub-agent. An empty list means that the child stays inside.
    """
    return (
        _check_tools(child, parent, name)
        + _check_io(child, parent, name)
        + _check_knowledge(child, parent, name, own_store_id)
        + _check_models(child, parent, name)
        + _check_limits(child, parent, name, distance)
        + _check_approvals(child, parent, name)
    )


def child_definition_data(
    parent: AgentDefinition, parent_store_id: str | None
) -> dict[str, Any]:
    """The default core of a new sub-agent, as definition data.

    It takes the core of the parent and narrows it: the manage and peer
    groups, the peer lists, Assist,
    the outputs, the inputs and the minimum wake-up are off, the nesting
    depth is one less, and the private store of the parent is not attached
    (the sub-agent gets its own). The approval rules stay. The caller sets
    the name, the instructions, the model and the skills.
    """
    data = parent.to_data()
    data["tools"]["manage"] = False
    data["tools"]["peer"] = False
    data["peers"]["send_to"] = []
    data["peers"]["accept_from"] = []
    data["assist"] = {"enabled": False}
    data["outputs"] = []
    data["inputs"] = {"entities": [], "devices": []}
    data["wake_up"] = {"min_interval_seconds": None, "note": None}
    data["guardrails"]["sub_agent_depth"] = max(
        parent.guardrails.sub_agent_depth - 1, 0
    )
    data["knowledge"] = [
        a for a in data["knowledge"] if a["store_id"] != parent_store_id
    ]
    data["skills"] = []
    approval = data["approval"]
    approval["tools"] = [
        r for r in approval["tools"] if r.split(".")[0] not in {"manage", "peer"}
    ]
    if parent.tools.ha.level == "none":
        # The parent can have these for its outputs; the sub-agent has none.
        approval["services"] = []
        approval["entities"] = []
    return data


def ancestor_errors(
    chain: list[Agent], definition: AgentDefinition, own_store_id: str | None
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
            own_store_id=own_store_id,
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
