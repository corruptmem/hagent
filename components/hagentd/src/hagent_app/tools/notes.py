"""The notes that people and agents write about entities and devices (TASK-291).

HA has no notes of its own. A custom integration can keep them. ``NoteSource`` is the
small interface to such an integration, so that another one can come. ``EntityNotes``
is the only one now: the integration "Entity Notes" (domain ``entity_notes``).

``NoteBook`` is what the app uses:

- ``read`` gives all notes for the directory, from a cache. The app reads them again
  after an event of the source, after its services came or went, after a new
  connection to HA, or after ``TTL``.
- ``now`` asks HA for one note.
- ``change`` writes a note only when its text is still the one that the writer saw.
  One change at a time runs, so two writers of the app cannot cross. After the last
  wait, the permission of the writer is checked again. HA has no check of its own: a
  person who saves a note between the last read and the write loses that text. The gap
  is one round trip to HA.

An entity ID can go to another entity, and the note moves with its entity. So a
``note_version`` names the text and the thing: its key in the registry of HA
(``registry_key``), which stays when the entity ID changes.

With no such integration in HA, ``NoteBook`` sends nothing to HA.

``SetNote`` is the only tool. The channel routes run it (``machine/note_routes.py``)
through the executor. The definition turns it on with ``tools.notes``. The audit row of
a change holds the text before it, and a person can put it back
(``machine/note_api.py``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import Field

from hagent_app.ha.client import HACommandError, HAError
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.registry import SERVICE_EVENTS
from hagent_app.tools.scope import NOTES_DOMAIN, registry_changing
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.ha.client import Event, HAClient, ServiceResult
    from hagent_app.tools.registry import HARegistry, RegistrySnapshot

_LOG = logging.getLogger(__name__)

type Kind = Literal["entity", "device"]

# The most characters of a note: what the storage of Entity Notes can hold. The
# integration has a lower limit of its own, which a person can change.
MAX_NOTE = 10_000
# The characters of a new text that a conflict shows.
CONFLICT_CHARS = 1000
TTL = 60.0
RETRY = 5.0
READ_TIMEOUT = 5.0
NO_SOURCE = "Home Assistant has no integration that keeps notes (Entity Notes)"


def note_version(key: str, text: str) -> str:
    """A short name for exactly this text of exactly this thing. A writer gives it back
    to show what it saw. ``key`` is the ``registry_key``, or the ID of a thing that has
    none. No text (``""``) has a version too."""
    return hashlib.sha256(f"{key}\n{text}".encode()).hexdigest()[:12]


def kind_of(target: str) -> Kind:
    """An entity ID has a dot. A device ID of HA has none."""
    return "entity" if "." in target else "device"


def registry_key(registry: RegistrySnapshot, target: str) -> str | None:
    """The ID that the thing keeps for its life. A device ID is one. ``None`` for an
    entity with no entry in the registry, and for a thing that HA does not have."""
    if kind_of(target) == "device":
        return target if target in registry.devices else None
    entry = registry.entities.get(target)
    return None if entry is None else entry.id


def sure_registry(registry: HARegistry, target: str) -> RegistrySnapshot:
    """The registry when it is sure which thing has the ID ``target`` now. Raise
    ``RegistryUnavailableError`` or ``ScopeDeniedError``."""
    found = registry.current()
    if target in found.doubt.entities or target in found.doubt.devices:
        raise registry_changing(target)
    return found


@dataclass(frozen=True, slots=True)
class Notes:
    """The text of each note, by entity ID and by device ID."""

    entities: Mapping[str, str] = field(default_factory=dict)
    devices: Mapping[str, str] = field(default_factory=dict)


class NoteSource(Protocol):
    """One integration of HA that keeps notes. No text (``""``) is no note."""

    # The event type that HA fires after a change, and the domain of the services.
    event: str
    domain: str

    def available(self) -> bool:
        """True when HA has the integration. It asks nothing."""

    async def read(self) -> Notes: ...

    async def get(self, target: str) -> str: ...

    async def set(self, target: str, text: str) -> str | None:
        """Write or delete a note. Return the HA context ID. Raise ``StoreError``
        ``invalid_note`` when the integration does not take the text."""


class EntityNotes:
    """The integration "Entity Notes". Its services are for administrators, as the
    connection of the app is."""

    event = "entity_notes_storage_updated"
    domain = NOTES_DOMAIN
    # The services of each kind: list, get, set and delete, and the field of the ID.
    _ENTITY = ("list_notes", "get_note", "set_note", "delete_note", "entity_id")
    _DEVICE = (
        "list_device_notes",
        "get_device_note",
        "set_device_note",
        "delete_device_note",
        "device_id",
    )

    def __init__(self, ha: HAClient, registry: Callable[[], HARegistry | None]) -> None:
        self._ha = ha
        self._registry = registry

    def available(self) -> bool:
        registry = self._registry()
        snapshot = None if registry is None else registry.last()
        return snapshot is not None and all(
            snapshot.has_service(self.domain, service)
            for service in (*self._ENTITY[:4], *self._DEVICE[:4])
        )

    async def _ask(self, service: str, data: Mapping[str, Any] | None = None) -> Any:
        done = await self._ha.call_service(
            self.domain, service, data, return_response=True
        )
        return done.response

    def _services(self, target: str) -> tuple[str, str, str, str, str]:
        return self._ENTITY if kind_of(target) == "entity" else self._DEVICE

    async def read(self) -> Notes:
        entities, devices = await asyncio.gather(
            self._ask(self._ENTITY[0]), self._ask(self._DEVICE[0])
        )
        return Notes(_texts(entities), _texts(devices))

    async def get(self, target: str) -> str:
        _, get, _, _, key = self._services(target)
        found = await self._ask(get, {key: target})
        text = found.get("note") if isinstance(found, Mapping) else None
        return text if isinstance(text, str) else ""

    async def set(self, target: str, text: str) -> str | None:
        _, _, write, delete, key = self._services(target)
        data = {key: target, "note": text} if text else {key: target}
        try:
            done: ServiceResult = await self._ha.call_service(
                self.domain, write if text else delete, data
            )
        except HACommandError as err:
            if err.code in {"service_validation_error", "invalid_format"}:
                raise StoreError("invalid_note", err.message) from err
            raise
        return done.context_id


def _texts(response: Any) -> dict[str, str]:
    """The notes of a list. An entry is the text, or an object with the text."""
    notes = response.get("notes") if isinstance(response, Mapping) else None
    found = {}
    for target, entry in notes.items() if isinstance(notes, Mapping) else ():
        text = entry.get("text") if isinstance(entry, Mapping) else entry
        if isinstance(text, str) and text:
            found[str(target)] = text
    return found


class NoteBook:
    """The notes of HA, with a cache. See the module docstring."""

    def __init__(
        self,
        source: NoteSource,
        ha: HAClient,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._ha = ha
        self._clock = clock
        self._notes = Notes()
        self._good = False
        self._next = 0.0
        # The link and the change that the cache has.
        self._link = -1
        self._loaded = -1
        self._changes = 0
        self._reading = asyncio.Lock()
        self._writing = asyncio.Lock()

    async def start(self) -> None:
        """Listen for changes. Without the events, the cache has ``TTL`` only."""
        try:
            await self._ha.subscribe_events(self._changed, self._source.event)
            # The integration can load again with other notes and no event of its own.
            for event in SERVICE_EVENTS:
                await self._ha.subscribe_events(self._service, event)
        except (HAError, TimeoutError) as err:
            _LOG.warning("no events for changed notes: %s", err)

    def _service(self, event: Event) -> None:
        if event["data"].get("domain") == self._source.domain:
            self._changed()

    def _changed(self, _event: Event | None = None) -> None:
        self._changes += 1

    @property
    def available(self) -> bool:
        return self._source.available()

    def _unchanged(self) -> bool:
        """No event and no new connection came since the start of the last load."""
        return self._link == self._ha.link and self._loaded == self._changes

    def _fresh(self) -> bool:
        return self._clock() < self._next and self._unchanged()

    async def read(self) -> tuple[Notes, bool]:
        """All notes, and true when they are not old. With no source: no notes."""
        if not self.available:
            # When the integration comes back, its notes can be others.
            self._changed()
            return Notes(), True
        async with self._reading:
            # A change during the load needs one more. With a change in that one too,
            # the caller gets the notes with a warning.
            for _ in range(2):
                if self._ha.connected and not self._fresh():
                    await self._load()
            good = self._good and self._ha.connected and self._unchanged()
            return self._notes, good

    async def _load(self) -> None:
        self._link, self._loaded = self._ha.link, self._changes
        try:
            async with asyncio.timeout(READ_TIMEOUT):
                self._notes = await self._source.read()
        except (HAError, TimeoutError) as err:
            _LOG.warning("cannot read the notes of HA: %s", err)
            self._good = False
            self._next = self._clock() + RETRY
            return
        self._good = True
        self._next = self._clock() + TTL

    async def now(self, target: str) -> str:
        """The text that HA has now. Raise ``HAError``."""
        if not self.available:
            raise ToolUnavailableError(NO_SOURCE)
        return await self._source.get(target)

    async def change(
        self,
        target: str,
        text: str,
        seen: str,
        key: str,
        check: Callable[[], Awaitable[object]],
    ) -> str | None:
        """Write the note when HA still has the text of the version ``seen``. Return
        the HA context ID. Raise ``StoreError`` and ``HAError``.

        ``check`` raises when the writer may not write any more, or when ``target`` is
        not the thing with ``key`` any more. It runs after each wait. When it has to
        wait itself, it must look at the text again."""
        async with self._writing:
            await check()
            check_seen(await self.now(target), seen, key)
            await check()
            # Nothing waits from here to the hand-over to HA.
            try:
                return await self._source.set(target, text)
            finally:
                self._changed()


def check_seen(now: str, seen: str, key: str) -> None:
    """Raise ``conflict`` with the text of now when ``seen`` is another version. The
    message has no version: the ID can belong to another thing now, so the writer must
    read that too."""
    if note_version(key, now) == seen:
        return
    if not now:
        text = "It has no note now."
    elif len(now) > CONFLICT_CHARS:
        text = f"The note has {len(now)} characters now: {now[:CONFLICT_CHARS]}…"
    else:
        text = f"The note is now: {now}"
    msg = (
        "the note changed after you read it, or the ID belongs to another thing now. "
        f"Read the thing and its note again. {text}"
    )
    raise StoreError("conflict", msg)


class SetNoteArgs(Args):
    """The arguments of ``notes.set``. An empty text deletes the note."""

    target: str = Field(min_length=1, max_length=255)
    text: str = Field(max_length=MAX_NOTE)
    seen: str = Field(pattern=r"^[0-9a-f]{12}$")


def _known(env: ToolEnv, registry: RegistrySnapshot, target: str) -> bool:
    """HA has the thing, and it is not disabled."""
    if kind_of(target) == "device":
        device = registry.devices.get(target)
        return device is not None and not device.disabled
    if env.states.get(target) is not None:
        return True
    entry = registry.entities.get(target)
    return entry is not None and not entry.disabled


class SetNote(Tool):
    """Write or delete the note of an entity or a device."""

    name = "notes.set"
    group = "notes"
    description = (
        "Write the note of a Home Assistant entity or device. Give the "
        "note_version of the text that you read."
    )
    args_model = SetNoteArgs
    changes_ha = True
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SetNoteArgs
    ) -> Prepared:
        if env.notes is None:
            raise ToolUnavailableError(NO_SOURCE)
        registry = sure_registry(env.registry, args.target)
        if not _known(env, registry, args.target):
            raise StoreError("not_found", "HA has no entity or device with this ID")
        key = registry_key(registry, args.target)
        now = await env.notes.now(args.target)
        check_seen(now, args.seen, key or args.target)
        text = args.text.strip()
        # With the key in the request, a new check that finds another thing at this ID
        # ends the call.
        return Prepared(
            {"target": args.target, "text": text, "registry_id": key},
            (args.target, text, args.seen, key or args.target),
            previous={"note": now},
            previous_note="the note before the change",
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        if env.notes is None or env.check is None:
            raise ToolUnavailableError(NO_SOURCE)
        target, text, seen, key = prepared.payload
        context_id = await env.notes.change(target, text, seen, key, env.check)
        return {"context_id": context_id, "note_version": note_version(key, text)}


NOTE_TOOLS: tuple[Tool, ...] = (SetNote(),)
