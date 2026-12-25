"""The notice of a new pin or message (TASK-158, TASK-267.4).

``PinNotifier`` is the interface. ``NoticeSender`` sends the notice: the agent
name and the title. The title is model text. The operator accepts that: the
title tells the operator what the agent needs. The notice has no action
buttons.

A notice has two paths:

- **Web Push** (``push/``): each device whose person turned the notices on.
- **HA**: the targets of the setting ``pin_notify``. ``users`` are HA user IDs:
  the notice goes to their phones through the person chain
  (``pins/phones.py``). ``services`` are notify services
  (``notify.<service>``): the notice goes to each one directly.

**The rule.** One message gives one notice on a device:

1. A normal notice goes to each Web Push device. A user of ``users`` also gets
   it on the phone through HA, but not when a phone or tablet of the user took
   the Web Push notice (``Device.handheld``). A computer is another device, so it
   does not replace the phone.
2. A critical notice goes through HA for the people of ``users``, because Web
   Push cannot pass the silent mode of a phone. At the same time it goes through
   Web Push to their computers and to each device of the other people. A phone or
   tablet of a user gets it through Web Push only when HA reached no phone of
   the user.
3. ``services`` get the normal notice. A service that is a phone in HA is left
   out when the person got the notice on a phone by rule 1 or 2.

**Named people (TASK-267.5).** A message can name its receivers
(``PinNotice.to``). The rule then sees only these people. The names only make the
receivers fewer: a named person who is not in ``users`` gets nothing through HA.
``services`` get nothing, because a service is not a person. The notice never goes
to the others when it reaches none of the named people.

The app cannot see that a phone in HA and a browser are one device, so it takes
each phone or tablet of a person as the phone in HA. An iPad can name itself a
Mac. It then counts as a computer, and it can get a second notice through HA.

A send never raises: a failure goes to the log and into the result.

``PinsComponent`` replaces each secret value in the title before it builds
the notice. It also applies the runaway guard: at most ``MAX_NOTICES``
notices for each agent in one hour (``pins/component.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from hagent_app.common.people import Person
from hagent_app.ha.client import HAError
from hagent_app.pins.phones import SERVICE_PREFIX, PhoneMessage
from hagent_app.push.service import PushNotice, Reached

if TYPE_CHECKING:
    from hagent_app.ha import HAClient
    from hagent_app.pins.phones import Phones

_LOG = logging.getLogger(__name__)
TAG_PREFIX = "hagent_pin_"
# The tag of a notice of a machine message with no pin (TASK-210.16).
MESSAGE_TAG_PREFIX = "hagent_msg_"
# The keys of a critical notice of the HA Companion app: it passes Do Not
# Disturb (design-machine section 5.7.5). iOS reads ``push``, Android the
# other keys.
CRITICAL_DATA: dict[str, object] = {
    "push": {"interruption-level": "critical"},
    "ttl": 0,
    "priority": "high",
    "channel": "alarm_stream",
}
# The most characters of the title in a notification.
NOTICE_TITLE_CHARS = 120


@dataclass(frozen=True, slots=True)
class PinNotice:
    """One new pin."""

    agent_id: str
    agent_name: str
    pin_id: str
    title: str
    # The chat message that a tap opens, with no prefix. With no pin
    # (TASK-210.16), ``pin_id`` is empty and the tag is
    # ``hagent_msg_<message ID>``.
    message_id: str | None = None
    # A critical notice goes to the phones with ``CRITICAL_DATA``. The
    # ``services`` targets get the normal notice.
    critical: bool = False
    # The only people who get the notice. ``None``: everyone.
    to: tuple[Person, ...] | None = None

    @property
    def tag(self) -> str:
        if self.pin_id:
            return TAG_PREFIX + self.pin_id
        return MESSAGE_TAG_PREFIX + (self.message_id or "")


@dataclass(frozen=True, slots=True)
class PinTargets:
    """The targets of the pin notices (setting ``pin_notify``)."""

    users: tuple[str, ...] = ()
    services: tuple[str, ...] = ()

    def only(self, to: Collection[Person] | None) -> PinTargets:
        """The targets of a notice for ``to``. ``None``: all targets."""
        if to is None:
            return self
        named = {p.id for p in to}
        return PinTargets(users=tuple(u for u in self.users if u in named))


def only_people(
    names: Mapping[str, str], to: Collection[Person] | None
) -> dict[str, str]:
    """The people of ``names`` (name by ID) that are in ``to``. ``None``: all."""
    if to is None:
        return dict(names)
    named = {p.id for p in to}
    return {ident: name for ident, name in names.items() if ident in named}


@dataclass(frozen=True, slots=True)
class Receiver:
    """One person or notify service of a notice. ``ok`` is false when no path
    took the notice. ``via`` holds each path that took it, or with ``ok`` false
    each path that the app tried. It is empty for a named person with no path."""

    kind: Literal["person", "service"]
    id: str
    name: str
    via: tuple[Literal["push", "ha"], ...]
    ok: bool


class PinNotifier(Protocol):
    """Tells the people about a new pin."""

    async def pin_added(self, notice: PinNotice) -> Sequence[Receiver] | None:
        """Send the notice. Return its receivers. Never raise."""
        ...


class DevicePush(Protocol):
    """The Web Push path (``PushComponent``)."""

    async def people(self) -> dict[str, str]:
        """The name of each person with a device, by ID."""
        ...

    async def send(
        self,
        notice: PushNotice,
        *,
        handhelds: Collection[str],
        computers: Collection[str],
    ) -> Reached:
        """Send to the phones and tablets of the users in ``handhelds``, and to
        the computers of the users in ``computers``."""
        ...


def notice_text(notice: PinNotice) -> tuple[str, str]:
    """What the agent did, and the title of the message."""
    title = " ".join(notice.title.split())[:NOTICE_TITLE_CHARS]
    if not notice.pin_id:
        return f"{notice.agent_name} sent a message", title
    return f"{notice.agent_name} pinned a message", title


type Path = Literal["push", "ha"]


def _person(
    user: str, name: str, *, tried: dict[Path, bool], took: dict[Path, bool]
) -> Receiver:
    ok = any(took.values())
    via = tuple(path for path, used in (took if ok else tried).items() if used)
    return Receiver("person", user, name, via, ok)


class NoticeSender:
    """See the module text."""

    def __init__(
        self,
        ha: HAClient,
        targets: Callable[[], PinTargets],
        phones: Callable[[], Phones | None],
        *,
        push: DevicePush | None = None,
        name_of: Callable[[str], str] = str,
    ) -> None:
        self._ha = ha
        self._targets = targets
        self._phones = phones
        self._push = push
        self._name_of = name_of

    async def pin_added(self, notice: PinNotice) -> tuple[Receiver, ...]:
        """Send the notice by the rule of the module text."""
        targets = self._targets().only(notice.to)
        names = only_people(await self._people(), notice.to)
        named = {p.id: p.name for p in notice.to or ()}
        listed, users = set(targets.users), list(dict.fromkeys(targets.users))
        if notice.critical:
            # HA does not wait for a push service.
            pushed, (phoned, used) = await asyncio.gather(
                self._to_devices(notice, names.keys() - listed, names.keys()),
                self._to_users(notice, users),
            )
            late = await self._to_devices(notice, (names.keys() & listed) - phoned, ())
            handhelds = pushed.handhelds | late.handhelds
        else:
            pushed = await self._to_devices(notice, names.keys(), names.keys())
            handhelds = pushed.handhelds
            rest = [u for u in users if u not in handhelds]
            phoned, used = await self._to_users(notice, rest)
        found = [
            _person(
                user,
                names.get(user) or named.get(user) or self._name_of(user),
                tried={"push": user in names, "ha": user in listed},
                took={
                    "push": user in handhelds or user in pushed.computers,
                    "ha": user in phoned,
                },
            )
            for user in dict.fromkeys([*named, *names, *users])
        ]
        used |= await self._phone_services(targets.services, handhelds)
        for service in targets.services:
            if service not in used:
                sent = await self._to_service(notice, service)
                name = f"notify.{service}"
                found.append(Receiver("service", service, name, ("ha",), sent))
        return tuple(found)

    async def _people(self) -> dict[str, str]:
        if self._push is None:
            return {}
        try:
            return await self._push.people()
        except Exception:
            _LOG.exception("the notice cannot read the Web Push devices")
            return {}

    async def _to_devices(
        self, notice: PinNotice, handhelds: Collection[str], computers: Collection[str]
    ) -> Reached:
        """Web Push. See ``DevicePush.send``."""
        if self._push is None or not (handhelds or computers):
            return Reached()
        heading, text = notice_text(notice)
        message = PushNotice(
            title=text,
            body=heading,
            tag=notice.tag,
            agent_id=notice.agent_id,
            message_id=notice.message_id,
        )
        try:
            return await self._push.send(
                message, handhelds=handhelds, computers=computers
            )
        except Exception:
            _LOG.exception("the notice to the Web Push devices failed")
            return Reached()

    async def _to_service(self, notice: PinNotice, service: str) -> bool:
        heading, text = notice_text(notice)
        data = {"title": heading, "message": text, "data": {"tag": notice.tag}}
        try:
            await self._ha.call_service("notify", service, data)
        except (HAError, TimeoutError) as err:
            _LOG.warning("pin notice to notify.%s failed: %s", service, err)
            return False
        return True

    async def _to_users(
        self, notice: PinNotice, users: Sequence[str]
    ) -> tuple[set[str], set[str]]:
        """The phones in HA. Return the users that it reached and the notify
        services that it used."""
        if not users:
            return set(), set()
        phones = self._phones()
        if phones is None:
            _LOG.warning("pin notice: the phone path does not run")
            return set(), set()
        heading, text = notice_text(notice)
        message = PhoneMessage(
            tag=notice.tag,
            title=heading,
            message=text,
            data=CRITICAL_DATA if notice.critical else None,
        )
        try:
            delivery = await phones.send(message, users)
        except Exception:
            _LOG.exception("pin notice to the phones failed")
            return set(), set()
        for problem in delivery.problems:
            _LOG.warning("pin notice: %s", problem)
        return set(delivery.users), set(delivery.targets)

    async def _phone_services(
        self, services: Sequence[str], users: Collection[str]
    ) -> set[str]:
        """The phones of ``users`` among ``services``."""
        phones = self._phones()
        if (
            phones is None
            or not users
            or not any(s.startswith(SERVICE_PREFIX) for s in services)
        ):
            return set()
        try:
            return set((await phones.resolve(sorted(users))).targets)
        except Exception:
            # HA is down, so its notices fail too.
            _LOG.warning("pin notice: cannot read the phones of the people")
            return set()
