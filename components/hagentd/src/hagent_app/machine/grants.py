"""The rules of a harness request for HA scope (design-machine section 5.10).

``request_kinds.py`` lists each kind of a request. This module has the rules
of the kind ``ha_scope``.

This module is pure: it takes the definition of the agent, a registry
snapshot and the request, and it does no I/O. It never calls HA.

Terms:

- **Access** (``Access``): the ``ha`` object of a request, of a subset and
  of a decision: what to read, what to control, the exact service names
  (``services``) and ``any`` (each service that is not indirect).
- **Held part**: a part of a request that the current scope already gives.
- **Grant** (``Grant``): the changes that an approval makes to the current
  definition. The operator sees the grant, not the request text.

The definition has a ``read`` and a ``control`` scope and the services
``any`` and ``allow`` (TASK-248). A request maps onto these fields
directly (TASK-248.2). An approval adds exactly the approved parts: the
control targets to ``control``, the read targets to ``read``, the service
names to ``allow``, and ``any`` only when the operator approves it. No
approval gives a part that the request does not name. No approval takes a
part away, with one exception: a first control turns ``any`` off unless
the operator approves it, because ``any`` had no effect before (``merge``).
A request has no level.

Before TASK-248.2, a request had a level and a list of services. Such a
request converts on load (``Access.from_json``): the level goes, and the
list becomes ``services``. The conversion never gives control or ``any``
from the old level, so an old open request never gives more than its
named parts.

A partial approval never opens a part that the operator refused, for read,
for control or for a service: ``merge`` compares the result with the whole
request (``_check_refused``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from hagent_app.agents.definition import (
    INDIRECT_DOMAINS,
    READ_ALLOWLIST,
    AgentDefinition,
    HAServices,
)
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.tools.registry import RegistrySnapshot, RegistryUnavailableError
from hagent_app.tools.scope import (
    NOTHING,
    AgentScope,
    ResolvedScope,
    agent_scope,
    read_service_permitted,
    scope_needs_registry,
    service_permitted,
)

if TYPE_CHECKING:
    from hagent_app.machine.limit_grants import MachineView

KIND = "ha_scope"
CARD_TEXT = (
    "The agent asks for more access to Home Assistant. "
    "Approve or deny the request in the chat of the agent."
)
MAX_REASON = 2000
MAX_NOTE = 2000
MAX_ENTITIES = 200
MAX_DOMAINS = 20
MAX_SERVICES = 50
# HA limits an entity ID to 255 characters.
MAX_NAME = 255
MAX_VERSION_NOTE = 2000
# The service names that the card text names before "and <n> more".
MAX_SHOWN = 5
_ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_DOMAIN = re.compile(r"[a-z0-9_]+")
_SERVICE = re.compile(r"([a-z0-9_]+)\.([a-z0-9_]+|\*)")
# The levels of a request body before TASK-248.2. The app checks and drops
# the field.
_OLD_LEVELS = ("read", "control")


class RequestError(Exception):
    """A refused request call, with a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _bad(message: str) -> RequestError:
    return RequestError("bad_request", message)


def _not_allowed(message: str) -> RequestError:
    return RequestError("request_not_allowed", message)


def domain_of(name: str) -> str:
    return name.split(".", 1)[0]


# ---------------------------------------------------------------- access


@dataclass(frozen=True, slots=True)
class Targets:
    """Entities and domains, each sorted and with no duplicate."""

    entities: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.entities or self.domains)

    def to_json(self) -> dict[str, Any]:
        return {"entities": list(self.entities), "domains": list(self.domains)}

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> Targets:
        if not data:
            return cls()
        return cls(tuple(data.get("entities") or ()), tuple(data.get("domains") or ()))


@dataclass(frozen=True, slots=True)
class Access:
    """The ``ha`` object. ``services`` holds exact service names (they go
    into ``tools.ha.services.allow``). ``any_`` asks for each service that
    is not indirect (``tools.ha.services.any``)."""

    read: Targets = Targets()
    control: Targets = Targets()
    services: tuple[str, ...] = ()
    any_: bool = False

    def __bool__(self) -> bool:
        return bool(self.read or self.control or self.services or self.any_)

    def to_json(self) -> dict[str, Any]:
        return {
            "read": self.read.to_json(),
            "control": self.control.to_json(),
            "services": {"any": self.any_, "allow": list(self.services)},
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Access:
        """A stored access object. ``parse_access`` checked it before.

        A stored object from before TASK-248.2 has ``level`` and a list of
        services. The level goes, and the list becomes ``services``. So the
        object never asks for control or ``any`` that it does not name."""
        services = data.get("services") or ()
        if isinstance(services, Mapping):
            names = tuple(services.get("allow") or ())
            any_ = services.get("any") is True
        else:
            names, any_ = tuple(services), False
        return cls(
            Targets.from_json(data.get("read")),
            Targets.from_json(data.get("control")),
            names,
            any_,
        )


def normal_json(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A stored ``ha`` object in the current shape (``Access.from_json``)."""
    return None if data is None else Access.from_json(data).to_json()


def _names(value: Any, what: str, form: re.Pattern[str]) -> tuple[str, ...]:
    if not isinstance(value, list):
        msg = f"{what} must be a list"
        raise _bad(msg)
    for name in value:
        if (
            not isinstance(name, str)
            or len(name) > MAX_NAME
            or not form.fullmatch(name)
        ):
            msg = f"{what}: {str(name)[:80]!r} has not the correct form"
            raise _bad(msg)
    return tuple(sorted(set(value)))


def _targets(value: Any, what: str) -> Targets:
    if value is None:
        return Targets()
    if not isinstance(value, Mapping):
        msg = f"{what} must be an object with entities and domains"
        raise _bad(msg)
    if value.get("all"):
        msg = f"{what}: a request cannot ask for all entities"
        raise _not_allowed(msg)
    unknown = sorted(set(value) - {"entities", "domains", "all"})
    if unknown:
        msg = f"{what} takes only entities and domains, not {unknown[0]!r}"
        raise _bad(msg)
    return Targets(
        _names(value.get("entities") or [], f"{what}.entities", _ENTITY),
        _names(value.get("domains") or [], f"{what}.domains", _DOMAIN),
    )


def _service_names(value: Any, what: str) -> tuple[str, ...]:
    found = _names(value or [], what, _SERVICE)
    for name in found:
        if name.endswith(".*"):
            if domain_of(name) in INDIRECT_DOMAINS:
                msg = f"{what}: name each {domain_of(name)} service exactly"
                raise _not_allowed(msg)
            msg = f"{what}: {name!r} is a wildcard; name each service exactly"
            raise _bad(msg)
    if len(found) > MAX_SERVICES:
        msg = f"{what} has more than {MAX_SERVICES} services"
        raise _bad(msg)
    return found


def _services(value: Any, what: str) -> tuple[tuple[str, ...], bool]:
    """``{"any": <bool>, "allow": [<name>]}``. A list is the form before
    TASK-248.2: the exact names, with ``any`` false."""
    if value is None or isinstance(value, list):
        return _service_names(value, what), False
    if not isinstance(value, Mapping):
        msg = f"{what} must be an object with any and allow"
        raise _bad(msg)
    unknown = sorted(set(value) - {"any", "allow"})
    if unknown:
        msg = f"{what} takes only any and allow, not {unknown[0]!r}"
        raise _bad(msg)
    any_ = value.get("any", False)
    if not isinstance(any_, bool):
        msg = f"{what}.any must be true or false"
        raise _bad(msg)
    return _service_names(value.get("allow"), f"{what}.allow"), any_


def parse_access(value: Any, what: str = "ha") -> Access:
    """Check the form of an ``ha`` object. Raise ``RequestError``.

    A body from before TASK-248.2 has ``level``. The app checks the value
    and drops it: the named parts say what the request asks for."""
    if not isinstance(value, Mapping):
        msg = f"{what} must be an object"
        raise _bad(msg)
    if value.get("all"):
        msg = f"{what}: a request cannot ask for all entities"
        raise _not_allowed(msg)
    unknown = sorted(set(value) - {"level", "read", "control", "services", "all"})
    if unknown:
        msg = f"{what} has the unknown field {unknown[0]!r}"
        raise _bad(msg)
    if "level" in value:
        level = value["level"]
        if level in ("none", "admin"):
            msg = f"{what}.level: a request cannot ask for the level {level!r}"
            raise _not_allowed(msg)
        if level not in _OLD_LEVELS:
            msg = f"{what}.level is an old field; leave it out"
            raise _bad(msg)
    read = _targets(value.get("read"), f"{what}.read")
    control = _targets(value.get("control"), f"{what}.control")
    services, any_ = _services(value.get("services"), f"{what}.services")
    if len(set(read.entities) | set(control.entities)) > MAX_ENTITIES:
        msg = f"{what} has more than {MAX_ENTITIES} entities"
        raise _bad(msg)
    if len(set(read.domains) | set(control.domains)) > MAX_DOMAINS:
        msg = f"{what} has more than {MAX_DOMAINS} domains"
        raise _bad(msg)
    found = Access(read, control, services, any_)
    if not found:
        msg = f"{what} names no entity, domain or service"
        raise _bad(msg)
    return found


def _encodable(value: str) -> bool:
    """False for text with a lone surrogate, which SQLite cannot store."""
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def parse_note(value: Any) -> str | None:
    """The optional note of the operator. Raise ``RequestError``."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_NOTE:
        msg = f"note must be text of at most {MAX_NOTE} characters"
        raise _bad(msg)
    if not _encodable(value):
        msg = "note has a lone surrogate, which is not valid text"
        raise _bad(msg)
    return value.strip() or None


def parse_reason(value: Any) -> str:
    """The reason of the agent. Raise ``RequestError``."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_REASON:
        msg = f"reason must be text of 1 to {MAX_REASON} characters"
        raise _bad(msg)
    if not _encodable(value):
        msg = "reason has a lone surrogate, which is not valid text"
        raise _bad(msg)
    return value.strip()


# ---------------------------------------------------------------- held parts


def current_scope(
    definition: AgentDefinition, snapshot: RegistrySnapshot | None
) -> AgentScope:
    """The current scope for the check of held parts. While the registry is
    not current, only the listed entities and domains count: a part that an
    area holds then stays in the request."""
    try:
        return agent_scope(definition, snapshot)
    except RegistryUnavailableError:
        ha = definition.tools.ha
        control = ResolvedScope(
            listed=frozenset(ha.control.entities),
            domains=frozenset(ha.control.domains),
        )
        inputs = frozenset(definition.inputs.entities)
        read = ResolvedScope(
            listed=frozenset(ha.read.entities) | inputs,
            domains=frozenset(ha.read.domains),
        )
        return AgentScope(
            read.union(control),
            control,
            ha.services,
            has_read=ha.enabled,
            has_control=not ha.control.empty,
        )


def _has_domain(scope: ResolvedScope, domain: str) -> bool:
    return scope.has_domain(domain)


def without_held(
    access: Access, definition: AgentDefinition, snapshot: RegistrySnapshot | None
) -> Access | None:
    """The access without the parts that the current scope holds, or
    ``None`` when nothing is left. What the agent asks to control is not
    in ``read`` again.

    A service name is held only when ``allow`` has the exact name: an exact
    name also permits a call with no target and a call on an entity of
    another domain, which ``any`` does not. ``any`` is held when it is on
    and the agent has a control target. An admin agent holds each part."""
    ha = definition.tools.ha
    if ha.admin:
        return None
    scope = current_scope(definition, snapshot)
    control = Targets(
        tuple(e for e in access.control.entities if not scope.control.contains(e)),
        tuple(d for d in access.control.domains if not _has_domain(scope.control, d)),
    )

    def read_held(entity: str) -> bool:
        return (
            (scope.can_read and scope.read.contains(entity))
            or entity in access.control.entities
            or domain_of(entity) in access.control.domains
        )

    read = Targets(
        tuple(e for e in access.read.entities if not read_held(e)),
        tuple(
            d
            for d in access.read.domains
            if not (scope.can_read and _has_domain(scope.read, d))
            and d not in access.control.domains
        ),
    )
    services = tuple(n for n in access.services if n not in ha.services.allow)
    # ``any`` with no control target has no effect, and a first control
    # turns it off (``merge``). So only ``any`` next to control holds it.
    any_held = ha.services.any_ and not ha.control.empty
    left = Access(read, control, services, access.any_ and not any_held)
    return left or None


def check_needs_scope(access: Access, definition: AgentDefinition) -> None:
    """An agent with no HA access has no scope, and services need a scope.
    So no approval of only services can work."""
    if not definition.tools.ha.enabled and not (access.read or access.control):
        msg = (
            "the agent has no HA scope, so a request must name an entity or a "
            "domain next to the services"
        )
        raise _not_allowed(msg)


# ---------------------------------------------------------------- subset


def parse_subset(value: Any, request: Access) -> Access:
    """The part of ``request`` that the operator approves. Each refusal is
    ``bad_request`` and names the first wrong part."""
    try:
        subset = parse_access(value, "subset")
    except RequestError as err:
        raise _bad(err.message) from None
    if subset.any_ and not request.any_:
        msg = "subset.services.any: the request does not ask for any service"
        raise _bad(msg)
    allowed = (
        (
            "subset.read.entities",
            subset.read.entities,
            {*request.read.entities, *request.control.entities},
        ),
        (
            "subset.read.domains",
            subset.read.domains,
            {*request.read.domains, *request.control.domains},
        ),
        (
            "subset.control.entities",
            subset.control.entities,
            set(request.control.entities),
        ),
        (
            "subset.control.domains",
            subset.control.domains,
            set(request.control.domains),
        ),
        ("subset.services.allow", subset.services, set(request.services)),
    )
    for what, names, pool in allowed:
        for name in names:
            if name not in pool:
                msg = f"{what}: {name!r} is not in the request"
                raise _bad(msg)
    read = Targets(
        tuple(e for e in subset.read.entities if e not in subset.control.entities),
        tuple(d for d in subset.read.domains if d not in subset.control.domains),
    )
    for entity in read.entities:
        if domain_of(entity) in subset.control.domains:
            msg = (
                f"subset.read.entities: {entity!r} cannot be read-only, because "
                f"the subset gives control of the domain {domain_of(entity)!r}"
            )
            raise _bad(msg)
    return replace(subset, read=read)


def _minus(names: Iterable[str], gone: Collection[str]) -> tuple[str, ...]:
    return tuple(n for n in names if n not in gone)


def not_granted(request: Access, granted: Access) -> Access:
    """The rest of the request. An entity of ``control`` that the operator
    granted for read only stays in ``not_granted.control``."""
    return Access(
        Targets(
            _minus(request.read.entities, granted.read.entities),
            _minus(request.read.domains, granted.read.domains),
        ),
        Targets(
            _minus(request.control.entities, granted.control.entities),
            _minus(request.control.domains, granted.control.domains),
        ),
        _minus(request.services, granted.services),
        request.any_ and not granted.any_,
    )


# ---------------------------------------------------------------- grant


@dataclass(frozen=True, slots=True)
class HAView:
    """What the app knows about HA now, from its memory. ``known`` is
    ``None`` while the states are not loaded."""

    snapshot: RegistrySnapshot | None
    known: frozenset[str] | None
    # True when there is no snapshot only because HA changed its registries
    # a moment ago (TASK-277).
    changing: bool = False
    # The machine of the agent, only for a request for limits (TASK-301). ``None``:
    # the app cannot read it.
    machine: MachineView | None = None
    # The standard list of developer hosts, for a request for hosts (TASK-321).
    standard_hosts: tuple[str, ...] = ()


# A grant and an undo compare whole scopes, so they wait until nothing is in
# doubt.
CHANGING_TEXT = (
    "HA changed its registries a moment ago, and the app loads the changes; "
    "try again in a few seconds"
)


@dataclass(frozen=True, slots=True)
class Grant:
    """The changes of an approval to the current definition.

    ``read_add`` goes into ``tools.ha.read``, ``control_add`` into
    ``tools.ha.control`` and ``services_add`` into
    ``tools.ha.services.allow``. ``any_from`` and ``any_to`` are
    ``tools.ha.services.any`` before and after. ``any`` goes off only at
    a first control, where it had no effect before (``merge``). ``changes``
    is the app
    text of the card: one line for each change, and a line on the services
    of new control (``changes_text``)."""

    base_version: int
    read_add: Targets = Targets()
    control_add: Targets = Targets()
    services_add: tuple[str, ...] = ()
    any_from: bool = False
    any_to: bool = False
    changes: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "base_version": self.base_version,
            "read_add": self.read_add.to_json(),
            "control_add": self.control_add.to_json(),
            "services_add": list(self.services_add),
            "services_any": {"from": self.any_from, "to": self.any_to},
            "changes": list(self.changes),
        }


def _unavailable(*, changing: bool) -> RequestError:
    if changing:
        return RequestError("ha_unavailable", CHANGING_TEXT)
    return RequestError(
        "ha_unavailable",
        "the HA entities are not loaded, so the app cannot show what the "
        "approval changes; try again when HA is connected",
    )


def _invalid(message: str, loc: list[str | int]) -> DefinitionInvalidError:
    return DefinitionInvalidError(
        message, [{"loc": loc, "msg": message, "type": "request_not_grantable"}]
    )


def _needs_registry(definition: AgentDefinition) -> bool:
    ha = definition.tools.ha
    return (
        scope_needs_registry(ha.read)
        or scope_needs_registry(ha.control)
        or bool(definition.inputs.devices)
    )


def merge(
    asked: Access,
    access: Access,
    definition: AgentDefinition,
    version: int,
    view: HAView,
) -> tuple[Grant, AgentDefinition]:
    """Map the granted ``access`` onto the current definition. ``asked`` is
    the whole request, equal to ``access`` for a full approval.

    Return the grant and the new definition. Raise
    ``DefinitionInvalidError`` when the definition has no place for a part,
    and ``RequestError``: ``bad_request`` when the result would open a part
    of the request that the operator refused or granted for read only;
    ``ha_unavailable`` when the app cannot resolve the current scope."""
    ha = definition.tools.ha
    if ha.admin:
        text = ("No change: the agent has admin access",)
        return Grant(version, changes=text), definition
    if view.snapshot is None and _needs_registry(definition):
        raise _unavailable(changing=view.changing)
    before = agent_scope(definition, view.snapshot)
    control_add = Targets(
        tuple(e for e in access.control.entities if not before.control.contains(e)),
        tuple(d for d in access.control.domains if not _has_domain(before.control, d)),
    )
    read_add = Targets(
        tuple(
            e
            for e in access.read.entities
            if not (before.can_read and before.read.contains(e))
        ),
        tuple(
            d
            for d in access.read.domains
            if not (before.can_read and _has_domain(before.read, d))
        ),
    )
    services_add = tuple(n for n in access.services if n not in ha.services.allow)
    # ``any`` of an agent with no control target has no effect: the read
    # path has no services limit then (``read_service_permitted``). A
    # converted old read agent has it on. A first control would make it
    # count, and nobody approved that. So a first control keeps ``any``
    # only when the operator approves it.
    first_control = ha.control.empty and bool(control_add)
    any_to = (ha.services.any_ and not first_control) or access.any_
    merged = _apply(definition, read_add, control_add, services_add, any_=any_to)
    after = agent_scope(merged, view.snapshot)
    _check_refused(asked, access, before, after)
    _check_result(access, after)
    grant = Grant(
        version,
        read_add,
        control_add,
        services_add,
        ha.services.any_,
        any_to,
    )
    # With a first control target, the read path needs ``services`` too
    # (``read_service_permitted``). Without ``any``, the data services of
    # the read targets then need a listed name.
    closes = first_control and before.can_read and not any_to
    # A first HA access makes the inputs readable too (``agent_scope``).
    inputs = definition.inputs
    inputs_read = 0 if before.can_read else len(inputs.entities) + len(inputs.devices)
    effects = CardEffects(
        closes_read=closes, first_control=first_control, inputs_read=inputs_read
    )
    grant = replace(grant, changes=changes_text(grant, merged, effects))
    return grant, merged


def _apply(
    definition: AgentDefinition,
    read_add: Targets,
    control_add: Targets,
    services_add: tuple[str, ...],
    *,
    any_: bool,
) -> AgentDefinition:
    data = definition.to_data()
    ha = data["tools"]["ha"]
    for key, add in (("read", read_add), ("control", control_add)):
        ha[key]["entities"] = [*ha[key]["entities"], *add.entities]
        ha[key]["domains"] = [*ha[key]["domains"], *add.domains]
    ha["services"] = {"any": any_, "allow": [*ha["services"]["allow"], *services_add]}
    try:
        return AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the definition with the approved access is not valid"
        details = [
            {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
            for e in err.errors(include_url=False, include_context=False)
        ]
        raise DefinitionInvalidError(msg, details) from err


def _opened_part(
    asked: Access, granted: Targets, before: ResolvedScope, after: ResolvedScope
) -> str | None:
    """The first requested part that ``granted`` does not name, and that
    ``after`` holds and ``before`` does not."""

    def opened(entity: str) -> bool:
        return (
            entity not in granted.entities
            and after.contains(entity)
            and not before.contains(entity)
        )

    for entity in (*asked.read.entities, *asked.control.entities):
        if opened(entity):
            return repr(entity)
    for domain in (*asked.read.domains, *asked.control.domains):
        if domain in granted.domains:
            continue
        if _has_domain(after, domain) and not _has_domain(before, domain):
            return f"the domain {domain!r}"
        # The scope can hold single entities of the domain, also from an
        # area, a device or a label.
        for entity in sorted(after.entities):
            if domain_of(entity) == domain and opened(entity):
                return f"{entity!r} of the domain {domain!r}"
    return None


def _refused_control(
    asked: Access, access: Access, before: AgentScope, after: AgentScope
) -> str | None:
    """The first part of the request that the approval does not control, but
    that the result makes controllable. The agent could not control it
    before."""
    return _opened_part(asked, access.control, before.control, after.control)


def _refused_read(
    asked: Access, access: Access, before: AgentScope, after: AgentScope
) -> str | None:
    """The first part of the request that the approval gives neither for
    read nor for control, but that the result makes readable. The agent
    could not read it before. With no read or control scope it can read
    nothing, also not its inputs."""
    given = Targets(
        (*access.read.entities, *access.control.entities),
        (*access.read.domains, *access.control.domains),
    )
    return _opened_part(
        asked,
        given,
        before.read if before.can_read else NOTHING,
        after.read if after.can_read else NOTHING,
    )


def _in_domain(scope: ResolvedScope, domain: str) -> bool:
    """True if the scope holds a target of the domain."""
    return scope.has_domain(domain) or any(
        domain_of(e) == domain for e in scope.entities
    )


def _new_in_domain(before: ResolvedScope, after: ResolvedScope, domain: str) -> bool:
    """True if ``after`` holds a target of the domain that ``before`` does
    not hold."""
    if after.has_domain(domain) and not before.has_domain(domain):
        return True
    return any(
        domain_of(e) == domain and not before.contains(e) for e in after.entities
    )


def _control_path(scope: AgentScope, name: str) -> bool:
    """True if the services permit ``name`` on a control target of its
    domain. ``any`` and a wildcard permit no call on another domain."""
    return scope.has_control and service_permitted(scope.services, *name.split(".", 1))


def _read_path(scope: AgentScope, name: str) -> bool:
    """True if ``name`` passes the read path on a read target of its
    domain: ``READ_ALLOWLIST`` or an exact name, and the services when the
    agent has a control target."""
    domain, service = name.split(".", 1)
    return (
        scope.can_read
        and (name in READ_ALLOWLIST or name in scope.services.allow)
        and read_service_permitted(
            scope.services, domain, service, has_control=scope.has_control
        )
    )


def _opens_service(before: AgentScope, after: AgentScope, name: str) -> bool:
    """True if the result permits ``name`` on a target where the agent
    could not call it before: on a new target of its domain, or on each
    target of its domain when the permission itself is new. The control
    path and the read path count apart."""
    domain = domain_of(name)
    read_before = before.read if before.can_read else NOTHING
    read_after = after.read if after.can_read else NOTHING
    for path, old, new in (
        (_control_path, before.control, after.control),
        (_read_path, read_before, read_after),
    ):
        if not path(after, name):
            continue
        if _new_in_domain(old, new, domain):
            return True
        if not path(before, name) and _in_domain(new, domain):
            return True
    return False


def _check_refused(
    asked: Access,
    access: Access,
    before: AgentScope,
    after: AgentScope,
) -> None:
    """The result opens no part of the request that the operator refused or
    granted for read only. Raise ``bad_request``.

    A domain of the subset can make a refused part readable or
    controllable. ``any`` and a wildcard of ``allow`` permit a refused
    service on new control of its domain, and the read path permits a
    data-only service (``READ_ALLOWLIST``) on a new read target. So a
    refusal of one part can have no effect. The app then refuses the
    subset (``_opens_service``)."""
    opened = _refused_control(asked, access, before, after)
    if opened is not None:
        msg = (
            f"the approval would give control of {opened}, which it does not "
            "allow. A domain that the approval allows gives it. Allow control "
            "of it too, or allow less control"
        )
        raise _bad(msg)
    opened = _refused_read(asked, access, before, after)
    if opened is not None:
        msg = (
            f"the approval would give read access to {opened}, which it does "
            "not allow. A domain that the approval allows, or a first HA "
            "access (the inputs become readable), gives it. Allow read access "
            "to it too, or allow less"
        )
        raise _bad(msg)
    for name in asked.services:
        if name in access.services:
            continue
        if _opens_service(before, after, name):
            msg = (
                f"the approval does not allow the service {name!r}, but the agent "
                "could call it on a part that the approval adds. Allow the "
                "service too, or allow less access"
            )
            raise _bad(msg)


def _check_result(access: Access, after: AgentScope) -> None:
    """The resolved result holds each granted part."""
    missing = [e for e in access.control.entities if not after.control.contains(e)]
    missing += [e for e in access.read.entities if not after.read.contains(e)]
    missing += [d for d in access.control.domains if not after.control.has_domain(d)]
    missing += [d for d in access.read.domains if not after.read.has_domain(d)]
    if missing:
        msg = f"the definition cannot give access to {missing[0]!r}"
        raise _invalid(msg, ["tools", "ha"])


# ---------------------------------------------------------------- text


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _targets_text(targets: Targets) -> str:
    counts = []
    if targets.entities:
        counts.append(_count(len(targets.entities), "entity", "entities"))
    if targets.domains:
        counts.append(_count(len(targets.domains), "domain", "domains"))
    return " and ".join(counts)


@dataclass(frozen=True, slots=True)
class CardEffects:
    """The effects of an approval that the grant alone does not show.

    ``closes_read``: a first control target makes the read path need a
    listed service. ``first_control``: the approval gives the first control
    target, so ``any`` starts to count only now. ``inputs_read``: the number
    of inputs (entities and devices) that a first HA access makes
    readable."""

    closes_read: bool = False
    first_control: bool = False
    inputs_read: int = 0


def _no_service_targets(grant: Grant, services: HAServices) -> list[str]:
    """The new control targets on which ``services`` permits no service:
    ``any`` is off and ``allow`` names no service of their domain."""
    if services.any_:
        return []
    named = {domain_of(n) for n in services.allow}
    targets = [
        *grant.control_add.entities,
        *(f"{d}.*" for d in grant.control_add.domains),
    ]
    return [t for t in targets if domain_of(t) not in named]


def _new_control_lines(
    grant: Grant, after: AgentDefinition, *, first: bool
) -> list[str]:
    """The line on the services of the new control targets."""
    services = after.tools.ha.services
    if grant.any_from and grant.any_to and first:
        return [
            "Any service: on (now counts for the new control targets: the "
            "agent can call each service that is not indirect on them)"
        ]
    if grant.any_from and grant.any_to:
        return [
            "Any service stays on: the agent can call each service that "
            "is not indirect on the new control targets"
        ]
    if services.empty:
        return [
            "No service: the agent cannot call a service on the new control targets"
        ]
    if none := _no_service_targets(grant, services):
        return [
            f"No service on {_cut(none, MAX_SHOWN)}: the list names no "
            "service of its domain"
        ]
    return []


def changes_text(
    grant: Grant, after: AgentDefinition, effects: CardEffects | None = None
) -> tuple[str, ...]:
    """The lines of the card: what the approval changes, for example
    "Control: 4 entities" and "Services: input_number.set_value". A line
    says which services the agent can call on new control targets, and a
    line names each indirect service, which runs with no target. Empty
    when the approval changes nothing."""
    effects = effects or CardEffects()
    lines = []
    if grant.read_add:
        lines.append(f"Read: {_targets_text(grant.read_add)}")
    if effects.inputs_read:
        count = _count(effects.inputs_read, "input becomes", "inputs become")
        lines.append(f"Read: the {count} readable too")
    if grant.control_add:
        lines.append(f"Control: {_targets_text(grant.control_add)}")
    if grant.services_add:
        lines.append(f"Services: {_cut(list(grant.services_add), MAX_SHOWN)}")
    # Each indirect name, uncut: an exact name permits a call with no
    # target, for example homeassistant.restart.
    indirect = [n for n in grant.services_add if domain_of(n) in INDIRECT_DOMAINS]
    if indirect:
        lines.append(
            f"Indirect services: {', '.join(indirect)} (each can run with no target)"
        )
    if grant.any_to and not grant.any_from:
        lines.append("Any service: on (each service that is not indirect)")
    if grant.any_from and not grant.any_to:
        lines.append(
            "Any service: off (it had no effect with no control target; the "
            "agent calls only the listed services)"
        )
    if grant.control_add:
        lines += _new_control_lines(grant, after, first=effects.first_control)
    if effects.closes_read:
        lines.append(
            "Read data services: with a control target, a data service on "
            "a read target (for example weather.get_forecasts) needs a "
            "listed service"
        )
    return tuple(lines)


def title(access: Access) -> str:
    """The app text of the pin and the notice, for example "HA access
    request: read 1 entity". It holds no text of the agent."""
    parts = []
    for verb, targets in (("read", access.read), ("control", access.control)):
        if targets:
            parts.append(f"{verb} {_targets_text(targets)}")
    if access.services:
        parts.append(f"call {_count(len(access.services), 'service', 'services')}")
    if access.any_:
        parts.append("call any service")
    return f"HA access request: {', '.join(parts)}"


def notice_title(access: Access) -> str:
    """The app text of the phone notice, for example "HA access request: 3
    parts (read, control)". A notice cuts a long title, and ``title`` can be
    longer. This text has the count first, and it always fits."""
    names = [*access.read.entities, *access.read.domains, *access.control.entities]
    names += [*access.control.domains, *access.services]
    kinds = [
        word
        for word, there in (
            ("read", access.read),
            ("control", access.control),
            ("call services", access.services and not access.any_),
            ("call any service", access.any_),
        )
        if there
    ]
    count = _count(len(names) + access.any_, "part", "parts")
    return f"HA access request: {count} ({', '.join(kinds)})"


def _cut(names: list[str], keep: int) -> str:
    if len(names) <= keep:
        return ", ".join(names)
    return ", ".join([*names[:keep], f"and {len(names) - keep} more"])


def version_note(request_id: str, request: Access, granted: Access) -> str:
    """The note of the definition version of an approval, at most
    ``MAX_VERSION_NOTE`` characters."""
    rest = not_granted(request, granted)
    asked_control = {*request.control.entities, *request.control.domains}
    granted_read = {*granted.read.entities, *granted.read.domains}

    def shown(name: str) -> str:
        return name if "." in name else f"{name}.*"

    def parts(access: Access, *, given: bool) -> list[str]:
        found = []
        for targets, control in ((access.read, False), (access.control, True)):
            for name in (*targets.entities, *targets.domains):
                if given and not control and name in asked_control:
                    found.append(f"{shown(name)} (read only)")
                elif not given and control and name in granted_read:
                    found.append(f"{shown(name)} (control)")
                else:
                    found.append(shown(name))
        found += access.services
        if access.any_:
            found.append("any service")
        return found

    given, left = parts(granted, given=True), parts(rest, given=False)
    whole = not rest
    state = "approved" if whole else "partly approved"
    for keep in range(max(len(given), len(left)), -1, -1):
        text = f"Harness request {request_id}, {state}. Granted: {_cut(given, keep)}."
        if not whole:
            text += f" Not granted: {_cut(left, keep)}."
        if len(text) <= MAX_VERSION_NOTE:
            return text
    return f"Harness request {request_id}, {state}."
