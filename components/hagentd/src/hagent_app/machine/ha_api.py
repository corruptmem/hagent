"""The HA subset of the machine channel (design-machine section 5.2).

``HAGateway`` holds the rules. The routes (``ha_routes.py``) hold the HTTP
and WebSocket forms. The gateway never trusts the machine:

- **Scope.** Each call resolves the scope of the current definition of the
  agent (``tools.scope.agent_scope``). A list or a stream holds only the
  items in the read scope. A read of one item outside it is ``not_found``,
  so the reply does not confirm that the entity exists.
- **Service calls** go through the tool executor (``ha.call_service``)
  with the origin ``machine``. So they get every rule of design section 8,
  and the audit row of a write comes before the write.
- **Reads** get an audit row each, with the origin ``machine`` and the
  ``code_read`` flag, so the retention rule of the audit log applies
  (``code/retention.py``).
- **Events.** ``event_fate`` checks each event against the scope at the
  time of the event, also after a scope change. When the app cannot know the
  answer yet, the route holds the event and asks again (TASK-277). So an
  agent does not keep an old state.
- **Limits.** At most ``HA_CALLS`` calls in ``HA_WINDOW`` seconds for each
  agent (design-machine section 6).

Terms:

- **Read scope**: the ``read`` or ``control`` scope, plus the inputs and
  the outputs of the agent (design section 8).
- **Gateway failure**: ``HAFailure`` with a code of design-machine section
  4.2. The routes give it the HA REST or WebSocket error shape.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from hagent_app.agents.definition import INDIRECT_DOMAINS, READ_ALLOWLIST
from hagent_app.ha import paging
from hagent_app.ha.client import HAError, HATooLargeError
from hagent_app.machine.grants import HAView
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall
from hagent_app.tools.base import ToolContext
from hagent_app.tools.registry import RegistryUnavailableError
from hagent_app.tools.scope import (
    ENTITY_ID,
    REGISTRY_CHANGING,
    AgentScope,
    ScopeDeniedError,
    agent_scope,
    check_read,
    read_service_permitted,
    registry_changing,
    service_permitted,
)

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.ha.client import HAClient
    from hagent_app.tools.audit import AuditLog
    from hagent_app.tools.base import StateView, ToolResult
    from hagent_app.tools.executor import ToolExecutor
    from hagent_app.tools.registry import HARegistry, RegistrySnapshot
    from hagent_app.tools.scope import ResolvedScope

_LOG = logging.getLogger(__name__)

# A paged read of ``ha.paging``.
type _PagedRead = Callable[..., Awaitable[Any]]
_PAGED_HINT = "ask for a shorter period or for fewer entities"

# Runaway limit of design-machine section 6: HA calls in a window.
HA_CALLS = 600
HA_WINDOW = 60.0
# A cached scope stays at most this long, also without a change event.
SCOPE_TTL = 5.0
# The events that name no entity and still pass (design-machine 5.2).
NO_ENTITY_EVENTS = frozenset(
    {"homeassistant_started", "homeassistant_stop", "core_config_updated"}
)
# The fields of the HA config that the machine sees (design-machine 5.2):
# no home location, no URL, no allowlist, no paths.
CONFIG_FIELDS = (
    "version",
    "unit_system",
    "time_zone",
    "language",
    "currency",
    "country",
    "state",
    "recovery_mode",
    "safe_mode",
)
# The target keys of an HA service call in the REST body.
TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
# The executor codes and the channel code of each (design-machine 4.2).
_UNAVAILABLE = frozenset({"registry_unavailable", REGISTRY_CHANGING, "unavailable"})
_UPSTREAM = frozenset({"ha_error", "audit_failed", "tool_error"})


# The keys of a ``recorder/statistics_during_period`` command that the
# channel takes (design-machine 5.2). HA also takes ``types`` and ``units``;
# the channel refuses them, so that the answer has the form of
# the tool ``ha.get_statistics``.
# The total time of one paged statistics read. It stays under the wait of
# known callers (75 s): so the machine gets the error of the channel, not a
# timeout of its own, and the channel does not work on for a caller that went
# away.
STATISTICS_LIMIT = 60.0
STATISTICS_KEYS = frozenset(
    {"id", "type", "statistic_ids", "start_time", "end_time", "period"}
)


class StatisticsQuery(BaseModel):
    """The arguments of a statistics read, with the rules of
    the tool ``ha.get_statistics`` (``tools/ha_tools.py``): 1 to
    50 entity IDs (an external statistic ID has a colon and fails), a start,
    an optional end and a period."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    statistic_ids: Annotated[
        list[
            Annotated[
                str,
                StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255),
            ]
        ],
        Field(min_length=1, max_length=50),
    ]
    start_time: datetime
    end_time: datetime | None = None
    period: Literal["5minute", "hour", "day", "week", "month"] = "hour"


class HAFailure(Exception):  # noqa: N818 - a refusal, not only a fault
    """A refused or failed HA call. ``code`` is a code of design-machine
    section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class HAServices:
    """The app services that the gateway uses. Each getter returns ``None``
    while its component does not run."""

    reader: AgentReader
    ha: HAClient
    states: StateView
    executor: Callable[[], ToolExecutor | None]
    registry: Callable[[], HARegistry | None]
    audit: Callable[[], AuditLog | None]


@dataclass(slots=True)
class _Scoped:
    agent: Agent
    scope: AgentScope
    snapshot: RegistrySnapshot | None
    at: float


def iso(value: Any) -> Any:
    """An HA time (seconds since the epoch) as ISO 8601 text."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC).isoformat()
    return value


def epoch(value: Any) -> float | None:
    """ISO 8601 text as seconds since the epoch."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def compressed(state: Mapping[str, Any]) -> dict[str, Any]:
    """An HA state object in the compressed form of ``subscribe_entities``."""
    out: dict[str, Any] = {
        "s": state.get("state"),
        "a": state.get("attributes") or {},
    }
    context = state.get("context")
    if isinstance(context, Mapping) and isinstance(context.get("id"), str):
        out["c"] = context["id"]
    changed = epoch(state.get("last_changed"))
    updated = epoch(state.get("last_updated"))
    if changed is not None:
        out["lc"] = changed
    if updated is not None and updated != changed:
        out["lu"] = updated
    return out


def event_entities(event: Mapping[str, Any]) -> set[str]:
    """The entity IDs that an event names: ``data.entity_id``,
    ``data.new_state`` and ``data.old_state``."""
    data = event.get("data")
    if not isinstance(data, Mapping):
        return set()
    found: set[str] = set()
    named = data.get("entity_id")
    if isinstance(named, str):
        found.add(named)
    elif isinstance(named, list | tuple):
        found.update(v for v in named if isinstance(v, str))
    for key in ("new_state", "old_state"):
        state = data.get(key)
        if isinstance(state, Mapping) and isinstance(state.get("entity_id"), str):
            found.add(state["entity_id"])
    return found


type Fate = Literal["pass", "drop", "hold"]


def event_fate(scope: AgentScope, event: Mapping[str, Any]) -> Fate:
    """``pass`` when the event may reach the machine (design-machine 5.2),
    ``hold`` when only a change in the HA registries makes that uncertain."""
    if scope.admin:
        return "pass"
    if not scope.can_read:
        return "drop"
    names = event_entities(event)
    if not names:
        return "pass" if event.get("event_type") in NO_ENTITY_EVENTS else "drop"
    missing = [name for name in names if not scope.read.contains(name)]
    if not missing:
        return "pass"
    return "hold" if all(map(scope.read.in_doubt, missing)) else "drop"


def state_data(state: Any) -> dict[str, Any]:
    """A cached state (``ha.state_cache.State``) as an HA state object."""
    return {
        "entity_id": state.entity_id,
        "state": state.state,
        "attributes": dict(state.attributes),
        "last_changed": state.last_changed.isoformat(),
        "last_reported": state.last_reported.isoformat(),
        "last_updated": state.last_updated.isoformat(),
        "context": dict(state.context),
    }


def split_target(data: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a REST service body into the service data and the target."""
    target = {k: data[k] for k in TARGET_KEYS if k in data}
    rest = {k: v for k, v in data.items() if k not in TARGET_KEYS}
    return rest, target


class HAGateway:
    """The HA rules of the channel. See the module docstring."""

    def __init__(
        self, services: HAServices, clock: Callable[[], float] = time.monotonic
    ):
        self._s = services
        self._clock = clock
        self._scopes: dict[str, _Scoped] = {}
        self._calls: dict[str, deque[float]] = {}
        self._config: dict[str, Any] | None = None

    # ------------------------------------------------------------ scope

    def invalidate(self, agent_id: str) -> None:
        """Forget the cached scope of ``agent_id`` (a definition change)."""
        self._scopes.pop(agent_id, None)

    def _snapshot(self) -> RegistrySnapshot | None:
        registry = self._s.registry()
        if registry is None or registry.stale:
            return None
        return registry.current()

    def view(self) -> HAView:
        """The registry snapshot and the known entity IDs that the app has
        in memory, for the harness requests (section 5.10). These compare
        whole scopes, so the snapshot has nothing in doubt."""
        states = self._s.states
        known = frozenset(s.entity_id for s in states) if states.ready else None
        registry = self._s.registry()
        if registry is None:
            return HAView(None, known)
        return HAView(registry.settled(), known, registry.state == "changing")

    def describe(self, entity_ids: Iterable[str]) -> list[dict[str, Any]]:
        """The entity ID, the friendly name and ``known`` of each entity, for
        the operator. ``known`` is ``None`` while the states are not
        loaded. The channel never returns this."""
        out = []
        for entity_id in entity_ids:
            state = self._s.states.get(entity_id) if self._s.states.ready else None
            name = None if state is None else state.attributes.get("friendly_name")
            out.append(
                {
                    "entity_id": entity_id,
                    "name": name if isinstance(name, str) else None,
                    "known": state is not None if self._s.states.ready else None,
                }
            )
        return out

    async def scoped(self, agent_id: str) -> _Scoped:
        """The agent and its current scope. Raise ``HAFailure``."""
        snapshot = self._snapshot()
        cached = self._scopes.get(agent_id)
        now = self._clock()
        if cached is not None and now - cached.at < SCOPE_TTL:
            if cached.snapshot is snapshot:
                return cached
            if snapshot is not None and snapshot.same_load(cached.snapshot):
                # Only the doubt changed. A burst has one event for each
                # change, so do not resolve the scope again (TASK-277).
                scope = cached.scope.with_touched(snapshot.touched)
                found = _Scoped(cached.agent, scope, snapshot, cached.at)
                self._scopes[agent_id] = found
                return found
        agent = await self._s.reader.get(agent_id)
        if agent is None:
            raise HAFailure("not_found", "the agent does not exist")
        # A change can arrive during the read.
        snapshot = self._snapshot()
        try:
            scope = agent_scope(agent.definition, snapshot)
        except RegistryUnavailableError as err:
            registry = self._s.registry()
            why = str(err) if registry is None else registry.problem
            raise HAFailure("ha_unavailable", why) from None
        found = _Scoped(agent, scope, snapshot, now)
        self._scopes[agent_id] = found
        return found

    @staticmethod
    def _certain(read: ResolvedScope, entity_ids: Iterable[str]) -> None:
        """Raise ``ha_unavailable`` when a change in the HA registries makes
        the access to a named entity uncertain. ``not_found`` or an answer
        without the entity would be wrong."""
        changed = sorted({e for e in entity_ids if read.in_doubt(e)})
        if changed:
            err = registry_changing(", ".join(changed))
            raise HAFailure("ha_unavailable", err.message)

    def count(self, agent_id: str) -> None:
        """Count one HA call. Raise ``HAFailure`` past the runaway limit."""
        now = self._clock()
        calls = self._calls.setdefault(agent_id, deque())
        while calls and now - calls[0] > HA_WINDOW:
            calls.popleft()
        if len(calls) >= HA_CALLS:
            msg = f"more than {HA_CALLS} HA calls in {int(HA_WINDOW)} s"
            raise HAFailure("rate_limited", msg)
        calls.append(now)

    def entity_count(self, scope: AgentScope) -> int:
        """The number of known entities in the read scope."""
        if not scope.can_read and not scope.read.entities:
            return 0
        return sum(1 for s in self._s.states if scope.read.contains(s.entity_id))

    async def scope_lists(self, agent_id: str) -> dict[str, Any]:
        """The resolved scope as lists of known entity IDs (``GET
        /self/scope``, design-machine 5.4)."""
        scope = (await self.scoped(agent_id)).scope
        known = sorted(s.entity_id for s in self._s.states)
        return {
            "level": scope.access_level,
            "read": [e for e in known if scope.read.contains(e)],
            "control": [e for e in known if scope.control.contains(e)],
            "services": {
                "any": scope.services.any_,
                "allow": list(scope.services.allow),
            },
        }

    # ------------------------------------------------------------ audit

    async def _read(
        self, scoped: _Scoped, tool: str, request: Mapping[str, Any]
    ) -> None:
        """Check the read level and write the audit row of a read."""
        audit = self._s.audit()
        call = AuditCall(
            scoped.agent.id,
            scoped.agent.version,
            None,
            tool,
            scoped.scope.access_level,
            dict(request),
            MACHINE_ORIGIN,
            code_read=True,
        )
        if not scoped.scope.can_read:
            if audit is not None:
                await audit.denied(call, "level", "the agent has no HA read access")
            raise HAFailure("scope_denied", "the agent has no HA read access")
        if audit is None:
            raise HAFailure("ha_unavailable", "the audit log does not run yet")
        row = await audit.begin(call)
        await audit.finish(row, "ok")

    async def _denied(
        self,
        scoped: _Scoped,
        tool: str,
        request: Mapping[str, Any],
        err: ScopeDeniedError,
    ) -> None:
        """Write the audit row of a read that the scope refuses."""
        audit = self._s.audit()
        if audit is None:
            return
        call = AuditCall(
            scoped.agent.id,
            scoped.agent.version,
            None,
            tool,
            scoped.scope.access_level,
            dict(request),
            MACHINE_ORIGIN,
            code_read=True,
        )
        await audit.denied(call, err.code, err.message)

    async def _command(
        self, message: Mapping[str, Any], read: _PagedRead | None = None
    ) -> Any:
        """Send one command, or a paged read (``ha.paging``) of it."""
        try:
            if read is not None:
                # The answer goes back in one HTTP answer: INLINE_TOTAL.
                return await read(
                    self._s.ha, message, limit=paging.INLINE_TOTAL, hint=_PAGED_HINT
                )
            return await self._s.ha.command(message)
        except HATooLargeError as err:
            raise HAFailure("too_large", str(err)) from None
        except (HAError, TimeoutError) as err:
            code = "ha_unavailable" if not self._s.ha.connected else "upstream_error"
            raise HAFailure(code, f"HA failed: {err}") from None

    # ------------------------------------------------------------ reads

    async def ha_version(self) -> str:
        """The HA version for the WebSocket handshake."""
        if self._config is None:
            try:
                await self.config()
            except HAFailure:
                return "unknown"
        return str((self._config or {}).get("version", "unknown"))

    async def config(self) -> dict[str, Any]:
        """The HA config with the fields of ``CONFIG_FIELDS`` only."""
        raw = await self._command({"type": "get_config"})
        if not isinstance(raw, Mapping):
            raise HAFailure("upstream_error", "HA sent no config")
        self._config = {k: raw[k] for k in CONFIG_FIELDS if k in raw}
        return dict(self._config)

    async def states(self, agent_id: str) -> list[dict[str, Any]]:
        scoped = await self.scoped(agent_id)
        await self._read(scoped, "ha.get_states", {"path": "states"})
        self._ready()
        read = scoped.scope.read
        return [state_data(s) for s in self._s.states if read.contains(s.entity_id)]

    async def state(self, agent_id: str, entity_id: str) -> dict[str, Any]:
        scoped = await self.scoped(agent_id)
        await self._read(scoped, "ha.get_state", {"entity_id": entity_id})
        self._ready()
        self._certain(scoped.scope.read, [entity_id])
        found = (
            self._s.states.get(entity_id) if ENTITY_ID.fullmatch(entity_id) else None
        )
        if found is None or not scoped.scope.read.contains(entity_id):
            raise HAFailure("not_found", "Entity not found.")
        return state_data(found)

    def _ready(self) -> None:
        if not self._s.states.ready:
            raise HAFailure("ha_unavailable", "the HA states are not loaded yet")

    async def services(self, agent_id: str) -> dict[str, dict[str, Any]]:
        """The services that the agent may call, as ``get_services`` gives
        them: domain -> service -> description."""
        scoped = await self.scoped(agent_id)
        await self._read(scoped, "ha.get_services", {"path": "services"})
        raw = await self._command({"type": "get_services"})
        if not isinstance(raw, Mapping):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for domain, services in raw.items():
            if not isinstance(services, Mapping):
                continue
            kept = {
                name: info
                for name, info in services.items()
                if self._may_call(scoped.scope, str(domain), str(name), info)
            }
            if kept:
                out[str(domain)] = kept
        return out

    @staticmethod
    def _may_call(scope: AgentScope, domain: str, service: str, info: Any) -> bool:
        if scope.admin:
            return True
        name = f"{domain}.{service}"
        control = scope.control
        domains = set(control.domains) | {e.split(".", 1)[0] for e in control.entities}
        permitted = service_permitted(scope.services, domain, service)
        if permitted and scope.has_control and (control.all or domain in domains):
            return True
        if domain in INDIRECT_DOMAINS or not read_service_permitted(
            scope.services, domain, service, has_control=scope.has_control
        ):
            return False
        response = info.get("response") if isinstance(info, Mapping) else None
        response_only = isinstance(response, Mapping) and not response.get(
            "optional", True
        )
        named = name in READ_ALLOWLIST or name in scope.services.allow
        return scope.can_read and response_only and named

    async def history(
        self,
        agent_id: str,
        start: str,
        end: str | None,
        entity_ids: list[str] | None,
        flags: Mapping[str, bool],
    ) -> list[list[dict[str, Any]]]:
        """The REST history: one list of states for each entity."""
        scoped = await self.scoped(agent_id)
        read = scoped.scope.read
        await self._read(
            scoped,
            "ha.get_history",
            {"start": start, "end": end, "entity_ids": entity_ids},
        )
        if entity_ids is None:
            ids = sorted(
                s.entity_id for s in self._s.states if read.contains(s.entity_id)
            )
        else:
            self._certain(read, entity_ids)
            ids = sorted({e for e in entity_ids if read.contains(e)})
        if not ids:
            return []
        command: dict[str, Any] = {
            "type": "history/history_during_period",
            "start_time": start,
            "entity_ids": ids,
            "minimal_response": flags.get("minimal_response", False),
            "no_attributes": flags.get("no_attributes", False),
            "significant_changes_only": flags.get("significant_changes_only", True),
        }
        if end is not None:
            command["end_time"] = end
        raw = await self._command(command, paging.history)
        if not isinstance(raw, Mapping):
            return []
        asked = set(ids)

        def convert() -> list[list[dict[str, Any]]]:
            out: list[list[dict[str, Any]]] = []
            for entity_id, rows in raw.items():
                if str(entity_id) not in asked or not isinstance(rows, list):
                    continue
                out.append([_history_row(str(entity_id), r) for r in rows])
            return out

        # 4 MiB of history is 120,000 rows: 0.57 s of work (TASK-188). The
        # thread lets the event loop run.
        return await asyncio.to_thread(convert)

    async def statistics(self, agent_id: str, message: Mapping[str, Any]) -> Any:
        """HA long-term statistics of entities in the read scope: the
        answer of ``recorder/statistics_during_period``, one list of rows
        for each statistic ID.

        As the tool ``ha.get_statistics``, one ID outside the
        read scope refuses the whole call before HA gets a command.
        """
        extra = sorted(str(k) for k in message if k not in STATISTICS_KEYS)
        if extra:
            msg = f"the channel does not take {', '.join(extra)}"
            raise HAFailure("bad_request", msg)
        fields = {k: v for k, v in message.items() if k not in {"id", "type"}}
        try:
            query = StatisticsQuery.model_validate(fields)
        except ValidationError as err:
            first = err.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise HAFailure("bad_request", f"{where}: {first['msg']}") from None
        ids = sorted(set(query.statistic_ids))
        command: dict[str, Any] = {
            "type": "recorder/statistics_during_period",
            "start_time": query.start_time.isoformat(),
            "statistic_ids": ids,
            "period": query.period,
        }
        if query.end_time is not None:
            command["end_time"] = query.end_time.isoformat()
        scoped = await self.scoped(agent_id)
        try:
            check_read(
                scoped.scope,
                ids,
                scoped.snapshot,
                scoped.agent.definition.tools.ha.targets,
            )
        except ScopeDeniedError as err:
            if scoped.scope.can_read:
                # A level refusal gets its audit row in _read.
                await self._denied(scoped, "ha.get_statistics", command, err)
                changing = err.code == REGISTRY_CHANGING
                code = "ha_unavailable" if changing else "scope_denied"
                raise HAFailure(code, err.message) from None
        await self._read(scoped, "ha.get_statistics", command)
        try:
            async with asyncio.timeout(STATISTICS_LIMIT):
                raw = await self._command(command, paging.statistics)
        except TimeoutError:
            msg = (
                f"the statistics read took more than {STATISTICS_LIMIT:g} s; "
                "ask for a shorter time or for fewer IDs"
            )
            raise HAFailure("upstream_error", msg) from None
        if not isinstance(raw, Mapping):
            return {}
        asked = set(ids)
        return {k: v for k, v in raw.items() if k in asked}

    async def logbook(
        self, agent_id: str, start: str, end: str | None, entity_ids: list[str] | None
    ) -> list[dict[str, Any]]:
        """The logbook entries of entities in the read scope."""
        scoped = await self.scoped(agent_id)
        read = scoped.scope.read
        await self._read(
            scoped,
            "ha.get_logbook",
            {"start": start, "end": end, "entity_ids": entity_ids},
        )
        command: dict[str, Any] = {"type": "logbook/get_events", "start_time": start}
        if end is not None:
            command["end_time"] = end
        if entity_ids is not None:
            self._certain(read, entity_ids)
            ids = sorted({e for e in entity_ids if read.contains(e)})
        elif not read.all:
            # HA filters, so that the answer holds no entity outside the scope
            # (TASK-188). The filter below stays for each row. A listed entity
            # that HA no longer has stays in the filter: its old rows count.
            # With a filter, HA reads only the event types of the integrations
            # of the entities (design-machine 5.2).
            ids = sorted(read.entity_set(s.entity_id for s in self._s.states))
        else:
            ids = None
        if ids is not None:
            if not ids:
                return []
            command["entity_ids"] = ids
        raw = await self._command(command, paging.logbook)
        rows = raw if isinstance(raw, list) else []
        return await asyncio.to_thread(
            lambda: [
                _logbook_row(row, read)
                for row in rows
                if isinstance(row, Mapping)
                and isinstance(row.get("entity_id"), str)
                and read.contains(row["entity_id"])
            ]
        )

    async def registry_list(self, agent_id: str, which: str) -> list[dict[str, Any]]:
        """A registry list (``entity``, ``device`` or ``area``) with the
        entities in the read scope, and the devices and areas of those."""
        scoped = await self.scoped(agent_id)
        await self._read(scoped, f"ha.{which}_registry", {"list": which})
        read = scoped.scope.read
        entities = await self._command({"type": "config/entity_registry/list"})
        kept = [
            e
            for e in (entities if isinstance(entities, list) else [])
            if isinstance(e, Mapping)
            and isinstance(e.get("entity_id"), str)
            and read.contains(e["entity_id"])
        ]
        if which == "entity":
            return [dict(e) for e in kept]
        devices_raw = await self._command({"type": "config/device_registry/list"})
        device_ids = {e.get("device_id") for e in kept} - {None}
        devices = [
            d
            for d in (devices_raw if isinstance(devices_raw, list) else [])
            if isinstance(d, Mapping)
            and (scoped.scope.admin or d.get("id") in device_ids)
        ]
        if which == "device":
            return [dict(d) for d in devices]
        areas_raw = await self._command({"type": "config/area_registry/list"})
        area_ids = {e.get("area_id") for e in kept} | {
            d.get("area_id") for d in devices
        }
        return [
            dict(a)
            for a in (areas_raw if isinstance(areas_raw, list) else [])
            if isinstance(a, Mapping)
            and (scoped.scope.admin or a.get("area_id") in area_ids - {None})
        ]

    # ---------------------------------------------------- service calls

    async def call_service(  # noqa: PLR0913 - one HA service call
        self,
        agent_id: str,
        domain: str,
        service: str,
        data: Mapping[str, Any] | None,
        target: Mapping[str, Any] | None,
        *,
        return_response: bool,
    ) -> dict[str, Any]:
        """Call a service through the tool executor (the scope check and the
        audit log). Return ``{"context_id", "response"}``."""
        scoped = await self.scoped(agent_id)
        executor = self._s.executor()
        if executor is None:
            raise HAFailure("ha_unavailable", "the tools do not run yet")
        ctx = ToolContext(scoped.agent, origin=MACHINE_ORIGIN)
        args: dict[str, Any] = {
            "domain": domain,
            "service": service,
            "return_response": return_response,
        }
        if data:
            args["data"] = dict(data)
        if target:
            args["target"] = dict(target)
        result = await executor.execute(ctx, "ha.call_service", args)
        return _result(result)

    # ----------------------------------------------------------- events

    async def subscribe_check(self, agent_id: str, what: str) -> None:
        """Check and audit a subscription."""
        scoped = await self.scoped(agent_id)
        await self._read(scoped, f"ha.{what}", {"subscribe": what})

    async def fates(
        self, agent_id: str, events: Sequence[Mapping[str, Any]]
    ) -> list[Fate]:
        """What happens to each event now. While the registry is stale, the
        app does not know the scope: ``hold``."""
        try:
            scoped = await self.scoped(agent_id)
        except HAFailure as err:
            fate: Fate = "hold" if err.code == "ha_unavailable" else "drop"
            return [fate] * len(events)
        return [event_fate(scoped.scope, event) for event in events]

    def current_states(self) -> Iterable[Any]:
        return iter(self._s.states)


def _history_row(entity_id: str, row: Any) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        return {"entity_id": entity_id}
    updated = row.get("lu")
    changed = row.get("lc", updated)
    out: dict[str, Any] = {
        "entity_id": entity_id,
        "state": row.get("s"),
        "last_changed": iso(changed),
        "last_updated": iso(updated if updated is not None else changed),
    }
    if "a" in row:
        out["attributes"] = row["a"]
    return out


def _result(result: ToolResult) -> dict[str, Any]:
    if result.ok:
        data = result.data if isinstance(result.data, Mapping) else {}
        return {"context_id": data.get("context_id"), "response": data.get("response")}
    code = result.error_code or "scope_denied"
    message = result.error or code
    if code == "invalid_arguments":
        raise HAFailure("bad_request", message)
    if code == "too_large":
        raise HAFailure("too_large", message)
    if code in _UNAVAILABLE:
        raise HAFailure("ha_unavailable", message)
    if code in _UPSTREAM:
        raise HAFailure("upstream_error", message)
    raise HAFailure("scope_denied", f"{code}: {message}")


async def gather_quietly(*tasks: asyncio.Task[Any]) -> None:
    """Cancel and wait for ``tasks``."""
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOG.exception("a machine HA task failed")


def _logbook_row(row: Mapping[str, Any], read: ResolvedScope) -> dict[str, Any]:
    """A logbook row of an entity in the read scope. The ``context_*`` keys
    name the cause of the entry: another entity, a service or a user. They
    stay only when the cause is an entity in the read scope. The user ID
    never stays."""
    cause = row.get("context_entity_id")
    keep = isinstance(cause, str) and read.contains(cause)
    out = {
        k: v
        for k, v in row.items()
        if not k.startswith("context_") or (keep and k != "context_user_id")
    }
    out["when"] = iso(row.get("when"))
    return out
