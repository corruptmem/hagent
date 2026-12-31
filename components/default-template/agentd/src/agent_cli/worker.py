"""The inbox loop of the default agent.

- The agent reads the inbox with a long poll. It holds a few items at most:
  an item that still waits in the app can merge with a newer one.
- The items of the chat run one after the other, in the order of the inbox.
  They share one history. An invocation has a deadline, so it runs beside
  them. When the hold is full, the agent still takes ``MAX_EXTRA`` invocations.
- An item about a planned stop of all agents (``shutdown``) goes before the other
  items of the chat, because it has a time limit. The app gives it first. While the
  agent holds ``MAX_HELD`` items, it looks for such an item
  before each turn. When the round of a notice is over, the notice needs no turn.
- The agent renews the leases of the items that it holds. After a stop or a
  crash, the items come back soon.
- An operator message, an answer and a decision on a request always get an answer,
  also after a failure. So does the mention of a person in a room, but there a
  reaction can be the answer. Another
  item that fails goes back to the inbox. After 5 attempts the app marks it
  as failed, and Report shows it. So a failure that repeats never fills the
  chat.
- The agent tells the app that it hears its rooms. The app then collects the new
  messages of a room into an item ``room_news``. An older app does not know this.
- When no model call works, such an item waits here. The agent renews its
  lease, so the wait costs no attempt. The causes are a spent budget, no
  callable model, and a run whose first call the provider refuses. The items go
  on when the budget day ends, or when the operator changes the budget of the
  agent, the budget of all machine agents or the model. After a refused call,
  they also go on when another run works, and after ``REFUSED_SECONDS``. The app
  shows the cause to the operator, so the agent posts nothing.
- A run can pay for calls and use tools, and then meet a spent budget. A budget
  that is free again can be too small for the same run. So such an item starts
  again at most ``PAID_RESTARTS`` times for a free budget. After that, it waits
  for the next budget day, or for a change of the budget of the agent or of the
  model. The agent then tells the operator one time.
- A refused call can also be the fault of one item. This is so when an earlier
  call of the same run worked, or when the first call fails again after another
  turn of the chat worked. Then the item goes back to the inbox as after each
  other failure.
- The operator can stop a turn. The app then ends the leased item with the mark
  ``ended_by``. The agent looks for this mark while it works, and ends the turn with no
  answer. Its ack then confirms the stop, and it takes the next item.
- A prompt from the command line or from stdin runs like an item of the chat, but the
  inbox does not know it.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from agent_cli.answer import must_arrive
from agent_cli.channel import (
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Item,
)
from agent_cli.controls import Controls
from agent_cli.journal import log_cause
from agent_cli.models import BlockedError, CallState
from agent_cli.replies import PROMPT
from agent_cli.status import BLOCKED, DONE, ERROR, IDLE, WORKING, Status
from agent_cli.store import DEFAULT_INBOX, InboxFiles
from agent_cli.trace import trace_context
from agent_cli.turns import Turns, cause_of

log = logging.getLogger(__name__)

MAX_HELD = 8
# The invocations that the agent takes past a full hold, and the time between two
# looks for one.
MAX_EXTRA = 4
FULL_POLL_SECONDS = 1.0
WAIT = 60
# The wait of a read while items are parked: they must not wait for its end.
PARKED_WAIT = 5
LEASE = 120
RENEW_SECONDS = 30.0
# The prompts of stdin that wait or run. The program reads no more of stdin then.
MAX_PROMPTS = 20
# The lease of an item at a stop of the agent, and of a failed item.
STOP_LEASE = 30
# The end of the program stops its threads. It waits this long for a read that just got
# an item. The app gives no item to a read whose program is gone.
STOP_GRACE = 1.0
RETRY_LEASE = 600
# The lease of an item that waits for the budget or a model, and the number
# of renew rounds between two renewals.
PARK_LEASE = 600
PARK_ROUNDS = 10
# The time to the next try after a refused call: the repair can be outside the
# things that the agent sees, for example a new key.
REFUSED_SECONDS = 600.0
FIRST_WAIT = 1.0
LAST_WAIT = 30.0
# The time between two looks at the item of a running turn: the operator can stop it.
STOP_POLL_SECONDS = 3.0
OPERATOR = "operator"
CLIENT = "client"
# The items with a refused call, or with a paid run, that the agent remembers.
MAX_REFUSED = 100
MAX_OVER = 100
NO_CALLS = "No model call works now"
PAID_RESTARTS = 2
WAITS_FOR_BUDGET = (
    "Some of my work waits for budget. A daily budget stopped it"
    f" {PAID_RESTARTS + 1} times, each time after model calls that cost money. It goes"
    " on at the start of the next budget day. To let it go on now, raise my own"
    " daily budget or change my chat model."
)
# The keys that name a trigger, as the app merges its queued triggers.
TRIGGER_KEYS = ("trigger_id", "schedule_id", "subscription_id", "review", "input")


def _trigger_of(item: Item) -> tuple[str, str, str] | None:
    """What ``item`` has in common with the items that can merge with it: its
    trigger, or the room of its news. Else ``None``."""
    trigger = item.data.get("trigger") if item.kind == "trigger" else None
    if item.kind == "room_news":
        return item.cause, "room", item.room
    if not isinstance(trigger, dict):
        return None
    for key in TRIGGER_KEYS:
        if trigger.get(key) is not None:
            return item.cause, key, repr(trigger[key])
    return None


@dataclass(frozen=True, slots=True)
class Block:
    """Why the items wait. ``budget``: the app refused a call for a spent
    budget, so the items go on when no budget is spent. After a refused call,
    ``worked`` is the number of the good runs at that time, and ``retry_at`` is
    the time of the next try (``time.monotonic``)."""

    state: CallState
    budget: bool = False
    worked: int = 0
    retry_at: float | None = None

    def ended(self, now: CallState, worked: int) -> bool:
        if now != self.state or (self.budget and now.spent is False):
            return True
        if self.retry_at is None:
            return False
        return worked > self.worked or time.monotonic() >= self.retry_at


class Worker:
    """Takes the items of ``inbox`` and the prompts, and ends each one. ``None``: only
    prompts. With ``one``, ``done`` is set after the first turn. Else it is set when no
    prompt can come any more and there is no inbox."""

    def __init__(  # noqa: PLR0913 - the parts of a worker
        self,
        channel: Channel,
        turns: Turns,
        inbox: InboxFiles | None,
        *,
        one: bool = False,
        status: Status | None = None,
        controls: Controls | None = None,
    ) -> None:
        self._channel = channel
        self._controls = controls
        self._status = status
        # The turns that run, and the state and the text after the last one.
        self._busy = 0
        self._rest = IDLE, ""
        self._turns = turns
        turns.halted = self._stopped_by_operator
        self._inbox = inbox
        self._name = inbox.name if inbox else ""
        self._ended = inbox.ended if inbox else ()
        self._one = one
        self.done = asyncio.Event()
        # The number of the prompts so far, and of the ones that did not end.
        self._prompts = 0
        self._open_prompts = 0
        self._last_prompt = False
        # The turn of the chat that runs, with its item.
        self._running: tuple[Item, asyncio.Task[None]] | None = None
        self._held: dict[str, Item] = {}
        # The items of ``_held`` that came past the limit.
        self._extra: set[str] = set()
        # The items that wait for the budget or a model, and the cause that
        # stops them. They do not count as held: the agent must still read
        # the messages of the operator.
        self._parked: dict[str, Item] = {}
        self._blocked: Block | None = None
        # The items with a refused call, and the number of the good turns of
        # the chat at their first refusal.
        self._refused: dict[str, int] = {}
        # The runs of an item that paid and then met a spent budget.
        self._paid: dict[str, int] = {}
        # The parked items with too many of these runs, and the state that must
        # change first. ``_told``: the operator knows about them.
        self._stopped: dict[str, CallState] = {}
        self._told = False
        # True after the app knows that this program hears its rooms.
        self._hears = False
        self._freed = asyncio.Event()
        self._prompt_ended = asyncio.Event()
        # True when the regular read ran out of room. One read at a time:
        # the reader and the chat both read then.
        self._full = False
        self._reads = asyncio.Lock()
        # The items of a read, from its thread until the worker takes them. A cancel
        # does not stop the thread, so after the stop, the thread gives them back.
        self._arrived: list[Item] = []
        self._closed = False
        self._handover = threading.Lock()
        # Set while no thread reads the inbox.
        self._quiet = threading.Event()
        self._quiet.set()
        # The planned stops that are over: cancelled, or the agents run again.
        self._over: deque[str] = deque(maxlen=MAX_OVER)
        # The prompts that did not start.
        self._waiting: set[str] = set()
        # The next items: the rank, the number of the arrival, and the item.
        self._chat: asyncio.PriorityQueue[tuple[int, int, Item]] = (
            asyncio.PriorityQueue()
        )
        self._numbers = itertools.count()

    async def run(self) -> None:
        """Run until the task is cancelled."""
        self._show()
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._chat_loop(group))
                if self._controls is not None:
                    group.create_task(self._controls.run())
                if self._inbox is not None:
                    group.create_task(self._renew_loop())
                    group.create_task(self._park_loop())
                    await self._read_loop(group)
        finally:
            await self._give_back()

    @property
    def idle(self) -> bool:
        """True when no turn runs and no item waits for one. A parked item can wait
        for new settings, so it does not count."""
        return not self._busy and not self._held

    def _show(self) -> None:
        """Tell the terminal what the agent does. Others can see it, so it has no text
        of a prompt."""
        if self._status is None:
            return
        if self._busy:
            self._status.show(WORKING, "Works on a turn")
        elif self._parked:
            self._status.show(BLOCKED, NO_CALLS)
        else:
            self._status.show(*self._rest)

    # ----------------------------------------------------------- prompts

    def prompt(self, text: str, traceparent: str | None = None) -> None:
        """Queue a prompt of the command line or of stdin."""
        self._prompts += 1
        self._open_prompts += 1
        ident = f"prompt-{self._prompts}"
        self._waiting.add(ident)
        self._queue(
            Item.prompt(text, self._channel, ident=ident, traceparent=traceparent)
        )

    async def room_for_prompt(self) -> None:
        """Wait while ``MAX_PROMPTS`` prompts are open."""
        while self._open_prompts >= MAX_PROMPTS:
            self._prompt_ended.clear()
            await self._prompt_ended.wait()

    def no_more_prompts(self) -> None:
        self._last_prompt = True
        self._look_for_end()

    def _look_for_end(self) -> None:
        if self._last_prompt and not self._open_prompts and self._inbox is None:
            self.done.set()

    def stop_running(self) -> None:
        """Stop the turn of the chat that runs, for the program at stdin, and the
        prompts before this stop that did not start. Each one gets its end event."""
        for ident in self._waiting:
            self._turns.stops[ident] = CLIENT
        if self._running is not None:
            self._stop(*self._running, CLIENT)

    def _stop(self, item: Item, task: asyncio.Task[None], who: str) -> None:
        self._turns.stops[item.id] = who
        task.cancel()

    # ------------------------------------------------------------- inbox

    async def _give_back(self) -> None:
        """Make the open items come back soon after a restart."""
        with self._handover:
            self._closed = True
            late = [i.id for i in self._arrived]
        for item_id in dict.fromkeys([*self._held, *self._parked, *late]):
            await self._lease(item_id, STOP_LEASE)
        if not self._quiet.is_set():
            await asyncio.to_thread(self._quiet.wait, STOP_GRACE)

    async def _read_loop(self, group: asyncio.TaskGroup) -> None:
        wait = FIRST_WAIT
        while True:
            self._freed.clear()
            try:
                # Only the inbox ``default`` gets the news of the rooms.
                if not self._hears and self._name == DEFAULT_INBOX:
                    await self._hear()
                async with self._reads:
                    room = self._room()
                    if room > 0:
                        idle = PARKED_WAIT if self._parked else WAIT
                        # The chat waits for this read, so it takes no time.
                        await self._read(0 if self._full else idle, room, group)
                        self._full = False
                    else:
                        self._full = not self._one
                        if self._one:
                            await self._freed.wait()
                        elif (more := MAX_EXTRA - len(self._extra)) > 0:
                            await self._read(0, more, group, kind="invocation")
            except ChannelError as err:
                if isinstance(err, ChannelUnavailableError):
                    # The app can be another one now.
                    self._hears = False
                log.warning(
                    "cannot read the inbox: %s; retry in %.0f s", log_cause(err), wait
                )
                await asyncio.sleep(wait)
                wait = min(wait * 2, LAST_WAIT)
                continue
            wait = FIRST_WAIT
            if self._full:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._freed.wait(), FULL_POLL_SECONDS)

    async def _read(
        self, wait: int, room: int, group: asyncio.TaskGroup, *, kind: str | None = None
    ) -> None:
        self._quiet.clear()
        await asyncio.to_thread(self._fetch, wait, room, kind)
        with self._handover:
            found, self._arrived = self._arrived, []
        for item in found:
            known = item.id in self._held
            self._take(item, group)
            # An older app does not know ``kind`` and gives any item. It counts too.
            if kind is not None and not known and item.id in self._held:
                self._extra.add(item.id)

    def _other_inbox(self) -> str | None:
        """No name for ``default``: an older app does not know the parameter."""
        return None if self._name == DEFAULT_INBOX else self._name

    def _fetch(self, wait: int, room: int, kind: str | None) -> None:
        """Read the inbox, in a thread."""
        try:
            found = self._channel.read(
                wait, room, LEASE, kind=kind, inbox=self._other_inbox()
            )
            with self._handover:
                if not self._closed:
                    self._arrived = found
                    return
            for item in found:
                try:
                    self._channel.renew(item.id, STOP_LEASE)
                except ChannelError as err:
                    log.info("cannot give %s back: %s", item.id, log_cause(err))
        finally:
            self._quiet.set()

    def _room(self) -> int:
        if self._one:
            return 0 if self._held or self.done.is_set() else 1
        return MAX_HELD - (len(self._held) - len(self._extra))

    async def _look_first(self, group: asyncio.TaskGroup) -> None:
        """Take the first item of the inbox before the next turn. The turn that ended
        made room for it."""
        async with self._reads:
            if not self._full or self._room() <= 0:
                return
            try:
                await self._read(0, 1, group)
            except ChannelError as err:
                log.info("cannot look at the inbox before the turn: %s", log_cause(err))

    async def _hear(self) -> None:
        """Ask the app for the new messages of the rooms. A refusal never stops the
        inbox. After a failure of the app, try again before the next read."""
        try:
            await asyncio.to_thread(self._channel.hear_rooms)
        except ChannelError as err:
            if isinstance(err, ChannelUnavailableError) and err.status is None:
                raise
            log.info("this app sends only the mentions of a room: %s", log_cause(err))
            if isinstance(err, ChannelUnavailableError) or err.code == "rate_limited":
                return
        self._hears = True

    def _take(self, item: Item, group: asyncio.TaskGroup) -> None:
        if item.id in self._held and item.id not in self._ended:
            # Its lease ended while the app was away. The work goes on.
            return
        # An ended item that comes again only needs an ack. Its ack can be
        # lost before the agent drops it, and a second ack does no harm.
        if item.id in self._parked:
            group.create_task(self._lease(item.id, PARK_LEASE))
            return
        self._held[item.id] = item
        if item.kind == "shutdown" and item.data.get("event") != "planned":
            self._over.append(str(item.data.get("shutdown_id")))
        if item.id in self._ended or item.kind == "invocation":
            group.create_task(self._handle(item))
        else:
            self._queue(item)

    def _queue(self, item: Item) -> None:
        rank = 0 if item.kind == "shutdown" else 1
        self._chat.put_nowait((rank, next(self._numbers), item))

    async def _chat_loop(self, group: asyncio.TaskGroup) -> None:
        await self._turns.send_waiting()
        while True:
            if self._full:
                await self._look_first(group)
            _, _, item = await self._chat.get()
            if self._blocked is not None and not self._turns.waits(item):
                await self._park(item, self._blocked)
            else:
                await self._handle(item)
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                # The turn ended by itself at the time of the stop, and its error or
                # its result came in place of the cancel. No second cancel comes.
                raise asyncio.CancelledError

    async def _renew_loop(self) -> None:
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            for item_id in list(self._held):
                await self._lease(item_id, LEASE)

    async def _lease(self, item_id: str, seconds: int) -> bool:
        """Renew a lease. False when the app ended the item.

        A cancel does not stop the thread of the call. So a cancel waits for its end:
        at a stop, no renewal reaches the app after ``_give_back``."""
        call = asyncio.create_task(
            asyncio.to_thread(self._channel.renew, item_id, seconds)
        )
        try:
            await asyncio.shield(call)
        except asyncio.CancelledError:
            await asyncio.wait({call})
            if not call.cancelled() and (failed := call.exception()) is not None:
                log.info("no new lease for %s: %s", item_id, log_cause(failed))
            raise
        except ChannelError as err:
            log.info("no new lease for %s: %s", item_id, log_cause(err))
            return isinstance(err, ChannelUnavailableError)
        return True

    # ------------------------------------------------ no budget or no model

    async def _park(self, item: Item, block: Block) -> None:
        """Keep ``item`` until ``block`` ends."""
        if self._blocked is None:
            log.warning("no model call works now; the items wait: %s", block.state)
        self._blocked = block
        name = _trigger_of(item)
        older = [i for i in self._parked.values() if name and _trigger_of(i) == name]
        # The app merges only queued triggers. Without a merge here, each tick
        # of a schedule would be one turn at the start of the next budget day.
        for old in older:
            data: dict[str, Any] = {**item.data, "count": old.count + item.count}
            if "from" in old.data:
                data["from"] = old.data["from"]
            item = replace(item, data=data, attempt=max(old.attempt, item.attempt))
            del self._parked[old.id]
            if old.id in self._refused:
                self._refused[item.id] = self._refused.pop(old.id)
            if old.id in self._paid:
                runs = self._paid.pop(old.id)
                self._paid[item.id] = max(runs, self._paid.get(item.id, 0))
            if old.id in self._stopped:
                self._stopped[item.id] = self._stopped.pop(old.id)
        self._parked[item.id] = item
        # When it goes on, only the parked items count.
        self._rest = IDLE, ""
        self._show()
        if self._paid.get(item.id, 0) > PAID_RESTARTS:
            self._stopped.setdefault(item.id, block.state)
        self._drop(item.id)
        await self._lease(item.id, PARK_LEASE)
        for old in older:
            await self._end(old.id)
            try:
                await asyncio.to_thread(self._channel.ack, old.id)
            except ChannelError as err:
                # The item comes back, and the agent only acks it then.
                log.info("no ack for the merged %s: %s", old.id, log_cause(err))

    async def _park_loop(self) -> None:
        rounds = 0
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            if not self._stopped:
                self._told = False
            if self._blocked is None and not self._parked:
                continue
            block = self._blocked
            try:
                now = await self._turns.state()
            except ChannelError as err:
                log.info("cannot read the budget: %s", log_cause(err))
                continue
            if block is None or block.ended(now, self._turns.worked):
                async with self._reads:
                    # The wait can be long. ``now`` says nothing about a block that
                    # came in this time, so the next round looks at it.
                    if self._blocked is block:
                        self._unpark(now)
            if self._stopped and not self._told:
                await self._tell()
            rounds += 1
            if rounds % PARK_ROUNDS == 0:
                for item_id in list(self._parked):
                    if not await self._lease(item_id, PARK_LEASE):
                        for kept in (self._parked, self._stopped, self._paid):
                            kept.pop(item_id, None)
                self._show()

    async def _tell(self) -> None:
        """Tell the operator that work waits. A failure: try again in the next
        round. The message is no reply to the item: such a message ends it."""
        try:
            await asyncio.to_thread(self._channel.post, WAITS_FOR_BUDGET)
        except ChannelError as err:
            log.info("cannot tell that work waits for budget: %s", log_cause(err))
        else:
            self._told = True

    def _unpark(self, now: CallState) -> None:
        """Let the parked items go on. An item of ``_stopped`` also needs
        another state."""
        changed = self._blocked is not None and self._blocked.state != now
        self._blocked = None
        free = [i for i in self._parked.values() if self._stopped.get(i.id) != now]
        if changed:
            for item in free:
                self._paid.pop(item.id, None)
        room = max(0, self._room())
        # A refused item goes last. The others can run before it stops them again.
        free = sorted(free, key=lambda i: i.id in self._refused)[:room]
        if free:
            log.info("a model call can work again; %d items go on", len(free))
        for item in free:
            if self._stopped.pop(item.id, None) is not None:
                self._paid.pop(item.id, None)
            del self._parked[item.id]
            self._held[item.id] = item
            self._queue(item)

    async def _handle(self, item: Item) -> None:
        """Do the work of ``item`` and end it. Never raise for one item. A
        cancel leaves the item in ``_held``, so ``_give_back`` returns it."""
        if item.kind == PROMPT:
            await self._handle_prompt(item)
            return
        old = item.id in self._ended
        await self._handle_item(item)
        if self._controls is not None:
            self._controls.look()
        if self._one and not old:
            self.done.set()

    async def _handle_prompt(self, item: Item) -> None:
        self._waiting.discard(item.id)
        try:
            with trace_context(item):
                await self._attempt(item, self._turns.chat(item, reply=True))
        except Exception as err:
            self._turns.unfinished(err, item)
        self._open_prompts -= 1
        self._prompt_ended.set()
        if self._one:
            self.done.set()
        self._look_for_end()

    async def _attempt(self, item: Item, work: Coroutine[Any, Any, None]) -> str | None:
        """Run the turn of ``item``. Return who stopped it."""
        if item.kind != PROMPT and await self._stopped_by_operator(item):
            # The operator stopped it while it waited here for its turn. An earlier
            # attempt can have an answer.
            work.close()
            await self._turns.stopped(item, OPERATOR)
            self._turns.stops.pop(item.id, None)
            self._turns.failure = "the operator stopped the turn"
            return OPERATOR
        task = asyncio.ensure_future(work)
        watch = None
        if item.kind != "invocation":
            self._running = item, task
        if item.kind != PROMPT:
            watch = asyncio.ensure_future(self._watch(item, task))
        self._busy += 1
        self._show()
        # A person looks at the answer to a prompt. Each other result goes to its place.
        rest = DONE if item.kind == PROMPT else IDLE, ""
        try:
            await task
            if self._turns.failure is not None:
                rest = ERROR, self._turns.failure
        except BlockedError:
            rest = BLOCKED, NO_CALLS
            raise
        except Exception as err:
            rest = ERROR, cause_of(err)
            raise
        except asyncio.CancelledError:
            rest = IDLE, ""
            own = asyncio.current_task()
            # A cancel of this task is the end of the agent.
            if item.id not in self._turns.stops or (own and own.cancelling()):
                raise
            who = self._turns.stops[item.id]
            self._turns.failure = f"the {who} stopped the turn"
            log.info("%s: the %s stopped it", item.id, who)
            return who
        finally:
            if item.kind != "invocation":
                self._running = None
            if watch is not None:
                watch.cancel()
            self._turns.stops.pop(item.id, None)
            self._busy -= 1
            self._rest = rest
            self._show()
        return None

    async def _watch(self, item: Item, task: asyncio.Task[None]) -> None:
        while True:
            await asyncio.sleep(STOP_POLL_SECONDS)
            if await self._stopped_by_operator(item):
                self._stop(item, task, OPERATOR)
                return

    async def _stopped_by_operator(self, item: Item) -> bool:
        """Look at the item in the app, and note a stop. The app ends an item also for
        another reason, for example a reply to it that the model posted. Then the turn
        goes on."""
        try:
            now = await asyncio.to_thread(self._channel.item, item.id)
        except ChannelError as err:
            log.info("cannot look at %s: %s", item.id, log_cause(err))
            return False
        data = now.get("data")
        found = (
            now.get("state") == "expired"
            and isinstance(data, dict)
            and data.get("ended_by") == OPERATOR
        )
        if found:
            self._turns.stops[item.id] = OPERATOR
        return found

    async def _handle_item(self, item: Item) -> None:
        try:
            with trace_context(item):
                await self._work(item)
        except BlockedError as err:
            log.warning("%s (%s) cannot run: %s", item.id, item.kind, log_cause(err))
            if self._one:
                self._turns.unfinished(err, item)
                await self._lease(item.id, STOP_LEASE)
            elif item.kind != "invocation":
                if err.refused and self._own_fault(item):
                    await self._lease(item.id, RETRY_LEASE)
                    self._drop(item.id)
                    self._rest = ERROR, cause_of(err)
                    self._show()
                    return
                if err.budget and err.paid:
                    self._paid[item.id] = self._paid.get(item.id, 0) + 1
                    if len(self._paid) > MAX_REFUSED:
                        del self._paid[next(iter(self._paid))]
                # The run can have done a part of its work, so the prompt of
                # the next one says that an attempt stopped.
                await self._park(
                    replace(item, attempt=item.attempt + 1), self._block(err)
                )
                return
        except Exception as err:
            log.warning(
                "%s (%s) failed: %s", item.id, item.kind, log_cause(err), exc_info=err
            )
            if self._one:
                self._turns.unfinished(err, item)
            if item.kind != "invocation":
                # The app was away, or nobody reads stdout: try soon. Each other
                # failure: try later.
                away = isinstance(err, ChannelUnavailableError | BrokenPipeError)
                await self._lease(item.id, STOP_LEASE if away else RETRY_LEASE)
        self._drop(item.id)

    def _block(self, err: BlockedError) -> Block:
        if not err.refused:
            return Block(err.state, budget=err.budget)
        retry_at = time.monotonic() + REFUSED_SECONDS
        return Block(err.state, worked=err.worked or 0, retry_at=retry_at)

    def _own_fault(self, item: Item) -> bool:
        """True when another turn of the chat worked after the first refused
        call of ``item``: the model takes calls, but not the call of this
        item."""
        first = self._refused.setdefault(item.id, self._turns.chats)
        if len(self._refused) > MAX_REFUSED:
            # The app never says that it ended an item in its inbox.
            del self._refused[next(iter(self._refused))]
        return self._turns.chats > first

    def _drop(self, item_id: str) -> None:
        self._held.pop(item_id, None)
        self._extra.discard(item_id)
        self._freed.set()

    async def _work(self, item: Item) -> None:
        if item.kind == "invocation":
            who = await self._attempt(item, self._turns.invocation(item))
            await self._turns.settle(item, ended=True)
            if who is not None:
                # The result ends an invocation. After a stop there is none, and this
                # confirms the end of the turn.
                await self._ack(item.ack)
            return
        over = (
            item.kind == "shutdown"
            and item.data.get("event") == "planned"
            and str(item.data.get("shutdown_id")) in self._over
        )
        ended = True
        if item.id not in self._ended and not over:
            await self._attempt(
                item, self._turns.chat(item, reply=self._turns.waits(item))
            )
            ended = await self._end(item.id)
        # After the mark of the end: a second attempt must show the same change.
        await self._turns.settle(item, ended=ended)
        self._refused.pop(item.id, None)
        self._paid.pop(item.id, None)
        # For an item that the operator stopped, this confirms the end of the turn.
        await self._ack(item.ack)

    async def _end(self, item_id: str) -> bool:
        """Note that the work of the item is done. True when that is on the disk."""
        assert self._inbox is not None  # noqa: S101 - each item is of an inbox
        return await asyncio.to_thread(self._inbox.ended.add, item_id)

    async def _ack(self, ack: Callable[[], None]) -> None:
        try:
            await must_arrive(ack)
        except ChannelUnavailableError:
            raise
        except ChannelError as err:
            # The item expired or failed in the app. The work is done.
            log.info("the app refused an ack: %s", log_cause(err))
