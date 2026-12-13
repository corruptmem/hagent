"""The rules of a harness request for HA scope (design-machine section 5.10).

This module is pure: it takes the definition of the agent, a registry
snapshot and the request, and it does no I/O. It never calls HA.

Terms:

- **Access** (``Access``): the ``ha`` object of a request, of a subset and
  of a decision: a level, what to read, what to control, and the services.
- **Held part**: a part of a request that the current scope already gives.
- **Grant** (``Grant``): the changes that an approval makes to the current
  definition. The operator sees the grant, not the request text.

The definition has a ``read`` and a ``control`` scope and the services
``any`` and ``allow`` (TASK-248). An approval adds the granted control
targets to ``control`` and the granted read targets to ``read``. It adds
the granted services to ``allow``. ``any`` follows the old rules of the
services list (``convert_legacy_ha``), so a grant gives the same services
as before TASK-248: a first read access gets ``any`` true; a first
control gets ``any`` true only with an empty ``allow`` (the old rise to
the level control, ``services_unlimited``). An agent with control, ``any``
and an empty ``allow`` gets ``any`` false when the grant adds a service:
the old empty list became a list that limits the agent
(``services_narrowed``). A level rise no longer exists: the grant
controls only the granted targets (``newly_controllable`` stays empty).
TASK-248.2 maps the request itself to the new model.

A partial approval never opens a part that the operator refused, for read
or for control: ``merge`` compares the result with the whole request
(``_check_refused``).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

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
    EVERYTHING,
    NOTHING,
    AgentScope,
    ResolvedScope,
    agent_scope,
    scope_needs_registry,
    service_permitted,
)

KIND = "ha_scope"
MAX_REASON = 2000
MAX_NOTE = 2000
MAX_ENTITIES = 200
MAX_DOMAINS = 20
MAX_SERVICES = 50
# HA limits an entity ID to 255 characters.
MAX_NAME = 255
MAX_VERSION_NOTE = 2000
_ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_DOMAIN = re.compile(r"[a-z0-9_]+")
_SERVICE = re.compile(r"([a-z0-9_]+)\.([a-z0-9_]+|\*)")
_ORDER = {"none": 0, "read": 1, "control": 2, "admin": 3}
# The scope targets that can hold more than the listed entities.
_OPEN_TARGETS = ("domains", "devices", "areas", "floors", "labels")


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


def higher(a: str, b: str) -> str:
    """The higher of two HA levels."""
    return a if _ORDER[a] >= _ORDER[b] else b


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


@dataclass(frozen=True, slots=True)
class Access:
    """The ``ha`` object. ``level`` is ``None`` only in ``not_granted``."""

    level: str | None
    read: Targets = Targets()
    control: Targets = Targets()
    services: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.read or self.control or self.services)

    def to_json(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "read": self.read.to_json(),
            "control": self.control.to_json(),
            "services": list(self.services),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Access:
        """A stored access object. ``parse_access`` checked it before."""
        return cls(
            data["level"],
            Targets(tuple(data["read"]["entities"]), tuple(data["read"]["domains"])),
            Targets(
                tuple(data["control"]["entities"]), tuple(data["control"]["domains"])
            ),
            tuple(data["services"]),
        )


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


def _services(value: Any, what: str) -> tuple[str, ...]:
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


def parse_access(value: Any, what: str = "ha") -> Access:
    """Check the form of an ``ha`` object. Raise ``RequestError``."""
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
    level = value.get("level")
    if level in ("none", "admin"):
        msg = f"{what}.level: a request cannot ask for the level {level!r}"
        raise _not_allowed(msg)
    if level not in ("read", "control"):
        msg = f"{what}.level must be read or control"
        raise _bad(msg)
    read = _targets(value.get("read"), f"{what}.read")
    control = _targets(value.get("control"), f"{what}.control")
    services = _services(value.get("services"), f"{what}.services")
    if len(set(read.entities) | set(control.entities)) > MAX_ENTITIES:
        msg = f"{what} has more than {MAX_ENTITIES} entities"
        raise _bad(msg)
    if len(set(read.domains) | set(control.domains)) > MAX_DOMAINS:
        msg = f"{what} has more than {MAX_DOMAINS} domains"
        raise _bad(msg)
    if control and level != "control":
        msg = f"{what}.control needs the level control"
        raise _not_allowed(msg)
    found = Access(level, read, control, services)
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


def parse_request(body: Any) -> tuple[str, Access]:
    """The reason and the access of a ``POST /requests`` body. The kind
    comes first: an unknown kind is ``request_not_allowed``."""
    if not isinstance(body, Mapping):
        msg = "the body must be a JSON object"
        raise _bad(msg)
    kind = body.get("kind")
    if not isinstance(kind, str):
        msg = f"kind must be {KIND!r}"
        raise _bad(msg)
    if kind != KIND:
        msg = f"the only kind of a request is {KIND!r}, not {kind[:80]!r}"
        raise _not_allowed(msg)
    unknown = sorted(set(body) - {"kind", "reason", "ha"})
    if unknown:
        msg = f"the request has the unknown field {unknown[0]!r}"
        raise _bad(msg)
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        msg = f"reason must be text of 1 to {MAX_REASON} characters"
        raise _bad(msg)
    if not _encodable(reason):
        msg = "reason has a lone surrogate, which is not valid text"
        raise _bad(msg)
    return reason.strip(), parse_access(body.get("ha"))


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
            entities=frozenset(ha.control.entities),
            domains=frozenset(ha.control.domains),
        )
        inputs = frozenset(definition.inputs.entities)
        read = ResolvedScope(
            entities=frozenset(ha.read.entities) | inputs,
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
    return scope.all or domain in scope.domains


def missing_services(
    definition: AgentDefinition, level: str, services: Iterable[str]
) -> tuple[str, ...]:
    """The services that the definition does not permit at ``level``, by
    the old rules of the services list (``convert_legacy_ha``).

    Control with ``any`` and an empty ``allow`` permits each service that
    is not indirect. When the request also names an indirect service, the
    grant makes ``allow`` limit the agent, so each named service must then
    be in it. A first control permits only what ``allow`` names: the old
    rise from the level read kept the read list."""
    ha = definition.tools.ha
    names = tuple(services)
    if ha.admin:
        return ()
    if not ha.enabled:
        return names
    if level == "control":
        if ha.control.empty:
            listed = HAServices.model_construct(any_=False, allow=ha.services.allow)
            return tuple(
                n
                for n in names
                if not listed.allow or not service_permitted(listed, *n.split(".", 1))
            )
        if ha.services.any_ and not ha.services.allow:
            indirect = any(domain_of(n) in INDIRECT_DOMAINS for n in names)
            return names if indirect else ()
        return tuple(
            n for n in names if not service_permitted(ha.services, *n.split(".", 1))
        )
    return tuple(
        n for n in names if n not in ha.services.allow and n not in READ_ALLOWLIST
    )


def without_held(
    access: Access, definition: AgentDefinition, snapshot: RegistrySnapshot | None
) -> Access | None:
    """The access without the parts that the current scope holds, or
    ``None`` when nothing is left. What the agent asks to control is not
    in ``read`` again. With nothing to control and no service left, the
    level is ``read``: a request never raises the level for nothing. An
    output of an indirect domain is not held for control."""
    assert access.level is not None  # noqa: S101 - parse_access gives a level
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
    level = higher(definition.tools.ha.access_level, access.level)
    services = missing_services(definition, level, access.services)
    left = Access(access.level, read, control, services)
    if not left:
        return None
    return left if control or services else replace(left, level="read")


def check_read_domains(access: Access, definition: AgentDefinition) -> None:
    """A request at ``control`` takes no read-only domain. The new model
    has a place for it (``tools.ha.read.domains``); TASK-248.2 decides
    whether a request can ask for one."""
    assert access.level is not None  # noqa: S101 - parse_access gives a level
    level = higher(definition.tools.ha.access_level, access.level)
    if level == "control" and access.read.domains:
        msg = (
            f"the domain {access.read.domains[0]!r} cannot be read-only at the "
            "level control; name its entities"
        )
        raise _not_allowed(msg)


def check_needs_scope(access: Access, definition: AgentDefinition) -> None:
    """At the level ``none`` the scope is empty, and a higher level needs a
    scope. So no approval of only services can work."""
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
    assert subset.level is not None  # noqa: S101 - parse_access gives a level
    assert request.level is not None  # noqa: S101 - a request has a level
    if _ORDER[subset.level] > _ORDER[request.level]:
        msg = f"subset.level {subset.level!r} is higher than the request"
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
        ("subset.services", subset.services, set(request.services)),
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
        request.level if granted.level != request.level else None,
        Targets(
            _minus(request.read.entities, granted.read.entities),
            _minus(request.read.domains, granted.read.domains),
        ),
        Targets(
            _minus(request.control.entities, granted.control.entities),
            _minus(request.control.domains, granted.control.domains),
        ),
        _minus(request.services, granted.services),
    )


# ---------------------------------------------------------------- grant


@dataclass(frozen=True, slots=True)
class HAView:
    """What the app knows about HA now, from its memory. ``known`` is
    ``None`` while the states are not loaded."""

    snapshot: RegistrySnapshot | None
    known: frozenset[str] | None


@dataclass(frozen=True, slots=True)
class Grant:
    """The changes of an approval to the current definition.

    ``level_from`` and ``level_to`` are the highest access before and
    after (``HATools.access_level``). ``scope_add`` holds the targets that
    go into the scope of the granted level: ``control`` at ``control``,
    else ``read``. ``inputs_add`` holds the read-only entities of a grant
    at ``control``; they go into ``tools.ha.read.entities``.
    ``services_to`` is ``tools.ha.services.allow`` after the approval.
    ``services_unlimited`` is true when the grant gives new control and
    ``any`` is true: the agent can then call each service that is not
    indirect on it. ``services_narrowed`` and ``newly_controllable`` stay
    empty in the model of TASK-248: no approval takes a service away, and
    no level rise exists."""

    base_version: int
    level_from: str
    level_to: str
    scope_add: Targets = Targets()
    inputs_add: tuple[str, ...] = ()
    services_add: tuple[str, ...] = ()
    services_to: tuple[str, ...] = ()
    services_narrowed: bool = False
    services_unlimited: bool = False
    newly_controllable: tuple[str, ...] = ()
    newly_controllable_targets: Mapping[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "base_version": self.base_version,
            "level_from": self.level_from,
            "level_to": self.level_to,
            "scope_add": self.scope_add.to_json(),
            "inputs_add": list(self.inputs_add),
            "services_add": list(self.services_add),
            "services_to": list(self.services_to),
            "services_narrowed": self.services_narrowed,
            "services_unlimited": self.services_unlimited,
            "newly_controllable": list(self.newly_controllable),
            "newly_controllable_targets": dict(self.newly_controllable_targets or {}),
        }


def _unavailable() -> RequestError:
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
    assert access.level is not None  # noqa: S101 - a granted part has a level
    ha = definition.tools.ha
    if ha.admin:
        return Grant(version, "admin", "admin"), definition
    if view.snapshot is None and _needs_registry(definition):
        raise _unavailable()
    level_from = ha.access_level
    level = higher(level_from, access.level)
    before = agent_scope(definition, view.snapshot)
    if level == "control":
        for domain in access.read.domains:
            if not _has_domain(before.read, domain):
                msg = (
                    f"the domain {domain!r} cannot be read-only at the level "
                    "control; leave it out of the approval"
                )
                raise _invalid(msg, ["tools", "ha", "read", "domains"])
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
    services = missing_services(definition, level, access.services)
    allow = ha.services.allow
    services_to = (*allow, *(s for s in services if s not in allow))
    first_control = level == "control" and ha.control.empty
    # The old rules on the services list (``convert_legacy_ha``): at
    # control, an empty list permits each service that is not indirect, and
    # a granted service makes the list limit the agent again.
    narrowed = (
        not first_control
        and ha.services.any_
        and not allow
        and bool(services_to)
        and level == "control"
    )
    if first_control:
        any_ = not services_to
    elif not ha.enabled:
        any_ = True
    else:
        any_ = ha.services.any_ and not narrowed
    grant = Grant(
        version,
        level_from,
        level,
        control_add if level == "control" else read_add,
        read_add.entities if level == "control" else (),
        services,
        services_to,
        services_narrowed=narrowed,
        services_unlimited=first_control and any_,
    )
    merged = _apply(definition, grant, read_add, any_=any_)
    after = agent_scope(merged, view.snapshot)
    # New control next to ``any``, from a first control or a new part.
    unlimited = any_ and bool(control_add)
    _check_refused(asked, access, before, after, unlimited=unlimited)
    _check_result(access, after)
    return grant, merged


def _apply(
    definition: AgentDefinition, grant: Grant, read_add: Targets, *, any_: bool
) -> AgentDefinition:
    data = definition.to_data()
    ha = data["tools"]["ha"]
    key = "control" if grant.level_to == "control" else "read"
    scope = ha[key]
    scope["entities"] = [*scope["entities"], *grant.scope_add.entities]
    scope["domains"] = [*scope["domains"], *grant.scope_add.domains]
    if key == "control":
        ha["read"]["entities"] = [*ha["read"]["entities"], *read_add.entities]
    ha["services"] = {"any": any_, "allow": list(grant.services_to)}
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


def _permits_service(scope: AgentScope, name: str) -> bool:
    """True if the scope permits the service for some entity."""
    if not scope.has_control:
        return scope.can_read and (
            name in scope.services.allow or name in READ_ALLOWLIST
        )
    return service_permitted(scope.services, *name.split(".", 1))


def _check_refused(
    asked: Access,
    access: Access,
    before: AgentScope,
    after: AgentScope,
    *,
    unlimited: bool,
) -> None:
    """The result opens no part of the request that the operator refused or
    granted for read only. Raise ``bad_request``.

    ``any`` permits each service that is not indirect, and a domain of the
    subset can make a refused part readable or controllable. So a refusal
    of one part can have no effect, or open more than the full approval.
    The app then refuses the subset. ``unlimited`` is true when the
    approval gives new control with ``any``."""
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
        if _permits_service(after, name):
            msg = (
                f"the approval does not allow the service {name!r}, but the agent "
                "could still call it after the approval. Allow the service too, "
                "or allow less access"
            )
            raise _bad(msg)
        if unlimited:
            msg = (
                f"the approval does not allow the service {name!r}, but the new "
                "control comes with any service that is not indirect. Allow the "
                "service too, or allow less access"
            )
            raise _bad(msg)


def _check_result(access: Access, after: AgentScope) -> None:
    """The resolved result holds each granted part."""
    held = after.control if access.level == "control" else EVERYTHING
    missing = [e for e in access.control.entities if not held.contains(e)]
    missing += [e for e in access.read.entities if not after.read.contains(e)]
    if missing:
        msg = f"the definition cannot give access to {missing[0]!r}"
        raise _invalid(msg, ["tools", "ha"])


# ---------------------------------------------------------------- text


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def title(access: Access) -> str:
    """The app text of the pin and the notice, for example "HA access
    request: read 1 entity". It holds no text of the agent."""
    parts = []
    for verb, targets in (("read", access.read), ("control", access.control)):
        counts = []
        if targets.entities:
            counts.append(_count(len(targets.entities), "entity", "entities"))
        if targets.domains:
            counts.append(_count(len(targets.domains), "domain", "domains"))
        if counts:
            parts.append(f"{verb} {' and '.join(counts)}")
    if access.services:
        parts.append(f"call {_count(len(access.services), 'service', 'services')}")
    return f"HA access request: {', '.join(parts)}"


def _cut(names: list[str], keep: int) -> str:
    if len(names) <= keep:
        return ", ".join(names)
    return ", ".join([*names[:keep], f"and {len(names) - keep} more"])


def version_note(request_id: str, request: Access, granted: Access) -> str:
    """The note of the definition version of an approval, at most
    ``MAX_VERSION_NOTE`` characters."""
    rest = not_granted(request, granted)
    read_only = {*request.control.entities, *request.control.domains}

    def parts(access: Access, mark: str) -> list[str]:
        found = [f"{access.level} level"] if access.level == "control" else []
        for targets, control in ((access.read, False), (access.control, True)):
            for name in (*targets.entities, *targets.domains):
                shown = name if "." in name else f"{name}.*"
                marked = name in read_only and (
                    not control
                    if mark == "read only"
                    else control
                    and name in (*granted.read.entities, *granted.read.domains)
                )
                found.append(f"{shown} ({mark})" if marked else shown)
        return [*found, *access.services]

    given, left = parts(granted, "read only"), parts(rest, "control")
    whole = not rest and rest.level is None
    state = "approved" if whole else "partly approved"
    for keep in range(max(len(given), len(left)), -1, -1):
        text = f"Harness request {request_id}, {state}. Granted: {_cut(given, keep)}."
        if not whole:
            text += f" Not granted: {_cut(left, keep)}."
        if len(text) <= MAX_VERSION_NOTE:
            return text
    return f"Harness request {request_id}, {state}."
