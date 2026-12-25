"""The phone path of the notices of the app (TASK-158, TASK-159).

The app sends a notice to the phones of an HA user through the legacy
notify services of the HA Companion app. Before TASK-159 the approvals area
held this path; the pin notices (``pins/notify.py``) use it now.

Terms:

- **Registration**: one mobile_app config entry. The HA Companion app
  creates it when a person signs in on a phone. HA adds one device for it to
  the device registry.
- **Notify target**: a legacy notify service ``notify.mobile_app_<slug>``.
  HA derives ``<slug>`` from the device name of the registration.

The app cannot read the registration data (the HA user ID and the webhook
ID) over the WebSocket API. ``MobileAppPhones`` therefore resolves a user
through the person chain: each ``person`` entity whose ``user_id``
attribute is the user, then each of its ``device_trackers`` that the
mobile_app integration owns, then the device of that tracker.

For each target, the path checks two things. If one fails, it does not
send to that target, and it records the reason:

- The service exists in HA.
- Exactly one mobile_app device has the slug of the service. The legacy
  service keys its targets by device name, so two devices with the same
  name route to one of them, and HA reports no error (TASK-4, TASK-138).

A notice has no action buttons. Limit: the user can link any device
tracker to a person, so a notice can reach a phone of another person.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from slugify import slugify

from hagent_app.common.people import clean_name
from hagent_app.ha import HAClient, StateCache
from hagent_app.ha.client import HAError

_LOG = logging.getLogger(__name__)

MOBILE_APP = "mobile_app"
SERVICE_PREFIX = "mobile_app_"


@dataclass(frozen=True, slots=True)
class PhoneMessage:
    """One notice. ``tag`` lets the phone replace an older notice."""

    tag: str
    title: str
    message: str
    # More keys of the ``data`` field of the notify call, for example the
    # critical keys of a machine notice (TASK-210.16).
    data: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Delivery:
    """The result of a send: the targets that HA accepted, and the problems."""

    targets: tuple[str, ...]
    problems: tuple[str, ...]
    # The users with at least one target of ``targets``.
    users: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Resolved(Delivery):
    """The targets before a send, also for each user."""

    services_of: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


class Phones(Protocol):
    """Send a notice to the phones of HA users."""

    async def send(self, message: PhoneMessage, users: Sequence[str]) -> Delivery:
        """Send ``message`` to the phones of ``users``."""
        ...

    async def resolve(self, users: Sequence[str]) -> Delivery:
        """The notify targets of ``users``. Send nothing."""
        ...


def person_name(states: StateCache, user_id: str) -> str:
    """The name of the ``person`` entity of an HA user, else the ID."""
    for state in states:
        if (
            state.entity_id.startswith("person.")
            and state.attributes.get("user_id") == user_id
        ):
            return clean_name(state.attributes.get("friendly_name"), user_id)
    return user_id


def ha_slug(name: str) -> str:
    """The slug that HA Core makes from a device name (``util.slugify``)."""
    slug = slugify(name, separator="_")
    return slug or "unknown"


class MobileAppPhones:
    """The phone path. See the module text for the resolution rules."""

    def __init__(self, ha: HAClient, states: StateCache) -> None:
        self._ha = ha
        self._states = states

    async def resolve(self, users: Sequence[str]) -> Resolved:
        """The notify targets of the users, with the reasons for gaps."""
        entities = await self._ha.command({"type": "config/entity_registry/list"})
        devices = await self._ha.command({"type": "config/device_registry/list"})
        services = await self._ha.command({"type": "get_services"})
        notify = (services or {}).get("notify") or {}
        mobile = {
            d["id"]: d
            for d in devices or []
            if isinstance(d, Mapping) and _is_mobile_app(d) and d.get("id")
        }
        # The registry ``name`` is the device name of the registration.
        # ``name_by_user`` does not change the service name.
        by_slug: dict[str, list[Mapping[str, Any]]] = {}
        for d in mobile.values():
            if d.get("name"):
                by_slug.setdefault(ha_slug(str(d["name"])), []).append(d)
        trackers = {
            e["entity_id"]: e
            for e in entities or []
            if isinstance(e, Mapping)
            and e.get("platform") == MOBILE_APP
            and isinstance(e.get("entity_id"), str)
        }

        targets: list[str] = []
        problems: list[str] = []
        services_of: dict[str, tuple[str, ...]] = {}

        def check(user_id: str, service: str) -> bool:
            slug = service.removeprefix(SERVICE_PREFIX)
            same = by_slug.get(slug, [])
            if len(same) > 1:
                problems.append(
                    f"user {user_id}: notify.{service} matches {len(same)} "
                    f"mobile_app devices, not exactly 1: {_devices(same)}. "
                    "Remove the stale Mobile App entry in HA, or rename one "
                    "phone in the Companion app"
                )
                return False
            if not same:
                problems.append(
                    f"user {user_id}: notify.{service} matches 0 "
                    "mobile_app devices, not exactly 1"
                )
                return False
            if service not in notify:
                problems.append(f"user {user_id}: notify.{service} does not exist")
                return False
            return True

        for user_id in users:
            found: list[str] = []
            for device_id in self._person_devices(user_id, trackers, problems):
                device = mobile.get(device_id)
                if device is None or not device.get("name"):
                    problems.append(
                        f"user {user_id}: tracker device is not a "
                        "mobile_app device with a name"
                    )
                    continue
                service = SERVICE_PREFIX + ha_slug(str(device["name"]))
                if check(user_id, service):
                    found.append(service)
            if not found:
                problems.append(f"user {user_id}: no notify target")
            services_of[user_id] = tuple(found)
            targets.extend(s for s in found if s not in targets)
        return Resolved(
            tuple(targets),
            tuple(problems),
            frozenset(u for u, found in services_of.items() if found),
            services_of,
        )

    def _person_devices(
        self,
        user_id: str,
        trackers: Mapping[str, Mapping[str, Any]],
        problems: list[str],
    ) -> list[str]:
        device_ids: list[str] = []
        persons = [
            s
            for s in self._states
            if s.entity_id.startswith("person.")
            and s.attributes.get("user_id") == user_id
        ]
        if not persons:
            problems.append(f"user {user_id}: no person entity links this user")
        for person in persons:
            linked = person.attributes.get("device_trackers") or []
            for tracker_id in linked if isinstance(linked, list) else []:
                entry = trackers.get(tracker_id)
                if entry is None:
                    continue  # Not a mobile_app tracker.
                device_id = entry.get("device_id")
                if isinstance(device_id, str) and device_id not in device_ids:
                    device_ids.append(device_id)
        return device_ids

    async def send(self, message: PhoneMessage, users: Sequence[str]) -> Delivery:
        """Resolve the targets and send. Return the targets that HA accepted."""
        try:
            resolved = await self.resolve(users)
        except (HAError, TimeoutError) as err:
            return Delivery((), (f"cannot read the HA registries: {err}",))
        sent: list[str] = []
        problems = list(resolved.problems)
        for service in resolved.targets:
            try:
                await self._ha.call_service(
                    "notify",
                    service,
                    {
                        "title": message.title,
                        "message": message.message,
                        "data": {**(message.data or {}), "tag": message.tag},
                    },
                )
            except (HAError, TimeoutError) as err:
                problems.append(f"notify.{service} failed: {err}")
                continue
            sent.append(service)
        reached = frozenset(
            u for u, found in resolved.services_of.items() if set(found) & set(sent)
        )
        return Delivery(tuple(sent), tuple(problems), reached)


def _devices(devices: Sequence[Mapping[str, Any]]) -> str:
    """The devices of one slug, for the problem text: name, model and ID."""
    parts = []
    for d in devices:
        model = d.get("model")
        about = f"model {model}, " if model else ""
        parts.append(f'"{d.get("name")}" ({about}device {d.get("id")})')
    return ", ".join(parts)


def _is_mobile_app(device: Mapping[str, Any]) -> bool:
    for ident in device.get("identifiers") or []:
        if isinstance(ident, list | tuple) and ident and ident[0] == MOBILE_APP:
            return True
    return False
