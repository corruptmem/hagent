"""The management routes of the maintenance mode (TASK-288, docs/api.md
"Maintenance mode")."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable

from aiohttp import web

from hagent_app import json_text
from hagent_app.common.people import person_of
from hagent_app.http.errors import json_response, read_json
from hagent_app.machine.traffic_text import forms, scrub
from hagent_app.maintenance.service import Maintenance


class MaintenanceApi:
    """``/api/maintenance...``. Each answer is the state after the call."""

    def __init__(
        self, maintenance: Maintenance, secrets: Callable[[], Iterable[str]] = list
    ) -> None:
        self._maintenance = maintenance
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        base = "/api/maintenance"
        return [
            web.get(base, self._get),
            web.post(base, self._start),
            web.post(f"{base}/cancel", self._cancel),
            web.post(f"{base}/end", self._end),
        ]

    async def _view(self, status: int = 200) -> web.Response:
        # A note comes from an agent: no secret that the app knows is in it.
        found = await self._maintenance.view()
        secrets = list(self._secrets())
        text = await asyncio.to_thread(
            lambda: scrub(json_text.dumps(found), forms(secrets))
        )
        return json_response(text=text, status=status)

    async def _get(self, _: web.Request) -> web.Response:
        return await self._view()

    async def _start(self, request: web.Request) -> web.Response:
        await self._maintenance.plan(
            await read_json(request), person=person_of(request)
        )
        return await self._view(201)

    async def _cancel(self, _: web.Request) -> web.Response:
        await self._maintenance.cancel()
        return await self._view()

    async def _end(self, _: web.Request) -> web.Response:
        await self._maintenance.end()
        return await self._view()
