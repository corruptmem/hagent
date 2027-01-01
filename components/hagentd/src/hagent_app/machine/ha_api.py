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
  time when the route sends it, also after a scope change. When the app
  cannot know the answer yet, the route holds the event and asks again
  (TASK-277). So an agent does not keep an old state.
- **Waits.** A scope is worth something only for its ``Basis``
  (``tools/basis.py``). ``current`` compares the basis and never waits. A read
  asks again after the audit write and before each command to HA.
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
import itertools
import logging
import time
from collections import deque
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Set,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from hagent_app.agents.definition import INDIRECT_DOMAINS, READ_ALLOWLIST
from hagent_app.ha import paging
from hagent_app.ha.client import HAError, HATooLargeError
from hagent_app.machine.grants import CHANGING_TEXT, HAView
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall
from hagent_app.tools.base import ToolContext
from hagent_app.tools.basis import CheckedHA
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
    from hagent_app.tools.basis import Basis, Grounds
    from hagent_app.tools.executor import ToolExecutor
    from hagent_app.tools.registry import HARegistry, RegistrySnapshot
    from hagent_app.tools.scope import ResolvedScope

_LOG = logging.getLogger(__name__)

# A paged read of ``ha.paging``.
type _PagedRead = Callable[..., Awaitable[Any]]
# The domain, the name and the description of an HA service.
type _Service = tuple[str, str, Any]
_PAGED_HINT = "ask for a shorter period or for fewer entities"

# Runaway limit of design-machine section 6: HA calls in a window.
HA_CALLS = 600
HA_WINDOW = 60.0
# A cached scope stays at most this long, also without a change event.
SCOPE_TTL = 5.0
# The reads of an agent before a request gives up: each one was old already.
MAX_READS = 5
# The states that one step of a list of all states takes. The event loop
# runs between two steps.
LIST_PART = 250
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
    grounds: Grounds
    executor: Callable[[], ToolExecutor | None]
    registry: Callable[[], HARegistry | None]
    audit: Callable[[], AuditLog | None]


@dataclass(slots=True)
class Scoped:
    agent: Agent
    scope: AgentScope
    snapshot: RegistrySnapshot | None
    basis: Basis


@dataclass(frozen=True, slots=True)
class Answer:
    """The data of a large answer, made with ``scoped``.

    The app waits while it makes the text of the data, so the access can end
    before the answer leaves. ``permitted`` tells if another scope permits all
    that the data holds. The caller asks ``HAGateway.permits`` after its last
    wait."""

    data: Any
    scoped: Scoped
    permitted: Callable[[Scoped], bool]


# Makes an answer from what HA gave, with the scope of the moment. HA gets no
# command. It raises ``HAFailure`` when the scope refuses the request.
type Make = Callable[[], Awaitable[Answer]]


def _covers(entity_ids: Collection[str]) -> Callable[[Scoped], bool]:
    """``Answer.permitted`` of data that holds these entities."""
    return lambda scoped: scoped.scope.read.covers(entity_ids)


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
        kind = event.get("event_type")
        free = isinstance(kind, str) and kind in NO_ENTITY_EVENTS
        return "pass" if free else "drop"
    missing = [name for name in names if not scope.read.contains(name)]
    if not missing:
        return "pass"
    return "hold" if all(map(scope.read.in_doubt, missing)) else "drop"


def entity_fate(scope: AgentScope, entity_id: str) -> Fate:
    """``event_fate`` of an event that names only this entity."""
    if scope.admin or (scope.can_read and scope.read.contains(entity_id)):
        return "pass"
    return "hold" if scope.can_read and scope.read.in_doubt(entity_id) else "drop"


def control_domains(scope: AgentScope) -> set[str]:
    """The domains that the control scope names, itself or by an entity."""
    control = scope.control
    return set(control.domains - control.excluded_domains) | {
        e.split(".", 1)[0] for e in control.entities
    }


def compressed_state(state: Any) -> dict[str, Any]:
    """``compressed`` of a cached state (``ha.state_cache.State``)."""
    out = {"s": state.state, "a": dict(state.attributes)}
    if isinstance(state.context.get("id"), str):
        out["c"] = state.context["id"]
    out["lc"] = state.last_changed.timestamp()
    if state.last_updated != state.last_changed:
        out["lu"] = state.last_updated.timestamp()
    return out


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
        # Each agent with the time of its read, and its scope.
        self._agents: dict[str, tuple[Agent, float]] = {}
        self._scopes: dict[str, Scoped] = {}
        # One machine at a time builds the list of all its states. After a
        # reconnect, each machine needs one, and the app must not stop.
        self.builds = asyncio.Lock()
        self._calls: dict[str, deque[float]] = {}
        self._config: dict[str, Any] | None = None

    # ------------------------------------------------------------ scope

    def invalidate(self, agent_id: str) -> None:
        """Forget the agent and its scope (a definition change)."""
        self._agents.pop(agent_id, None)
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

    async def scoped(self, agent_id: str) -> Scoped:
        """The agent and its scope as they are now. Raise ``HAFailure``. It
        returns with no wait after the check."""
        for _ in range(MAX_READS):
            found = self.current(agent_id)
            if found is not None:
                return found
            await self._load(agent_id)
        msg = "the definition of the agent changes again and again; try again"
        raise HAFailure("ha_unavailable", msg)

    def current(self, agent_id: str) -> Scoped | None:
        """The agent and its scope as they are now, with no wait. ``None``
        when the app must read the agent first (``_load``). Raise
        ``HAFailure``."""
        agent, at = self._agents.get(agent_id, (None, 0.0))
        grounds = self._s.grounds
        if (
            agent is None
            or self._clock() - at >= SCOPE_TTL
            or not grounds.definitions.newest(agent.id, agent.version)
        ):
            return None
        cached = self._scopes.get(agent_id)
        if cached is not None and cached.agent is not agent:
            cached = None
        if cached is not None and grounds.holds(cached.basis):
            return cached
        basis, snapshot = grounds.take(agent), self._snapshot()
        if (
            cached is not None
            and snapshot is not None
            and snapshot.same_load(cached.snapshot)
        ):
            # Only the doubt changed. A burst has one event for each change,
            # so do not resolve the scope again.
            scope = cached.scope.with_touched(snapshot.touched)
        else:
            try:
                scope = agent_scope(agent.definition, snapshot)
            except RegistryUnavailableError as err:
                registry = self._s.registry()
                why = str(err) if registry is None else registry.problem
                raise HAFailure("ha_unavailable", why) from None
        found = self._scopes[agent_id] = Scoped(agent, scope, snapshot, basis)
        return found

    async def _load(self, agent_id: str) -> None:
        """Read the agent for ``current``. Raise ``HAFailure``."""
        agent = await self._s.reader.get(agent_id)
        if agent is None:
            self.invalidate(agent_id)
            raise HAFailure("not_found", "the agent does not exist")
        self._agents[agent_id] = (agent, self._clock())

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
        scoped = await self.scoped(agent_id)
        scope, tools = scoped.scope, scoped.agent.definition.tools
        known = sorted(s.entity_id for s in self._s.states)
        return {
            "level": scope.access_level,
            "read": [e for e in known if scope.read.contains(e)],
            "control": [e for e in known if scope.control.contains(e)],
            "services": {
                "any": scope.services.any_,
                "allow": list(scope.services.allow),
            },
            "automations": tools.ha.automation_rights.model_dump(mode="json"),
            "config_files": tools.config_files,
        }

    # ------------------------------------------------------------ audit

    async def _readable(self, agent_id: str) -> Scoped:
        """``scoped``, for an agent with read access."""
        scoped = await self.scoped(agent_id)
        if not scoped.scope.can_read:
            raise HAFailure("scope_denied", "the agent has no HA read access")
        return scoped

    async def _same_access(
        self, agent_id: str, entity_ids: Collection[str] | None
    ) -> Scoped:
        """The scope as it is now. Raise ``HAFailure`` when its read scope does not
        permit the request that the app made from an earlier scope: each of
        ``entity_ids``, or each entity of HA for ``None``."""
        scoped = await self._readable(agent_id)
        read = scoped.scope.read
        self._certain(read, entity_ids or ())
        if read.unrestricted if entity_ids is None else read.covers(entity_ids):
            return scoped
        msg = "the access of the agent changed during the read; try again"
        raise HAFailure("ha_unavailable", msg)

    async def _now(self, agent_id: str, named: Collection[str] | None) -> Scoped:
        """The scope for ``Make``. Raise ``HAFailure`` when it does not permit
        each entity that the request named. With no named ones, the answer
        leaves out what the scope does not permit."""
        if named:
            return await self._same_access(agent_id, named)
        return await self._readable(agent_id)

    @asynccontextmanager
    async def _reading(
        self, agent_id: str, tool: str, request: Mapping[str, Any]
    ) -> AsyncIterator[Scoped]:
        """Check the read level and write the audit row of a read. The block
        gets the scope after that write, and the row gets its result."""
        scoped = await self.scoped(agent_id)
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
        try:
            scoped = await self._readable(agent_id)
        except HAFailure as err:
            # HA gets nothing.
            await audit.refused(row, call, err.code, err.message)
            raise
        try:
            yield scoped
        except HAFailure as err:
            await audit.finish(row, "error", error=f"{err.code}: {err.message}")
            raise
        except BaseException as err:
            await asyncio.shield(audit.finish(row, "error", error=repr(err)))
            raise
        await audit.finish(row, "ok")

    async def _denied(
        self,
        scoped: Scoped,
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

    async def _pages(
        self,
        read: _PagedRead,
        message: Mapping[str, Any],
        check: Callable[[], Awaitable[object]],
    ) -> Any:
        """A paged read (``ha.paging``). ``check`` runs before each page."""
        ha = cast("HAClient", CheckedHA(self._s.ha, check))
        # The answer goes back in one HTTP answer: INLINE_TOTAL.
        work = read(ha, message, limit=paging.INLINE_TOTAL, hint=_PAGED_HINT)
        return await self._ha_errors(work)

    async def _command(self, message: Mapping[str, Any]) -> Any:
        """Send one command."""
        return await self._ha_errors(self._s.ha.command(message))

    async def _ha_errors(self, work: Awaitable[Any]) -> Any:
        """Wait for HA. Each fault is an ``HAFailure``."""
        try:
            return await work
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

    async def states(self, agent_id: str) -> Make:
        async with self._reading(agent_id, "ha.get_states", {"path": "states"}):
            self._ready()

        async def make() -> Answer:
            """The event loop runs between two parts: 4,000 states need about
            100 ms (TASK-188)."""
            async with self.builds:
                scoped = await self._readable(agent_id)
                self._ready()
                read = scoped.scope.read
                states = [s for s in self._s.states if read.contains(s.entity_id)]
                out: list[dict[str, Any]] = []
                for part in itertools.batched(states, LIST_PART, strict=False):
                    out += map(state_data, part)
                    await asyncio.sleep(0)
            return Answer(out, scoped, _covers([s.entity_id for s in states]))

        return make

    async def state(self, agent_id: str, entity_id: str) -> dict[str, Any]:
        async with self._reading(
            agent_id, "ha.get_state", {"entity_id": entity_id}
        ) as scoped:
            read = scoped.scope.read
            self._ready()
            self._certain(read, [entity_id])
            valid = ENTITY_ID.fullmatch(entity_id) and read.contains(entity_id)
            found = self._s.states.get(entity_id) if valid else None
            if found is None:
                raise HAFailure("not_found", "Entity not found.")
            return state_data(found)

    def _ready(self) -> None:
        if not self._s.states.ready:
            raise HAFailure("ha_unavailable", "the HA states are not loaded yet")

    async def services(self, agent_id: str) -> Make:
        """The services that the agent may call, as ``get_services`` gives
        them: domain -> service -> description."""
        async with self._reading(agent_id, "ha.get_services", {"path": "services"}):
            raw = await self._command({"type": "get_services"})
        services = [
            (str(domain), str(name), info)
            for domain, named in (raw if isinstance(raw, Mapping) else {}).items()
            if isinstance(named, Mapping)
            for name, info in named.items()
        ]

        def kept(scoped: Scoped, among: list[_Service]) -> list[_Service]:
            # Once for all services: the scope can hold thousands of entities.
            domains = control_domains(scoped.scope)
            return [s for s in among if self._may_call(scoped.scope, domains, *s)]

        async def make() -> Answer:
            scoped = await self._readable(agent_id)
            # HA can have more than 1,000 services (TASK-188).
            found = await asyncio.to_thread(kept, scoped, services)
            data: dict[str, dict[str, Any]] = {}
            for domain, name, info in found:
                data.setdefault(domain, {})[name] = info
            return Answer(data, scoped, lambda now: len(kept(now, found)) == len(found))

        return make

    @staticmethod
    def _may_call(
        scope: AgentScope, domains: Set[str], domain: str, service: str, info: Any
    ) -> bool:
        """``domains``: ``control_domains`` of the scope."""
        if scope.admin:
            return True
        name = f"{domain}.{service}"
        permitted = service_permitted(scope.services, domain, service)
        if (
            permitted
            and scope.has_control
            and (scope.control.has_domain(domain) or domain in domains)
        ):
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

    async def history(  # noqa: PLR0913 - keep the audit source out of HA flags
        self,
        agent_id: str,
        start: str,
        end: str | None,
        entity_ids: list[str] | None,
        flags: Mapping[str, bool],
        *,
        panel: bool = False,
    ) -> Make:
        """The REST history: one list of states for each entity."""
        request = {"start": start, "end": end, "entity_ids": entity_ids}
        tool = "panel.get_history" if panel else "ha.get_history"
        async with self._reading(agent_id, tool, request) as scoped:
            read = scoped.scope.read
            if entity_ids is None:
                ids = sorted(
                    s.entity_id for s in self._s.states if read.contains(s.entity_id)
                )
            else:
                self._certain(read, entity_ids)
                ids = sorted({e for e in entity_ids if read.contains(e)})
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
            check = partial(self._same_access, agent_id, ids)
            raw = await self._pages(paging.history, command, check) if ids else {}

        def convert(asked: set[str]) -> dict[str, list[dict[str, Any]]]:
            return {
                str(entity_id): [_history_row(str(entity_id), r) for r in rows]
                for entity_id, rows in raw.items()
                if str(entity_id) in asked and isinstance(rows, list)
            }

        async def make() -> Answer:
            scoped = await self._now(agent_id, entity_ids and ids)
            read = scoped.scope.read
            asked = {e for e in ids if read.contains(e)}
            if not isinstance(raw, Mapping):
                return Answer([], scoped, _covers(()))
            # 4 MiB of history is 120,000 rows: 0.57 s of work (TASK-188). The
            # thread lets the event loop run.
            found = await asyncio.to_thread(convert, asked)
            return Answer(list(found.values()), scoped, _covers(found))

        return make

    async def statistics(
        self, agent_id: str, message: Mapping[str, Any], *, panel: bool = False
    ) -> Make:
        """HA long-term statistics of entities in the read scope: the
        answer of ``recorder/statistics_during_period``, one list of rows
        for each statistic ID.

        As the tool ``ha.get_statistics``, one ID outside the
        read scope refuses the whole call before HA gets a command.
        """
        tool = "panel.get_statistics" if panel else "ha.get_statistics"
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
                await self._denied(scoped, tool, command, err)
                changing = err.code == REGISTRY_CHANGING
                code = "ha_unavailable" if changing else "scope_denied"
                raise HAFailure(code, err.message) from None
        check = partial(self._same_access, agent_id, ids)
        async with self._reading(agent_id, tool, command):
            try:
                async with asyncio.timeout(STATISTICS_LIMIT):
                    raw = await self._pages(paging.statistics, command, check)
            except TimeoutError:
                msg = (
                    f"the statistics read took more than {STATISTICS_LIMIT:g} s; "
                    "ask for a shorter time or for fewer IDs"
                )
                raise HAFailure("upstream_error", msg) from None
        asked = set(ids)
        rows = raw if isinstance(raw, Mapping) else {}
        found = {k: v for k, v in rows.items() if k in asked}

        async def make() -> Answer:
            return Answer(found, await self._same_access(agent_id, ids), _covers(found))

        return make

    async def logbook(
        self, agent_id: str, start: str, end: str | None, entity_ids: list[str] | None
    ) -> Make:
        """The logbook entries of entities in the read scope."""
        request = {"start": start, "end": end, "entity_ids": entity_ids}
        async with self._reading(agent_id, "ha.get_logbook", request) as scoped:
            read = scoped.scope.read
            command: dict[str, Any] = {
                "type": "logbook/get_events",
                "start_time": start,
            }
            if end is not None:
                command["end_time"] = end
            if entity_ids is not None:
                self._certain(read, entity_ids)
                ids = sorted({e for e in entity_ids if read.contains(e)})
            elif not read.unrestricted:
                # HA filters, so that the answer holds no entity outside the
                # scope (TASK-188). The filter below stays for each row. A
                # listed entity that HA no longer has stays in the filter: its
                # old rows count. With a filter, HA reads only the event types
                # of the integrations of the entities (design-machine 5.2).
                ids = sorted(read.entity_set(s.entity_id for s in self._s.states))
            else:
                ids = None
            if ids is not None:
                command["entity_ids"] = ids
            check = partial(self._same_access, agent_id, ids)
            none = ids is not None and not ids
            raw = [] if none else await self._pages(paging.logbook, command, check)
        rows = [
            row
            for row in (raw if isinstance(raw, list) else [])
            if isinstance(row, Mapping) and isinstance(row.get("entity_id"), str)
        ]

        async def make() -> Answer:
            scoped = await self._now(agent_id, entity_ids and ids)
            read = scoped.scope.read

            def convert() -> tuple[list[dict[str, Any]], set[str]]:
                found = [
                    _logbook_row(r, read) for r in rows if read.contains(r["entity_id"])
                ]
                # A row can also name its cause.
                keys = ("entity_id", "context_entity_id")
                return found, {r[k] for r in found for k in keys if k in r}

            found, held = await asyncio.to_thread(convert)
            return Answer(found, scoped, _covers(held))

        return make

    async def registry_list(self, agent_id: str, which: str) -> Make:
        """A registry list (``entity``, ``device`` or ``area``) with the
        entities in the read scope, and the devices and areas of those.

        The lists and the scope must come from one registry view: an old list
        and a new scope together can name a device outside both."""
        request = {"list": which}
        async with self._reading(agent_id, f"ha.{which}_registry", request) as first:
            scoped = first
            for _ in range(MAX_READS):
                lists = await self._registry_lists(scoped.basis, which)
                if lists is not None:
                    break
                scoped = await self._readable(agent_id)
            else:
                raise HAFailure("ha_unavailable", CHANGING_TEXT)
        entries = self._registry_entries(scoped, lists, which)
        key = "id" if which == "device" else f"{which}_id"

        async def make() -> Answer:
            now, kept = await self._readable(agent_id), entries
            if now.basis != scoped.basis:
                # Not the lists again with the scope of now: see above.
                ids = _registry_permits(now, which, {e.get(key) for e in entries})
                kept = [e for e in entries if e.get(key) in ids]
            held = {e.get(key) for e in kept}
            named: set[str] = set()
            if which == "area":
                kept, named = _area_entities(kept, now.scope.read)
            return Answer(
                kept,
                now,
                lambda s: (
                    _registry_permits(s, which, held) == held
                    and s.scope.read.covers(named)
                ),
            )

        return make

    @staticmethod
    def _registry_entries(
        scoped: Scoped, lists: list[Any], which: str
    ) -> list[dict[str, Any]]:
        """The entries of ``registry_list`` from the lists of HA."""
        entities, devices_raw, areas_raw = lists
        read = scoped.scope.read
        kept = [
            e
            for e in (entities if isinstance(entities, list) else [])
            if isinstance(e, Mapping)
            and isinstance(e.get("entity_id"), str)
            and read.contains(e["entity_id"])
        ]
        if which == "entity":
            return [dict(e) for e in kept]
        device_ids = {e.get("device_id") for e in kept} - {None}
        devices = [
            d
            for d in (devices_raw if isinstance(devices_raw, list) else [])
            if isinstance(d, Mapping)
            and (scoped.scope.admin or d.get("id") in device_ids)
        ]
        if which == "device":
            return [dict(d) for d in devices]
        area_ids = {e.get("area_id") for e in kept} | {
            d.get("area_id") for d in devices
        }
        return [
            dict(a)
            for a in (areas_raw if isinstance(areas_raw, list) else [])
            if isinstance(a, Mapping)
            and (scoped.scope.admin or a.get("area_id") in area_ids - {None})
        ]

    async def _registry_lists(self, basis: Basis, which: str) -> list[Any] | None:
        """The entity list, and for ``device`` and ``area`` the lists that
        they need too. ``None`` when the basis ends before the last answer."""
        needs = {"entity": 1, "device": 2, "area": 3}[which]
        lists: list[Any] = [None] * 3
        for n, kind in enumerate(("entity", "device", "area")[:needs]):
            lists[n] = await self._command({"type": f"config/{kind}_registry/list"})
            if not self._s.grounds.holds(basis):
                return None
        return lists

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
        async with self._reading(agent_id, f"ha.{what}", {"subscribe": what}):
            pass

    def fate(self, agent_id: str, event: Mapping[str, Any]) -> Fate | None:
        """What happens to the event now, with no wait. While the registry is
        stale, the app does not know the scope: ``hold``. ``None`` when the
        caller must call ``known`` first."""
        try:
            scoped = self.current(agent_id)
        except HAFailure:
            return "hold"
        return None if scoped is None else event_fate(scoped.scope, event)

    async def known(self, agent_id: str) -> bool:
        """Read the agent for ``fate``. False when it is gone."""
        try:
            await self._load(agent_id)
        except HAFailure:
            return False
        return True

    def holds(self, scoped: Scoped) -> bool:
        """True if ``scoped`` is still right. It never waits."""
        return self._s.grounds.holds(scoped.basis)

    async def permits(self, answer: Answer) -> bool:
        """True if the scope of now permits all that the answer holds. Raise
        ``HAFailure`` when the agent has no scope now. HA gets no command. It
        returns with no wait after the check: the answer must leave at once.

        Another change of the definition or of the HA registries does not
        matter: a machine must not lose a read for it."""
        now = await self._readable(answer.scoped.agent.id)
        return now.basis == answer.scoped.basis or answer.permitted(now)

    async def present(self, agent_id: str) -> tuple[Scoped, list[Any]] | None:
        """The scope and every state as they are now, or ``None`` while the
        app does not know one of them. It returns with no wait after the
        look."""
        try:
            scoped = await self.scoped(agent_id)
        except HAFailure:
            return None
        states = self._s.states
        if not states.ready or states.stale:
            return None
        return scoped, list(states)


def _area_entities(
    areas: list[dict[str, Any]], read: ResolvedScope
) -> tuple[list[dict[str, Any]], set[str]]:
    """The area entries with ``None`` for each entity outside the read scope, and
    the entities that they still name. HA has fields such as
    ``temperature_entity_id`` in an entry. A later field of this form counts
    too."""
    named: set[str] = set()

    def field(key: str, value: Any) -> Any:
        if not key.endswith("_entity_id") or value is None:
            return value
        if not isinstance(value, str) or not read.contains(value):
            return None
        named.add(value)
        return value

    return [{k: field(k, v) for k, v in area.items()} for area in areas], named


def _registry_permits(scoped: Scoped, which: str, ids: set[Any]) -> set[Any]:
    """Those of ``ids`` that a registry list may show now: a permitted entity,
    its device, and the areas of both. A device or an area counts only through
    an entity with no change since the last load."""
    read, reg = scoped.scope.read, scoped.snapshot
    if scoped.scope.admin:
        return ids
    if which == "entity":
        return {e for e in ids if read.contains(e)}
    if reg is None:
        return set()
    entries = [
        e
        for e in reg.entities.values()
        if e.entity_id not in reg.touched and read.contains(e.entity_id)
    ]
    devices = {e.device_id for e in entries if e.device_id is not None}
    if which == "device":
        return ids & devices
    areas = {e.area_id for e in entries if e.area_id is not None}
    return ids & (areas | {d.area_id for d in reg.devices.values() if d.id in devices})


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
    if code in {"too_large", "rate_limited"}:
        raise HAFailure(code, message)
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
