"""The service of the rooms: posts, wakes and change events (TASK-268.2).

A post has two steps:

1. One transaction writes the message and its mentions (``store.post``). An
   accepted mention is ``pending`` and has the ID of its invocation.
2. The router gets an invocation with this ID for each mention.

When the app stops between the steps, the next start does step 2. The ID is the
same, so an agent never gets a mention two times.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Coroutine, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, Final, Protocol

from hagent_app.rooms import store
from hagent_app.rooms.store import Page, Pending, RoomError, Sender
from hagent_app.router.models import ROOM_KEY, ROOM_SOURCE, InvocationRequest

if TYPE_CHECKING:
    from hagent_app.http.events import ChangeEvents
    from hagent_app.peers.service import Handle
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

TOPIC: Final = "rooms"


class Submit(Protocol):
    """``RouterComponent.submit``."""

    async def __call__(
        self, request: InvocationRequest, *, invocation_id: str | None = None
    ) -> Handle: ...


def invocation_of(mention: Pending) -> InvocationRequest:
    return InvocationRequest(
        mention.agent_id,
        ROOM_SOURCE,
        text=mention.text,
        caller={
            ROOM_KEY: {
                "room": {"id": mention.room_id, "name": mention.room_name},
                "message_id": mention.message_id,
                "sender": mention.sender.to_json(),
            }
        },
    )


class RoomService:
    """The rooms of the installation. Each caller names who acts: the agent of
    the socket, or the person of the session."""

    def __init__(
        self, events: ChangeEvents | None = None, lock: asyncio.Lock | None = None
    ) -> None:
        self._events = events
        # The lock of the hourly limit (``PeerService.lock``). It also keeps
        # the order of the posts in the queue of each agent.
        self._lock = lock or asyncio.Lock()
        self._db: Database | None = None
        self._submit: Submit | None = None
        self._posts: set[asyncio.Task[Any]] = set()

    async def start(self, db: Database, submit: Submit) -> None:
        """Bind the service, then send the mentions that the last run left."""
        self._db, self._submit = db, submit
        async with self._lock:
            await self._send()

    async def stop(self) -> None:
        if self._posts:
            await asyncio.wait(self._posts)
        self._db = self._submit = None

    async def _run[R](self, fn: Callable[[sqlite3.Connection], R]) -> R:
        if self._db is None:
            raise RoomError("unavailable", "the rooms do not run yet")
        return await self._db.run(fn)

    def _publish(self, action: str, room_id: str, **data: Any) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, room_id, data)

    # ------------------------------------------------------------ rooms

    async def create(self, by: Sender, name: str, agents: Sequence[str]) -> str:
        room_id = await self._run(lambda c: store.create(c, by, name, agents))
        self._publish("created", room_id)
        return room_id

    async def add_member(self, room_id: str, by: Sender, agent_id: str) -> None:
        await self._run(lambda c: store.add_member(c, room_id, by, agent_id))
        self._publish("members", room_id)

    async def remove_member(self, room_id: str, agent_id: str) -> None:
        await self._run(lambda c: store.remove_member(c, room_id, agent_id))
        self._publish("members", room_id)

    async def change(
        self, room_id: str, *, name: str | None = None, paused: bool | None = None
    ) -> None:
        await self._run(lambda c: store.change(c, room_id, name=name, paused=paused))
        self._publish("updated", room_id)

    async def mark_read(self, room_id: str, user_id: str, message_id: int) -> None:
        await self._run(lambda c: store.mark_read(c, room_id, user_id, message_id))
        self._publish("read", room_id)

    # ------------------------------------------------------------ reads

    async def rooms_of_agent(self, agent_id: str) -> list[dict[str, Any]]:
        return await self._run(lambda c: store.rooms_of_agent(c, agent_id))

    async def room_for_agent(self, room_id: str, agent_id: str) -> dict[str, Any]:
        return await self._run(lambda c: store.room_for_agent(c, room_id, agent_id))

    async def rooms_for_person(self, user_id: str) -> list[dict[str, Any]]:
        return await self._run(lambda c: store.rooms_for_person(c, user_id))

    async def room_for_person(self, room_id: str, user_id: str) -> dict[str, Any]:
        return await self._run(lambda c: store.room_for_person(c, room_id, user_id))

    async def history(
        self, room_id: str, reader: str | None, page: Page
    ) -> dict[str, Any]:
        return await self._run(lambda c: store.history(c, room_id, reader, page))

    # ------------------------------------------------------------ posts

    async def post(
        self,
        room_id: str,
        by: Sender,
        text: str,
        mention: Sequence[str],
        *,
        mention_all: bool = False,
    ) -> dict[str, Any]:
        """Store the message and wake the mentioned agents. The answer has the
        state of each mention."""
        if by.kind == "agent" and mention_all:
            raise RoomError(
                "mention_all_not_allowed", "only a person can mention all agents"
            )
        return await self._whole(
            self._post(room_id, by, text, mention, mention_all=mention_all)
        )

    async def _whole[R](self, work: Coroutine[Any, Any, R]) -> R:
        """Run ``work`` to its end, also when the caller goes away."""
        task = asyncio.create_task(work)
        self._posts.add(task)
        task.add_done_callback(self._posts.discard)
        return await asyncio.shield(task)

    async def _post(
        self,
        room_id: str,
        by: Sender,
        text: str,
        mention: Sequence[str],
        *,
        mention_all: bool,
    ) -> dict[str, Any]:
        async with self._lock:
            posted = await self._run(
                lambda c: store.post(
                    c, room_id, by, text, mention, mention_all=mention_all
                )
            )
            await self._send()
        self._publish("message", room_id, message_id=posted.id)
        found = await self._run(lambda c: store.message(c, room_id, posted.id))
        found["mentions"] = [
            {**m, "reason": posted.reasons.get(m["agent_id"])}
            for m in (*found["mentions"], *posted.refused)
        ]
        return found

    async def _send(self) -> None:
        """Hand each pending mention to the router. A mention that the router
        does not take now stays pending until the next post or start."""
        for mention in await self._run(store.pending):
            try:
                code = None if mention.known else await self._submit_one(mention)
                await self._run(partial(store.settle, mention=mention, code=code))
            except Exception:
                _LOG.exception(
                    "message %d of %s waits: the router did not take it",
                    mention.message_id,
                    mention.room_id,
                )

    async def _submit_one(self, mention: Pending) -> str | None:
        """The code of a refusal of the router, or ``None``."""
        if self._submit is None:
            raise RoomError("unavailable", "the router does not run")
        handle = await self._submit(
            invocation_of(mention), invocation_id=mention.invocation_id
        )
        if not handle.done():
            return None
        result = await handle.result()
        if result.status in {"error", "cancelled"} and result.path is None:
            return "peer_off" if result.error_code == "agent_off" else result.error_code
        return None
