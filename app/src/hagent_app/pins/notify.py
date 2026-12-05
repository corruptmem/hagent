"""The notice of a new pin (TASK-158).

``PinNotifier`` is the interface. ``HaPinNotifier`` sends one HA
notification for each new pin: the agent name and the title of the pin.
The title is model text. The operator accepts that for pins: a pin is a
request of the agent to the operator, and the title tells the operator
what the agent needs. The notification has no action buttons.

The targets come from the setting ``pin_notify``:

- ``users``: HA user IDs. The notice goes to their phones through the
  person chain of the phone notifier (``approvals/notifier.py``,
  ``MobileAppNotifier``). The app uses that path for now. When TASK-159
  removes the approvals area, the path moves here and this interface
  stays.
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

from hagent_app.approvals.notifier import ApprovalMessage
from hagent_app.ha.client import HAError

if TYPE_CHECKING:
    from hagent_app.approvals.notifier import Notifier
    from hagent_app.ha import HAClient

_LOG = logging.getLogger(__name__)
TAG_PREFIX = "hagent_pin_"
# The most characters of the title in a notification.
NOTICE_TITLE_CHARS = 120


@dataclass(frozen=True, slots=True)
class PinNotice:
    """One new pin."""

    agent_id: str
    agent_name: str
    pin_id: str
    title: str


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
    return f"{notice.agent_name} pinned a message", title


class HaPinNotifier:
    """See the module text."""

    def __init__(
        self,
        ha: HAClient,
        targets: Callable[[], PinTargets],
        phones: Callable[[], Notifier | None],
    ) -> None:
        self._ha = ha
        self._targets = targets
        self._phones = phones

    async def pin_added(self, notice: PinNotice) -> None:
        """Send the notice to each target of ``pin_notify``."""
        targets = self._targets()
        heading, text = notice_text(notice)
        tag = TAG_PREFIX + notice.pin_id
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
            _LOG.warning("pin notice: the phone notifier does not run")
            return
        message = ApprovalMessage(
            request_id=notice.pin_id,
            tag=tag,
            title=heading,
            message=text,
            accept_action="",
            reject_action="",
            buttons=False,
        )
        try:
            delivery = await phones.send(message, users)
        except Exception:
            _LOG.exception("pin notice to the phones failed")
            return
        for problem in delivery.problems:
            _LOG.warning("pin notice: %s", problem)
