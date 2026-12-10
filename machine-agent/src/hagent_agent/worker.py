"""The inbox loop of the default agent (design-machine section 5.7.6).

- The agent reads the inbox with a long poll. It holds a few items at most:
  an item that still waits in the app can merge with a newer one.
- The items of the chat run one after the other, in the order of the inbox.
  They share one history. An invocation has a deadline, so it runs beside
  them.
- The agent renews the leases of the items that it holds. After a stop or a
  crash, the items come back soon.
- An operator message always gets an answer, also after a failure. Another
  item that fails goes back to the inbox. After 5 attempts the app marks it
  as failed, and Report shows it. So a failure that repeats never fills the
  chat.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from hagent_agent.answer import must_arrive
from hagent_agent.history import EndedItems
from hagent_agent.settings import Settings
from hagent_agent.turns import Turns, cause_of
from hagent_machine import (
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Item,
    trace_context,
)

log = logging.getLogger(__name__)

MAX_HELD = 8
WAIT = 60
LEASE = 120
RENEW_SECONDS = 30.0
# The lease of an item at a stop of the agent, and of a failed item.
STOP_LEASE = 30
RETRY_LEASE = 600
FIRST_WAIT = 1.0
LAST_WAIT = 30.0
# The kinds that the operator waits for.
REPLY_KINDS = frozenset({"message", "answer"})


class Worker:
    """Takes the items of the inbox and ends each one."""

    def __init__(self, settings: Settings, channel: Channel, turns: Turns) -> None:
        self._channel = channel
        self._turns = turns
        self._ended = EndedItems(settings.state)
        self._held: dict[str, Item] = {}
        self._freed = asyncio.Event()
        self._chat: asyncio.Queue[Item] = asyncio.Queue()

    async def run(self) -> None:
        """Run until the task is cancelled."""
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._chat_loop())
                group.create_task(self._renew_loop())
                await self._read_loop(group)
        finally:
            await self._give_back()

    async def _give_back(self) -> None:
        """Make the open items come back soon after a restart."""
        for item_id in list(self._held):
            await self._lease(item_id, STOP_LEASE)

    async def _read_loop(self, group: asyncio.TaskGroup) -> None:
        wait = FIRST_WAIT
        while True:
            while len(self._held) >= MAX_HELD:
                self._freed.clear()
                await self._freed.wait()
            room = MAX_HELD - len(self._held)
            try:
                items = await asyncio.to_thread(self._channel.read, WAIT, room, LEASE)
            except ChannelError as err:
                log.warning("cannot read the inbox: %s; retry in %.0f s", err, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, LAST_WAIT)
                continue
            wait = FIRST_WAIT
            for item in items:
                self._take(item, group)

    def _take(self, item: Item, group: asyncio.TaskGroup) -> None:
        if item.id in self._held:
            # Its lease ended while the app was away. The work goes on.
            return
        self._held[item.id] = item
        if item.id in self._ended or item.kind == "invocation":
            group.create_task(self._handle(item))
        else:
            self._chat.put_nowait(item)

    async def _chat_loop(self) -> None:
        while True:
            await self._handle(await self._chat.get())

    async def _renew_loop(self) -> None:
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            for item_id in list(self._held):
                await self._lease(item_id, LEASE)

    async def _lease(self, item_id: str, seconds: int) -> None:
        try:
            await asyncio.to_thread(self._channel.renew, item_id, seconds)
        except ChannelError as err:
            log.info("no new lease for %s: %s", item_id, err)

    async def _handle(self, item: Item) -> None:
        """Do the work of ``item`` and end it. Never raise for one item. A
        cancel leaves the item in ``_held``, so ``_give_back`` returns it."""
        try:
            with trace_context(item):
                await self._work(item)
        except Exception as err:
            log.warning(
                "%s (%s) failed: %s", item.id, item.kind, cause_of(err), exc_info=err
            )
            if item.kind != "invocation":
                # The app was away: try soon. Each other failure: try later.
                away = isinstance(err, ChannelUnavailableError)
                await self._lease(item.id, STOP_LEASE if away else RETRY_LEASE)
        self._drop(item.id)

    def _drop(self, item_id: str) -> None:
        self._held.pop(item_id, None)
        self._freed.set()

    async def _work(self, item: Item) -> None:
        if item.kind == "invocation":
            await self._turns.invocation(item)
            return
        if item.id not in self._ended:
            await self._turns.chat(item, reply=item.kind in REPLY_KINDS)
            await asyncio.to_thread(self._ended.add, item.id)
        await self._ack(item.ack)

    async def _ack(self, ack: Callable[[], None]) -> None:
        try:
            await must_arrive(ack)
        except ChannelUnavailableError:
            raise
        except ChannelError as err:
            # The item expired or failed in the app. The work is done.
            log.info("the app refused an ack: %s", err)
