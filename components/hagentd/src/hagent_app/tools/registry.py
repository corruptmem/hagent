"""The HA registries that the scope check needs.

The scope check resolves area, label, device and floor targets to entity IDs
(design section 8). For this it needs the HA entity, device, area, floor and
label registries, and the list of HA services. ``HARegistry`` loads them
over the WebSocket API and keeps a ``RegistrySnapshot``.

Terms:

- **Registry snapshot**: one copy of the registries and the service list. It
  never changes. A reload makes a new snapshot.
- **In doubt**: an entry that HA changed, and that no load shows yet. Each
  registry event puts the entry that it names in doubt (``Doubt``).
- **Stale**: no part of the snapshot counts. This is true before the first
  load after a connect, after a disconnect, after a refused subscription,
  after a failed load, and after an event that names no entry. A load that
  works ends it. No load starts before the client has set up all its
  subscriptions: until then, HA can change an entry with no event.
- **Version**: a number that changes with each change of the view, also when
  only an entry comes in doubt or the snapshot gets stale. A permission from
  another version needs a new check (``tools/basis.py``).

An entry in doubt never gives access. The scope check denies a call that an
entry in doubt could change, and each call that needs registry data while
the registry is stale (ADR 2026-12-29 "Keep the registry snapshot during a
burst of changes").

Why the other entries are right: a load is always a full load. The registry
collects the events from before the first command of the load until it keeps
the result. An entry with no event in that time had one value for the whole
load. So all entries that are not in doubt fit together, although the load
sends six commands. This needs only that HA sends an event after its change,
and that the client reads the messages of HA in order.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Literal

from hagent_app.ha.client import Event, HAClient, HAError, Subscription

_LOG = logging.getLogger(__name__)

# The backoff of a load that failed while the client is connected
# (TASK-136).
RETRY_FIRST_SECONDS = 5.0
RETRY_MAX_SECONDS = 60.0
# The pause between the end of a load and the next one while changes keep
# coming (TASK-277). A stale registry loads with no pause.
LOAD_PAUSE_SECONDS = 1.0

type DoubtKind = Literal["entities", "devices", "areas", "floors", "labels", "services"]

# The registry events: the kind of the entry and the field of its ID.
_REGISTRY_IDS: Mapping[str, tuple[DoubtKind, str]] = {
    "entity_registry_updated": ("entities", "entity_id"),
    "device_registry_updated": ("devices", "device_id"),
    "area_registry_updated": ("areas", "area_id"),
    "floor_registry_updated": ("floors", "floor_id"),
    "label_registry_updated": ("labels", "label_id"),
}
SERVICE_EVENTS = ("service_registered", "service_removed")
_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_ACTIONS = frozenset({"create", "remove", "update"})
# The events that change the data in a snapshot.
REGISTRY_EVENTS = (*_REGISTRY_IDS, *SERVICE_EVENTS)

type RegistryState = Literal[
    "current", "changing", "disconnected", "loading", "failed", "refused"
]
# Why the registry is stale, for a denial.
_STALE_TEXT: Mapping[RegistryState, str] = {
    "disconnected": "the app is not connected to HA",
    "loading": "the app loads the HA registries",
    "failed": "HA is connected, but the last load of the HA registries failed",
    "refused": "HA is connected, but it refuses the registry events",
}

type ReloadListener = Callable[["RegistrySnapshot"], Awaitable[None]]


class RegistryUnavailableError(Exception):
    """The registry is stale, so the scope check cannot run."""


@dataclass(frozen=True, slots=True)
class EntityEntry:
    """One entity registry entry, with the fields that the check uses."""

    entity_id: str
    device_id: str | None = None
    area_id: str | None = None
    labels: frozenset[str] = frozenset()
    hidden: bool = False
    disabled: bool = False
    entity_category: str | None = None
    name: str | None = None
    # Extra names for the entity catalogue search (task-11).
    aliases: tuple[str, ...] = ()
    # The integration and its unique ID, to find the entity of a managed
    # output (TASK-111). The scope check does not use them.
    platform: str | None = None
    unique_id: str | None = None
    # The config entry, for the directory (TASK-289).
    config_entry_id: str | None = None
    # The ID of the registry entry. It stays when a person changes the entity ID
    # (TASK-291).
    id: str | None = None

    @property
    def indirect_target(self) -> bool:
        """True if an area, device, floor or label target includes it.

        HA leaves out hidden entities, disabled entities and entities with
        an entity category (config or diagnostic) when it resolves such a
        target. The check does the same.
        """
        return not (self.hidden or self.disabled or self.entity_category)


@dataclass(frozen=True, slots=True)
class DeviceEntry:
    """One device registry entry."""

    id: str
    area_id: str | None = None
    labels: frozenset[str] = frozenset()
    name: str | None = None
    # The next fields are for the directory (TASK-289). HA also sends the serial
    # number, the addresses and the URL of a device: the app does not keep them.
    manufacturer: str | None = None
    model: str | None = None
    disabled: bool = False
    # The config entries, the primary one first.
    config_entries: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AreaEntry:
    """One area registry entry."""

    id: str
    floor_id: str | None = None
    labels: frozenset[str] = frozenset()
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ServiceInfo:
    """What the ``get_services`` reply declares for one service.

    - ``target_domains``: the entity domains that the declared entity target
      accepts. ``None`` means that the service declares no entity target.
    - ``any_domain``: an entity target filter has no domain, so the target
      accepts entities of every domain.
    - ``fields``: the declared data fields. Sections are flattened.
    - ``response_only``: the service only returns data. HA declares this
      with ``"response": {"optional": false}`` (task-13: rule context).
    """

    target_domains: frozenset[str] | None = None
    any_domain: bool = False
    fields: frozenset[str] = frozenset()
    response_only: bool = False

    def accepts_target(self, entity_domain: str) -> bool:
        """True if the declared entity target accepts the domain."""
        if self.target_domains is None:
            return False
        return self.any_domain or entity_domain in self.target_domains


@dataclass(frozen=True, slots=True)
class Doubt:
    """The entries in doubt, by ID. A service has its full name."""

    entities: frozenset[str] = frozenset()
    devices: frozenset[str] = frozenset()
    areas: frozenset[str] = frozenset()
    floors: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()
    services: frozenset[str] = frozenset()

    def __len__(self) -> int:
        """The number of entries in doubt."""
        return sum(
            len(ids)
            for ids in (
                self.entities,
                self.devices,
                self.areas,
                self.floors,
                self.labels,
                self.services,
            )
        )


NO_DOUBT = Doubt()


@dataclass(frozen=True, slots=True)
class RegistrySnapshot:
    """One copy of the HA registries and services.

    The mappings and the resolution methods show the values of the last
    load, also for an entry in ``doubt``. Never permit with them alone:
    ``touched`` holds each entity whose membership may be different now.
    ``ResolvedScope`` and ``check_service_call`` apply it.
    """

    entities: Mapping[str, EntityEntry] = field(
        default_factory=lambda: MappingProxyType({})
    )
    devices: Mapping[str, DeviceEntry] = field(
        default_factory=lambda: MappingProxyType({})
    )
    areas: Mapping[str, AreaEntry] = field(default_factory=lambda: MappingProxyType({}))
    floors: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()
    label_names: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    services: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    service_info: Mapping[str, ServiceInfo] = field(
        default_factory=lambda: MappingProxyType({})
    )
    # The entity ID of each managed output and input of hagent, by its unique ID.
    own_entities: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    # Set both only with ``doubting``.
    doubt: Doubt = NO_DOUBT
    touched: frozenset[str] = frozenset()

    def doubting(self, doubt: Doubt) -> RegistrySnapshot:
        """The same load with other entries in doubt."""
        return replace(self, doubt=doubt, touched=self._touched_by(doubt))

    def same_load(self, other: RegistrySnapshot | None) -> bool:
        """True if both come from one load. Only the doubt can differ."""
        return other is not None and self.entities is other.entities

    def _touched_by(self, doubt: Doubt) -> frozenset[str]:
        """Each entity in doubt, and each entity with an entry in doubt on a
        path to a target: its labels, its device, its area, and their labels
        and floor. An entity in no such path has the same membership in HA."""
        if not doubt:
            return frozenset()
        areas = {
            a.id
            for a in self.areas.values()
            if a.floor_id in doubt.floors or a.labels & doubt.labels
        } | doubt.areas
        devices = {
            d.id for d in self.devices.values() if d.labels & doubt.labels
        } | doubt.devices
        # The area of a device counts only for an entity with no own area.
        by_area = {d.id for d in self.devices.values() if d.area_id in areas}
        return doubt.entities | {
            e.entity_id
            for e in self.entities.values()
            if e.device_id in devices
            or e.labels & doubt.labels
            or (e.device_id in by_area if e.area_id is None else e.area_id in areas)
        }

    def has_service(self, domain: str, service: str) -> bool:
        """True if HA has the service."""
        return service in self.services.get(domain, frozenset())

    def info(self, domain: str, service: str) -> ServiceInfo | None:
        """The declared metadata of the service, or ``None`` if it is missing."""
        return self.service_info.get(f"{domain}.{service}")

    # Resolution. These follow HA's target resolution (helpers/target.py).

    def entities_of_devices(self, device_ids: Iterable[str]) -> set[str]:
        """The entities of the devices that an indirect target includes."""
        wanted = set(device_ids)
        return {
            e.entity_id
            for e in self.entities.values()
            if e.device_id in wanted and e.indirect_target
        }

    def entities_of_areas(self, area_ids: Iterable[str]) -> set[str]:
        """The entities in the areas, directly or through their device."""
        wanted = set(area_ids)
        devices = {d.id for d in self.devices.values() if d.area_id in wanted}
        # An entity with its own area counts only through that area. One pass for
        # all areas: a scope of 12 areas needed 24 passes before (TASK-188).
        return {
            e.entity_id
            for e in self.entities.values()
            if e.indirect_target
            and (e.device_id in devices if e.area_id is None else e.area_id in wanted)
        }

    # Membership. For searches and reports, not for service targets.

    def area_of(self, entity_id: str) -> str | None:
        """The area of the entity: its own area, else the area of its device.

        This is area membership. It does not apply the target rules, so a
        hidden entity or an entity with an entity category has an area too.
        """
        entry = self.entities.get(entity_id)
        if entry is None:
            return None
        if entry.area_id is not None:
            return entry.area_id
        device = self.devices.get(entry.device_id) if entry.device_id else None
        return device.area_id if device is not None else None

    def entities_in_areas(self, area_ids: Iterable[str]) -> set[str]:
        """The entities that are members of the areas (``area_of``).

        Unlike ``entities_of_areas``, it includes hidden entities and
        entities with an entity category. It leaves out disabled entities.
        Use it for searches only. Service targets use ``entities_of_areas``.
        """
        wanted = set(area_ids)
        return {
            entry.entity_id
            for entry in self.entities.values()
            if not entry.disabled and self.area_of(entry.entity_id) in wanted
        }

    def areas_of_floors(self, floor_ids: Iterable[str]) -> set[str]:
        """The areas on the floors."""
        wanted = set(floor_ids)
        return {a.id for a in self.areas.values() if a.floor_id in wanted}

    def entities_of_labels(self, label_ids: Iterable[str]) -> set[str]:
        """The entities that a label target includes.

        A label includes the entities, the devices and the areas that have
        the label.
        """
        wanted = set(label_ids)
        found = {
            e.entity_id
            for e in self.entities.values()
            if e.labels & wanted and e.indirect_target
        }
        devices = [d.id for d in self.devices.values() if d.labels & wanted]
        found |= self.entities_of_devices(devices)
        areas = [a.id for a in self.areas.values() if a.labels & wanted]
        found |= self.entities_of_areas(areas)
        return found

    def all_entities_of_device(self, device_id: str) -> set[str]:
        """Every entity of a device, also hidden and disabled ones."""
        return {e.entity_id for e in self.entities.values() if e.device_id == device_id}


def _labels(value: Any) -> frozenset[str]:
    if not isinstance(value, list):
        return frozenset()
    return frozenset(str(v) for v in value if isinstance(v, str))


def _aliases(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list | tuple | set | frozenset):
        return ()
    return tuple(sorted(str(v) for v in value if isinstance(v, str) and v))


def _config_entries(item: Mapping[str, Any]) -> tuple[str, ...]:
    """The config entries of a device, the primary one first. HA Core 2027 drops
    the older fields ``primary_config_entry`` and ``config_entries``."""
    listed = item.get("config_entries")
    found = [item.get("config_entry_id"), item.get("primary_config_entry")]
    found += listed if isinstance(listed, list) else []
    return tuple(dict.fromkeys(e for e in found if isinstance(e, str) and e))


def _opt(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _field_names(fields: Any) -> frozenset[str] | None:
    """The declared field names. A section adds its child fields."""
    if not isinstance(fields, Mapping):
        return None
    names: set[str] = set()
    for name, spec in fields.items():
        if not isinstance(name, str):
            return None
        if (
            isinstance(spec, Mapping)
            and "selector" not in spec
            and isinstance(spec.get("fields"), Mapping)
        ):
            children = _field_names(spec["fields"])
            if children is None:
                return None
            names |= children
        else:
            names.add(name)
    return frozenset(names)


def _target(target: Any) -> tuple[frozenset[str] | None, bool]:
    """The entity domains of a declared target, and the any-domain flag.

    An unknown shape returns ``(None, False)``: no entity target.
    """
    if not isinstance(target, Mapping) or "entity" not in target:
        return None, False
    filters = target["entity"]
    if filters is None:
        filters = [{}]
    elif isinstance(filters, Mapping):
        filters = [filters]
    if not isinstance(filters, list):
        return None, False
    domains: set[str] = set()
    any_domain = False
    for raw in filters:
        item = {} if raw is None else raw
        if not isinstance(item, Mapping):
            return None, False
        domain = item.get("domain")
        if domain is None:
            # No domain filter (for example only an integration filter).
            any_domain = True
        elif isinstance(domain, str):
            domains.add(domain)
        elif isinstance(domain, list) and all(isinstance(d, str) for d in domain):
            domains |= set(domain)
        else:
            return None, False
    return frozenset(domains), any_domain


def parse_service_info(description: Any) -> ServiceInfo | None:
    """Parse one service description. Return ``None`` if the shape is unknown."""
    # HA always sends "fields" (helpers/service.py), so a description
    # without it is not a description that the check can trust.
    if not isinstance(description, Mapping) or "fields" not in description:
        return None
    raw = description["fields"]
    fields = _field_names({} if raw is None else raw)
    if fields is None:
        return None
    target_domains, any_domain = _target(description.get("target"))
    response = description.get("response")
    response_only = isinstance(response, Mapping) and response.get("optional") is False
    return ServiceInfo(target_domains, any_domain, fields, response_only)


def parse_snapshot(  # noqa: PLR0913
    *,
    entities: Iterable[Mapping[str, Any]],
    devices: Iterable[Mapping[str, Any]],
    areas: Iterable[Mapping[str, Any]],
    floors: Iterable[Mapping[str, Any]],
    labels: Iterable[Mapping[str, Any]],
    services: Mapping[str, Any],
) -> RegistrySnapshot:
    """Build a snapshot from the replies of the HA registry commands."""
    entity_map = {}
    for item in entities:
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str):
            continue
        entity_map[entity_id] = EntityEntry(
            entity_id=entity_id,
            device_id=_opt(item.get("device_id")),
            area_id=_opt(item.get("area_id")),
            labels=_labels(item.get("labels")),
            hidden=item.get("hidden_by") is not None,
            disabled=item.get("disabled_by") is not None,
            entity_category=_opt(item.get("entity_category")),
            name=_opt(item.get("name")) or _opt(item.get("original_name")),
            aliases=_aliases(item.get("aliases")),
            platform=_opt(item.get("platform")),
            unique_id=_opt(item.get("unique_id")),
            config_entry_id=_opt(item.get("config_entry_id")),
            id=_opt(item.get("id")),
        )
    device_map = {}
    for item in devices:
        device_id = item.get("id")
        if isinstance(device_id, str):
            device_map[device_id] = DeviceEntry(
                id=device_id,
                area_id=_opt(item.get("area_id")),
                labels=_labels(item.get("labels")),
                name=_opt(item.get("name_by_user")) or _opt(item.get("name")),
                manufacturer=_opt(item.get("manufacturer")),
                model=_opt(item.get("model")),
                disabled=item.get("disabled_by") is not None,
                config_entries=_config_entries(item),
            )
    area_map = {}
    for item in areas:
        area_id = item.get("area_id")
        if isinstance(area_id, str):
            area_map[area_id] = AreaEntry(
                id=area_id,
                floor_id=_opt(item.get("floor_id")),
                labels=_labels(item.get("labels")),
                name=_opt(item.get("name")),
            )
    label_names = {
        str(lb["label_id"]): str(lb.get("name") or lb["label_id"])
        for lb in labels
        if isinstance(lb.get("label_id"), str)
    }
    service_map = {
        str(domain): frozenset(str(s) for s in names)
        for domain, names in services.items()
        if isinstance(names, Mapping)
    }
    info_map = {}
    for domain, names in services.items():
        if not isinstance(names, Mapping):
            continue
        for name, description in names.items():
            info = parse_service_info(description)
            if info is not None:
                info_map[f"{domain}.{name}"] = info
    return RegistrySnapshot(
        entities=MappingProxyType(entity_map),
        devices=MappingProxyType(device_map),
        areas=MappingProxyType(area_map),
        floors=frozenset(
            str(f["floor_id"]) for f in floors if isinstance(f.get("floor_id"), str)
        ),
        labels=frozenset(label_names),
        label_names=MappingProxyType(label_names),
        services=MappingProxyType(service_map),
        service_info=MappingProxyType(info_map),
        own_entities=MappingProxyType(
            {
                e.unique_id: e.entity_id
                for e in entity_map.values()
                if e.platform == "hagent" and e.unique_id is not None
            }
        ),
    )


class RegistryHandle:
    """The registry of the tools component, once it has started.

    A component that only needs the registry gets this handle, not the
    whole tools component (task-31.2 review N1): the handle leads to no
    other tool service.
    """

    __slots__ = ("registry",)

    def __init__(self) -> None:
        self.registry: HARegistry | None = None


class _Changes:
    """The entries that registry events named since a point in time."""

    __slots__ = ("ids", "whole")

    def __init__(self) -> None:
        self.ids: dict[DoubtKind, set[str]] = {}
        # True when the change can be anywhere: no part of a load that ran
        # at that time counts.
        self.whole = False

    def add(self, kind: DoubtKind, ids: Iterable[str]) -> None:
        self.ids.setdefault(kind, set()).update(ids)

    def doubt(self) -> Doubt:
        return Doubt(**{kind: frozenset(ids) for kind, ids in self.ids.items()})


def changed_entries(event: Event) -> tuple[DoubtKind, tuple[str, ...]] | None:
    """The entries that a registry event names. ``None`` when the event does
    not say it, for example the new order of the areas.

    The event must have the form of HA Core. When a field is missing or
    wrong, the app cannot know which entries changed: ``None`` too."""
    kind = event.get("event_type")
    data = event.get("data")
    if not isinstance(kind, str) or not isinstance(data, Mapping):
        return None
    if kind in SERVICE_EVENTS:
        domain, service = _opt(data.get("domain")), _opt(data.get("service"))
        name = f"{domain}.{service}"
        if domain is None or service is None or not _ENTITY_ID.fullmatch(name):
            return None
        return "services", (name,)
    action = data.get("action")
    known = isinstance(action, str) and action in _ACTIONS
    if kind not in _REGISTRY_IDS or not known:
        return None
    what, key = _REGISTRY_IDS[kind]
    if what == "entities":
        ids = _changed_entity(data)
        return None if ids is None else (what, ids)
    entry = _opt(data.get(key))
    return None if entry is None else (what, (entry,))


def _changed_entity(data: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The ID of a changed entity. A rename gives the old ID too: another
    entity can have it now. HA names the old ID of a rename in
    ``old_entity_id`` and in ``changes``, and both must agree."""
    entity_id = data.get("entity_id")
    if not isinstance(entity_id, str) or not _ENTITY_ID.fullmatch(entity_id):
        return None
    changes = data.get("changes", {} if data["action"] != "update" else None)
    if not isinstance(changes, Mapping):
        return None
    if "old_entity_id" not in data and "entity_id" not in changes:
        return (entity_id,)
    old = data.get("old_entity_id")
    if (
        data["action"] != "update"
        or not isinstance(old, str)
        or not _ENTITY_ID.fullmatch(old)
        or changes.get("entity_id") != old
        or old == entity_id
    ):
        return None
    return entity_id, old


class HARegistry:
    """The live registry snapshot, kept current over the WebSocket API.

    Event handlers only note the change and start a reload task. They do not
    wait, because the HA client calls them on its reader task.
    """

    def __init__(self, ha: HAClient) -> None:
        self._ha = ha
        # The last load, with nothing in doubt.
        self._loaded_snapshot: RegistrySnapshot | None = None
        # The last load with the doubt of now, or None until someone asks.
        self._view: RegistrySnapshot | None = None
        self._stale = True
        # True from the end of the setup of a connection to its loss. Only
        # then does HA tell each change, so only then can a load start.
        self._linked = False
        # The number of the view (module text).
        self.version = 0
        self._watchers: set[asyncio.Event] = set()
        # The changes that the last load does not show for certain.
        self._changes = _Changes()
        # The changes since the start of the running load. After the load,
        # they are ``_changes``.
        self._during = self._changes
        # True when a reload ended after the last connect (TASK-136).
        self._synced = False
        # True when a load failed after the last connect and no load
        # worked after it (TASK-136).
        self._failed = False
        self._dirty = False
        self._task: asyncio.Task[None] | None = None
        self._subs: dict[str, Subscription] = {}
        # The event types that HA refused after a connect. The next load
        # subscribes to them again first.
        self._refused: set[str] = set()
        self._listeners: list[ReloadListener] = []
        self._loaded = asyncio.Event()
        # Ends the pause between two loads: a new connection.
        self._hurry = asyncio.Event()
        self._rest_since: float | None = None
        self.last_load_seconds: float | None = None
        self.reload_count = 0

    @property
    def stale(self) -> bool:
        """True while no part of the snapshot counts (module text)."""
        return self._stale or self._loaded_snapshot is None or not self._linked

    @property
    def state(self) -> RegistryState:
        """The state for a person. ``changing`` means that HA is connected
        and that only some entries are in doubt."""
        if not self.stale:
            return "changing" if self._changes.ids else "current"
        if not self._ha.connected:
            return "disconnected"
        if self._refused:
            return "refused"
        return "failed" if self._failed else "loading"

    @property
    def problem(self) -> str:
        """Why the registry is stale, for a denial."""
        reason = _STALE_TEXT.get(self.state, "the app loads the HA registries")
        return f"the HA registry data is not current: {reason}"

    def status(self) -> dict[str, Any]:
        """The figures for the diagnostics."""
        loaded = self._loaded_snapshot
        return {
            "state": self.state,
            "in_doubt": 0 if self.stale else len(self._changes.doubt()),
            "entities": None if loaded is None else len(loaded.entities),
            "loads": self.reload_count,
            "last_load_seconds": self.last_load_seconds,
        }

    @property
    def synced(self) -> bool:
        """True when a reload ended after the last connect. A registry
        event while HA is up does not change it: the HA outage view of the
        state cache uses it (TASK-136)."""
        return self._synced

    @property
    def load_failed(self) -> bool:
        """True when a load failed after the last connect and no load
        worked after it: the state cache counts it as a stuck load."""
        return self._failed

    def current(self) -> RegistrySnapshot:
        """The current snapshot, with its entries in doubt. Raise if it is
        stale."""
        if self.stale or self._loaded_snapshot is None:
            raise RegistryUnavailableError(self.problem)
        if self._view is None:
            self._view = self._loaded_snapshot.doubting(self._changes.doubt())
        return self._view

    def settled(self) -> RegistrySnapshot | None:
        """The current snapshot when nothing is in doubt, else ``None``. For
        a decision that compares whole scopes."""
        if self.stale or self._changes.ids:
            return None
        return self._loaded_snapshot

    def last(self) -> RegistrySnapshot | None:
        """The current snapshot, or the last one if it is stale. For
        best-effort use only."""
        return self._loaded_snapshot if self.stale else self.current()

    def add_reload_listener(self, listener: ReloadListener) -> None:
        """Call ``listener(snapshot)`` after each successful reload. The
        snapshot can have entries in doubt."""
        self._listeners.append(listener)

    async def wait_loaded(self) -> None:
        """Wait until a reload ends and the snapshot is not stale."""
        while self.stale:
            self._loaded.clear()
            await self._loaded.wait()

    async def start(self) -> None:
        """Subscribe to the registry events and to connect events."""
        for event_type in REGISTRY_EVENTS:
            await self._subscribe(event_type)
        self._ha.add_connect_listener(self._on_connect)
        self._ha.add_disconnect_listener(self._on_disconnect)
        if self._ha.connected:
            self._linked = True
            self._schedule()

    async def stop(self) -> None:
        """Remove the subscriptions and stop a running reload."""
        subs, self._subs = self._subs, {}
        self._refused.clear()
        for sub in subs.values():
            await sub.unsubscribe()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _subscribe(self, event_type: str) -> None:
        self._subs[event_type] = await self._ha.subscribe_events(
            self._on_event,
            event_type,
            on_refused=self._on_refused,
            on_lost=self._on_lost,
        )

    def _on_refused(self, sub: Subscription, err: HAError) -> None:
        """HA refused a subscription after a connect. Without the events, a
        snapshot can be wrong and no one knows it, and the scope checks use
        it. So the registry stays stale until HA accepts the subscription."""
        event_type = str(sub.event_type)
        self._subs.pop(event_type, None)
        self._refused.add(event_type)
        self._doubt_all()
        _LOG.error("the registry gets no %s events from HA: %s", event_type, err)

    async def _load_all(self) -> RegistrySnapshot:
        """Subscribe again to the refused event types, then load."""
        for event_type in sorted(self._refused):
            await self._subscribe(event_type)
            self._refused.discard(event_type)
        return await self._load()

    def _doubt_all(self) -> None:
        """No part of the snapshot counts, and no part of a running load."""
        self._stale = True
        self._during.whole = True
        self._new_view()

    def watch(self, wake: asyncio.Event) -> Callable[[], None]:
        """Wake a read stream also when an entry first comes in doubt."""
        self._watchers.add(wake)
        return lambda: self._watchers.discard(wake)

    def _new_view(self) -> None:
        self._view = None
        self.version += 1
        for wake in self._watchers:
            wake.set()

    def _on_lost(self) -> None:
        """The connection is lost. The client calls this at once, and
        ``_on_disconnect`` later."""
        self._linked = False
        self._doubt_all()

    def _on_event(self, event: Event) -> None:
        changed = changed_entries(event)
        if changed is None or self._unknown_entity(event, changed):
            self._doubt_all()
        else:
            self._changes.add(*changed)
            self._during.add(*changed)
            self._new_view()
        self._schedule()

    def _unknown_entity(
        self, event: Event, changed: tuple[DoubtKind, tuple[str, ...]]
    ) -> bool:
        """True if an update names only an entity that no load and no event
        showed. The app then missed a change, or the event is a rename that
        does not name the old ID."""
        kind, ids = changed
        if kind != "entities" or event["data"]["action"] != "update":
            return False
        loaded = self._loaded_snapshot
        known = self._changes.ids.get(kind, set())
        return not any(
            i in known or (loaded is not None and i in loaded.entities) for i in ids
        )

    async def _on_connect(self) -> None:
        self._linked = True
        self._doubt_all()
        # A reconnect does not wait for the pause of an earlier load.
        self._rest_since = None
        self._hurry.set()
        self._synced = False
        self._failed = False
        self._schedule()

    async def _on_disconnect(self) -> None:
        self._on_lost()
        self._synced = False
        # A failure of the last connection must not count as a stuck load
        # of the next one (TASK-136): the next connect loads again.
        self._failed = False

    def _schedule(self) -> None:
        self._dirty = True
        if not self._linked:
            return  # The end of the setup starts the load.
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._reload_loop(), name="ha-registry")

    def _can_load(self) -> bool:
        """True while HA tells the app each change (``_linked``)."""
        return self._linked

    async def _pause(self) -> None:
        """Wait ``LOAD_PAUSE_SECONDS`` after the last load, also after one
        that did not count. A burst of changes then gives few loads. Only a
        new connection does not wait."""
        if self._rest_since is None:
            return
        left = self._rest_since + LOAD_PAUSE_SECONDS - time.monotonic()
        if left > 0:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(left):
                    await self._hurry.wait()

    async def _reload_loop(self) -> None:
        delay = RETRY_FIRST_SECONDS
        while self._dirty:
            await self._pause()
            if not self._can_load():
                return  # The next connect starts the loop again.
            self._dirty = False
            self._hurry.clear()
            # From here, before the first command, each change counts as not
            # in this load.
            self._during = during = _Changes()
            start = time.monotonic()
            try:
                snapshot = await self._load_all()
            except Exception as err:
                if isinstance(err, HAError | TimeoutError):
                    _LOG.warning("cannot load the HA registries: %s", err)
                else:
                    _LOG.exception("cannot read the HA registries")
                self._failed = True
                self._stale = True
                self._new_view()
                if not self._can_load():
                    # The next connect loads again.
                    return
                # Retry with a backoff while the client is connected
                # (TASK-136).
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX_SECONDS)
                # A disconnect during the sleep ends the loop.
                self._dirty = self._can_load()
                continue
            if during.whole:
                # A change that no entry shows, or a new connection: this
                # load can mix old and new data. Load again.
                self._rest_since = time.monotonic()
                continue
            self.last_load_seconds = round(time.monotonic() - start, 3)
            self._loaded_snapshot = snapshot
            self._changes = during
            self._stale = False
            self._new_view()
            self._synced = True
            self._failed = False
            self.reload_count += 1
            self._loaded.set()
            view = self.current()
            for listener in list(self._listeners):
                try:
                    await listener(view)
                except Exception:
                    _LOG.exception("registry reload listener failed")
            self._rest_since = time.monotonic()

    async def _load(self) -> RegistrySnapshot:
        cmd = self._ha.command
        entities = await cmd({"type": "config/entity_registry/list"})
        devices = await cmd({"type": "config/device_registry/list"})
        areas = await cmd({"type": "config/area_registry/list"})
        floors = await cmd({"type": "config/floor_registry/list"})
        labels = await cmd({"type": "config/label_registry/list"})
        services = await cmd({"type": "get_services"})
        # 4,000 entities and 900 services need about 100 ms. The thread lets the
        # event loop run (TASK-188). A change in this time is in ``_during``.
        return await asyncio.to_thread(
            parse_snapshot,
            entities=entities or [],
            devices=devices or [],
            areas=areas or [],
            floors=floors or [],
            labels=labels or [],
            services=services or {},
        )
