"""The directory: the names of everything in HA (TASK-289, design-machine 5.18).

A person speaks about a thing by the name that HA shows. The directory gives each
agent these names, also outside its read scope and also with no HA access: the
entities, the devices and the integrations.

It gives names and places only: ``entity_row``, ``device_row`` and
``integration_row`` name each field. It never gives a state, another attribute, a
serial number, an address, or the data or the options of an integration. It gives
no right: each other route keeps its scope check.

- **The friendly name** is the attribute ``friendly_name`` of the state. HA makes it
  from the names of the entity and the device, and the rule changes between
  versions of HA. So the app takes the result and does not make it again.
- **No load.** The entities, the devices and the areas come from the state cache and
  the registry snapshot, which follow the events of HA. Only the integrations and
  the notes (``tools/notes.py``) need a command, and the app keeps the answer. The
  integrations can be ``ENTRIES_TTL`` old: the app does not use the subscription of HA
  for their changes.
- **A note** is text of a person or an agent (TASK-291). A list has its start, and the
  answer for one thing has all of it with its ``note_version``. A writer gives the
  version back, so it must read the whole text first.
- **Doubt.** For some seconds after a change, the snapshot can hold the old values
  (``tools/registry.py``). During an outage, all can be old. The answer then has a
  ``warning``.
- **The event loop** runs between two parts of a search (``PART``).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hagent_app.ha.client import HAError
from hagent_app.machine.ha_api import HAFailure
from hagent_app.machine.public_title import public_title
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall
from hagent_app.tools.notes import Notes, note_version, registry_key
from hagent_app.tools.registry import RegistrySnapshot

if TYPE_CHECKING:
    from hagent_app.ha.client import HAClient
    from hagent_app.ha.state_cache import State
    from hagent_app.machine.ha_api import HAGateway, HAServices, Scoped
    from hagent_app.tools.registry import DeviceEntry

_LOG = logging.getLogger(__name__)

# The things that one step of a search looks at.
PART = 250
# The titles of integrations that one step looks at (``public_title``).
TITLES = 5
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# A page ends before this many bytes of JSON. The shell of an agent shows only 16 KB
# of an output, and the text of hagent-cli is shorter than the JSON.
PAGE_BYTES = 14_000
MAX_QUERY = 200
# The entity IDs of a device in a list, and in the answer for one device.
LIST_ENTITIES = 10
DEVICE_ENTITIES = 200

# The characters of a note in a list.
SHORT_NOTE = 160

# The integrations stay this long. A failed read gets no new try for a shorter time.
ENTRIES_TTL = 30.0
ENTRIES_RETRY = 5.0
ENTRIES_TIMEOUT = 5.0

OUTAGE = (
    "the app has no current data of Home Assistant now, so names, IDs and places can"
    " be old"
)
CHANGING = (
    "Home Assistant changed some things a moment ago, so some names, IDs and places"
    " can be old; ask again in some seconds"
)
NO_ENTRIES = "the app cannot read the integrations now, so they can be old or missing"
OLD_NOTES = "the app cannot read the notes now, so they can be old or missing"


@dataclass(frozen=True, slots=True)
class Integration:
    """One config entry of HA, with the only fields that the app keeps. HA sends no
    ``data`` and no ``options``, but it sends texts of errors, which can hold an
    address. The title can hold one too, so the app keeps ``public_title`` of it:
    also a search does not find the address."""

    domain: str
    title: str
    state: str


async def _integrations(raw: Any) -> dict[str, Integration]:
    found = {}
    for number, item in enumerate(raw if isinstance(raw, list) else ()):
        if number % TITLES == 0:
            await asyncio.sleep(0)
        if not isinstance(item, Mapping) or not isinstance(item.get("entry_id"), str):
            continue
        if item.get("source") == "ignore":
            continue  # A discovered thing that a person does not want.
        off = item.get("disabled_by") is not None
        found[item["entry_id"]] = Integration(
            str(item.get("domain") or ""),
            public_title(str(item.get("title") or "")),
            "disabled" if off else str(item.get("state") or ""),
        )
    return found


class Integrations:
    """The config entries of HA, kept for ``ENTRIES_TTL``."""

    def __init__(
        self, ha: HAClient, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._ha = ha
        self._clock = clock
        self._entries: Mapping[str, Integration] = {}
        self._good = False
        self._next = 0.0
        self._link = -1
        self._lock = asyncio.Lock()

    async def read(self) -> tuple[Mapping[str, Integration], bool]:
        """The entries, and true when they are not old."""
        async with self._lock:
            if self._ha.connected and (
                self._clock() >= self._next or self._link != self._ha.link
            ):
                await self._load()
            return self._entries, self._good and self._ha.connected

    async def _load(self) -> None:
        self._link = self._ha.link
        try:
            async with asyncio.timeout(ENTRIES_TIMEOUT):
                raw = await self._ha.command({"type": "config_entries/get"})
        except (HAError, TimeoutError) as err:
            _LOG.warning("cannot read the integrations of HA: %s", err)
            self._good = False
            self._next = self._clock() + ENTRIES_RETRY
            return
        self._entries = await _integrations(raw)
        self._good = True
        self._next = self._clock() + ENTRIES_TTL


@dataclass(frozen=True, slots=True)
class Search:
    """The checked query of a list. ``""`` is no filter."""

    words: tuple[str, ...] = ()
    domain: str = ""
    area: str = ""
    device: str = ""
    integration: str = ""
    limit: int = DEFAULT_LIMIT
    offset: int = 0

    def finds(self, *texts: str | None) -> bool:
        """Each word is a part of one of the texts, in any case of letters."""
        if not self.words:
            return True
        # A word has no line end, so it never matches over two texts.
        text = "\n".join(t for t in texts if t).casefold()
        return all(word in text for word in self.words)


@dataclass(frozen=True, slots=True)
class View:
    """What the app holds of HA at one moment."""

    states: Mapping[str, State]
    registry: RegistrySnapshot
    # The entries whose values are not known at the moment.
    doubt: Collection[str]
    notes: Notes = field(default_factory=Notes)

    def entity_ids(self) -> list[str]:
        """Each entity that is not disabled. During a change, an entity counts only
        with a state: a renamed one has its state at the new ID at once, and the old
        ID has none."""
        entries = self.registry.entities
        found = [
            e
            for e in self.states
            if e in self.doubt or e not in entries or not entries[e].disabled
        ]
        found += [
            e.entity_id
            for e in entries.values()
            if not e.disabled
            and e.entity_id not in self.states
            and e.entity_id not in self.doubt
        ]
        return sorted(found)

    def device_of(self, entity_id: str) -> DeviceEntry | None:
        entry = self.registry.entities.get(entity_id)
        if entry is None or entry.device_id is None:
            return None
        return self.registry.devices.get(entry.device_id)

    def area_name(self, area_id: str | None) -> str | None:
        area = None if area_id is None else self.registry.areas.get(area_id)
        return None if area is None else area.name or area.id

    def areas(self, text: str) -> set[str]:
        """The areas with this ID or this name."""
        wanted = text.casefold()
        return {
            a.id
            for a in self.registry.areas.values()
            if wanted in (a.id.casefold(), (a.name or "").casefold())
        }

    def name(self, entity_id: str) -> str:
        """The name that HA shows (module text). An entity with no state has the name
        of the registry. With no name at all, HA shows the ID as words."""
        state = self.states.get(entity_id)
        name = None if state is None else state.attributes.get("friendly_name")
        if isinstance(name, str) and name.strip():
            return name
        entry = self.registry.entities.get(entity_id)
        if entry is not None and entry.name:
            return entry.name
        device = self.device_of(entity_id)
        if device is not None and device.name:
            return device.name
        return entity_id.partition(".")[2].replace("_", " ")

    def by_device(self) -> dict[str, list[str]]:
        """The entity IDs of each device."""
        found: dict[str, list[str]] = {}
        for entity_id in self.entity_ids():
            entry = self.registry.entities.get(entity_id)
            if entry is not None and entry.device_id is not None:
                found.setdefault(entry.device_id, []).append(entity_id)
        return found


def short_note(text: str | None) -> dict[str, Any]:
    """The note of a list: its start, marked when the app cut it."""
    if not text or len(text) <= SHORT_NOTE:
        return {"note": text or None, "note_cut": False}
    return {"note": text[:SHORT_NOTE].rstrip() + "…", "note_cut": True}


def whole_note(view: View, target: str, text: str | None) -> dict[str, Any]:
    """The note of one thing, with the version that a change must name. There is no
    version while the app does not know which thing has this ID now."""
    doubt = view.registry.doubt
    known = target not in doubt.entities and target not in doubt.devices
    key = registry_key(view.registry, target)
    return {
        "note": text or None,
        "note_cut": False,
        "note_version": note_version(key or target, text or "") if known else None,
    }


def _readable(scoped: Scoped | None, entity_id: str) -> bool | None:
    """True if the HA routes give the state of the entity to the agent now. ``None``
    while the app cannot know it."""
    if scoped is None:
        return None
    scope = scoped.scope
    if not scope.can_read:
        return False
    if scope.read.contains(entity_id):
        return True
    return None if scope.read.in_doubt(entity_id) else False


def entity_row(view: View, scoped: Scoped | None, entity_id: str) -> dict[str, Any]:
    """The only facts of an entity that the directory gives."""
    entry = view.registry.entities.get(entity_id)
    device = view.device_of(entity_id)
    return {
        "entity_id": entity_id,
        "name": view.name(entity_id),
        "domain": entity_id.partition(".")[0],
        "device": None if device is None else device.name,
        "device_id": None if device is None else device.id,
        "area": view.area_name(view.registry.area_of(entity_id)),
        "hidden": entry is not None and entry.hidden,
        "readable": _readable(scoped, entity_id),
        **short_note(view.notes.entities.get(entity_id)),
    }


def _domain_of(device: DeviceEntry, entries: Mapping[str, Integration]) -> str | None:
    known = (entries[e].domain for e in device.config_entries if e in entries)
    return next(known, None)


def device_row(
    view: View,
    entries: Mapping[str, Integration],
    device: DeviceEntry,
    entity_ids: Sequence[str],
    most: int,
) -> dict[str, Any]:
    """The only facts of a device that the directory gives."""
    return {
        "device_id": device.id,
        "name": device.name,
        "manufacturer": device.manufacturer,
        "model": device.model,
        "area": view.area_name(device.area_id),
        "integration": _domain_of(device, entries),
        "entity_count": len(entity_ids),
        "entities": list(entity_ids[:most]),
        **short_note(view.notes.devices.get(device.id)),
    }


def integration_row(entry: Integration, devices: int, entities: int) -> dict[str, Any]:
    """The only facts of an integration that the directory gives."""
    return {
        "domain": entry.domain,
        "title": entry.title,
        "state": entry.state,
        "devices": devices,
        "entities": entities,
    }


async def _kept[T](items: Iterable[T], keep: Callable[[T], bool]) -> list[T]:
    """The items that ``keep`` takes. The event loop runs between two parts."""
    found: list[T] = []
    for part in itertools.batched(items, PART, strict=False):
        found += filter(keep, part)
        await asyncio.sleep(0)
    return found


def _page[T](
    key: str,
    found: Sequence[T],
    search: Search,
    row: Callable[[T], dict[str, Any]],
    warning: str | None,
) -> dict[str, Any]:
    """One page: at most ``limit`` rows and ``PAGE_BYTES``, and at least one row."""
    rows: list[dict[str, Any]] = []
    size = 0
    for item in found[search.offset : search.offset + search.limit]:
        data = row(item)
        size += len(json.dumps(data, ensure_ascii=False).encode()) + 1
        if rows and size > PAGE_BYTES:
            break
        rows.append(data)
    after = search.offset + len(rows)
    return {
        key: rows,
        "total": len(found),
        "next_offset": after if rows and after < len(found) else None,
        "warning": warning,
    }


class Directory:
    """The searches of the directory. The routes (``directory_routes.py``) hold the
    HTTP form. Each method raises ``HAFailure``."""

    def __init__(self, services: HAServices, gateway: HAGateway) -> None:
        self.services = services
        self.gateway = gateway
        self._entries = Integrations(services.ha)

    # ----------------------------------------------------------- the data

    def _snapshot(self) -> RegistrySnapshot:
        registry = self.services.registry()
        found = None if registry is None else registry.last()
        return found or RegistrySnapshot()

    def _view(self, notes: Notes | None = None) -> View:
        if not self.services.states.ready:
            raise HAFailure("ha_unavailable", "the HA states are not loaded yet")
        registry = self._snapshot()
        states = {s.entity_id: s for s in self.services.states}
        return View(states, registry, registry.doubt.entities, notes or Notes())

    async def _notes(self) -> tuple[Notes, str | None]:
        """The notes, and why they can be old."""
        executor = self.services.executor()
        book = None if executor is None else executor.env.notes
        if book is None:
            return Notes(), None
        notes, good = await book.read()
        return notes, None if good else OLD_NOTES

    def warning(self) -> str | None:
        """Why the names can be old now, or ``None``."""
        registry = self.services.registry()
        if registry is None or registry.stale or self.services.states.stale:
            return OUTAGE
        doubt = registry.current().doubt
        return CHANGING if doubt.entities or doubt.devices or doubt.areas else None

    def own_names(self, unique_id: str) -> dict[str, str | None]:
        """The entity ID and the friendly name of a managed output or input."""
        registry = self._snapshot()
        entity_id = registry.own_entities.get(unique_id)
        state = None if entity_id is None else self.services.states.get(entity_id)
        if entity_id is None or (
            state is None and entity_id in registry.doubt.entities
        ):
            # HA does not have it yet, or a rename is not loaded yet.
            return {"entity_id": None, "friendly_name": None}
        states = {} if state is None else {entity_id: state}
        name = View(states, registry, ()).name(entity_id)
        return {"entity_id": entity_id, "friendly_name": name}

    async def _scoped(self, agent_id: str) -> Scoped | None:
        """The scope of the agent, or ``None`` while the app cannot resolve it."""
        try:
            return await self.gateway.scoped(agent_id)
        except HAFailure as err:
            if err.code == "not_found":
                raise
            return None

    async def _begin(
        self, agent_id: str, what: str, request: Mapping[str, Any]
    ) -> None:
        """Count the call and write its audit row."""
        self.gateway.count(agent_id)
        audit = self.services.audit()
        if audit is None:
            raise HAFailure("ha_unavailable", "the audit log does not run yet")
        scoped = await self._scoped(agent_id)
        agent = (
            await self.services.reader.get(agent_id) if scoped is None else scoped.agent
        )
        if agent is None:
            raise HAFailure("not_found", "the agent does not exist")
        level = agent.definition.tools.ha.access_level
        call = AuditCall(
            agent.id,
            agent.version,
            None,
            f"ha.directory_{what}",
            level,
            {k: v for k, v in request.items() if v},
            MACHINE_ORIGIN,
            code_read=True,
        )
        await audit.finish(await audit.begin(call), "ok")

    # ---------------------------------------------------------- searches

    async def entities(self, agent_id: str, search: Search) -> dict[str, Any]:
        await self._begin(agent_id, "entities", _asked(search))
        notes, old = await self._notes()
        view = self._view(notes)
        registry = view.registry
        areas = view.areas(search.area) if search.area else None

        def keep(entity_id: str) -> bool:
            if search.domain and entity_id.partition(".")[0] != search.domain:
                return False
            area = registry.area_of(entity_id)
            if areas is not None and area not in areas:
                return False
            device = view.device_of(entity_id)
            if search.device and (device is None or device.id != search.device):
                return False
            return search.finds(
                entity_id,
                view.name(entity_id),
                None if device is None else device.name,
                view.area_name(area),
                notes.entities.get(entity_id),
            )

        found = await _kept(view.entity_ids(), keep)
        scoped = await self._scoped(agent_id)
        # Nothing waits from here, so ``readable`` is right for this moment.
        return _page(
            "entities",
            found,
            search,
            lambda e: entity_row(view, scoped, e),
            self.warning() or old,
        )

    async def entity(self, agent_id: str, entity_id: str) -> dict[str, Any]:
        await self._begin(agent_id, "entity", {"entity_id": entity_id})
        notes, old = await self._notes()
        view = self._view(notes)
        if entity_id not in view.entity_ids():
            raise HAFailure("not_found", "HA has no entity with this ID")
        scoped = await self._scoped(agent_id)
        note = whole_note(view, entity_id, notes.entities.get(entity_id))
        row = entity_row(view, scoped, entity_id) | note
        return row | {"warning": self.warning() or old}

    async def _integrations(self) -> tuple[Mapping[str, Integration], str | None]:
        """The integrations, and why the answer can be old."""
        entries, good = await self._entries.read()
        return entries, self.warning() or (None if good else NO_ENTRIES)

    async def devices(self, agent_id: str, search: Search) -> dict[str, Any]:
        await self._begin(agent_id, "devices", _asked(search))
        entries, warning = await self._integrations()
        notes, old = await self._notes()
        view = self._view(notes)
        areas = view.areas(search.area) if search.area else None

        def keep(device: DeviceEntry) -> bool:
            if device.disabled or (areas is not None and device.area_id not in areas):
                return False
            domains = {entries[e].domain for e in device.config_entries if e in entries}
            if search.integration and search.integration not in domains:
                return False
            return search.finds(
                device.id,
                device.name,
                device.manufacturer,
                device.model,
                view.area_name(device.area_id),
                notes.devices.get(device.id),
                *domains,
            )

        found = await _kept(view.registry.devices.values(), keep)
        found.sort(key=lambda d: ((d.name or "").casefold(), d.id))
        ids = view.by_device()
        return _page(
            "devices",
            found,
            search,
            lambda d: device_row(view, entries, d, ids.get(d.id, ()), LIST_ENTITIES),
            warning or old,
        )

    async def device(self, agent_id: str, device_id: str) -> dict[str, Any]:
        await self._begin(agent_id, "device", {"device_id": device_id})
        entries, warning = await self._integrations()
        notes, old = await self._notes()
        view = self._view(notes)
        device = view.registry.devices.get(device_id)
        if device is None or device.disabled:
            raise HAFailure("not_found", "HA has no device with this ID")
        ids = view.by_device().get(device_id, ())
        row = device_row(view, entries, device, ids, DEVICE_ENTITIES)
        note = whole_note(view, device_id, notes.devices.get(device_id))
        return row | note | {"warning": warning or old}

    async def integrations(self, agent_id: str, search: Search) -> dict[str, Any]:
        await self._begin(agent_id, "integrations", _asked(search))
        entries, warning = await self._integrations()
        view = self._view()
        registry = view.registry
        devices = Counter(
            e
            for d in registry.devices.values()
            if not d.disabled
            for e in d.config_entries
        )
        entities = Counter(
            e.config_entry_id for e in registry.entities.values() if not e.disabled
        )
        found = [
            (ident, entry)
            for ident, entry in entries.items()
            if search.finds(entry.domain, entry.title)
        ]
        found.sort(key=lambda f: (f[1].domain, f[1].title.casefold(), f[0]))
        return _page(
            "integrations",
            found,
            search,
            lambda f: integration_row(f[1], devices[f[0]], entities[f[0]]),
            warning,
        )


def _asked(search: Search) -> dict[str, Any]:
    """The query for the audit row."""
    return {
        "q": " ".join(search.words),
        "domain": search.domain,
        "area": search.area,
        "device": search.device,
        "integration": search.integration,
        "offset": search.offset,
    }
