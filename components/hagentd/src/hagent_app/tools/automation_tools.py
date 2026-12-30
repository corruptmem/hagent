"""The ``automation`` tools: view and run the automations of HA (TASK-290).

- ``automation.list`` lists the automations. With the right ``run`` only, it
  lists the ones that the agent can run.
- ``automation.get`` reads the content of one automation and its last runs
  (right ``view``).
- ``automation.run`` starts one, or switches it on or off (right ``run``).

``machine/automations.py`` makes and changes automations.

Scope: ``tools.ha.automations`` of the definition, or ``admin``. The scope of
the agent plays no part. HA runs an automation with full rights, so ``run``
can have an effect outside the scope.

The answer of ``automation.get`` can hold secrets. No log and no audit row
holds it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Final, Literal

from hagent_app.agents.definition import AgentDefinition
from hagent_app.ha.client import HACommandError
from hagent_app.ha.config_api import valid_id
from hagent_app.ha.config_items import content, digest
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.ha import State
    from hagent_app.tools.base import StateView

_LOG = logging.getLogger(__name__)

GROUP: Final = "automation"
DOMAIN: Final = "automation"
MAX_RUNS: Final = 10
_RUN_FIELDS: Final = (
    "run_id",
    "state",
    "script_execution",
    "last_step",
    "error",
    "trigger",
)
NOT_EDITABLE: Final = (
    "HA cannot edit this automation: it is not in automations.yaml, or it has "
    "no ID. It can come from a package or from another file"
)


def config_id(state: State) -> str | None:
    """The ID of the automation in the configuration of HA."""
    found = state.attributes.get("id")
    return found if isinstance(found, str) and valid_id(found) else None


def automations(states: StateView) -> Iterable[State]:
    """Each automation that HA has now."""
    if not states.ready:
        msg = "the states of HA are not loaded yet"
        raise ToolUnavailableError(msg)
    return (s for s in states if s.entity_id.startswith(f"{DOMAIN}."))


def find(states: StateView, entity_id: str) -> State:
    """One automation. Raise ``StoreError`` ``not_found``."""
    if not states.ready:
        msg = "the states of HA are not loaded yet"
        raise ToolUnavailableError(msg)
    state = states.get(entity_id)
    if state is None or not entity_id.startswith(f"{DOMAIN}."):
        raise StoreError("not_found", f"HA has no automation {entity_id!r}")
    return state


def summary(state: State) -> dict[str, Any]:
    """One automation in a list."""
    name = state.attributes.get("friendly_name")
    last = state.attributes.get("last_triggered")
    return {
        "entity_id": state.entity_id,
        "name": name if isinstance(name, str) else None,
        "state": state.state,
        "last_triggered": None if last is None else str(last),
    }


class _NoArgs(Args):
    pass


class _OneArgs(Args):
    entity_id: str


class _RunArgs(Args):
    entity_id: str
    action: Literal["trigger", "turn_on", "turn_off"]
    # Start it also when its conditions are not true, as HA does by default.
    skip_condition: bool = True


class _AutomationTool(Tool):
    group = GROUP
    checks_registry = False

    def level(self, definition: AgentDefinition) -> str:
        return "admin" if definition.tools.ha.admin else GROUP


class ListAutomations(_AutomationTool):
    """``automation.list``."""

    name = "automation.list"
    description = "List the automations of Home Assistant."
    args_model = _NoArgs

    def available(self, definition: AgentDefinition) -> bool:
        rights = definition.tools.ha.automation_rights
        return rights.view or not rights.run.empty

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: _NoArgs
    ) -> Prepared:
        # The rights are a part of the request: a change of them during the
        # call refuses it.
        rights = ctx.definition.tools.ha.automation_rights
        return Prepared({"view": rights.view}, payload=rights)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        rights = prepared.payload
        return {
            "automations": [
                {**summary(s), "can_run": rights.run.covers(s.entity_id)}
                for s in sorted(automations(env.states), key=lambda s: s.entity_id)
                if rights.view or rights.run.covers(s.entity_id)
            ]
        }


class GetAutomation(_AutomationTool):
    """``automation.get``."""

    name = "automation.get"
    description = "Read the content and the last runs of one automation."
    args_model = _OneArgs
    # The first read follows the check of the executor with no wait. Each later
    # command and the answer have their own check.
    paged = True
    checks_answer = True

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.ha.automation_rights.view

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: _OneArgs
    ) -> Prepared:
        find(env.states, args.entity_id)
        return Prepared(
            {"entity_id": args.entity_id}, entities=frozenset({args.entity_id})
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        state = find(env.states, prepared.request["entity_id"])
        ident = config_id(state)
        item = None
        if ident is not None and env.config is not None:
            item = await env.config.get(DOMAIN, ident)
        editable = item is not None
        if item is None:
            # HA has the content of each automation that it loaded.
            found = await env.ha.command(
                {"type": "automation/config", "entity_id": state.entity_id}
            )
            raw = found.get("config") if isinstance(found, Mapping) else None
            item = raw if isinstance(raw, dict) else None
        return {
            **summary(state),
            "id": ident,
            "editable": editable,
            "problem": None if editable else NOT_EDITABLE,
            "digest": digest(item) if editable else None,
            "config": None if item is None else content(item),
            "runs": await _runs(env, ident),
        }


async def _runs(env: ToolEnv, ident: str | None) -> list[dict[str, Any]] | None:
    """The last runs, newest first, or ``None`` when HA gives none."""
    if ident is None:
        return None
    try:
        found = await env.ha.command(
            {"type": "trace/list", "domain": DOMAIN, "item_id": ident}
        )
    except HACommandError as err:
        _LOG.info("HA gave no runs of an automation (%s)", err.code)
        return None
    if not isinstance(found, list):
        return None
    rows = [r for r in found if isinstance(r, Mapping)]

    def started(row: Mapping[str, Any]) -> str:
        times = row.get("timestamp")
        return str(times.get("start") or "") if isinstance(times, Mapping) else ""

    rows.sort(key=started, reverse=True)
    out = []
    for row in rows[:MAX_RUNS]:
        times = row.get("timestamp")
        times = times if isinstance(times, Mapping) else {}
        out.append(
            {
                "started_at": times.get("start"),
                "finished_at": times.get("finish"),
                **{key: row.get(key) for key in _RUN_FIELDS},
            }
        )
    return out


class RunAutomation(_AutomationTool):
    """``automation.run``."""

    name = "automation.run"
    description = "Start one automation, or switch it on or off."
    args_model = _RunArgs
    changes_ha = True
    writes = True

    def available(self, definition: AgentDefinition) -> bool:
        return not definition.tools.ha.automation_rights.run.empty

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: _RunArgs
    ) -> Prepared:
        if not ctx.definition.tools.ha.automation_rights.run.covers(args.entity_id):
            msg = f"the agent does not have the right to run {args.entity_id}"
            raise ScopeDeniedError("scope_denied", msg)
        find(env.states, args.entity_id)
        request: dict[str, Any] = {
            "entity_id": args.entity_id,
            "action": args.action,
        }
        if args.action == "trigger":
            request["skip_condition"] = args.skip_condition
        return Prepared(
            request,
            services=frozenset({f"{DOMAIN}.{args.action}"}),
            entities=frozenset({args.entity_id}),
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        request = prepared.request
        data = {k: request[k] for k in ("skip_condition",) if k in request}
        token = env.calls.call_started(ctx.agent.id) if env.calls else None
        context_id = None
        try:
            result = await env.ha.call_service(
                DOMAIN,
                request["action"],
                service_data=data,
                target={"entity_id": [request["entity_id"]]},
            )
            context_id = result.context_id
        finally:
            if env.calls is not None and token is not None:
                env.calls.call_finished(token, context_id)
        return {"entity_id": request["entity_id"], "context_id": context_id}


AUTOMATION_TOOLS: tuple[Tool, ...] = (
    ListAutomations(),
    GetAutomation(),
    RunAutomation(),
)
# The audit names of the writes that ``machine/automations.py`` makes. No model
# and no channel call names them.
CHANGE: Final = "automation.change"
PROPOSE: Final = "automation.propose"
UNDO: Final = "automation.undo"
AUTOMATION_WRITES: Final = frozenset({CHANGE, UNDO})
