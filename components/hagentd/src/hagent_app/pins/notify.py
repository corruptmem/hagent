"""The notice of a new pin (TASK-158).

``PinNotifier`` is the interface. ``HaPinNotifier`` sends one HA
notification for each new pin: the agent name and the title of the pin.
The title is model text. The operator accepts that for pins: a pin is a
request of the agent to the operator, and the title tells the operator
what the agent needs. The notification has no action buttons.

The targets come from the setting ``pin_notify``:

- ``users``: HA user IDs. The notice goes to their phones through the
  person chain of the phone path (``pins/phones.py``, ``MobileAppPhones``).
- ``services``: notify services of HA (``notify.<service>``). The notice
  goes to each one directly.

A send never raises: a failure goes to the log.

``PinsComponent`` replaces each secret value in the title before it builds
the notice. It also applies the runaway guard: at most ``MAX_NOTICES``
notices for each agent in one hour (``pins/component.py``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from hagent_app.ha.client import HAError
from hagent_app.pins.phones import PhoneMessage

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
    # A notice of a machine message with no pin (TASK-210.16): the tag is
    # ``hagent_msg_<message ID>`` and ``pin_id`` is empty.
    message_id: str | None = None
    # A critical notice goes to the phones with ``CRITICAL_DATA``. The
    # ``services`` targets get the normal notice.
    critical: bool = False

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


class PinNotifier(Protocol):
    """Tells the operator about a new pin."""

    async def pin_added(self, notice: PinNotice) -> None:
        """Send the notice. Never raise."""
        ...


def notice_text(notice: PinNotice) -> tuple[str, str]:
    """The title and the message of the notification."""
    title = " ".join(notice.title.split())[:NOTICE_TITLE_CHARS]
    if not notice.pin_id:
        return f"{notice.agent_name} sent a message", title
    return f"{notice.agent_name} pinned a message", title


class HaPinNotifier:
    """See the module text."""

    def __init__(
        self,
        ha: HAClient,
        targets: Callable[[], PinTargets],
        phones: Callable[[], Phones | None],
    ) -> None:
        self._ha = ha
        self._targets = targets
        self._phones = phones

    async def pin_added(self, notice: PinNotice) -> None:
        """Send the notice to each target of ``pin_notify``."""
        targets = self._targets()
        heading, text = notice_text(notice)
        tag = notice.tag
        if targets.users:
            await self._to_users(notice, heading, text, tag, targets.users)
        for service in targets.services:
            try:
                await self._ha.call_service(
                    "notify",
                    service,
                    {"title": heading, "message": text, "data": {"tag": tag}},
                )
            except (HAError, TimeoutError) as err:
                _LOG.warning("pin notice to notify.%s failed: %s", service, err)

    async def _to_users(
        self,
        notice: PinNotice,
        heading: str,
        text: str,
        tag: str,
        users: Sequence[str],
    ) -> None:
        phones = self._phones()
        if phones is None:
            _LOG.warning("pin notice: the phone path does not run")
            return
        message = PhoneMessage(
            tag=tag,
            title=heading,
            message=text,
            data=CRITICAL_DATA if notice.critical else None,
        )
        try:
            delivery = await phones.send(message, users)
        except Exception:
            _LOG.exception("pin notice to the phones failed")
            return
        for problem in delivery.problems:
            _LOG.warning("pin notice: %s", problem)
