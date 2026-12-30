"""The scope check (design sections 8 and 19).

The app has administrator access to HA. This module is the only barrier
between an agent and full access. It is pure and synchronous: it takes a
registry snapshot, the scope of an agent and a call, and it returns either a
denial or a rewritten call. It does no I/O.

Terms:

- **Resolved scope**: the set of entity IDs and domains that a scope
  permits, after area, device, floor and label targets are resolved.
- **Prepared call**: a service call that passed the check. Its target names
  explicit entity IDs only. HA therefore acts on exactly the entities that
  the check saw, even if the registry changes after the check.
- **Indirect service**: a service that runs other actions, for example
  ``script.turn_on``. A ``control`` scope permits one only by its exact name.

The HA access of a definition (``tools.ha``, TASK-248): a ``read``
scope, a ``control`` scope, the services (``any`` and ``allow``) and the
``admin`` flag. Control implies read. The inputs are in the read scope.

A service call needs a permitted service (``service_permitted``) and
targets in the control scope (the control path), or a response-only
service on targets in the read scope (the read path). The check denies a
call when:

- the registry is stale and the call or the scope needs registry data;
- an entry in doubt could change the answer (``registry_changing``, see
  below);
- HA does not have the service;
- the target has an unknown key, a value that is not text, or an unknown
  device, area, floor or label;
- the target or the service data names ``all`` or ``none``, unless the
  control scope sets ``all``;
- the service data contains a template (``{{``, ``{%`` or ``{#``);
- an entity in the target, or a known entity or device in the service data,
  is outside the scope;
- the service is indirect and ``allow`` does not name it;
- ``any`` is false and ``allow`` does not permit the service;
- the call resolves to no entity, unless ``allow`` names the service
  exactly. Services such as ``mqtt.publish`` or ``recorder.purge`` have no
  target, so this rule stops them;
- HA declares no metadata for the service (``get_services``);
- the call has target entities, and the service declares no entity target
  that accepts the domain of each one;
- an explicit target entity has a domain other than the service domain,
  unless ``allow`` names the service exactly (``domain.service``, not
  ``domain.*``);
- the service data has a key that the service does not declare as a field.
  Some services take fields that select other things (domains, globs,
  broadcast flags). The field check stops undeclared keys, and the indirect
  list stops the services with such declared fields.

``group.set`` and ``group.remove`` name a group by ``object_id``. The check
treats it as the entity ``group.<object_id>``.

A **response-only service** always returns data. HA declares it with
``"response": {"optional": false}``, for example ``weather.get_forecasts``.
HA does not promise that it changes nothing: ``matter.set_lock_credential``
is response-only. The indirect and domain rules below stop such services.
The read scope permits such a call (the read path) when the control path
does not apply and:

- HA declares metadata for the service, and the response is required;
- the call sets ``return_response``;
- the call names at least one target entity, and no ``all`` or ``none``;
- the service is not indirect;
- the agent has no control target, or the services permit the service;
- every entity that the call names (target, service data and group
  members) is in the read scope;
- each target entity has the domain of the service;
- the service is in ``READ_ALLOWLIST``, or ``allow`` names it exactly.
  Response-only does not mean free of side effects, and
  ``media_player.browse_media`` can list entities outside the scope, so
  the read path does not trust the HA metadata alone;
- the declared target and field checks pass.

A service with an optional response or no response, and a call without
``return_response``, never passes the read path.

``admin`` is a blanket scope with no narrower form. The check passes every
``admin`` call unchanged.

**Entries in doubt** (``tools/registry.py``, TASK-277). HA changed them, and
no load shows the new values yet. The rules:

- A device, area, floor or label scope never permits an entity that a change
  touched (``RegistrySnapshot.touched``). An entity that the scope names by
  ID or by domain needs no registry data.
- A device, area, floor or label target fails when an entity of the service
  domain could enter or leave it. The app does not act on a part of a target
  in silence.
- The scan of the service data looks for the old IDs and for the IDs in
  doubt. Else a call could name a new device, and the check would not see it.
- A service in doubt fails.

The code is ``registry_changing`` only when the doubt is the one reason. The
caller can then try again in a few seconds.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from hagent_app.agents.definition import (
    INDIRECT_DOMAINS,
    READ_ALLOWLIST,
    AgentDefinition,
    HAExceptions,
    HAScope,
    HAServices,
)
from hagent_app.tools.registry import (
    RegistrySnapshot,
    RegistryUnavailableError,
    ServiceInfo,
)

# Use fullmatch: "$" in Python also matches before a final newline.
ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_NAME = re.compile(r"[a-z0-9_]+")
# The integration that keeps the notes (``tools/notes.py``, TASK-291). Only the tool
# ``notes.set`` changes a note: it has its own right, checks the text that the agent
# read and keeps the old text. So the general service call has only the services that
# are known to change nothing.
NOTES_DOMAIN = "entity_notes"
NOTES_READS = frozenset(
    {"list_notes", "get_note", "list_device_notes", "get_device_note"}
)
GROUP_ATTRIBUTES = ("entity_id", "group_entities")
TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
# HA 2026.11 adds this target modifier. Scoped calls cannot use it until
# the app can resolve it before sending explicit entity IDs.
REFUSED_TARGET_KEYS = {"exclude"}
_TEMPLATE_MARKS = ("{{", "{%", "{#")
_SPECIAL = frozenset({"all", "none"})
MAX_DEPTH = 12
MAX_GROUP_DEPTH = 5

type Path = Literal["control", "read", "admin"]


class ScopeDeniedError(Exception):
    """The scope does not permit the call. ``code`` is a stable identifier."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


REGISTRY_CHANGING = "registry_changing"


def registry_changing(what: str) -> ScopeDeniedError:
    """The denial of a call that an entry in doubt could change."""
    return ScopeDeniedError(
        REGISTRY_CHANGING,
        f"HA changed the registry entries of {what}, and the app loads them; "
        "try again in a few seconds",
    )


@dataclass(frozen=True, slots=True)
class ResolvedScope:
    """The entity IDs and domains that a scope permits.

    ``listed`` holds the entities that the definition names. ``derived``
    holds the entities of its devices, areas, floors and labels, as of the
    last load. With ``by_registry``, the scope names such targets, and
    ``touched`` holds the entities that a change since then touched: they
    count as derived only after the next load.
    """

    all: bool = False
    listed: frozenset[str] = frozenset()
    domains: frozenset[str] = frozenset()
    derived: frozenset[str] = frozenset()
    by_registry: bool = False
    touched: frozenset[str] = frozenset()

    excluded: frozenset[str] = frozenset()
    excluded_domains: frozenset[str] = frozenset()
    registry_exceptions: bool = False
    # Keep an independent grant separate when its exceptions differ.
    alternative: ResolvedScope | None = None

    @property
    def restricted(self) -> bool:
        return bool(self.excluded or self.excluded_domains or self.registry_exceptions)

    @property
    def unrestricted(self) -> bool:
        return (self.all and not self.restricted) or (
            self.alternative is not None and self.alternative.unrestricted
        )

    @property
    def entities(self) -> frozenset[str]:
        """The entities that the scope permits by ID or by a target."""
        ids = self.listed | (self.derived - self.touched)
        if self.restricted:
            ids = frozenset(e for e in ids if self.contains(e))
        return ids | self.alternative.entities if self.alternative else ids

    def contains(self, entity_id: str) -> bool:
        """True if the scope permits the entity."""
        if self.alternative is not None and self.alternative.contains(entity_id):
            return True
        if self.restricted and (
            entity_id in self.excluded
            or entity_id.split(".", 1)[0] in self.excluded_domains
            or (self.registry_exceptions and entity_id in self.touched)
        ):
            return False
        if self.all or entity_id in self.listed:
            return True
        if entity_id in self.derived and entity_id not in self.touched:
            return True
        return entity_id.split(".", 1)[0] in self.domains

    def has_domain(self, domain: str) -> bool:
        """Whether a domain is granted, subject to individual exceptions."""
        return (
            (self.all or domain in self.domains) and domain not in self.excluded_domains
        ) or (self.alternative is not None and self.alternative.has_domain(domain))

    def in_doubt(self, entity_id: str) -> bool:
        """True if the scope does not permit the entity now, but could do so
        after the next load."""
        return (
            entity_id in self.touched
            or (self.alternative is not None and self.alternative.in_doubt(entity_id))
        ) and not self.contains(entity_id)

    def with_touched(self, touched: frozenset[str]) -> ResolvedScope:
        """The same scope after other changes. It resolves nothing again."""
        if self.alternative is not None:
            return replace(
                self,
                touched=touched if self.by_registry else self.touched,
                alternative=self.alternative.with_touched(touched),
            )
        return replace(self, touched=touched) if self.by_registry else self

    def covers(self, entity_ids: Iterable[str]) -> bool:
        """True if the scope permits every entity."""
        return all(self.contains(e) for e in entity_ids)

    def entity_set(self, known: Iterable[str]) -> frozenset[str]:
        """The permitted entities among ``known``, plus ``entities``."""
        return frozenset(e for e in known if self.contains(e)) | self.entities

    def union(self, other: ResolvedScope) -> ResolvedScope:
        """The entities and domains that either scope permits."""
        if self.unrestricted or other.unrestricted:
            return EVERYTHING
        if self == NOTHING:
            return other
        if other == NOTHING:
            return self
        if self.restricted or other.restricted or self.alternative or other.alternative:
            return replace(
                self,
                alternative=self.alternative.union(other)
                if self.alternative
                else other,
            )
        return ResolvedScope(
            listed=self.listed | other.listed,
            domains=self.domains | other.domains,
            derived=self.derived | other.derived,
            by_registry=self.by_registry or other.by_registry,
            touched=self.touched | other.touched,
        )


NOTHING = ResolvedScope()
EVERYTHING = ResolvedScope(all=True)


def scope_needs_registry(scope: HAScope) -> bool:
    """True if the scope uses devices, areas, floors or labels."""
    return bool(
        scope.devices
        or scope.areas
        or scope.floors
        or scope.labels
        or scope.except_.by_registry
    )


def _subtract(
    scope: ResolvedScope, exceptions: HAExceptions, reg: RegistrySnapshot | None
) -> ResolvedScope:
    """Subtract all matching entries, including hidden and diagnostic entities."""
    if exceptions.empty:
        return scope
    excluded = set(exceptions.entities)
    if exceptions.by_registry:
        if reg is None:
            msg = "the scope uses registry exceptions and the registry is not current"
            raise RegistryUnavailableError(msg)
        labels = set(exceptions.labels)
        areas = {a.id for a in reg.areas.values() if a.labels & labels}
        devices = set(exceptions.devices) | {
            d.id for d in reg.devices.values() if d.labels & labels
        }
        excluded.update(
            e.entity_id
            for e in reg.entities.values()
            if e.device_id in devices
            or e.labels & labels
            or reg.area_of(e.entity_id) in areas
        )
        scope = replace(
            scope, by_registry=True, registry_exceptions=True, touched=reg.touched
        )
    return replace(
        scope,
        excluded=scope.excluded | excluded,
        excluded_domains=scope.excluded_domains.union(exceptions.domains),
    )


def _targets(scope: HAScope, reg: RegistrySnapshot | None) -> ResolvedScope:
    result = ResolvedScope(
        all=scope.all,
        listed=frozenset(scope.entities),
        domains=frozenset(scope.domains),
    )
    if scope.devices or scope.areas or scope.floors or scope.labels:
        if reg is None:
            msg = "the scope uses registry targets and the registry is not current"
            raise RegistryUnavailableError(msg)
        derived = reg.entities_of_devices(scope.devices)
        areas = set(scope.areas) | reg.areas_of_floors(scope.floors)
        derived |= reg.entities_of_areas(areas)
        derived |= reg.entities_of_labels(scope.labels)
        result = replace(
            result, derived=frozenset(derived), by_registry=True, touched=reg.touched
        )
    return result


def resolve_scope(scope: HAScope, reg: RegistrySnapshot | None) -> ResolvedScope:
    """Resolve the targets, then subtract exceptions using the same registry."""
    return _subtract(_targets(scope, reg), scope.except_, reg)


NO_SERVICES = HAServices()


@dataclass(frozen=True, slots=True)
class AgentScope:
    """The resolved HA access of one agent definition.

    ``read`` holds the read scope, the control scope and the inputs:
    control implies read. ``has_read`` is true when the definition sets a
    read or a control scope; the inputs alone give no HA read tools.
    ``has_control`` is true when it sets a control scope.
    """

    read: ResolvedScope
    control: ResolvedScope
    services: HAServices = NO_SERVICES
    admin: bool = False
    has_read: bool = False
    has_control: bool = False

    @property
    def can_call_services(self) -> bool:
        """True if the agent can call services at all.

        With a read scope only, only response-only services pass (the read
        path of ``check_service_call``).
        """
        return self.admin or self.has_read

    @property
    def can_read(self) -> bool:
        """True if the agent has the HA read tools."""
        return self.admin or self.has_read

    @property
    def access_level(self) -> str:
        """The highest access, for the audit log: ``admin``, ``control``,
        ``read`` or ``none``."""
        if self.admin:
            return "admin"
        if self.has_control:
            return "control"
        return "read" if self.has_read else "none"

    def with_touched(self, touched: frozenset[str]) -> AgentScope:
        """The same scope after other changes in the HA registries."""
        return replace(
            self,
            read=self.read.with_touched(touched),
            control=self.control.with_touched(touched),
        )


ADMIN = AgentScope(
    EVERYTHING,
    EVERYTHING,
    HAServices(any_=True),
    admin=True,
    has_read=True,
    has_control=True,
)


def inputs_scope(
    definition: AgentDefinition, reg: RegistrySnapshot | None
) -> ResolvedScope:
    """The input entities, also those of the input devices. Raise
    ``RegistryUnavailableError`` for input devices with no registry."""
    listed = frozenset(definition.inputs.entities)
    if not definition.inputs.devices:
        return ResolvedScope(listed=listed)
    if reg is None:
        msg = "the inputs use devices and the registry is not current"
        raise RegistryUnavailableError(msg)
    return ResolvedScope(
        listed=listed,
        derived=frozenset(reg.entities_of_devices(definition.inputs.devices)),
        by_registry=True,
        touched=reg.touched,
    )


def agent_scope(
    definition: AgentDefinition, reg: RegistrySnapshot | None
) -> AgentScope:
    """Resolve the HA access of a definition.

    The read scope is the ``read`` scope, plus the ``control`` scope and
    the inputs. Raise ``RegistryUnavailableError`` if resolution needs
    registry data and ``reg`` is ``None``.
    """
    ha = definition.tools.ha
    if ha.admin:
        return ADMIN
    extra = inputs_scope(definition, reg)
    # An input is another read target. Control implies read, so each
    # control target must also pass the read exceptions.
    read = _subtract(_targets(ha.read, reg).union(extra), ha.read.except_, reg)
    control = resolve_scope(ha.control, reg)
    if read.restricted:
        control = replace(
            control,
            excluded=control.excluded | read.excluded,
            excluded_domains=control.excluded_domains | read.excluded_domains,
            registry_exceptions=control.registry_exceptions or read.registry_exceptions,
            by_registry=control.by_registry or read.registry_exceptions,
            touched=read.touched if read.registry_exceptions else control.touched,
        )
    return AgentScope(
        read.union(control),
        control,
        ha.services,
        has_read=not (ha.read.empty and ha.control.empty),
        has_control=not ha.control.empty,
    )


# ------------------------------------------------------------ read checks


def left_out_members(
    targets: HAScope, reg: RegistrySnapshot, entity_ids: Iterable[str]
) -> list[str]:
    """The entities of ``entity_ids`` that a device, area, floor or label of
    ``targets`` holds by membership, but that the HA target rules leave out:
    hidden entities and entities with an entity category (TASK-133).
    Disabled entities do not count."""
    candidates = []
    for entity_id in entity_ids:
        entry = reg.entities.get(entity_id)
        if (
            entry is not None
            and not entry.disabled
            and (entry.hidden or entry.entity_category is not None)
        ):
            candidates.append(entry)
    if not candidates:
        return []
    areas = set(targets.areas) | reg.areas_of_floors(targets.floors)
    labels = set(targets.labels)
    areas |= {a.id for a in reg.areas.values() if a.labels & labels}
    devices = set(targets.devices)
    devices |= {d.id for d in reg.devices.values() if d.labels & labels}
    return sorted(
        entry.entity_id
        for entry in candidates
        if entry.device_id in devices
        or entry.labels & labels
        or reg.area_of(entry.entity_id) in areas
    )


def check_read(
    scope: AgentScope,
    entity_ids: Iterable[str],
    reg: RegistrySnapshot | None = None,
    targets: HAScope | None = None,
) -> None:
    """Deny unless the read scope permits every entity.

    The read scope resolves areas, devices, floors and labels with the HA
    target rules, so it leaves out hidden entities and entities with an
    entity category (TASK-133, design section 8). Only the entity ID (or
    the domain, or ``all``) admits such an entity. With ``reg`` and the
    scope ``targets`` of the definition, the denial says so for each
    entity that a scoped device, area, floor or label holds by membership.
    Other denials keep the plain message, so it tells nothing about
    entities outside the scope. When a change in the HA registries is the
    one reason, the code is ``registry_changing``.
    """
    if not scope.can_read:
        raise ScopeDeniedError("level", "the agent has no HA read access")
    ids = list(entity_ids)
    for entity_id in ids:
        if not isinstance(entity_id, str) or not ENTITY_ID.fullmatch(entity_id):
            raise ScopeDeniedError("invalid_target", f"not an entity ID: {entity_id!r}")
    missing = sorted({e for e in ids if not scope.read.contains(e)})
    if not missing:
        return
    outside = [e for e in missing if not scope.read.in_doubt(e)]
    if not outside:
        raise registry_changing(", ".join(missing))
    message = f"outside the read scope: {', '.join(outside)}"
    left_out = (
        []
        if reg is None or targets is None
        else left_out_members(targets, reg, outside)
    )
    if left_out:
        message += (
            f". {', '.join(left_out)}: hidden or with an entity category. An "
            "area, device, floor or label scope leaves such an entity out, as "
            "an HA target does. The operator can add it to the scope by its "
            "entity ID"
        )
    raise ScopeDeniedError("out_of_scope", message)


# ---------------------------------------------------------- service calls


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """A service call that passed the check.

    ``target`` names explicit entity IDs only (or ``all`` for a scope with
    ``all``). ``entities`` holds every entity that the call names, in the
    target and in the service data.
    """

    domain: str
    service: str
    data: Mapping[str, Any]
    target: Mapping[str, Any] | None
    entities: frozenset[str]
    path: Path
    return_response: bool = False
    data_entities: frozenset[str] = field(default=frozenset())

    @property
    def service_name(self) -> str:
        """The full service name, ``domain.service``."""
        return f"{self.domain}.{self.service}"

    def request(self) -> dict[str, Any]:
        """The call as JSON data, for the audit log."""
        return {
            "domain": self.domain,
            "service": self.service,
            "target": dict(self.target) if self.target else None,
            "data": dict(self.data),
            "return_response": self.return_response,
        }


def service_permitted(services: HAServices, domain: str, service: str) -> bool:
    """True if the services permit the service.

    ``any`` permits every service that is not indirect. ``allow`` permits
    a service by its exact name or by ``domain.*``. An indirect service
    needs its exact name in ``allow``.
    """
    name = f"{domain}.{service}"
    allow = services.allow
    if domain in INDIRECT_DOMAINS:
        return name in allow
    return services.any_ or name in allow or f"{domain}.*" in allow


def read_service_permitted(
    services: HAServices, domain: str, service: str, *, has_control: bool
) -> bool:
    """True if the services do not stop the read path for the service.

    An agent with no control target always has the read path: the services
    do not limit it. ``READ_ALLOWLIST`` or an exact name in ``allow`` then
    decides (``_check_read_path``). An agent with a control target has the
    read path only when the services permit the service too.
    """
    return not has_control or service_permitted(services, domain, service)


def _as_list(key: str, value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ScopeDeniedError("invalid_target", f"{key} must be text or a list of text")


@dataclass(slots=True)
class _DataRefs:
    entities: set[str] = field(default_factory=set)
    devices: set[str] = field(default_factory=set)
    special: bool = False
    scope: ResolvedScope | None = None


MAX_SERVICE_TEXT = 256 * 1024
MAX_SERVICE_PIECES = 32 * 1024
MAX_SERVICE_VALUES = 6144


def check_service_size(data: Any, target: Any) -> None:
    """Bound the work before validation, including keys and nested lists."""
    chars = MAX_SERVICE_TEXT
    pieces = MAX_SERVICE_PIECES
    values = MAX_SERVICE_VALUES

    def visit(value: Any) -> None:
        nonlocal chars, pieces, values
        values -= 1
        if values < 0:
            raise ScopeDeniedError("too_large", "too many service values")
        if isinstance(value, str):
            chars -= len(value)
            if chars < 0:
                raise ScopeDeniedError("too_large", "too much text in service data")
            # Bound the total work of _scan_text before it splits any text.
            pieces -= value.count(",") + 1
            if pieces < 0:
                raise ScopeDeniedError("too_large", "too many service data text parts")
        elif isinstance(value, Mapping):
            for key, item in value.items():
                visit(key)
                visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    for part in (data, target):
        if part is not None:
            visit(part)


def _scan_text(
    value: str, reg: RegistrySnapshot, known: Collection[str], refs: _DataRefs
) -> None:
    """Find templates and entity or device IDs in one text value or key."""
    if any(mark in value for mark in _TEMPLATE_MARKS):
        raise ScopeDeniedError(
            "template", "templates are not permitted in service data"
        )
    # HA validators lower-case entity IDs and split text at commas
    # (cv.entity_ids), so the check does the same.
    for piece in value.split(","):
        name = piece.strip().lower()
        if ENTITY_ID.fullmatch(name) and (
            name in known
            or name in reg.entities
            or name in reg.doubt.entities
            or (
                refs.scope is not None
                and (
                    name in refs.scope.excluded
                    or name.split(".", 1)[0] in refs.scope.excluded_domains
                )
            )
        ):
            refs.entities.add(name)
        if name in reg.devices or name in reg.doubt.devices:
            refs.devices.add(name)


def _expand_groups(
    entity_ids: Iterable[str], members: Mapping[str, Collection[str]]
) -> frozenset[str]:
    """Add the members of group entities, also of nested groups.

    A group entity (for example a light group or a ``group.*`` entity)
    acts on its members. HA lists them in the attributes in ``GROUP_ATTRIBUTES``.
    """
    found = set(entity_ids)
    frontier = set(found)
    for _ in range(MAX_GROUP_DEPTH):
        new = {m for e in frontier for m in members.get(e, ())} - found
        if not new:
            return frozenset(found)
        found |= new
        frontier = new
    raise ScopeDeniedError("invalid_target", "the groups are nested too deep")


def _walk_data(  # noqa: PLR0912
    value: Any,
    reg: RegistrySnapshot,
    known: Collection[str],
    refs: _DataRefs,
    depth: int = 0,
) -> None:
    """Find the entity and device references in service data."""
    if depth > MAX_DEPTH:
        raise ScopeDeniedError("invalid_data", "the service data is nested too deep")
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        _scan_text(value, reg, known, refs)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ScopeDeniedError("invalid_data", "service data keys must be text")
            if key == "entity_id":
                for name in _as_list(key, item):
                    if name in _SPECIAL:
                        refs.special = True
                    elif not ENTITY_ID.fullmatch(name):
                        raise ScopeDeniedError(
                            "invalid_target", f"not an entity ID: {name!r}"
                        )
                    else:
                        refs.entities.add(name)
                continue
            if key in TARGET_KEYS:
                raise ScopeDeniedError(
                    "invalid_target",
                    f"{key} is permitted only at the top level of the service data",
                )
            # Keys can name entities too, for example in scene.apply.
            _scan_text(key, reg, known, refs)
            _walk_data(item, reg, known, refs, depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _walk_data(item, reg, known, refs, depth + 1)
        return
    raise ScopeDeniedError("invalid_data", "the service data is not JSON data")


def _check_names(domain: str, service: str) -> None:
    if not (_NAME.fullmatch(domain) and _NAME.fullmatch(service)):
        raise ScopeDeniedError(
            "invalid_service", f"not a valid service name: {domain}.{service}"
        )
    if domain == NOTES_DOMAIN and service not in NOTES_READS:
        raise ScopeDeniedError(
            "use_notes",
            f"{domain}.{service} is not open as a service, also with admin access. "
            "Change a note with hagent-cli ha set-note or ha delete-note "
            "(PUT or DELETE /notes/<target>); they need the right for notes",
        )


def _check_declared(  # noqa: PLR0913
    reg: RegistrySnapshot,
    domain: str,
    service: str,
    data: Mapping[str, Any],
    entities: Collection[str],
    *,
    cross_domain_ok: bool,
) -> None:
    """Check the call against what HA declares for the service.

    ``entities`` are the target entities. ``data`` is the service data
    without the target keys. Fail closed when the metadata is missing.
    """
    info = reg.info(domain, service)
    if info is None:
        raise ScopeDeniedError(
            "service_metadata",
            f"HA declares no metadata for {domain}.{service}; the call is denied",
        )
    for entity_id in sorted(entities):
        entity_domain = entity_id.split(".", 1)[0]
        if entity_domain != domain and not cross_domain_ok:
            raise ScopeDeniedError(
                "cross_domain",
                f"{domain}.{service} cannot act on {entity_id}: the domains differ. "
                "Only a control scope that names the service exactly permits this",
            )
        if not info.accepts_target(entity_domain):
            raise ScopeDeniedError(
                "target_not_declared",
                f"{domain}.{service} declares no entity target for "
                f"{entity_domain} entities",
            )
    unknown = sorted(set(data) - info.fields)
    if unknown:
        raise ScopeDeniedError(
            "unknown_field",
            f"{domain}.{service} does not declare the fields: {', '.join(unknown)}",
        )


def _check_read_path(  # noqa: PLR0913
    reg: RegistrySnapshot,
    domain: str,
    service: str,
    entities: Collection[str],
    *,
    return_response: bool,
    allow: Collection[str],
) -> None:
    """Deny unless the call can take the read path.

    The call names entities in the read scope only. The caller checks that.
    """
    info = reg.info(domain, service)
    if info is None:
        raise ScopeDeniedError(
            "service_metadata",
            f"HA declares no metadata for {domain}.{service}; the call is denied",
        )
    if not info.response_only:
        raise ScopeDeniedError(
            "not_response_only",
            f"{domain}.{service} can change HA. The read scope permits only "
            "services that only return data",
        )
    if not return_response:
        raise ScopeDeniedError(
            "return_response_required",
            f"{domain}.{service} only returns data: set return_response to true",
        )
    name = f"{domain}.{service}"
    if name not in READ_ALLOWLIST and name not in allow:
        raise ScopeDeniedError(
            "not_allowlisted",
            f"{name} is not on the list of data-only services. The read scope "
            "permits it only if tools.ha.services.allow names it",
        )
    for entity_id in sorted(entities):
        if entity_id.split(".", 1)[0] != domain:
            raise ScopeDeniedError(
                "cross_domain",
                f"{domain}.{service} cannot act on {entity_id}: the domains "
                "differ. The read scope does not permit this",
            )


def _check_target_doubt(
    reg: RegistrySnapshot, domain: str, refs: Mapping[str, Collection[str]]
) -> None:
    """Deny a device, area, floor or label target when a change could move an
    entity of the service domain into it or out of it."""
    doubt = reg.doubt
    if not doubt or not any(refs[k] for k in TARGET_KEYS if k != "entity_id"):
        return
    for key, ids in (
        ("device_id", doubt.devices),
        ("area_id", doubt.areas),
        ("floor_id", doubt.floors),
        ("label_id", doubt.labels),
    ):
        changed = ", ".join(sorted(set(refs[key]) & ids))
        if changed:
            raise registry_changing(changed)
    # A floor or a label can hold an area, and an area, a floor or a label can
    # hold a device. A device target needs the entity entries only.
    by_area = bool(refs["floor_id"] or refs["label_id"])
    by_device = by_area or bool(refs["area_id"])
    if any(e.split(".", 1)[0] == domain for e in doubt.entities) or any(
        entry.indirect_target
        and entry.entity_id.split(".", 1)[0] == domain
        and (
            (by_device and entry.device_id in doubt.devices)
            or (by_area and reg.area_of(entry.entity_id) in doubt.areas)
        )
        for entry in reg.entities.values()
    ):
        what = f"{domain} entities that the target could hold"
        raise registry_changing(what)


def _widest(scope: AgentScope, info: ServiceInfo | None) -> ResolvedScope:
    """The scope that could permit the service: the read scope when the call
    could take the read path, else the control scope."""
    if not scope.has_control or (info is not None and info.response_only):
        return scope.read
    return scope.control


def check_service_call(  # noqa: PLR0912, PLR0913, PLR0915
    scope: AgentScope,
    reg: RegistrySnapshot | None,
    known_entities: Collection[str],
    domain: str,
    service: str,
    *,
    data: Mapping[str, Any] | None = None,
    target: Mapping[str, Any] | None = None,
    return_response: bool = False,
    group_members: Mapping[str, Collection[str]] | None = None,
) -> PreparedCall:
    """Check a service call against the scope. Return the prepared call.

    ``known_entities`` is the set of entity IDs in the state cache.
    ``group_members`` maps each group entity to its members. Every member
    must be in the scope too. Raise ``ScopeDeniedError`` or
    ``RegistryUnavailableError``.
    """
    _check_names(domain, service)
    data = dict(data or {})
    target = dict(target or {})
    if scope.admin:
        return PreparedCall(
            domain,
            service,
            data,
            target or None,
            frozenset(),
            "admin",
            return_response,
        )
    if not scope.can_call_services:
        raise ScopeDeniedError("level", "the agent cannot call HA services")
    if reg is None:
        msg = "the HA registry data is not current"
        raise RegistryUnavailableError(msg)
    if f"{domain}.{service}" in reg.doubt.services:
        what = f"the service {domain}.{service}"
        raise registry_changing(what)
    if not reg.has_service(domain, service):
        raise ScopeDeniedError(
            "unknown_service", f"HA has no service {domain}.{service}"
        )

    # The target and the target keys at the top level of the service data.
    # Target keys outside TARGET_KEYS already fail below. Also refuse
    # unsupported modifiers in REST bodies and WebSocket service data.
    if refused := REFUSED_TARGET_KEYS.intersection(data):
        raise ScopeDeniedError(
            "unknown_field", f"unsupported target keys: {', '.join(sorted(refused))}"
        )
    unknown = set(target) - set(TARGET_KEYS)
    if unknown:
        raise ScopeDeniedError(
            "invalid_target", f"unknown target keys: {', '.join(sorted(unknown))}"
        )
    refs: dict[str, list[str]] = {key: [] for key in TARGET_KEYS}
    for key in TARGET_KEYS:
        if key in target:
            refs[key] += _as_list(key, target[key])
        if key in data:
            refs[key] += _as_list(key, data.pop(key))

    special = [e for e in refs["entity_id"] if e in _SPECIAL]
    explicit = {e for e in refs["entity_id"] if e not in _SPECIAL}
    for entity_id in explicit:
        if not ENTITY_ID.fullmatch(entity_id):
            raise ScopeDeniedError("invalid_target", f"not an entity ID: {entity_id!r}")
    _check_target_doubt(reg, domain, refs)
    for key, known, what in (
        ("device_id", reg.devices, "device"),
        ("area_id", reg.areas, "area"),
        ("floor_id", reg.floors, "floor"),
        ("label_id", reg.labels, "label"),
    ):
        missing = [v for v in refs[key] if v not in known]
        if missing:
            raise ScopeDeniedError(
                "invalid_target", f"unknown {what}: {', '.join(sorted(missing))}"
            )

    # Resolve indirect targets. Keep only the entities of the service domain,
    # as HA does for an entity service.
    indirect = reg.entities_of_devices(refs["device_id"])
    areas = set(refs["area_id"]) | reg.areas_of_floors(refs["floor_id"])
    indirect |= reg.entities_of_areas(areas)
    indirect |= reg.entities_of_labels(refs["label_id"])
    indirect = {e for e in indirect if e.split(".", 1)[0] == domain}
    entities = frozenset(explicit | indirect)
    registry_refs = any(refs[k] for k in TARGET_KEYS if k != "entity_id")
    if registry_refs and not entities and not special:
        # Do not drop a target in silence: HA would get a call with none.
        raise ScopeDeniedError(
            "invalid_target",
            f"the area, device, floor or label target has no {domain} entity",
        )

    # References inside the service data.
    data_refs = _DataRefs(scope=scope.control)
    _walk_data(data, reg, known_entities, data_refs)
    data_entities = set(data_refs.entities)
    if data_refs.devices and (
        reg.doubt.entities or data_refs.devices & reg.doubt.devices
    ):
        # Each entity of the device must be in the scope, and an entity in
        # doubt can belong to it now.
        what = "a device in the service data"
        raise registry_changing(what)
    for device_id in data_refs.devices:
        device_entities = reg.all_entities_of_device(device_id)
        if not device_entities:
            raise ScopeDeniedError(
                "out_of_scope", "the service data names a device with no entities"
            )
        data_entities |= device_entities
    if (special or data_refs.special) and not scope.control.unrestricted:
        raise ScopeDeniedError(
            "out_of_scope", "'all' and 'none' need a scope with all=true"
        )

    if domain == "group" and "object_id" in data:
        object_id = data["object_id"]
        if not isinstance(object_id, str) or not _NAME.fullmatch(object_id):
            raise ScopeDeniedError("invalid_data", "object_id must be a slug")
        data_entities.add(f"group.{object_id}")
        data_refs.entities.add(f"group.{object_id}")  # named in a denial

    refs_all = _expand_groups(entities | data_entities, group_members or {})
    indirect_service = domain in INDIRECT_DOMAINS
    in_control = scope.has_control and scope.control.covers(refs_all)
    permitted = service_permitted(scope.services, domain, service)

    named = f"{domain}.{service}" in scope.services.allow
    # The read path: a response-only service on entities in the read scope.
    read_candidate = (
        bool(entities)
        and not special
        and not data_refs.special
        and not indirect_service
        and read_service_permitted(
            scope.services, domain, service, has_control=scope.has_control
        )
        and scope.read.covers(refs_all)
    )
    if read_candidate and scope.has_control:
        # With a control scope, only a response-only service takes the read
        # path. Any other call keeps the control denial (out_of_scope).
        info = reg.info(domain, service)
        read_candidate = info is not None and info.response_only
    widest = _widest(scope, reg.info(domain, service))
    if in_control and permitted:
        if not entities and not special and not named:
            raise ScopeDeniedError(
                "no_target",
                f"{domain}.{service} names no entity in the scope; "
                "the services must name this service to permit it",
            )
        path: Path = "control"
    elif read_candidate:
        _check_read_path(
            reg,
            domain,
            service,
            entities,
            return_response=return_response,
            allow=scope.services.allow,
        )
        path = "read"
    elif in_control and indirect_service:
        raise ScopeDeniedError(
            "indirect_service",
            f"{domain}.{service} runs other actions; the services must name it",
        )
    elif in_control:
        raise ScopeDeniedError(
            "service_not_permitted", f"the services do not permit {domain}.{service}"
        )
    elif not scope.has_control and indirect_service:
        raise ScopeDeniedError(
            "indirect_service",
            f"{domain}.{service} runs other actions; the read scope does not permit it",
        )
    elif not scope.has_control and not entities:
        raise ScopeDeniedError(
            "no_target",
            f"{domain}.{service} names no target entity; the read scope permits "
            "only response-only services on target entities",
        )
    elif any(map(widest.in_doubt, refs_all)) and all(
        widest.contains(e) or widest.in_doubt(e) for e in refs_all
    ):
        # A change in the HA registries is the one reason for the denial.
        waits = sorted(e for e in explicit | data_refs.entities if widest.in_doubt(e))
        raise registry_changing(", ".join(waits) or "a member of a group")
    else:
        # With no control scope, name the entities outside the read scope.
        limit = scope.control if scope.has_control else scope.read
        named_outside = sorted(
            e for e in explicit | data_refs.entities if not limit.contains(e)
        )
        hidden = len([e for e in refs_all if not limit.contains(e)]) - len(
            named_outside
        )
        parts = []
        if named_outside:
            parts.append(", ".join(named_outside))
        if hidden > 0:
            parts.append(f"{hidden} entities from the area, device, floor or label")
        detail = "; ".join(parts) or "the call"
        raise ScopeDeniedError("out_of_scope", f"outside the scope: {detail}")

    _check_declared(
        reg,
        domain,
        service,
        data,
        entities,
        cross_domain_ok=named and path == "control",
    )

    if special:
        new_target: dict[str, Any] | None = {"entity_id": special[0]}
    elif entities:
        new_target = {"entity_id": sorted(entities)}
    else:
        new_target = None
    return PreparedCall(
        domain,
        service,
        data,
        new_target,
        entities,
        path,
        return_response,
        refs_all - entities,
    )


@dataclass(frozen=True, slots=True)
class AdminEntities:
    """The entities that an ``admin`` call names, as far as known.

    ``complete`` is false when the scan could not finish, for example with
    no current registry, with an entry in doubt, with a template in the
    data, or with groups that are nested too deep. The audit note then says
    that the list can be short.
    """

    entities: frozenset[str]
    complete: bool


def admin_entities(  # noqa: PLR0912
    reg: RegistrySnapshot | None,
    known_entities: Collection[str],
    data: Mapping[str, Any] | None,
    target: Mapping[str, Any] | None,
    group_members: Mapping[str, Collection[str]] | None = None,
) -> AdminEntities:
    """The entities that an ``admin`` call names, for the audit log.

    This is best effort and never raises. It resolves the target keys,
    scans the service data for entity and device IDs and expands groups.
    """
    found: set[str] = set()
    complete = reg is not None and not reg.doubt
    data = dict(data or {})
    sources = [target or {}, {k: v for k, v in data.items() if k in TARGET_KEYS}]
    for source in sources:
        for key in TARGET_KEYS:
            value = source.get(key)
            values = [value] if isinstance(value, str) else value
            if values is None:
                continue
            if not isinstance(values, (list, tuple)):
                complete = False
                continue
            if not all(isinstance(v, str) for v in values):
                complete = False
            names = [v for v in values if isinstance(v, str)]
            if key == "entity_id":
                # HA splits text at commas, strips and lower-cases it
                # (cv.comp_entity_ids). An "all" or a bad piece makes the
                # scan incomplete.
                for name in names:
                    for piece in name.split(","):
                        entity_id = piece.strip().lower()
                        if ENTITY_ID.fullmatch(entity_id):
                            found.add(entity_id)
                        else:
                            complete = False
            elif reg is not None:
                if key == "device_id":
                    found |= reg.entities_of_devices(names)
                elif key == "area_id":
                    found |= reg.entities_of_areas(names)
                elif key == "floor_id":
                    found |= reg.entities_of_areas(reg.areas_of_floors(names))
                else:
                    found |= reg.entities_of_labels(names)
    if reg is not None:
        refs = _DataRefs()
        rest = {k: v for k, v in data.items() if k not in TARGET_KEYS}
        try:
            _walk_data(rest, reg, known_entities, refs)
        except ScopeDeniedError:
            complete = False
        if refs.special:
            complete = False
        found |= refs.entities
        for device_id in refs.devices:
            found |= reg.all_entities_of_device(device_id)
    try:
        found = set(_expand_groups(found, group_members or {}))
    except ScopeDeniedError:
        complete = False
    return AdminEntities(frozenset(found), complete)
