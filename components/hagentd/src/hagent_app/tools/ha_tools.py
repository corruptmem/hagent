"""The ``ha`` tool group (design section 8).

Read tools need a read scope, a control scope or ``admin``. They read the
state cache, or send a history or statistics command that names only
entities in the read scope. ``ha.call_service`` needs the same. The admin
tools need ``admin``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, JsonValue, StringConstraints

from hagent_app.agents.definition import INDIRECT_DOMAINS, AgentDefinition
from hagent_app.ha import paging
from hagent_app.ha.client import HAClient
from hagent_app.tools.admin import CHANGE_COMMANDS, READ_COMMANDS
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
)
from hagent_app.tools.output_file import (
    OUTPUT_FILE_HELP,
    WorkspacePath,
    refuse_output_file,
)
from hagent_app.tools.registry import RegistrySnapshot, RegistryUnavailableError
from hagent_app.tools.scope import (
    GROUP_ATTRIBUTES,
    AgentScope,
    PreparedCall,
    ScopeDeniedError,
    admin_entities,
    agent_scope,
    check_read,
    check_service_call,
)

_LOG = logging.getLogger(__name__)

EntityIdArg = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)
]
EntityIds = Annotated[list[EntityIdArg], Field(min_length=1, max_length=50)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$", max_length=100)]


def snapshot_or_none(env: ToolEnv) -> RegistrySnapshot | None:
    """The current registry snapshot, or ``None`` while it is stale."""
    return None if env.registry.stale else env.registry.current()


def data_service(env: ToolEnv, prepared: Prepared) -> bool:
    """Only current HA metadata can exempt a service from the change limit.

    Admin and Control can both call data services. A request for a response
    by itself says nothing about the effects of a call.
    """
    call = prepared.payload
    if not isinstance(call, PreparedCall) or call.domain in INDIRECT_DOMAINS:
        return False
    reg = snapshot_or_none(env)
    if reg is None or call.service_name in reg.doubt.services:
        return False
    info = reg.info(call.domain, call.service)
    return info is not None and info.response_only


def scope_of(ctx: ToolContext, env: ToolEnv) -> AgentScope:
    """The resolved scope of the agent. Deny while the registry is stale."""
    try:
        return agent_scope(ctx.definition, snapshot_or_none(env))
    except RegistryUnavailableError:
        # The reason of the registry tells an HA outage from a failed load.
        raise ScopeDeniedError("registry_unavailable", env.registry.problem) from None


def require_states(env: ToolEnv) -> None:
    """Deny while the state cache is not loaded or may not match HA.

    The group check and the data scan read the cache. An empty or old cache
    would let them miss entities, so the tools fail closed.
    """
    if not env.states.ready or env.states.stale:
        raise ScopeDeniedError("states_unavailable", "the HA state data is not current")


def _state_data(env: ToolEnv, entity_id: str) -> dict[str, Any] | None:
    state = env.states.get(entity_id)
    if state is None:
        return None
    return {
        "entity_id": state.entity_id,
        "state": state.state,
        "attributes": dict(state.attributes),
        "last_changed": state.last_changed.isoformat(),
        "last_updated": state.last_updated.isoformat(),
        "last_reported": state.last_reported.isoformat(),
    }


class _ReadTool(Tool):
    group = "ha"

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.ha.enabled


# ------------------------------------------------------------- read tools


AttributeKey = Annotated[str, StringConstraints(min_length=1, max_length=255)]
STATE_TIMES = ("last_changed", "last_updated", "last_reported")


class GetStateArgs(Args):
    """Arguments of ``ha.get_state``.

    ``entity_id`` is one entity ID, or a list of 1 to 50 entity IDs
    (task-53). ``attributes`` and ``times`` project each state:
    ``attributes`` is true (all), false (none) or a list of the attribute
    keys to keep; ``times`` is true (the three times) or false (none).
    """

    entity_id: EntityIdArg | EntityIds
    attributes: bool | Annotated[list[AttributeKey], Field(max_length=50)] = True
    times: bool = True


@dataclass(frozen=True, slots=True)
class _StateQuery:
    entity_ids: tuple[str, ...]
    single: bool
    attributes: bool | tuple[str, ...]
    times: bool


class GetState(_ReadTool):
    """Read the current state of one entity or of a list of entities.

    The scope check covers every ID before the tool reads the state cache.
    One ID outside the read scope refuses the whole call, as for the other
    list tools (``ha.get_history`` and ``ha.get_statistics``). A string
    gives one state object. A list gives ``{"states": [...]}`` in the order
    of the request, with each ID once. ``attributes`` and ``times`` make
    each state smaller, so that a bulk read stays under the summary
    threshold of large tool results.
    """

    name = "ha.get_state"
    description = (
        "Read the current state, attributes and times of one entity, or of a "
        "list of up to 50 entities in one call. Give a list when you need "
        'more than one entity: the result is {"states": [...]} in the '
        "order of the list. An unknown entity has state null. One entity "
        "outside your scope refuses the whole call. "
        "attributes: true (all, the default), false (none) or a list of the "
        "attribute keys to keep. times: true (the default) or false (no "
        "times). A large result (for example a list with all attributes) "
        "comes back as a summary and a workspace file, not as the full "
        "data. For a bulk read, set attributes to false or to the keys that "
        "you need, and times to false when you do not need them. "
        "last_changed: the last change of the value. last_updated: the last "
        "change of the value or an attribute. last_reported: the last report, "
        "also with the same value. An old last_changed with a recent "
        "last_reported means a live sensor with a steady value. This works only "
        "while the operator setting true_last_reported is on. last_reported is "
        "then up to one refresh interval late (the states option "
        "report_refresh_seconds, 5 minutes by default). With the setting off, a "
        "report of the same value usually does not move last_reported: an old "
        "time then does not prove a dead sensor. A gateway can also report the "
        "last value of a dead device again."
    )
    args_model = GetStateArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: GetStateArgs
    ) -> Prepared:
        single = isinstance(args.entity_id, str)
        ids = (
            [args.entity_id]
            if isinstance(args.entity_id, str)
            else list(dict.fromkeys(args.entity_id))
        )
        check_read(
            scope_of(ctx, env),
            ids,
            snapshot_or_none(env),
            ctx.definition.tools.ha.targets,
        )
        require_states(env)
        request: dict[str, Any] = {"entity_id": ids[0] if single else ids}
        if args.attributes is not True:
            request["attributes"] = args.attributes
        if not args.times:
            request["times"] = False
        attributes = (
            args.attributes
            if isinstance(args.attributes, bool)
            else tuple(dict.fromkeys(args.attributes))
        )
        query = _StateQuery(tuple(ids), single, attributes, args.times)
        return Prepared(request, query)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        query: _StateQuery = prepared.payload
        states = [_one_state(env, e, query) for e in query.entity_ids]
        return states[0] if query.single else {"states": states}


def _one_state(env: ToolEnv, entity_id: str, query: _StateQuery) -> dict[str, Any]:
    data = _state_data(env, entity_id)
    if data is None:
        return {"entity_id": entity_id, "state": None}
    if query.attributes is False:
        del data["attributes"]
    elif query.attributes is not True:
        attributes = data["attributes"]
        data["attributes"] = {
            k: attributes[k] for k in query.attributes if k in attributes
        }
    if not query.times:
        for key in STATE_TIMES:
            del data[key]
    return data


class FindEntitiesArgs(Args):
    """Arguments of ``ha.find_entities``."""

    query: Annotated[str, StringConstraints(max_length=200)] | None = None
    domain: Slug | None = None
    area_id: Annotated[str, StringConstraints(max_length=128)] | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 50


class FindEntities(_ReadTool):
    """Find entities in the read scope by text, domain or area."""

    name = "ha.find_entities"
    description = (
        "Find entities in your scope by words in the entity ID or name, "
        "by domain, or by area."
    )
    args_model = FindEntitiesArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: FindEntitiesArgs
    ) -> Prepared:
        scope = scope_of(ctx, env)
        if not scope.can_read:
            raise ScopeDeniedError("level", "the agent has no HA read access")
        require_states(env)
        reg = snapshot_or_none(env)
        if args.area_id is not None and reg is None:
            raise ScopeDeniedError("registry_unavailable", env.registry.problem)
        known = {s.entity_id for s in env.states}
        if reg is not None:
            known |= set(reg.entities)
        # Area membership, not service target resolution (TASK-132): a
        # search also finds a hidden entity whose device is in the area.
        area_entities = (
            # Not the old area of an entity that a change touched.
            reg.entities_in_areas([args.area_id]) - reg.touched
            if reg is not None and args.area_id is not None
            else None
        )
        words = (args.query or "").lower().split()
        candidates = [
            entity_id
            for entity_id in sorted(known)
            if scope.read.contains(entity_id)
            and (not args.domain or entity_id.split(".", 1)[0] == args.domain)
            and (area_entities is None or entity_id in area_entities)
        ]
        found = []
        for entity_id in candidates:
            if words:
                state = env.states.get(entity_id)
                name = str(state.attributes.get("friendly_name", "")) if state else ""
                entry = reg.entities.get(entity_id) if reg is not None else None
                text = f"{entity_id} {name} {entry.name if entry else ''}".lower()
                if not all(w in text for w in words):
                    continue
            found.append(entity_id)
            if len(found) >= args.limit:
                break
        return Prepared(args.model_dump(), tuple(found))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        results = []
        for entity_id in prepared.payload:
            state = env.states.get(entity_id)
            entry: dict[str, Any] = {
                "entity_id": entity_id,
                "name": state.attributes.get("friendly_name") if state else None,
                "state": state.state if state else None,
                "last_reported": state.last_reported.isoformat() if state else None,
            }
            results.append(entry)
        return results


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _filter_keys(result: Any, allowed: set[str]) -> Any:
    """Drop every entry that the scope check did not permit."""
    if not isinstance(result, Mapping):
        return {}
    return {k: v for k, v in result.items() if k in allowed}


OutputFile = Annotated[WorkspacePath | None, Field(description=OUTPUT_FILE_HELP)]
# The limit of a paged read: an answer in the tool result is useful only up
# to a few MiB (``paging.INLINE_TOTAL``).
_INLINE_LIMIT: dict[str, Any] = {
    "limit": paging.INLINE_TOTAL,
    "hint": "ask for a shorter period or fewer entities",
}


class HistoryArgs(Args):
    """Arguments of ``ha.get_history``."""

    entity_ids: EntityIds
    start: datetime
    end: datetime | None = None
    output_file: OutputFile = None


class GetHistory(_ReadTool):
    """Read the state history of entities in the read scope."""

    name = "ha.get_history"
    description = (
        "Read the state history of up to 50 entities in a time range. Give "
        "output_file to write the full history to a workspace file (one row "
        "for each state) and get only a summary."
    )
    args_model = HistoryArgs
    paged = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: HistoryArgs
    ) -> Prepared:
        check_read(
            scope_of(ctx, env),
            args.entity_ids,
            snapshot_or_none(env),
            ctx.definition.tools.ha.targets,
        )
        refuse_output_file(args.output_file)
        command = {
            "type": "history/history_during_period",
            "start_time": _iso(args.start),
            "end_time": _iso(args.end),
            "entity_ids": sorted(set(args.entity_ids)),
            "minimal_response": True,
            "no_attributes": True,
            "significant_changes_only": False,
        }
        if args.end is None:
            del command["end_time"]
        return Prepared(
            command,
            command,
            entities=frozenset(args.entity_ids),
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        # In pages, so that no HA frame is large (TASK-188).
        result = await paging.history(env.ha, prepared.payload, **_INLINE_LIMIT)
        return _filter_keys(result, set(prepared.entities))


class StatisticsArgs(Args):
    """Arguments of ``ha.get_statistics``."""

    statistic_ids: EntityIds
    start: datetime
    end: datetime | None = None
    period: Literal["5minute", "hour", "day", "week", "month"] = "hour"
    output_file: OutputFile = None


class GetStatistics(_ReadTool):
    """Read long-term statistics of entities in the read scope."""

    name = "ha.get_statistics"
    description = (
        "Read long-term statistics (mean, min, max, sum) of up to 50 entities. "
        "Give output_file to write the full statistics to a workspace file "
        "(one row for each period) and get only a summary."
    )
    args_model = StatisticsArgs
    paged = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: StatisticsArgs
    ) -> Prepared:
        # Only entity statistics: an external statistic ID has a colon and
        # fails the argument pattern.
        check_read(
            scope_of(ctx, env),
            args.statistic_ids,
            snapshot_or_none(env),
            ctx.definition.tools.ha.targets,
        )
        refuse_output_file(args.output_file)
        command = {
            "type": "recorder/statistics_during_period",
            "start_time": _iso(args.start),
            "end_time": _iso(args.end),
            "statistic_ids": sorted(set(args.statistic_ids)),
            "period": args.period,
        }
        if args.end is None:
            del command["end_time"]
        return Prepared(
            command,
            command,
            entities=frozenset(args.statistic_ids),
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        result = await paging.statistics(env.ha, prepared.payload, **_INLINE_LIMIT)
        return _filter_keys(result, set(prepared.entities))


# ---------------------------------------------------------- service calls


class CallServiceArgs(Args):
    """Arguments of ``ha.call_service``."""

    domain: Slug
    service: Slug
    target: dict[str, JsonValue] | None = None
    data: dict[str, JsonValue] | None = None
    return_response: bool = False


def group_members(env: ToolEnv) -> dict[str, tuple[str, ...]]:
    """Collect the union of the member lists that HA reports."""
    members = {}
    for state in env.states:
        names: set[str] = set()
        for key in GROUP_ATTRIBUTES:
            value = state.attributes.get(key)
            if isinstance(value, (list, tuple)):
                names.update(v.lower() for v in value if isinstance(v, str))
        if names:
            members[state.entity_id] = tuple(sorted(names))
    return members


def _snapshot_states(env: ToolEnv, entity_ids: frozenset[str]) -> dict[str, Any]:
    return {e: _state_data(env, e) for e in sorted(entity_ids)}


class CallService(Tool):
    """Call an HA service on entities in the control scope.

    The read scope also permits a response-only service with
    ``return_response`` (the read path).
    """

    name = "ha.call_service"
    group = "ha"
    description = (
        "Call a Home Assistant service. Name the target entities. The call "
        "must stay inside your control scope. With read access, you can "
        "call only data-only services: weather.get_forecasts, "
        "calendar.get_events, todo.get_items, schedule.get_schedule, and the "
        "response-only services that your definition names. Set "
        "return_response to true and name target entities in your read scope."
    )
    args_model = CallServiceArgs
    changes_ha = True
    writes = True

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.ha.enabled

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: CallServiceArgs
    ) -> Prepared:
        scope = scope_of(ctx, env)
        require_states(env)
        reg = snapshot_or_none(env)
        known = frozenset(s.entity_id for s in env.states)
        members = group_members(env)
        try:
            call = check_service_call(
                scope,
                reg,
                known,
                args.domain,
                args.service,
                data=args.data,
                target=args.target,
                return_response=args.return_response,
                group_members=members,
            )
        except RegistryUnavailableError:
            raise ScopeDeniedError(
                "registry_unavailable", env.registry.problem
            ) from None
        previous = None
        note = None
        entities = call.entities | call.data_entities
        if call.path == "admin":
            found = admin_entities(reg, known, args.data, args.target, members)
            entities = found.entities
            previous = {"states": _snapshot_states(env, entities)}
            note = "the states of the named entities before the call"
            if not found.complete:
                note += "; the entity scan did not finish, so the list can be short"
        return Prepared(
            call.request(),
            call,
            services=frozenset({call.service_name}),
            entities=entities,
            previous=previous,
            previous_note=note,
            read_only=call.path == "read",
            audit_level=call.path,
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        call: PreparedCall = prepared.payload
        observer = env.calls
        token = None if observer is None else observer.call_started(ctx.agent.id)
        context_id: str | None = None
        try:
            result = await env.ha.call_service(
                call.domain,
                call.service,
                call.data,
                target=call.target,
                return_response=call.return_response,
            )
            context_id = result.context_id
        finally:
            # Also on failure, so that the observer never waits for this call.
            if observer is not None and token is not None:
                observer.call_finished(token, context_id)
        return {"context_id": result.context_id, "response": result.response}


# ------------------------------------------------------------ admin tools


class AdminArgs(Args):
    """Arguments of the admin tools: one HA WebSocket command."""

    command: dict[str, JsonValue]


def _command(args: AdminArgs, allowed: Any) -> dict[str, Any]:
    command = {k: v for k, v in args.command.items() if k != "id"}
    kind = command.get("type")
    if not isinstance(kind, str) or kind not in allowed:
        raise ScopeDeniedError(
            "command_not_permitted", f"the admin tools do not accept {kind!r}"
        )
    return command


class _AdminTool(Tool):
    group = "ha"
    checks_registry = False

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.ha.admin

    def _require_admin(self, ctx: ToolContext) -> None:
        if not ctx.definition.tools.ha.admin:
            raise ScopeDeniedError("level", "this tool needs the admin level")


class AdminRead(_AdminTool):
    """Read HA configuration with one WebSocket command (``admin`` only)."""

    name = "ha.admin_read"
    description = (
        "Read HA configuration: registries, helpers, dashboards, automation "
        "and script configuration. Admin level only."
    )
    args_model = AdminArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AdminArgs
    ) -> Prepared:
        self._require_admin(ctx)
        command = _command(args, READ_COMMANDS)
        return Prepared(command, command)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await env.ha.command(prepared.payload)


class AdminChange(_AdminTool):
    """Change HA configuration with one WebSocket command (``admin`` only)."""

    name = "ha.admin_change"
    description = (
        "Change HA configuration: registry entries, helpers and dashboards. "
        "Admin level only. The audit log keeps the previous version."
    )
    args_model = AdminArgs
    changes_ha = True
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AdminArgs
    ) -> Prepared:
        self._require_admin(ctx)
        command = _command(args, CHANGE_COMMANDS)
        reader = CHANGE_COMMANDS[command["type"]]
        try:
            previous = await reader(env.ha, command)
        except Exception as err:
            # Fail closed: no change without its previous version.
            raise ScopeDeniedError(
                "previous_unavailable",
                f"cannot read the previous version: {err}",
            ) from err
        return Prepared(
            command,
            command,
            previous=previous.value,
            previous_note=previous.note,
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        ha: HAClient = env.ha
        return {"result": await ha.command(prepared.payload)}


HA_TOOLS: tuple[Tool, ...] = (
    GetState(),
    FindEntities(),
    GetHistory(),
    GetStatistics(),
    CallService(),
    AdminRead(),
    AdminChange(),
)
