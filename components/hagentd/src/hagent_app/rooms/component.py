"""The rooms component: it binds ``RoomService`` at start (TASK-268.2)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.rooms.service import RoomService

if TYPE_CHECKING:
    import asyncio

    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents
    from hagent_app.router import RouterComponent


class RoomsComponent:
    """Owns ``RoomService``. List it after the router: its start hands the
    mentions of the last run to the router."""

    name = "rooms"

    def __init__(
        self, router: RouterComponent, events: ChangeEvents, lock: asyncio.Lock
    ) -> None:
        self._router = router
        self.service = RoomService(events, lock)

    async def start(self, ctx: AppContext) -> None:
        await self.service.start(ctx.db, self._router.submit)

    async def stop(self) -> None:
        await self.service.stop()
