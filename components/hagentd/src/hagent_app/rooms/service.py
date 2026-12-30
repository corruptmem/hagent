"""The service of the rooms: posts, wakes and change events (TASK-268.2).

A post has two steps:

1. One transaction writes the message and its mentions (``store.post``). An
   accepted mention is ``pending`` and has the ID of its invocation.
2. The router gets an invocation with this ID for each mention.

When the app stops between the steps, the next start does step 2. The ID is the
same, so an agent never gets a mention two times.

One task hands over the news (TASK-276): the messages that an agent hears without a
mention (``news.py``). Each change that can make news wakes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections import deque
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Final, Protocol

from hagent_app.common.traces import utc_text
from hagent_app.rooms import hearing, news, reactions, store
from hagent_app.rooms.store import Page, Pending, RoomError, Sender
from hagent_app.router.models import ROOM_KEY, ROOM_SOURCE, InvocationRequest

if TYPE_CHECKING:
    from hagent_app.http.events import ChangeEvents
    from hagent_app.peers.service import Handle
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

TOPIC: Final = "rooms"
# The limit of the changes of ``hearing`` and of ``reactions`` of one agent, each:
# as the posts. It only stops a runaway, so a restart of the app can forget it.
MAX_CHANGES: Final = 600
CHANGE_SECONDS: Final = 3600.0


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


def _too_many(what: str) -> RoomError:
    msg = f"you made {MAX_CHANGES} changes of {what} in the last hour, the limit"
    return RoomError("rate_limited", msg)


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
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # ``MachineComponent`` sets both. ``deliver`` tells the inbox about the
        # news of an agent, and ``wake`` starts its machine.
        self.deliver: Callable[[str], None] | None = None
        self.wake: Callable[[str], None] | None = None
        # The times of the last changes of each agent, for the runaway limit.
        self._changes: dict[tuple[str, str], deque[float]] = {}
        self._news: asyncio.Task[None] | None = None
        self._poke = asyncio.Event()

    async def start(self, db: Database, submit: Submit) -> None:
        """Bind the service, then send the mentions that the last run left."""
        self._db, self._submit = db, submit
        await self._run(news.repair)
        async with self._lock:
            await self._send()
        self._news = asyncio.create_task(self._hand_over(), name="room-news")

    async def stop(self) -> None:
        if self._news is not None:
            self._news.cancel()
            await asyncio.wait([self._news])
            self._news = None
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

    def activity(self, room_id: str, agent_id: str) -> None:
        """The activity of a member can have changed."""
        self._publish("activity", room_id, agent_id=agent_id)

    # ------------------------------------------------------------- news

    async def _hand_over(self) -> None:
        """Hand over the news when it is due. A fault does not end the task."""
        while True:
            self._poke.clear()
            wait: float | None = news.RETRY_SECONDS
            try:
                wait = await self._hand_over_due()
            except Exception:
                _LOG.exception("the hand-over of the room news failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._poke.wait(), wait)

    async def _hand_over_due(self) -> float | None:
        """Hand over what is due now. Return the seconds to the next news."""
        now = self.now()
        waits: list[float | None] = []
        known: store.Known = {}
        members = await self._run(news.behind)
        for at in range(0, len(members), news.GROUP):
            group = members[at : at + news.GROUP]
            handed, wait = await self._run(
                partial(news.hand_over, members=group, known=known, now=now)
            )
            waits.append(wait)
            for one in handed:
                if self.deliver is not None:
                    self.deliver(one.agent_id)
                self.activity(one.room_id, one.agent_id)
        if self.wake is not None:
            start, wait = await self._run(partial(news.wakes, known=known, now=now))
            waits.append(wait)
            for agent_id in start:
                self.wake(agent_id)
        return min((w for w in waits if w is not None), default=None)

    def poke(self) -> None:
        """Something changed that can let news go on: look again."""
        self._poke.set()

    async def woke(self, db: Database, agent_id: str) -> None:
        """The machine of the agent runs. The caller gives the database, as for
        ``forget_hearing``."""
        await db.run(lambda c: news.woke(c, agent_id))

    def _check_changes(self, what: str, agent_id: str) -> deque[float]:
        """The times of the last changes. At the runaway limit, refuse."""
        times = self._change_times(what, agent_id)
        if len(times) >= MAX_CHANGES:
            raise _too_many(what)
        return times

    def _change_times(self, what: str, agent_id: str) -> deque[float]:
        times = self._changes.setdefault((what, agent_id), deque())
        while times and times[0] <= time.monotonic() - CHANGE_SECONDS:
            times.popleft()
        return times

    async def set_hearing(self, agent_id: str, *, hears: bool) -> None:
        """The program of the agent says if it knows news."""
        times = self._change_times("hearing", agent_id)
        full = len(times) >= MAX_CHANGES

        def run(conn: sqlite3.Connection) -> tuple[bool, list[str]]:
            # A program says it at each start: a repeat is always good.
            if full and hearing.can_hear(conn, agent_id) != hears:
                raise _too_many("hearing")
            return hearing.set_hearing(conn, agent_id, hears=hears)

        changed, rooms = await self._run(run)
        if changed:
            times.append(time.monotonic())
        self._heard_changed(rooms)

    async def forget_hearing(self, db: Database, agent_id: str) -> None:
        """The machine of the agent starts now. It can start before the service, so
        the caller gives the database."""
        _, rooms = await db.run(
            lambda c: hearing.set_hearing(c, agent_id, hears=False, starting=True)
        )
        self._heard_changed(rooms)

    def _heard_changed(self, rooms: Sequence[str]) -> None:
        self._poke.set()
        for room_id in rooms:
            self._publish("members", room_id)

    async def set_hears(self, room_id: str, agent_id: str, hears: str) -> None:
        await self._run(lambda c: hearing.set_hears(c, room_id, agent_id, hears))
        self._publish("members", room_id)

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

    async def rooms_for_person(
        self, user_id: str, offset: int, limit: int
    ) -> dict[str, Any]:
        return await self._run(
            lambda c: store.rooms_for_person(c, user_id, offset, limit)
        )

    async def delete_room(self, room_id: str) -> None:
        async with self._lock:
            await self._run(lambda c: store.delete_room(c, room_id))
        self._publish("deleted", room_id)

    async def room_for_person(self, room_id: str, user_id: str) -> dict[str, Any]:
        return await self._run(lambda c: store.room_for_person(c, room_id, user_id))

    async def history(
        self, room_id: str, reader: str | None, page: Page
    ) -> dict[str, Any]:
        """One page. The read of an agent that has an item of the room starts its
        activity ``reading``."""
        now = utc_text(self.now())

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
            found = store.history(conn, room_id, reader, page)
            reads = reader is not None and hearing.mark_reading(
                conn, room_id, reader, now
            )
            return found, reads

        found, reads = await self._run(run)
        if reads and reader is not None:
            self.activity(room_id, reader)
        return found

    async def react(
        self, room_id: str, message_id: int, by: Sender, emoji: str, *, on: bool
    ) -> dict[str, Any]:
        """Add or remove a reaction. Return the message."""
        change = reactions.add if on else reactions.remove
        reader = by.id if by.kind == "agent" else None
        times = None if reader is None else self._check_changes("reactions", reader)

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
            changed = change(conn, room_id, message_id, by, emoji)
            return store.message(conn, room_id, message_id, reader), changed

        found, changed = await self._run(run)
        if changed:
            if times is not None:
                times.append(time.monotonic())
            self._publish("reaction", room_id, message_id=message_id)
        return found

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
        now = self.now()
        async with self._lock:
            posted = await self._run(
                lambda c: store.post(
                    c, room_id, by, text, mention, mention_all=mention_all, now=now
                )
            )
            await self._send()
        self._poke.set()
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
