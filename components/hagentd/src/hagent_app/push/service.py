"""The send of a notice to the devices of people.

- Only a device of a live session gets a notice. The app asks the sessions
  again before each request, so a sign-out has effect at once.
- The push service answers 404 or 410 for a subscription that ended: the app
  deletes the device.
- A fault of the push service or no answer gives one more try. ``Topic`` then
  replaces the first notice, if the push service has it.
- A send never raises. The log holds the ID of the device, not its endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from hagent_app.common.people import Person
from hagent_app.push import devices
from hagent_app.push.devices import Device
from hagent_app.push.keys import VapidKey, encrypt
from hagent_app.push.transport import (
    EndpointError,
    Transport,
    UnreachableError,
    check_endpoint,
)

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
# The push service keeps a notice this long for a phone that is off.
TTL_SECONDS: Final = 86_400
RETRY_SECONDS: Final = 1.0
_ATTEMPTS = 2
_GONE = frozenset({404, 410})
_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,32}")

# ``sent``: the push service took the notice. ``gone``: the subscription ended.
type Result = Literal["sent", "gone", "refused", "unreachable"]


@dataclass(frozen=True, slots=True)
class PushNotice:
    """The content of a notice. It shows on a lock screen, so it has only the
    title of the message and a short text. ``agent_id`` and ``message_id`` tell
    the app in the browser what a tap opens."""

    title: str
    body: str
    tag: str
    agent_id: str | None = None
    message_id: str | None = None

    def payload(self) -> bytes:
        found = {
            "title": self.title,
            "body": self.body,
            "tag": self.tag,
            "agent": self.agent_id,
            "message": self.message_id,
        }
        return json.dumps(found, ensure_ascii=False).encode("utf-8", "replace")

    @property
    def topic(self) -> str | None:
        """The name under which a push service replaces an older notice."""
        name = self.tag.rpartition("_")[2]
        return name if _TOPIC.fullmatch(name) else None


@dataclass(frozen=True, slots=True)
class Reached:
    """The users with a phone or tablet that took the notice, and the users with
    a computer that took it. The push service took it: this does not prove that
    the device showed it."""

    handhelds: frozenset[str] = frozenset()
    computers: frozenset[str] = frozenset()

    @property
    def users(self) -> frozenset[str]:
        return self.handhelds | self.computers


class PushService:
    """``live`` gives the person of a session that did not end."""

    def __init__(
        self,
        db: Database,
        key: VapidKey,
        live: Callable[[str], Person | None],
        transport: Transport,
    ) -> None:
        self._db = db
        self.key = key
        self._live = live
        self.transport = transport
        self.retry_seconds = RETRY_SECONDS

    async def devices(self) -> list[tuple[Device, Person]]:
        """Each device of a live session, with its person."""
        found = await self._db.run(devices.read)
        return [(d, p) for d in found if (p := self._live(d.session)) is not None]

    async def people(self) -> dict[str, str]:
        """The name of each person with a device, by ID."""
        return {p.id: p.name for _device, p in await self.devices()}

    async def send(
        self,
        notice: PushNotice,
        *,
        handhelds: Collection[str],
        computers: Collection[str],
    ) -> Reached:
        """Send to the phones and tablets of the users in ``handhelds``, and to
        the computers of the users in ``computers``."""
        targets = [
            (d, p)
            for d, p in await self.devices()
            if p.id in (handhelds if d.handheld else computers)
        ]
        results = await asyncio.gather(*(self.send_to(d, notice) for d, _ in targets))
        took = [t for t, r in zip(targets, results, strict=True) if r == "sent"]
        return Reached(
            frozenset(p.id for d, p in took if d.handheld),
            frozenset(p.id for d, p in took if not d.handheld),
        )

    async def send_to(self, device: Device, notice: PushNotice) -> Result:
        """Send to one device. Never raise."""
        try:
            result = await self._send_to(device, notice)
            if result == "gone":
                await self._db.run(lambda c: devices.delete(c, device))
        except EndpointError:
            result = "refused"
        except Exception:
            # No traceback: its text can hold a part of the endpoint.
            _LOG.error("push device %s: the send failed", device.id)
            return "refused"
        if result != "sent":
            _LOG.warning("push device %s (%s): %s", device.id, device.name, result)
        return result

    async def _send_to(self, device: Device, notice: PushNotice) -> Result:
        origin = check_endpoint(device.endpoint)
        body = encrypt(notice.payload(), device.p256dh, device.auth)
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Encoding": "aes128gcm",
            "TTL": str(TTL_SECONDS),
            "Urgency": "high",
        }
        if notice.topic is not None:
            headers["Topic"] = notice.topic
        result: Result = "unreachable"
        for attempt in range(_ATTEMPTS):
            if attempt:
                await asyncio.sleep(self.retry_seconds)
            if self._live(device.session) is None:
                return "gone"
            headers["Authorization"] = self.key.authorization(origin)
            try:
                status = await self.transport.post(device.endpoint, headers, body)
            except UnreachableError as err:
                _LOG.info("push device %s: no answer (%s)", device.id, err)
                continue
            result = _result(status)
            if result != "sent":
                _LOG.info("push device %s: HTTP %d", device.id, status)
            if result != "unreachable":
                break
        return result


def _result(status: int) -> Result:
    if 200 <= status < 300:  # noqa: PLR2004 - the HTTP success codes
        return "sent"
    if status in _GONE:
        return "gone"
    # A second try gets the same answer, but not for a fault of the service.
    return "unreachable" if status >= 500 else "refused"  # noqa: PLR2004
