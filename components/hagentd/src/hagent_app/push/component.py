"""The push component and its routes (TASK-267.4, ``docs/api.md``).

A device belongs to the login session of the request. So Web Push needs the
login: with the login off, the app makes no key and takes no device.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.common.device_name import device_name
from hagent_app.common.people import Person, person_of
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.login.component import session_of
from hagent_app.push import devices
from hagent_app.push.devices import Device, is_handheld
from hagent_app.push.keys import KeyFormatError, check_device_keys, load_or_create_key
from hagent_app.push.service import PushNotice, PushService, Reached
from hagent_app.push.transport import (
    EndpointError,
    HttpTransport,
    Transport,
    check_endpoint,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.login.sessions import Sessions

_LOG = logging.getLogger(__name__)
_DEVICE = "/api/push/devices/{device_id:[a-f0-9]{32}}"
_HEADERS = {"Cache-Control": "no-store"}
_MAX_KEY = 200
TEST_NOTICE = PushNotice("Test notice", "hagent can reach this device.", "hagent_test")


class PushComponent:
    """List it after ``login`` and before ``pins`` in the components."""

    name = "push"

    def __init__(
        self,
        sessions: Callable[[], Sessions | None],
        transport: Transport | None = None,
    ) -> None:
        self._sessions = sessions
        self._transport = transport or HttpTransport()
        self._ctx: AppContext | None = None
        # ``None`` when the login is off.
        self.service: PushService | None = None

    async def start(self, ctx: AppContext) -> None:
        """Load the key when the login is on."""
        self._ctx = ctx
        if self._sessions() is None:
            return
        key = await asyncio.to_thread(load_or_create_key, ctx.config.data_dir)
        dropped = await ctx.db.run(lambda c: devices.delete_other_keys(c, key.public))
        if dropped:
            _LOG.warning(
                "the Web Push key is new: %d devices must turn the notices on again",
                dropped,
            )
        self.service = PushService(ctx.db, key, self._live, self._transport)

    async def stop(self) -> None:
        """Take no more requests."""
        self.service = None
        self._ctx = None

    def _live(self, session: str) -> Person | None:
        sessions = self._sessions()
        return None if sessions is None else sessions.person(session)

    def secret_values(self) -> list[str]:
        """The private key, for the redaction."""
        return [] if self.service is None else [self.service.key.secret]

    # ------------------------------------------------------------ the pins

    async def people(self) -> dict[str, str]:
        """The name of each person with a device, by ID (``DevicePush``)."""
        return {} if self.service is None else await self.service.people()

    async def send(
        self,
        notice: PushNotice,
        *,
        handhelds: Collection[str],
        computers: Collection[str],
    ) -> Reached:
        """See ``PushService.send`` (``DevicePush``)."""
        if self.service is None:
            return Reached()
        return await self.service.send(notice, handhelds=handhelds, computers=computers)

    # ------------------------------------------------------------ routes

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get("/api/push", self._show),
            web.put("/api/push/device", self._turn_on),
            web.delete(_DEVICE, self._turn_off),
            web.post(f"{_DEVICE}/test", self._test),
        ]

    def _on(self, request: web.Request) -> tuple[AppContext, PushService, Person, str]:
        """The parts of a request with a session. Raise ``ApiError``."""
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the app is starting or stopping")
        person, session = person_of(request), session_of(request)
        if self.service is None or person is None or session is None:
            raise ApiError(409, "login_off", "Web Push needs the login with HA")
        return self._ctx, self.service, person, session

    async def _show(self, request: web.Request) -> web.Response:
        """``GET api/push``: the devices of the person."""
        if self._ctx is not None and self.service is None:
            return json_response(
                {"available": False, "public_key": None, "devices": []},
                headers=_HEADERS,
            )
        _ctx, service, person, session = self._on(request)
        return json_response(
            {
                "available": True,
                "public_key": service.key.public,
                "devices": [
                    _device_json(d, session)
                    for d, owner in await service.devices()
                    if owner.id == person.id
                ],
            },
            headers=_HEADERS,
        )

    async def _turn_on(self, request: web.Request) -> web.Response:
        """``PUT api/push/device``: the subscription of this browser."""
        ctx, service, person, session = self._on(request)
        endpoint, p256dh, auth = _subscription(await read_json(request))
        agent = request.headers.get("User-Agent", "")
        name = device_name(agent)
        now = datetime.now(UTC).isoformat()
        try:
            await ctx.db.run(
                lambda c: devices.save(
                    c,
                    session=session,
                    endpoint=endpoint,
                    p256dh=p256dh,
                    auth=auth,
                    vapid_key=service.key.public,
                    name=name,
                    handheld=is_handheld(agent),
                    now=now,
                )
            )
        except sqlite3.IntegrityError:
            # The session ended during the request.
            raise ApiError(401, "login_required", "sign in to hagent") from None
        _LOG.info("the HA user %s turned the notices on: %s", person.id, name)
        return await self._show(request)

    async def _own(self, request: web.Request) -> tuple[Device, PushService]:
        """The device of the path, if it belongs to the person."""
        _ctx, service, person, _session = self._on(request)
        wanted = request.match_info["device_id"]
        for device, owner in await service.devices():
            if device.id == wanted and owner.id == person.id:
                return device, service
        raise ApiError(404, "device_not_found", "you have no device with this ID")

    async def _turn_off(self, request: web.Request) -> web.Response:
        """``DELETE api/push/devices/{id}``."""
        device, _service = await self._own(request)
        ctx, *_ = self._on(request)
        await ctx.db.run(lambda c: devices.delete(c, device))
        return await self._show(request)

    async def _test(self, request: web.Request) -> web.Response:
        """``POST api/push/devices/{id}/test``: wait for the push service."""
        device, service = await self._own(request)
        result = await service.send_to(device, TEST_NOTICE)
        return json_response({"result": result}, headers=_HEADERS)


def _device_json(device: Device, session: str) -> dict[str, Any]:
    own = device.session == session
    return {
        "id": device.id,
        "name": device.name,
        "created_at": device.created_at,
        "this_browser": own,
        # The page compares it with the subscription of the browser.
        "endpoint_sha256": (
            hashlib.sha256(device.endpoint.encode()).hexdigest() if own else None
        ),
    }


def _subscription(body: Any) -> tuple[str, str, str]:
    """The endpoint and the keys of the body. Raise ``ApiError`` 400."""
    keys = body.get("keys") if isinstance(body, dict) else None
    if not isinstance(keys, dict):
        raise ApiError(400, "invalid_body", "the body needs endpoint and keys")
    values = (body.get("endpoint"), keys.get("p256dh"), keys.get("auth"))
    endpoint, p256dh, auth = values
    if (
        not isinstance(endpoint, str)
        or not isinstance(p256dh, str)
        or not isinstance(auth, str)
        or len(p256dh) > _MAX_KEY
        or len(auth) > _MAX_KEY
    ):
        raise ApiError(400, "invalid_body", "endpoint, p256dh and auth must be texts")
    try:
        check_endpoint(endpoint)
        check_device_keys(p256dh, auth)
    except (EndpointError, KeyFormatError) as err:
        raise ApiError(400, "invalid_subscription", str(err)) from None
    return endpoint, p256dh, auth
