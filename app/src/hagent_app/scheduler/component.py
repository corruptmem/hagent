"""The scheduler: time triggers and event triggers (TASK-160).

Design section 12. Terms:

- **Trigger**: an item of an agent that starts an invocation of it. A
  pipeline agent makes one with the ``self`` tools; ``agent.toml`` declares
  the triggers of a code agent. A **time trigger** fires at a cron
  expression, at a fixed interval, or once (a one-off time). An **event
  trigger** fires on HA state changes of named entities or on an HA event
  type, after its debounce.
- **Delivery**: where the invocation of a trigger goes. ``code`` invokes
  the code: the source ``schedule`` (a time trigger) or ``event`` (an
  event trigger) goes to handle() of a code agent or to the handlers of a
  pipeline agent. ``conversation`` starts an LLM turn without the code: a
  code agent gets a ``trigger`` wake reason (``conversation``, set by the
  app); a pipeline agent gets an invocation with the source ``review`` and
  the review reason ``trigger``, which skips the handlers. The
  ``instructions`` of the trigger travel with each delivery.
- **Review mark**: a time trigger with code delivery and ``review: true``
  marks its invocations as reviews (task-59): the data gets ``review``
  with the reason ``schedule``. The invocation keeps the source
  ``schedule`` and goes through the handlers, so a handler that matches
  ``data.review`` answers it. If it reaches the fallback, the fallback gets
  the effective wake-up note as its request text.
- **Job**: one APScheduler entry. The job ID is ``item:<item ID>`` for a
  time trigger.
- **Own write**: a state change that a service call of the subscriber
  caused. ``OwnWriteTracker`` finds it through the HA context ID.

The limits of the core apply to each trigger and each delivery: the
minimum interval, the maximum count and the debounce. A turned-off agent
gets no delivery: the scheduler records the skip.

APScheduler 3 runs the jobs. The job store (``jobstore.py``) keeps the jobs
in memory. A writer thread writes them to a separate SQLite file, so no
SQLite commit runs on the event loop (TASK-188). The table
``scheduler_items`` is the source of truth: on each start, the component
makes the job store match it. The component applies the missed-run policy
itself before APScheduler starts, because APScheduler reads the wall clock
directly and a test cannot replace it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any, Protocol
from zoneinfo import ZoneInfo

import tzlocal
from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from hagent_app.agents import Agent, AgentReader
from hagent_app.common.author import change_author
from hagent_app.common.reviews import REVIEW_KEY, TRIGGER_REVIEW, WAKE_UP_SOURCE
from hagent_app.ha.client import HACommandError, HATooLargeError
from hagent_app.harness.descriptor import Feature, has
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.own_writes import Classified, OwnWriteTracker
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.scheduler import store
from hagent_app.scheduler.config import SchedulerConfig
from hagent_app.scheduler.cron import cron_trigger, min_gap_seconds
from hagent_app.scheduler.jobstore import WriteBehindJobStore, load_rows
from hagent_app.scheduler.redact import redact
from hagent_app.scheduler.specs import (
    DENIED_EVENT_TYPES,
    MAX_TIMER_DELAY,
    RADIO_EVENT_TYPE,
    SPEC_CHECKS,
    check_radio_trigger,
    event_type_of,
    radio_debounce_floor,
    radio_max_wait,
    radio_passes,
    time_kind,
)
from hagent_app.storage import transaction
from hagent_app.tools.base import ToolContext, ToolEnv
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import (
    AgentStateStore,
    Guard,
    ItemStore,
    StateKind,
    StoreError,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.ha.client import HAError, Subscription
    from hagent_app.storage import Database
    from hagent_app.tools import ToolsComponent

_LOG = logging.getLogger(__name__)

type Clock = Callable[[], datetime]
type Payload = tuple[Mapping[str, Any], str]
# The conversation delivery of a code agent (TASK-160): the agent, the
# trigger block of the wake reason. The app sets it to the wake service.
type ConversationSink = Callable[[Agent, dict[str, Any]], Awaitable[None]]

JOB_FUNC = "hagent_app.scheduler.component:fire_job"
TICK_SECONDS = 0.5
PRUNE_SECONDS = 3600.0
# The wait before a new subscribe when HA did not answer the last one.
SYNC_RETRY_SECONDS = 60
_CATCH_UP_LIMIT = 100_000
# The wait for the job store writer at the stop. It must stay below the
# stop budget of a component (``app.COMPONENT_STOP_SECONDS``, 5 s).
_CLOSE_SECONDS = 4.0

# Running components by installation ID. APScheduler stores each job with a
# text reference to ``fire_job`` and plain keyword arguments, so a job finds
# its component through this map after a restart. Tests run several apps in
# one process, each with its own installation ID.
_RUNNING: dict[str, SchedulerComponent] = {}
# The review reason of a time trigger with ``review: true`` (task-59).
SCHEDULE_REVIEW = "schedule"


async def fire_job(key: str, job_id: str) -> None:
    """The APScheduler job function: fire one job of one component."""
    component = _RUNNING.get(key)
    if component is None:
        _LOG.warning("job %s fired with no running scheduler", job_id)
        return
    await component.fire(job_id)


# The margin after the minimum interval before a deferred run fires.
DEFER_MARGIN_SECONDS = 1.0


@dataclass(slots=True)
class _Waiting:
    """A schedule run that waits for the minimum interval of its agent."""

    due: datetime
    count: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


# The fields of a trigger spec that the trigger block repeats, so that a
# receiver (and the trigger card of the chat) sees the time or the event
# without another request.
_TIME_FIELDS = ("cron", "every_seconds")
_EVENT_FIELDS = (
    "entity_ids",
    "event_type",
    "radio_events",
    "identity",
    "address",
    "first",
    "reasons",
)


def spec_block(
    item_id: str,
    declared_id: str | None,
    spec: Mapping[str, Any],
    *,
    run_at: str | None = None,
    debounce: float | None = None,
) -> dict[str, Any]:
    """The trigger block of a spec: the ID (the declared ID of a code
    agent), the type, the delivery, the review mark (only when set), the
    instructions, the note, the time
    (``cron``, ``every_seconds``, or ``at`` for a one-off) or the event
    (``entity_ids`` or ``event_type``, and the effective
    ``debounce_seconds``), and the spec ``data``."""
    block: dict[str, Any] = {
        "id": declared_id or item_id,
        "item_id": item_id,
        "type": spec["type"],
        "deliver": spec.get("deliver", "code"),
    }
    if spec.get("review"):
        block["review"] = True
    for key in ("instructions", "note"):
        if spec.get(key):
            block[key] = spec[key]
    for key in _TIME_FIELDS if spec["type"] == "time" else _EVENT_FIELDS:
        if key in spec:
            block[key] = spec[key]
    if spec["type"] == "time" and not any(k in spec for k in _TIME_FIELDS):
        at = run_at or spec.get("at")
        if at is not None:
            block["at"] = at
    if spec["type"] == "event":
        block["debounce_seconds"] = (
            debounce if debounce is not None else spec.get("debounce_seconds")
        )
        if block["debounce_seconds"] is None:
            del block["debounce_seconds"]
    if "data" in spec:
        block["data"] = spec["data"]
    return block


def trigger_block(
    item: store.Item,
    due: datetime | None = None,
    count: int = 1,
    *,
    debounce: float | None = None,
) -> dict[str, Any]:
    """The trigger block of a delivery (``spec_block``) with the due time
    and the count of merged due times."""
    block = spec_block(
        item.id, item.declared_id, item.spec, run_at=item.run_at, debounce=debounce
    )
    if due is not None:
        block["due_at"] = _iso(due)
        block["missed_count"] = count
    return block


def _schedule_request(
    item: store.Item, source: str, due: datetime, count: int
) -> InvocationRequest:
    """The code delivery of one run of a time trigger. The data keeps the
    ``schedule`` block of the versions before TASK-160, so that handlers
    and agent code that match on it keep working."""
    spec = item.spec
    schedule = {
        "id": item.id,
        "type": time_kind(spec),
        "due_at": _iso(due),
        "missed_count": count,
    }
    if item.declared_id is not None:
        # A code agent matches on the ID of its agent.toml.
        schedule["id"] = item.declared_id
        schedule["item_id"] = item.id
    for key in ("cron", "every_seconds", "note"):
        if key in spec:
            schedule[key] = spec[key]
    data: dict[str, Any] = {
        "schedule": schedule,
        "trigger": trigger_block(item, due, count),
    }
    if "data" in spec:
        data["data"] = spec["data"]
    caller: dict[str, Any] = {"schedule_id": item.id, "trigger_id": item.id}
    if spec.get("review"):
        # The review mark (task-59): ``data.review`` and the mark of the
        # scheduler in the caller data, which ``InvocationRequest.app_review``
        # needs, so that only the app can make a schedule review.
        data[REVIEW_KEY] = {"reason": SCHEDULE_REVIEW}
        caller[REVIEW_KEY] = SCHEDULE_REVIEW
    return InvocationRequest(item.agent_id, source, data=data, caller=caller)


def _review_request(
    item: store.Item,
    due: datetime,
    count: int,
    extra: Mapping[str, Any] | None,
    *,
    debounce: float | None = None,
) -> InvocationRequest:
    """The conversation delivery of a trigger to a pipeline agent: the
    source ``review`` with the reason ``trigger`` skips the handlers. The
    instructions are the request text; without them the effective wake-up
    note applies (``agents/prompts.py``)."""
    block = trigger_block(item, due, count, debounce=debounce)
    if extra:
        block.update(extra)
    data: dict[str, Any] = {REVIEW_KEY: {"reason": TRIGGER_REVIEW, "trigger": block}}
    if "data" in item.spec:
        data["data"] = item.spec["data"]
    return InvocationRequest(
        item.agent_id,
        WAKE_UP_SOURCE,
        text=item.spec.get("instructions"),
        data=data,
        caller={REVIEW_KEY: TRIGGER_REVIEW, "trigger_id": item.id},
    )


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


class Handle(Protocol):
    """The handle of a submitted invocation (``InvocationHandle``)."""

    @property
    def invocation_id(self) -> str:
        """The invocation ID."""
        ...

    async def result(self) -> InvocationResult:
        """The final result."""
        ...


class Router(Protocol):
    """The router entry point (``RouterComponent.submit``)."""

    async def submit(self, request: InvocationRequest) -> Any:
        """Accept one invocation and return its handle."""
        ...


@dataclass(slots=True)
class _Sub:
    """One subscription in the in-memory index."""

    item_id: str
    agent_id: str
    spec: dict[str, Any]
    event_type: str
    entity_ids: frozenset[str]
    include_own_writes: bool
    debounce: float
    # The ID in agent.toml of a code agent (task-66.6), or None.
    declared_id: str | None = None
    pending: list[Classified[Payload]] = field(default_factory=list)
    timer: asyncio.TimerHandle | None = None
    # The loop time of the first pending event of a radio trigger: its
    # quiet-period debounce waits at most ``radio_max_wait`` from it.
    first_at: float | None = None
    # A conversation delivery waits for the minimum interval (TASK-160):
    # the buffer is held, and ``extra`` counts the changes that it dropped.
    held: bool = False
    extra: int = 0
    # The reason why HA refused the event type, when a record has it.
    refused: str | None = None


class RadioEvents(Protocol):
    """The derived events of the radio store (``RadioStore``, TASK-254.3)."""

    def subscribe_events(
        self, listener: Callable[[Sequence[Any]], None]
    ) -> Callable[[], None]:
        """Call ``listener`` on the loop with the events of each write."""
        ...


def radio_event(event: Any) -> dict[str, Any]:
    """The event form of one ``RadioEvent`` for the index and the
    delivery: ``event_type`` ``RADIO_EVENT_TYPE`` and the event fields as
    ``data``."""
    data = dict(event.as_dict())
    at = data.get("at")
    fired = (
        datetime.fromtimestamp(at, UTC).isoformat()
        if isinstance(at, int | float)
        else None
    )
    return {"event_type": RADIO_EVENT_TYPE, "data": data, "time_fired": fired}


class _CallObserver:
    """The ``ServiceCallObserver`` of the tool executor."""

    def __init__(self, component: SchedulerComponent) -> None:
        self._component = component

    def call_started(self, agent_id: str) -> int:
        tracker = self._component.tracker
        return 0 if tracker is None else tracker.call_started(agent_id)

    def call_finished(self, token: int, context_id: str | None) -> None:
        tracker = self._component.tracker
        if tracker is None or token == 0:
            return
        try:
            released = tracker.call_finished(token, context_id)
        except KeyError:
            return  # The tracker restarted during the call.
        self._component.handle_classified(released)


class SchedulerStateStore:
    """The ``AgentStateStore`` of the ``self`` tools.

    It holds schedules and subscriptions. Rules belong to task-13: set
    ``rules`` to its store. Until then, rule calls fail with
    ``not_supported``.
    """

    def __init__(self, component: SchedulerComponent) -> None:
        self._component = component
        self.rules: AgentStateStore | None = None
        # The managed outputs (task-64): ``OutputsComponent``.
        self.outputs: ItemStore | None = None

    def _rules(self) -> AgentStateStore:
        if self.rules is None:
            raise StoreError("not_supported", "rules are not supported yet")
        return self.rules

    def _other(self, kind: StateKind) -> ItemStore | None:
        """The store of a kind that the scheduler does not hold."""
        if kind == "rule":
            return self._rules()
        if kind in {"output", "device"}:
            if self.outputs is None:
                raise StoreError("not_supported", "outputs are not supported yet")
            return self.outputs
        return None

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        if kind == "rule":
            # The tools call owner() inside the scope check. With no rule
            # store, no agent owns a rule: the tools return not_owner.
            if self.rules is None:
                return None
            return await self.rules.owner(kind, item_id)
        if kind in {"output", "device"}:
            if self.outputs is None:
                return None
            return await self.outputs.owner(kind, item_id)
        item = await self._component.get_item(item_id)
        return item.agent_id if item is not None and item.kind == kind else None

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        other = self._other(kind)
        if other is not None:
            return await other.list_items(agent_id, kind)
        return await self._component.list_public(agent_id, kind)

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        other = self._other(kind)
        if other is not None:
            return await other.create(agent_id, kind, spec, guard=guard)
        return await self._component.create_item(agent_id, kind, spec, guard=guard)

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        other = self._other(kind)
        if other is not None:
            return await other.update(agent_id, kind, item_id, spec, guard=guard)
        return await self._component.update_item(
            agent_id, kind, item_id, spec, guard=guard
        )

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        other = self._other(kind)
        if other is not None:
            await other.set_enabled(agent_id, kind, item_id, enabled, guard=guard)
            return
        await self._component.set_item_enabled(
            agent_id, kind, item_id, enabled, guard=guard
        )

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        other = self._other(kind)
        if other is not None:
            await other.delete(agent_id, kind, item_id, guard=guard)
            return
        await self._component.delete_item(agent_id, kind, item_id, guard=guard)

    async def reorder_rules(self, agent_id: str, rule_ids: Sequence[str]) -> list[str]:
        """Set the order of the agent's rules (task-13)."""
        return await self._rules().reorder_rules(agent_id, rule_ids)

    async def apply_changes(
        self, agent_id: str, changes: Sequence[Mapping[str, Any]], *, reason: str
    ) -> dict[str, Any]:
        """Apply several handler changes as one pipeline version (task-51.3)."""
        return await self._rules().apply_changes(agent_id, changes, reason=reason)

    async def rollback_rule(
        self, agent_id: str, rule_id: str, version: int
    ) -> dict[str, Any]:
        """Roll one of the agent's rules back (task-13)."""
        return await self._rules().rollback_rule(agent_id, rule_id, version)

    async def backtest_rule(
        self, agent: Any, rule_id: str, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run a backtest of one of the agent's rules (task-14)."""
        return await self._rules().backtest_rule(agent, rule_id, options)

    async def set_rule_state(
        self, agent_id: str, rule_id: str, state: Any, *, guard: Any = None
    ) -> dict[str, Any]:
        """Set the state of one of the agent's rules (task-42)."""
        return await self._rules().set_rule_state(agent_id, rule_id, state, guard=guard)

    async def invocation_owner(self, invocation_id: str) -> str | None:
        """The agent of an invocation (task-42)."""
        return await self._rules().invocation_owner(invocation_id)

    async def test_template(
        self, agent: Any, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Render one rule template for the agent (task-42)."""
        return await self._rules().test_template(agent, options)


class SchedulerComponent:
    """Runs the time triggers and the event triggers (design section 12).

    ``default_components()`` sets ``tools.agent_state`` to ``state_store``
    and ``tools.calls`` to ``calls``. Start the component after the router:
    the missed-run policy submits invocations during ``start``.
    """

    name = "scheduler"

    def __init__(
        self,
        router: Router,
        tools: ToolsComponent | None = None,
        events: ChangeEvents | None = None,
        *,
        clock: Clock = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._router = router
        self._tools = tools
        self._events = events
        self._clock = clock
        self._monotonic = monotonic
        self.state_store = SchedulerStateStore(self)
        self.calls = _CallObserver(self)
        self.tracker: OwnWriteTracker[Payload] | None = None
        self._ctx: AppContext | None = None
        self._config = SchedulerConfig()
        self._tz: tzinfo = UTC
        self._key = ""
        self._scheduler: AsyncIOScheduler | None = None
        self._store: WriteBehindJobStore | None = None
        self._agents: dict[str, Agent] = {}
        # The conversation delivery of a code agent (TASK-160). Without it,
        # such a delivery records ``skipped_unavailable``.
        self.conversation: ConversationSink | None = None
        self._subs: dict[str, _Sub] = {}
        self._by_entity: dict[str, set[str]] = {}
        self._ha_subs: dict[str, Subscription] = {}
        # The event types that HA refused, with the reason. The next connect
        # tries them again.
        self._refused: dict[str, str] = {}
        # When the next tick subscribes again, after HA did not answer.
        self._sync_at: float | None = None
        self._listening = False
        self._ha_lock = asyncio.Lock()
        self._queue: asyncio.Queue[Mapping[str, Any]] = asyncio.Queue()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._loops: list[asyncio.Task[None]] = []
        self._unsubscribe: Callable[[], None] | None = None
        # The derived events of the radio store (TASK-254.3). ``app.py``
        # sets it. The radio triggers need no HA subscription.
        self.radio: RadioEvents | None = None
        self._radio_off: Callable[[], None] | None = None
        # The waiting schedule runs of each agent (``_hold``): at most one
        # for each item, and one release task for each agent. ``sleep``
        # waits for a free slot; a test replaces it.
        self._waiting: dict[str, dict[str, _Waiting]] = {}
        self._waiters: dict[str, asyncio.Task[Any]] = {}
        self.sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    # ------------------------------------------------------------ life

    async def start(self, ctx: AppContext) -> None:
        """Restore the jobs and subscriptions, and apply the missed-run policy."""
        self._ctx = ctx
        self._config = ctx.config.section("scheduler", SchedulerConfig)
        self._tz = (
            ZoneInfo(self._config.timezone)
            if self._config.timezone
            else tzlocal.get_localzone()
        )
        self._key = ctx.installation_id
        self.tracker = OwnWriteTracker(
            hold=self._config.own_write_hold_seconds,
            ttl=self._config.own_write_ttl_seconds,
            clock=self._monotonic,
        )
        # The job store keeps the jobs in memory. A writer thread writes
        # them to the file (TASK-188): no SQLite commit runs on the loop.
        path = ctx.config.data_dir / self._config.job_store
        rows = await asyncio.to_thread(load_rows, path)
        self._store = WriteBehindJobStore(path, rows)
        self._scheduler = AsyncIOScheduler(
            jobstores={"default": self._store},
            executors={"default": AsyncIOExecutor()},
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": int(self._config.missed_run_grace_seconds),
            },
            timezone=self._tz,
        )
        _RUNNING[self._key] = self
        self._scheduler.add_listener(self._on_missed, EVENT_JOB_MISSED)
        # Paused: the job store is open, but no job runs before the catch-up.
        self._scheduler.start(paused=True)
        await self._prune()
        agents = await self._reader.list_agents()
        self._agents = {a.id: a for a in agents}
        await self._reconcile()
        await self._catch_up()
        self._scheduler.resume()
        if not self._listening:
            # Before the first subscribe, so that no refusal gets lost. The
            # client has no call to remove a listener.
            self._listening = True
            ctx.ha.add_connect_listener(self._on_connect)
        for item in await self._db.run(store.list_items):
            if item.enabled and _is_event(item):
                self._index(item)
        await self._sync_ha()
        self._loops = [
            asyncio.create_task(self._consume()),
            asyncio.create_task(self._tick()),
        ]
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        if self.radio is not None:
            self._radio_off = self.radio.subscribe_events(self._on_radio)

    async def stop(self) -> None:
        """Stop the jobs and the subscriptions."""
        if self._radio_off is not None:
            self._radio_off()
            self._radio_off = None
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for task in [*self._loops, *self._tasks]:
            task.cancel()
        for task in [*self._loops, *self._tasks]:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._loops = []
        self._tasks.clear()
        self._waiting.clear()
        self._waiters.clear()
        for sub in self._subs.values():
            if sub.timer is not None:
                sub.timer.cancel()
        self._subs.clear()
        self._by_entity.clear()
        if self._ctx is not None:
            for ha_sub in self._ha_subs.values():
                with contextlib.suppress(Exception):
                    await self._ctx.ha.unsubscribe(ha_sub)
        self._ha_subs.clear()
        self._refused.clear()
        self._sync_at = None
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
        # Clear the state before the wait for the writer: the app can cancel
        # the stop at its time limit.
        if _RUNNING.get(self._key) is self:
            del _RUNNING[self._key]
        self.tracker = None
        self._ctx = None
        if self._store is not None:
            store_, self._store = self._store, None
            await self._close_store(store_)

    async def _close_store(self, store_: WriteBehindJobStore) -> None:
        stopped = False
        try:
            stopped = await asyncio.to_thread(store_.close, _CLOSE_SECONDS)
        finally:
            if not stopped:
                _LOG.warning(
                    "scheduler job store: the writer did not stop in time; "
                    "%d changes are not written",
                    store_.pending(),
                )

    @property
    def _db(self) -> Database:
        if self._ctx is None:
            raise StoreError("unavailable", "the scheduler is not running")
        return self._ctx.db

    @property
    def _reader(self) -> AgentReader:
        return AgentReader(self._db)

    @property
    def _jobs(self) -> AsyncIOScheduler:
        if self._scheduler is None:
            raise StoreError("unavailable", "the scheduler is not running")
        return self._scheduler

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            _LOG.error("scheduler task failed", exc_info=task.exception())

    # ------------------------------------------------------------ jobs

    def _trigger(self, item: store.Item) -> tuple[BaseTrigger, str]:
        spec = item.spec
        kind = time_kind(spec)
        if kind == "timer":
            assert item.run_at is not None  # noqa: S101 - set for each timer
            return DateTrigger(run_date=_parse(item.run_at)), f"timer {item.run_at}"
        if kind == "interval":
            every = int(spec["every_seconds"])
            trigger = IntervalTrigger(seconds=every, timezone=self._tz)
            return trigger, f"interval {every}"
        return cron_trigger(spec["cron"], self._tz), f"cron {spec['cron']} {self._tz}"

    def _wanted(self, items: list[store.Item]) -> dict[str, tuple[BaseTrigger, str]]:
        wanted: dict[str, tuple[BaseTrigger, str]] = {}
        for item in items:
            if not item.enabled or not _is_time(item):
                continue
            try:
                wanted[f"item:{item.id}"] = self._trigger(item)
            except Exception:
                # One bad item (for example a cron expression that the
                # trigger refuses) must never stop the other schedules.
                _LOG.exception(
                    "skipping time trigger %s of agent %s: its trigger fails",
                    item.id,
                    item.agent_id,
                )
        return wanted

    def _put_job(self, job_id: str, trigger: BaseTrigger, signature: str) -> None:
        """Add a job, or replace it if its trigger changed."""
        scheduler = self._jobs
        job = scheduler.get_job(job_id)
        if job is not None and job.name == signature:
            return
        scheduler.add_job(
            JOB_FUNC,
            trigger=trigger,
            id=job_id,
            name=signature,
            kwargs={"key": self._key, "job_id": job_id},
            replace_existing=True,
        )

    def _drop_job(self, job_id: str) -> None:
        if self._scheduler is not None and self._scheduler.get_job(job_id):
            self._scheduler.remove_job(job_id)

    async def _reconcile(self) -> None:
        """Make the job store match ``scheduler_items``. A job of an older
        version that no item wants goes, for example a ``wake:`` job of the
        minimum wake-up that TASK-160 removed."""
        items = await self._db.run(store.list_items)
        wanted = self._wanted(items)
        for job in self._jobs.get_jobs():
            if job.id not in wanted:
                self._jobs.remove_job(job.id)
        for job_id, (trigger, signature) in wanted.items():
            self._put_job(job_id, trigger, signature)

    async def _catch_up(self) -> None:
        """Apply the missed-run policy of design section 12.

        A job that was due while the app was stopped runs once if its last
        due time is less than ``missed_run_grace_seconds`` late. Otherwise
        the component records a skip. Several missed due times of one job
        count as one run. A conversation trigger runs once whatever the
        delay (TASK-160): a late turn is better than a lost wake-up, and the
        turn merges the missed due times.
        """
        now = self._clock()
        grace = self._config.missed_run_grace_seconds
        items = {i.id: i for i in await self._db.run(store.list_items)}
        for job in self._jobs.get_jobs():
            due: datetime | None = job.next_run_time
            if due is None or due > now:
                continue
            latest, upcoming, count = self._missed(job, due, now)
            late = (now - latest).total_seconds()
            item = items.get(job.id.partition(":")[2])
            if late < grace or (item is not None and _to_conversation(item)):
                await self.fire(job.id, due=latest, missed_count=count)
            else:
                await self._skip_missed(job.id, latest, count)
            current = self._jobs.get_job(job.id)
            if current is None:
                continue
            if upcoming is None:
                self._jobs.remove_job(job.id)
                await self._timer_done(job.id)
            else:
                current.modify(next_run_time=upcoming)

    @staticmethod
    def _missed(
        job: Job, due: datetime, now: datetime
    ) -> tuple[datetime, datetime | None, int]:
        """The last missed due time, the next future due time, and the count."""
        latest, count = due, 1
        upcoming: datetime | None = None
        while count < _CATCH_UP_LIMIT:
            upcoming = job.trigger.get_next_fire_time(
                latest, latest + timedelta(microseconds=1)
            )
            if upcoming is None or upcoming > now:
                break
            latest, count = upcoming, count + 1
        else:
            upcoming = job.trigger.get_next_fire_time(latest, now)
        return latest, upcoming, count

    async def _skip_missed(self, job_id: str, due: datetime, count: int) -> None:
        owner = await self._job_owner(job_id)
        if owner is None:
            return
        agent_id, item_id, source = owner
        at = _iso(self._clock())
        await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=agent_id,
                item_id=item_id,
                source=source,
                due_at=_iso(due),
                at=at,
                status="skipped_missed",
                missed_count=count,
            )
        )
        _LOG.info("skipped job %s: %d missed due times", job_id, count)

    async def _job_owner(self, job_id: str) -> tuple[str, str | None, str] | None:
        _, _, ident = job_id.partition(":")
        item = await self._db.run(lambda c: store.get_item(c, ident))
        if item is None:
            return None
        return item.agent_id, item.id, _run_source(item)

    async def _timer_done(self, job_id: str) -> None:
        kind, _, ident = job_id.partition(":")
        if kind != "item":
            return
        item = await self._db.run(lambda c: store.get_item(c, ident))
        if item is not None and _is_time(item) and time_kind(item.spec) == "timer":
            await self._db.run(lambda c: store.delete_item(c, ident))

    def _on_missed(self, event: JobExecutionEvent) -> None:
        """APScheduler missed a job while the app ran (a stalled loop)."""
        self._spawn(self._missed_at_runtime(event.job_id, event.scheduled_run_time))

    async def _missed_at_runtime(self, job_id: str, due: datetime) -> None:
        await self._skip_missed(job_id, due, 1)
        if self._scheduler is not None and self._scheduler.get_job(job_id) is None:
            await self._timer_done(job_id)

    async def fire(
        self, job_id: str, *, due: datetime | None = None, missed_count: int = 1
    ) -> None:
        """Run one job: submit its invocation, or record why not."""
        due = due or self._clock()
        kind, _, ident = job_id.partition(":")
        if kind == "item":
            await self._fire_item(ident, due, missed_count)
        else:
            # A job of an older version, for example ``wake:`` (TASK-160).
            self._drop_job(job_id)

    async def _fire_item(self, item_id: str, due: datetime, count: int) -> None:
        item = await self._db.run(lambda c: store.get_item(c, item_id))
        if item is None or not item.enabled or not _is_time(item):
            self._drop_job(f"item:{item_id}")
            self._unwait(item_id)
            return
        spec = item.spec
        source = _run_source(item)
        agent = await self._reader.get(item.agent_id)
        waits = False
        try:
            if agent is None:
                return
            waiting = self._waiting.get(agent.id, {})
            held = waiting.get(item.id)
            if not agent.enabled:
                # A turned-off agent gets no run (TASK-78). A waiting run of
                # the item goes too, so that ``_release`` ends.
                if held is not None:
                    waiting.pop(item.id, None)
                    due, count = min(due, held.due), count + held.count
                await self._skip_agent_off(agent.id, item.id, source, due, count)
                return
            wait = await self._wait_for_slot(agent)
            if wait is not None:
                waits = await self._hold(
                    agent.id, item, source=source, due=due, count=count, wait=wait
                )
                return
            if held is not None:
                # The slot is free before the waiting run fired: this run
                # takes it over, with the earlier due time.
                waiting.pop(item.id, None)
                due, count = min(due, held.due), count + held.count
            await self._deliver_time(agent, item, due, count)
        finally:
            if time_kind(spec) == "timer" and not waits:
                self._drop_job(f"item:{item.id}")
                await self._db.run(lambda c: store.delete_item(c, item.id))

    async def _deliver_time(
        self, agent: Agent, item: store.Item, due: datetime, count: int
    ) -> None:
        """Deliver one run of a time trigger to the code or the
        conversation."""
        source = _run_source(item)
        if not _to_conversation(item):
            request = _schedule_request(item, source, due, count)
            await self._submit(request, item.id, source, due, count)
        elif has(agent.definition, Feature.CONVERSATION):
            await self._wake(agent, item, trigger_block(item, due, count), due, count)
        else:
            request = _review_request(item, due, count, None)
            await self._submit(request, item.id, source, due, count)

    async def _wake(
        self,
        agent: Agent,
        item: store.Item,
        block: dict[str, Any],
        due: datetime,
        count: int,
    ) -> tuple[str, str | None]:
        """Give a trigger to the conversation of a code agent: a
        ``trigger`` wake reason. Return the status of the run row and the
        error code. The run counts as submitted, so the minimum interval
        applies to it as to a code delivery."""
        at = _iso(self._clock())
        status = "submitted"
        code: str | None = None
        sink = self.conversation
        try:
            if sink is None:
                status, code = "skipped_unavailable", "no_conversation"
            else:
                await sink(agent, block)
        except Exception as err:
            _LOG.warning("cannot wake agent %s for a trigger: %s", agent.id, err)
            status, code = "skipped_unavailable", type(err).__name__
        await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=agent.id,
                item_id=item.id,
                source=_run_source(item),
                due_at=_iso(due),
                at=at,
                status=status,
                missed_count=count,
                result_code=code,
            )
        )
        return status, code

    async def _wait_for_slot(self, agent: Agent) -> float | None:
        """The seconds until the agent may have its next schedule run.

        ``None`` when it may run now. The minimum interval
        (``scheduling.min_interval_seconds``) counts from the last schedule
        run of the agent.
        """
        last = await self._db.run(lambda c: store.last_scheduled_run(c, agent.id))
        if last is None:
            return None
        minimum = agent.effective.scheduling.min_interval_seconds
        left = minimum - (self._clock() - _parse(last)).total_seconds()
        return left if left > 0 else None

    async def _hold(  # noqa: PLR0913
        self,
        agent_id: str,
        item: store.Item,
        *,
        source: str,
        due: datetime,
        count: int,
        wait: float,
    ) -> bool:
        """Keep a run that comes too soon until the slot is free (task-51.3).

        Return True if the run waits. The rules:

        - At most one run of each item waits. A further fire of the item
          joins it: the waiting run keeps the earliest due time and counts
          each due time in ``missed_count``.
        - A run whose item fires again on its own before the slot is free
          does not wait: the next regular run takes its place
          (``skipped_min_interval``).
        - When the slot is free, the waiting run with the earliest due time
          of the agent runs first, through ``_fire_item`` again, so the
          item is read fresh (deleted, off).
        - ``scheduler_runs`` records each waiting run as ``deferred``. A
          waiting run lives in memory: a restart drops it, and the
          missed-run policy of section 12 applies to the item.
        """
        waiting = self._waiting.setdefault(agent_id, {})
        held = waiting.get(item.id)
        if held is not None:
            held.due = min(held.due, due)
            held.count += count
            return True
        status = "deferred"
        upcoming = self._next_due(item.id)
        start = self._clock() + timedelta(seconds=wait + DEFER_MARGIN_SECONDS)
        if upcoming is not None and upcoming <= start:
            status = "skipped_min_interval"
        await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=agent_id,
                item_id=item.id,
                source=source,
                due_at=_iso(due),
                at=_iso(self._clock()),
                status=status,
                missed_count=count,
            )
        )
        if status != "deferred":
            return False
        waiting[item.id] = _Waiting(due, count)
        _LOG.info("schedule %s comes too soon; it waits %.0f s", item.id, wait)
        if agent_id not in self._waiters:
            task = asyncio.create_task(self._release(agent_id))
            self._waiters[agent_id] = task
            self._tasks.add(task)
            task.add_done_callback(self._task_done)
        return True

    def _next_due(self, item_id: str) -> datetime | None:
        """The next regular due time of a schedule item, or ``None``."""
        if self._scheduler is None:
            return None
        job = self._scheduler.get_job(f"item:{item_id}")
        when: datetime | None = None if job is None else job.next_run_time
        return when

    def _unwait(self, item_id: str) -> None:
        for waiting in self._waiting.values():
            waiting.pop(item_id, None)

    async def _release(self, agent_id: str) -> None:
        """Fire the waiting runs of one agent, earliest due time first."""
        try:
            while waiting := self._waiting.get(agent_id):
                agent = await self._reader.get(agent_id)
                if agent is None:
                    waiting.clear()
                    break
                wait = await self._wait_for_slot(agent)
                if wait is not None:
                    await self.sleep(wait + DEFER_MARGIN_SECONDS)
                    continue
                item_id = min(waiting, key=lambda k: waiting[k].due)
                held = waiting[item_id]
                # _fire_item takes the waiting run over when it submits, and
                # drops it when the item is gone or off.
                await self._fire_item(item_id, held.due, 0)
        finally:
            self._waiters.pop(agent_id, None)
            if not self._waiting.get(agent_id):
                self._waiting.pop(agent_id, None)

    async def _submit(
        self,
        request: InvocationRequest,
        item_id: str | None,
        source: str,
        due: datetime,
        count: int,
    ) -> tuple[Handle | None, str | None]:
        """Submit one run and record its row. Return the handle, or
        ``None`` and the error code."""
        at = _iso(self._clock())
        try:
            handle: Handle = await self._router.submit(request)
        except Exception as err:
            _LOG.warning("cannot submit %s invocation: %s", source, err)
            code = type(err).__name__
            await self._db.run(
                lambda c: store.insert_run(
                    c,
                    agent_id=request.agent_id,
                    item_id=item_id,
                    source=source,
                    due_at=_iso(due),
                    at=at,
                    status="skipped_unavailable",
                    missed_count=count,
                    result_code=code,
                )
            )
            return None, code
        run_id = await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=request.agent_id,
                item_id=item_id,
                source=source,
                due_at=_iso(due),
                at=at,
                status="submitted",
                missed_count=count,
                invocation_id=handle.invocation_id,
            )
        )
        self._spawn(self._await_result(handle, run_id))
        return handle, None

    async def _skip_agent_off(
        self,
        agent_id: str,
        item_id: str | None,
        source: str,
        due: datetime,
        count: int,
    ) -> None:
        """Record a run of a turned-off agent. The router gets nothing."""
        await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=agent_id,
                item_id=item_id,
                source=source,
                due_at=_iso(due),
                at=_iso(self._clock()),
                status="skipped_agent_off",
                missed_count=count,
            )
        )
        _LOG.info("skipped %s run of agent %s: the agent is off", source, agent_id)

    async def _await_result(self, handle: Handle, run_id: int) -> None:
        result = await handle.result()
        await self._db.run(
            lambda c: store.finish_run(
                c, run_id, result_status=result.status, result_code=result.error_code
            )
        )

    async def next_due(self, agent_id: str | None = None) -> dict[str, str | None]:
        """The next due time of each time trigger, of one agent or of all
        agents, by item ID. An item with no job (off, or an event trigger)
        is missing."""
        found: dict[str, str | None] = {}
        if self._scheduler is None:
            return found
        for job in self._scheduler.get_jobs():
            kind, _, ident = job.id.partition(":")
            if kind != "item":
                continue
            when = job.next_run_time
            found[ident] = None if when is None else _iso(when)
        if agent_id is None:
            return found
        items = await self._db.run(lambda c: store.list_items(c, agent_id=agent_id))
        own = {item.id for item in items}
        return {k: v for k, v in found.items() if k in own}

    async def next_conversation(self, agent_id: str) -> datetime | None:
        """The earliest next due time of the enabled time triggers of the
        agent that deliver to the conversation, or ``None``. The cache
        check of the wake service uses it (TASK-160)."""
        if self._scheduler is None:
            return None
        items = await self._db.run(lambda c: store.list_items(c, agent_id=agent_id))
        times: list[datetime] = []
        for item in items:
            if not (item.enabled and _is_time(item) and _to_conversation(item)):
                continue
            job = self._scheduler.get_job(f"item:{item.id}")
            if job is not None and job.next_run_time is not None:
                times.append(job.next_run_time)
        return min(times, default=None)

    # ---------------------------------------------------- agent changes

    def _on_change(self, event: ChangeEvent) -> None:
        if event.topic == "agents":
            self._spawn(self._agent_changed(event.id, event.action))

    async def _agent_changed(self, agent_id: str, action: str) -> None:
        agent = None if action == "deleted" else await self._reader.get(agent_id)
        if agent is None:
            self._agents.pop(agent_id, None)
            ids = await self._db.run(lambda c: store.delete_agent_items(c, agent_id))
            for item_id in ids:
                self._drop_job(f"item:{item_id}")
                self._unindex(item_id)
            await self._sync_ha()
            return
        self._agents[agent_id] = agent

    # ------------------------------------------------------ the store

    async def get_item(self, item_id: str) -> store.Item | None:
        """One item, or ``None``."""
        return await self._db.run(lambda c: store.get_item(c, item_id))

    async def agent_items(self, agent_id: str) -> list[store.Item]:
        """Each trigger of one agent, oldest first."""
        return await self._db.run(lambda c: store.list_items(c, agent_id=agent_id))

    def tool_env(self) -> ToolEnv | None:
        """The tool environment of the scope checks, or ``None`` before the
        tools start."""
        return self._tool_env()

    def check_schedule(self, agent: Agent, spec: Mapping[str, Any]) -> None:
        """Check the time limits of a time trigger for the definition of ``agent``:
        the minimum interval, and a cron expression that fires. Raise
        ``StoreError``."""
        self._check_schedule(agent, spec)

    async def _owned(self, agent_id: str, kind: str, item_id: str) -> store.Item:
        item = await self.get_item(item_id)
        if item is None or item.agent_id != agent_id or item.kind != kind:
            raise StoreError("not_owner", f"the {kind} does not belong to the agent")
        return item

    def _check_spec(self, agent: Agent, spec: Mapping[str, Any]) -> str | None:
        """The time limits of a time trigger, or nothing for an event
        trigger. Return the due time of a one-off trigger."""
        if spec.get("type") != "time":
            return None
        return self._check_schedule(agent, spec)

    def _public(self, item: store.Item) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": item.id,
            "item_id": item.id,
            "kind": item.kind,
            "description": _describe(item),
            "type": item.spec.get("type"),
            "deliver": item.spec.get("deliver", "code"),
            "enabled": item.enabled,
            "spec": item.spec,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }
        if _is_time(item):
            job = (
                None
                if self._scheduler is None
                else self._scheduler.get_job(f"item:{item.id}")
            )
            next_run = None if job is None else job.next_run_time
            data["next_run_at"] = None if next_run is None else _iso(next_run)
        else:
            data["debounce_seconds"] = self._debounce(item.agent_id, item.spec)
            refused = self._refused.get(event_type_of(item.spec))
            if refused is not None and item.enabled:
                data["error"] = f"HA refuses this event type: {refused}"
        return data

    async def list_public(self, agent_id: str, kind: str) -> list[dict[str, Any]]:
        """The items of one kind that the agent owns, for ``self.list``."""
        items = await self._db.run(
            # ty: the state store sends only the kind of the scheduler here.
            lambda c: store.list_items(c, agent_id=agent_id, kind=kind)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        )
        return [self._public(item) for item in items]

    async def _agent(self, agent_id: str) -> Agent:
        agent = await self._reader.get(agent_id)
        if agent is None:
            raise StoreError("agent_not_found", "the agent does not exist")
        self._agents[agent_id] = agent
        return agent

    def _check_schedule(self, agent: Agent, spec: Mapping[str, Any]) -> str | None:
        """Check the time limits of a schedule. Return the timer due time."""
        now = self._clock()
        minimum = agent.effective.scheduling.min_interval_seconds
        kind = time_kind(spec)
        if kind == "timer":
            if "delay_seconds" in spec:
                run_at = now + timedelta(seconds=int(spec["delay_seconds"]))
            else:
                run_at = _parse(str(spec["at"]))
            ahead = (run_at - now).total_seconds()
            if ahead < minimum:
                raise StoreError(
                    "min_interval",
                    f"a one-off trigger must be at least {minimum} seconds in the "
                    "future",
                )
            if ahead > MAX_TIMER_DELAY:
                raise StoreError(
                    "too_far", "a one-off trigger must be at most 366 days ahead"
                )
            return _iso(run_at)
        if kind == "interval":
            every = int(spec["every_seconds"])
            if every < minimum:
                raise StoreError(
                    "min_interval",
                    f"the trigger fires {every} seconds apart; the minimum "
                    f"interval is {minimum} seconds",
                )
            return None
        trigger = cron_trigger(str(spec["cron"]), self._tz)
        if trigger.get_next_fire_time(None, now) is None:
            raise StoreError("never_fires", "the cron expression never fires")
        gap = min_gap_seconds(trigger, now)
        if gap is not None and gap < minimum:
            raise StoreError(
                "min_interval",
                f"the trigger fires {gap:.0f} seconds apart; the minimum "
                f"interval is {minimum} seconds",
            )
        return None

    async def create_item(  # noqa: PLR0913 - keyword-only options
        self,
        agent_id: str,
        kind: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
        declared_id: str | None = None,
        limits: Agent | None = None,
    ) -> dict[str, Any]:
        """Create a trigger, within the definition limits.

        ``guard`` runs in the same database call as the insert.
        ``declared_id`` is the ID of the item in agent.toml (task-66.6).
        ``limits`` is the agent whose scheduling limits apply, for the
        sync of a new agent.toml whose runtime is not stored yet
        (TASK-82.2). Else the stored agent applies.
        """
        agent = limits if limits is not None else await self._agent(agent_id)
        run_at = self._check_spec(agent, spec)
        limit = agent.effective.scheduling.max_schedules
        now = _iso(self._clock())

        def insert(conn: Any) -> store.Item:
            if guard is not None:
                guard(conn)
            return store.insert_item(
                conn,
                agent_id=agent_id,
                # ty: the state store sends only the kind of the scheduler here.
                kind=kind,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
                spec=spec,
                run_at=run_at,
                limit=limit,
                now=now,
                declared_id=declared_id,
            )

        try:
            item = await self._db.run(insert)
        except store.LimitError:
            raise StoreError(
                "limit_reached",
                f"the agent can have at most {limit} triggers",
            ) from None
        await self._activate(item)
        return self._public(item)

    async def update_item(  # noqa: PLR0913 - keyword-only options
        self,
        agent_id: str,
        kind: str,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
        limits: Agent | None = None,
    ) -> dict[str, Any]:
        """Replace the spec of an item that the agent owns.

        ``guard`` runs in the same transaction as the update. ``limits``
        is as for ``create_item``.

        A **protected** item (``spec.protected``, set by the review handover
        of task-51.3) keeps its cadence: the agent itself (the ``self``
        tools, author ``agent``) cannot change it. Another agent through
        the ``manage`` tools, in its scope, can. The agent can
        still turn it off or delete it.
        """
        current = await self._owned(agent_id, kind, item_id)
        if current.spec.get("protected") is True and change_author.get() == "agent":
            raise StoreError(
                "protected",
                "this trigger runs a model-call handler that the upgrade made "
                "from your old review loop; only the user can change its "
                "cadence. You can turn it off or delete it.",
            )
        agent = limits if limits is not None else await self._agent(agent_id)
        run_at = self._check_spec(agent, spec)
        now = _iso(self._clock())

        def update(conn: Any) -> store.Item | None:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                return store.update_item(
                    conn, item_id, spec=spec, run_at=run_at, now=now
                )

        item = await self._db.run(update)
        if item is None:
            raise StoreError("not_owner", f"the {kind} does not belong to the agent")
        await self._deactivate(item)
        await self._activate(item)
        return self._public(item)

    async def set_item_enabled(
        self,
        agent_id: str,
        kind: str,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Turn an item on or off. ``guard`` runs in the same transaction."""
        current = await self._owned(agent_id, kind, item_id)
        if (
            enabled
            and current.run_at is not None
            and _parse(current.run_at) <= self._clock()
        ):
            raise StoreError("in_the_past", "the timer time has passed")
        now = _iso(self._clock())

        def set_flag(conn: Any) -> store.Item | None:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                return store.set_enabled(conn, item_id, enabled, now)

        item = await self._db.run(set_flag)
        if item is None:
            return
        await self._deactivate(item)
        await self._activate(item)

    async def delete_item(
        self, agent_id: str, kind: str, item_id: str, *, guard: Guard | None = None
    ) -> None:
        """Delete an item. ``guard`` runs in the same transaction."""
        item = await self._owned(agent_id, kind, item_id)

        def delete(conn: Any) -> None:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                store.delete_item(conn, item_id)

        await self._db.run(delete)
        await self._deactivate(item)

    async def _activate(self, item: store.Item) -> None:
        if not item.enabled:
            return
        if _is_time(item):
            self._put_job(f"item:{item.id}", *self._trigger(item))
        else:
            self._index(item)
            await self._sync_ha()

    async def _deactivate(self, item: store.Item) -> None:
        if _is_time(item):
            self._drop_job(f"item:{item.id}")
        else:
            self._unindex(item.id)
            await self._sync_ha()

    # -------------------------------------------------- event triggers

    def _debounce(self, agent_id: str, spec: Mapping[str, Any]) -> float:
        """The debounce of an event trigger: the definition value is a floor.
        A radio trigger on all devices has a higher floor
        (``radio_debounce_floor``)."""
        agent = self._agents.get(agent_id)
        floor = 0.0 if agent is None else agent.effective.scheduling.debounce_seconds
        floor = max(floor, radio_debounce_floor(spec))
        return max(float(spec.get("debounce_seconds") or 0.0), floor)

    def _index(self, item: store.Item) -> None:
        spec = item.spec
        event_type = event_type_of(spec)
        if event_type in DENIED_EVENT_TYPES:
            return  # Defence in depth: the tools refuse these specs.
        self._unindex(item.id)
        sub = _Sub(
            item_id=item.id,
            agent_id=item.agent_id,
            spec=dict(spec),
            event_type=event_type,
            entity_ids=frozenset(spec.get("entity_ids") or ()),
            include_own_writes=bool(spec.get("include_own_writes", False)),
            debounce=float(spec.get("debounce_seconds") or 0.0),
            declared_id=item.declared_id,
        )
        self._subs[item.id] = sub
        for entity_id in sub.entity_ids:
            self._by_entity.setdefault(entity_id, set()).add(item.id)

    def _unindex(self, item_id: str) -> None:
        sub = self._subs.pop(item_id, None)
        if sub is None:
            return
        if sub.timer is not None:
            sub.timer.cancel()
        for entity_id in sub.entity_ids:
            ids = self._by_entity.get(entity_id)
            if ids is not None:
                ids.discard(item_id)
                if not ids:
                    del self._by_entity[entity_id]

    async def _sync_ha(self, *, again: bool = False) -> None:
        """Hold one HA event subscription for each event type in use.

        HA can refuse an event type. That must not stop the other triggers
        or the app start, so it is a log line and a ``denied`` event of each
        trigger with the type. ``again`` tries the refused types again."""
        if self._ctx is None:
            return
        ha = self._ctx.ha
        async with self._ha_lock:
            wanted = {sub.event_type for sub in self._subs.values()}
            wanted -= DENIED_EVENT_TYPES | {RADIO_EVENT_TYPE}
            for event_type in list(self._ha_subs):
                if event_type not in wanted:
                    await ha.unsubscribe(self._ha_subs.pop(event_type))
            for event_type in set(self._refused) - wanted:
                del self._refused[event_type]
            for event_type in sorted(wanted - set(self._ha_subs)):
                if event_type in self._refused and not again:
                    continue
                try:
                    self._ha_subs[event_type] = await ha.subscribe_events(
                        self._on_event, event_type, on_refused=self._on_refused
                    )
                except TimeoutError:
                    # The type can be good, so a later tick tries it again.
                    self._sync_at = self._monotonic() + SYNC_RETRY_SECONDS
                    _LOG.warning(
                        "HA did not answer the subscription to %s events; the "
                        "scheduler tries again in %d s",
                        event_type,
                        SYNC_RETRY_SECONDS,
                    )
                    break
                except (HACommandError, HATooLargeError) as err:
                    self._refused[event_type] = f"{err}"[:300]
                    _LOG.error(
                        "HA refuses the subscription to %s events: %s",
                        event_type,
                        self._refused[event_type],
                    )
                else:
                    self._refused.pop(event_type, None)
            await self._record_refused()

    def _on_refused(self, ha_sub: Subscription, _err: HAError) -> None:
        """HA refused a subscription after a connect. ``_on_connect`` comes
        next: it tries once more and records the refusal."""
        for event_type, found in list(self._ha_subs.items()):
            if found is ha_sub:
                del self._ha_subs[event_type]

    async def _on_connect(self) -> None:
        if self._ctx is not None:
            # A task: a slow answer must not hold the other listeners.
            self._spawn(self._sync_ha(again=True))

    async def _record_refused(self) -> None:
        """Record the refusal once for each trigger that gets no events. The
        triggers view shows it as the last event of the trigger."""
        rows = []
        for sub in self._subs.values():
            reason = self._refused.get(sub.event_type)
            if reason is not None and sub.refused != reason:
                rows.append(
                    store.EventRow(
                        subscription_id=sub.item_id,
                        agent_id=sub.agent_id,
                        event_type=sub.event_type,
                        entity_id=None,
                        context_id=None,
                        origin="external",
                        origin_agent_id=None,
                        received_at=_iso(self._clock()),
                        outcome="denied",
                        detail=f"ha_refused: {reason}",
                    )
                )
            sub.refused = reason
        if rows:
            await self._db.run(lambda c: store.insert_events(c, rows))

    def _on_event(self, event: Mapping[str, Any]) -> None:
        """The HA event handler. It must be fast, so it only queues."""
        self._queue.put_nowait(event)

    async def _consume(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                self._accept(event)
            except Exception:
                _LOG.exception("cannot handle an HA event")

    async def _tick(self) -> None:
        last_prune = self._monotonic()
        while True:
            await asyncio.sleep(TICK_SECONDS)
            if self.tracker is not None:
                self.handle_classified(self.tracker.tick())
            if self._sync_at is not None and self._monotonic() >= self._sync_at:
                self._sync_at = None
                self._spawn(self._sync_ha())
            if self._monotonic() - last_prune > PRUNE_SECONDS:
                last_prune = self._monotonic()
                await self._prune()

    async def _prune(self) -> None:
        before = self._clock() - timedelta(days=self._config.retention_days)
        await self._db.run(lambda c: store.prune(c, before))

    def _on_radio(self, events: Sequence[Any]) -> None:
        """The listener of the radio events. It runs on the loop after each
        write of the store, so it only routes the events to the radio
        triggers. Their debounce gives one delivery for a burst. A radio
        event has no HA context: its origin is ``external``."""
        if self.tracker is None:
            return
        if not any(s.event_type == RADIO_EVENT_TYPE for s in self._subs.values()):
            return
        received = _iso(self._clock())
        released: list[Classified[Payload]] = [
            Classified((radio_event(e), received), "", "external", None) for e in events
        ]
        self.handle_classified(released)

    def _matching(self, event: Mapping[str, Any]) -> list[_Sub]:
        event_type = event.get("event_type")
        if event_type == RADIO_EVENT_TYPE:
            data = event.get("data") or {}
            return [
                s
                for s in self._subs.values()
                if s.event_type == RADIO_EVENT_TYPE and radio_passes(s.spec, data)
            ]
        if event_type == "state_changed":
            entity_id = (event.get("data") or {}).get("entity_id")
            ids = self._by_entity.get(str(entity_id), set())
            return [self._subs[i] for i in sorted(ids) if i in self._subs]
        return [s for s in self._subs.values() if s.event_type == event_type]

    def _accept(self, event: Mapping[str, Any]) -> None:
        if self.tracker is None or not self._matching(event):
            return
        context_id = str((event.get("context") or {}).get("id") or "")
        received = _iso(self._clock())
        self.handle_classified(self.tracker.event(context_id, (event, received)))

    def handle_classified(self, released: list[Classified[Payload]]) -> None:
        """Route classified events to their subscriptions."""
        ignored: list[store.EventRow] = []
        loop = asyncio.get_running_loop()
        for classified in released:
            event, _ = classified.payload
            for sub in self._matching(event):
                own = (
                    classified.origin == "agent" and classified.agent_id == sub.agent_id
                )
                if own and not sub.include_own_writes:
                    ignored.append(self._row(sub, classified, "own_write"))
                    continue
                sub.pending.append(classified)
                self._trim(sub)
                if sub.timer is None:
                    delay = self._debounce(sub.agent_id, sub.spec)
                    sub.first_at = loop.time()
                    sub.timer = loop.call_later(delay, self._flush, sub.item_id)
                elif sub.event_type == RADIO_EVENT_TYPE and not sub.held:
                    self._quiet(sub, loop)
        if ignored:
            self._spawn(self._db.run(lambda c: store.insert_events(c, ignored)))

    def _quiet(self, sub: _Sub, loop: asyncio.AbstractEventLoop) -> None:
        """Move the timer of a radio trigger: it fires after a quiet period
        of one debounce, and at most ``radio_max_wait`` after its first
        pending event. So a burst gives one delivery, and a steady stream
        gives one delivery for each maximum wait."""
        assert sub.timer is not None  # noqa: S101 - the caller checks it
        delay = self._debounce(sub.agent_id, sub.spec)
        now = loop.time()
        first = now if sub.first_at is None else sub.first_at
        due = min(now + delay, first + radio_max_wait(delay))
        if due <= sub.timer.when():
            return
        sub.timer.cancel()
        sub.timer = loop.call_at(due, self._flush, sub.item_id)

    def _flush(self, item_id: str) -> None:
        sub = self._subs.get(item_id)
        if sub is None:
            return
        changes, sub.pending, sub.timer = sub.pending, [], None
        sub.first_at = None
        extra, sub.extra, sub.held = sub.extra, 0, False
        if changes:
            self._spawn(self._deliver(sub, changes, extra))

    @staticmethod
    def _row(
        sub: _Sub,
        classified: Classified[Payload],
        outcome: str,
        *,
        detail: str | None = None,
        invocation_id: str | None = None,
    ) -> store.EventRow:
        event, received = classified.payload
        data = event.get("data") or {}
        entity_id = data.get("entity_id") if sub.event_type == "state_changed" else None
        return store.EventRow(
            subscription_id=sub.item_id,
            agent_id=sub.agent_id,
            event_type=sub.event_type,
            entity_id=None if entity_id is None else str(entity_id),
            context_id=classified.context_id or None,
            origin=classified.origin,
            origin_agent_id=classified.agent_id,
            received_at=received,
            outcome=outcome,
            detail=detail,
            invocation_id=invocation_id,
        )

    def _tool_env(self) -> ToolEnv | None:
        registry = None if self._tools is None else self._tools.registry
        if registry is None or self._ctx is None:
            return None
        return ToolEnv(ha=self._ctx.ha, states=self._ctx.states, registry=registry)

    def _recheck(self, agent: Agent, sub: _Sub) -> str | None:
        """Check the event trigger against the current scope. Return a
        denial. A radio trigger needs no HA registry."""
        if sub.event_type == RADIO_EVENT_TYPE:
            try:
                check_radio_trigger(ToolContext(agent), sub.spec)
            except ScopeDeniedError as err:
                return err.code
            return None
        env = self._tool_env()
        if env is None:
            return "registry_unavailable"
        try:
            SPEC_CHECKS["trigger"](ToolContext(agent), env, sub.spec)
        except ScopeDeniedError as err:
            return err.code
        return None

    async def _deliver(
        self, sub: _Sub, changes: list[Classified[Payload]], extra: int = 0
    ) -> None:
        agent = await self._reader.get(sub.agent_id)

        async def record(
            outcome: str, detail: str | None = None, invocation_id: str | None = None
        ) -> None:
            rows = [
                self._row(sub, c, outcome, detail=detail, invocation_id=invocation_id)
                for c in changes
            ]
            await self._db.run(lambda c: store.insert_events(c, rows))

        if agent is None or not agent.enabled:
            await record("dropped", "agent_unavailable")
            return
        denial = self._recheck(agent, sub)
        if denial is not None:
            await record("denied", denial)
            return
        item = await self._db.run(lambda c: store.get_item(c, sub.item_id))
        if item is None or not item.enabled:
            await record("dropped", "trigger_gone")
            return
        if _to_conversation(item):
            wait = await self._wait_for_slot(agent)
            if wait is not None:
                await self._hold_event(item, changes, extra, wait)
                return
            data = redact(self._payload(sub, changes, extra))
            await self._deliver_event_turn(agent, item, data, record)
            return
        data = redact(self._payload(sub, changes))
        request = InvocationRequest(
            agent.id,
            "event",
            data=data,
            caller={"subscription_id": sub.item_id, "trigger_id": sub.item_id},
        )
        try:
            handle: Handle = await self._router.submit(request)
        except Exception as err:
            await record("dropped", type(err).__name__)
            return
        await record("delivered", invocation_id=handle.invocation_id)

    async def _deliver_event_turn(
        self,
        agent: Agent,
        item: store.Item,
        data: dict[str, Any],
        record: Callable[..., Awaitable[None]],
    ) -> None:
        """Deliver an event trigger to the conversation: the changes go
        with the trigger block (TASK-160)."""
        changes: dict[str, Any] = {
            k: data[k] for k in ("count", "changes", "events") if k in data
        }
        now = self._clock()
        debounce = self._debounce(agent.id, item.spec)
        if has(agent.definition, Feature.CONVERSATION):
            block = trigger_block(item, now, debounce=debounce) | changes
            status, code = await self._wake(agent, item, block, now, 1)
            if status == "submitted":
                await record("delivered")
            else:
                await record("dropped", code)
            return
        request = _review_request(item, now, 1, changes, debounce=debounce)
        handle, code = await self._submit(request, item.id, WAKE_UP_SOURCE, now, 1)
        if handle is None:
            await record("dropped", code)
            return
        await record("delivered", invocation_id=handle.invocation_id)

    async def _hold_event(
        self,
        item: store.Item,
        changes: list[Classified[Payload]],
        extra: int,
        wait: float,
    ) -> None:
        """Keep the changes of a conversation event trigger that comes
        before the minimum interval of its agent (TASK-160).

        The changes go back to the front of the buffer of the trigger, and
        one timer flushes the buffer when the slot is free. Further events
        join the buffer, so the agent gets one turn for all of them. The
        buffer keeps the newest ``max_changes_per_delivery`` changes (a
        delivery shows no more) and counts the others in ``count``. The
        first hold of a buffer records a ``deferred`` run. A hold lives in
        memory: a restart drops it.
        """
        sub = self._subs.get(item.id)
        if sub is None:
            return
        # Two deliveries of the trigger can hold in either order: keep the
        # order of arrival.
        sub.pending = sorted([*changes, *sub.pending], key=lambda c: c.payload[1])
        sub.extra += extra
        self._trim(sub)
        if sub.timer is not None:
            sub.timer.cancel()
        loop = asyncio.get_running_loop()
        sub.timer = loop.call_later(
            wait + DEFER_MARGIN_SECONDS, self._flush, sub.item_id
        )
        if sub.held:
            return
        sub.held = True
        now = self._clock()
        await self._db.run(
            lambda c: store.insert_run(
                c,
                agent_id=item.agent_id,
                item_id=item.id,
                source=WAKE_UP_SOURCE,
                due_at=_iso(now),
                at=_iso(now),
                status="deferred",
                missed_count=1,
            )
        )
        _LOG.info("event trigger %s comes too soon; it waits %.0f s", item.id, wait)

    def _trim(self, sub: _Sub) -> None:
        """Keep the newest changes of a held buffer; count the others."""
        keep = self._config.max_changes_per_delivery
        if sub.held and len(sub.pending) > keep:
            sub.extra += len(sub.pending) - keep
            sub.pending = sub.pending[-keep:]

    def _payload(
        self, sub: _Sub, changes: list[Classified[Payload]], extra: int = 0
    ) -> dict[str, Any]:
        shown = changes[-self._config.max_changes_per_delivery :]
        items: list[dict[str, Any]] = []
        for classified in shown:
            event, _ = classified.payload
            data = event.get("data") or {}
            entry: dict[str, Any] = {
                "origin": classified.origin,
                "own": classified.agent_id == sub.agent_id,
                "time": event.get("time_fired"),
            }
            if sub.event_type == "state_changed":
                entry["entity_id"] = data.get("entity_id")
                entry["old_state"] = _slim(data.get("old_state"))
                entry["new_state"] = _slim(data.get("new_state"))
            else:
                entry["data"] = data
            items.append(entry)
        subscription: dict[str, Any] = {"id": sub.item_id, "event_type": sub.event_type}
        if sub.declared_id is not None:
            # A code agent matches on the ID of its agent.toml.
            subscription |= {"id": sub.declared_id, "item_id": sub.item_id}
        trigger = spec_block(
            sub.item_id, sub.declared_id, sub.spec, debounce=sub.debounce
        )
        return {
            # ``subscription`` is the block of the versions before TASK-160.
            "subscription": subscription,
            "trigger": trigger,
            "count": len(changes) + extra,
            "changes" if sub.event_type == "state_changed" else "events": items,
        }


def _is_time(item: store.Item) -> bool:
    return item.spec.get("type") == "time"


def _is_event(item: store.Item) -> bool:
    return item.spec.get("type") == "event"


def _to_conversation(item: store.Item) -> bool:
    return item.spec.get("deliver") == "conversation"


def _run_source(item: store.Item) -> str:
    """The source of a row of ``scheduler_runs``: ``schedule`` for a code
    delivery, ``review`` for a conversation delivery. Rows of the minimum
    wake-up before TASK-160 have ``review`` and no item."""
    return WAKE_UP_SOURCE if _to_conversation(item) else "schedule"


def _describe(item: store.Item) -> str:
    """A short text for the item. It holds no value that changes by itself.

    The prompt builder puts it into the stable part of the prompt.
    """
    spec = item.spec
    if _is_event(item):
        event_type = event_type_of(spec)
        entities = ", ".join(spec.get("entity_ids") or ())
        text = f"event {event_type} {entities}".strip()
    else:
        kind = time_kind(spec)
        if kind == "timer":
            text = f"once at {item.run_at}"
        elif kind == "interval":
            text = f"every {spec.get('every_seconds')} s"
        else:
            text = f"cron {spec.get('cron')}"
    if spec.get("deliver") == "conversation":
        text += " (to the conversation)"
    if spec.get("review"):
        text += " (review)"
    if spec.get("note"):
        text += f": {spec['note']}"
    return text


def _slim(state: Any) -> dict[str, Any] | None:
    """The delivered form of one HA state, or ``None``.

    It keeps the value, the attributes and the three times, as the state
    reads give them. HA before 2024.3 sends no ``last_reported``. The state
    then uses ``last_updated``, as ``State.from_ha`` does. The same is true
    for a missing ``last_changed``.
    """
    if not isinstance(state, Mapping):
        return None
    last_updated = state.get("last_updated")
    return {
        "state": state.get("state"),
        "attributes": state.get("attributes") or {},
        "last_changed": state.get("last_changed") or last_updated,
        "last_updated": last_updated,
        "last_reported": state.get("last_reported") or last_updated,
    }


__all__ = [
    "JOB_FUNC",
    "SchedulerComponent",
    "SchedulerStateStore",
    "fire_job",
]
