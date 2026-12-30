"""The router: one entry point for every invocation (design 9.4, 9.6, 9.7).

``RouterComponent.submit(request)`` handles one invocation in this order:

1. If the agent does not exist or is turned off, refuse it with an error.
2. Apply the limit of the unanswered items of the agent (section 9.6).
3. When the invocation starts, read the agent snapshot. The invocation
   keeps it to the end, so that a change takes effect only between
   invocations.
4. Hand the invocation to the harness of the agent (TASK-208.1). If the
   harness cannot give a result, return the fallback (section 9.7).
5. Record the path, the result, the cost and the definition version in
   ``invocations``.

The ``invocations`` table is also the persistent queue. After a restart,
the router runs the queued invocations again, and records the running ones
as failed with the fallback.

Terms:

- **Lane**: the queue of one agent, or of one Assist conversation. Each
  inbox of an agent other than ``default`` has its own lane (TASK-266.2).
- **Active job**: a running invocation that nobody cancelled and that the harness
  does not hold yet.
- **Unanswered job**: a job that waits, is active, or that the harness holds.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from hagent_app.agents import Agent, AgentDefinition, AgentReader
from hagent_app.agents.bounds import ancestor_errors
from hagent_app.agents.models import AgentNotFoundError
from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.common.reviews import (
    REVIEW_KEY,
    TRIGGER_REVIEW,
    WAKE_UP_SOURCE,
)
from hagent_app.common.triggers import merge_trigger
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    ancestor_guards,
    clear_context,
    start_invocation,
)
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.interface import (
    AgentChange,
    Harness,
    HarnessRuntimes,
)
from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.providers.meter import (
    OperatorTurn,
    current_invocation,
    current_operator,
)
from hagent_app.providers.prices import from_pusd
from hagent_app.providers.retry import RetryingModel, RetryPolicy
from hagent_app.router import coalesce, store
from hagent_app.router.config import REMOVED_OPTIONS, RouterConfig
from hagent_app.router.errors import AlreadySentError, RouterNotRunningError
from hagent_app.router.models import (
    AGENT_NOT_FOUND,
    AGENT_OFF,
    ASSIST_OFF,
    CANCELLED,
    EXCEEDS_PARENT,
    FALLBACK_ERROR,
    HARNESS_UNAVAILABLE,
    INPUT_SOURCE,
    KEPT_SOURCES,
    MAX_KEPT_MESSAGES,
    MAX_WAITING_INPUTS,
    NO_LAST_RESULT,
    NOT_RUNNING,
    PARENT_NOT_FOUND,
    PARENT_OFF,
    PEER_KEY,
    PEER_SOURCE,
    QUEUE_FULL,
    REMOVED_SOURCES,
    FallbackReason,
    InvocationRequest,
    InvocationResult,
)
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.config import Config
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)


def _router_config(config: Config) -> RouterConfig:
    """The ``router`` options. Ignore an option that an earlier version had."""
    raw = config.options.get("router")
    if isinstance(raw, Mapping) and (old := REMOVED_OPTIONS & set(raw)):
        _LOG.warning("ignoring removed router options: %s", sorted(old))
        kept = {k: v for k, v in raw.items() if k not in REMOVED_OPTIONS}
        config = replace(config, options={**config.options, "router": kept})
    return config.section("router", RouterConfig)


def _is_input(job: _Job) -> bool:
    return job.request.source == INPUT_SOURCE


@dataclass(frozen=True, slots=True)
class _Limit:
    """The most unanswered invocations of one lane, and the rule for one more."""

    size: int
    replace: bool = False
    # Count only the messages that nothing replaces (``KEPT_SOURCES``).
    kept_only: bool = False


def _limit_refusal(
    limit: _Limit, lane: _Lane, request: InvocationRequest
) -> tuple[str, str] | None:
    """The refusal of a new invocation that takes a place, or ``None``."""
    if request.source == INPUT_SOURCE:
        # The changes of inputs have a limit of their own (TASK-272). The harness
        # counts the ones that it holds, because there a change can still merge.
        if sum(_is_input(j) for j in lane.waiting) >= MAX_WAITING_INPUTS:
            return QUEUE_FULL, f"{MAX_WAITING_INPUTS} changes wait for the agent"
        return None
    if limit.replace or len(lane.unanswered(request, limit)) < limit.size:
        return None
    return QUEUE_FULL, f"{limit.size} invocations have no answer yet"


def _join_trigger_fire(job: _Job, request: InvocationRequest) -> None:
    """Merge a further fire of a conversation trigger into the waiting
    review ``job`` (TASK-160): its changes or events, its count and its
    missed count join the trigger block (``merge_trigger``). Only memory
    changes, as for a merge of the router (``_add_part``): the stored row of
    the waiting job keeps the first block, so a restart loses the joined
    fires."""
    head = job.request.data.get(REVIEW_KEY)
    fire = request.data.get(REVIEW_KEY)
    if not (isinstance(head, Mapping) and isinstance(fire, Mapping)):
        return
    mine, data = head.get("trigger"), fire.get("trigger")
    if not (isinstance(mine, Mapping) and isinstance(data, Mapping)):
        return
    review = {**head, "trigger": merge_trigger(mine, data)}
    job.request = replace(job.request, data={**job.request.data, REVIEW_KEY: review})


def _agent_refusal(agent: Agent, request: InvocationRequest) -> tuple[str, str] | None:
    """The code and message if the agent cannot take the request now.

    The agent is off, or the source is ``assist`` and the definition does
    not allow Assist. The integration makes a conversation entity only for
    agents that allow Assist, but the app owns the definition and checks it
    too (design section 15).
    """
    if not agent.enabled:
        return AGENT_OFF, "the agent is turned off"
    if request.source == "assist" and not agent.definition.assist.enabled:
        return ASSIST_OFF, "the agent does not allow Assist"
    return None


type ResultListener = Callable[[InvocationResult], None]


type ActivityListener = Callable[[str, int], None]
#: The write that goes with a new invocation (``submit``).
Claim = Callable[[sqlite3.Connection, str], bool]


def _claimed(
    conn: sqlite3.Connection,
    invocation_id: str,
    claim: Claim,
    insert: Callable[[sqlite3.Connection], None],
) -> bool:
    """Write the row of a new invocation, with its claim in one transaction."""
    with transaction(conn):
        if not claim(conn, invocation_id):
            return False
        insert(conn)
    return True


@dataclass(eq=False, slots=True)
class _Job:
    """One invocation in a lane."""

    id: str
    request: InvocationRequest
    future: asyncio.Future[InvocationResult]
    task: asyncio.Task[None] | None = None
    # "cancelled" (a newer invocation or ``cancel``) or "app_stopped". It is set
    # one time: a second cancel of the task would stop the record of the end.
    cancel_reason: str | None = None
    # The job has its result. Only the record of its parts and the delivery are
    # left, so nothing cancels it any more.
    ended: bool = False
    # The task ran its first step.
    begun: bool = False
    agent: Agent | None = None
    # The live guard of the parent invocation that waits for this sub-agent
    # invocation (task-51.5), or None. Never a context variable: the job
    # task must not inherit a guard from the task that submitted it.
    parent_guard: InvocationGuard | None = None
    # The parent of the agent of a sub-agent job, once the router read it.
    parent_agent_id: str | None = None
    # The parts that merged into this job (task-57). Their rows stay
    # ``queued`` until this job ends: then they become ``coalesced`` (or
    # ``cancelled``), or, after a stop, they run again on the next start.
    parts: list[_Job] = field(default_factory=list)
    # The guard of the ancestors that ``_admit`` found, for the fallback
    # turn of a sub-agent (task-51.5).
    parent_guard_run: InvocationGuard | None = None
    # The harness holds the invocation (``HarnessRun.release``, TASK-151),
    # for example a message in the inbox of a machine agent. It stays
    # running, but it does not hold its lane.
    released: bool = False
    # The number of the arrival. Only ``_arrive`` gives it, and only this number
    # says which of two invocations is newer. A job that takes a newer fire of its
    # trigger takes the number of that fire too.
    order: int = 0
    # The last app run handed the job to the harness, so its work can wait there.
    resumed: bool = False
    # A caller waits for the result, so a stop of the app ends the job.
    waits: bool = False
    # The write that goes with the row of a new invocation (``submit``).
    claim: Claim | None = None
    # The end of the time that the agent has, from the time of the arrival.
    deadline: datetime | None = None
    # Set when the harness holds the invocation (``InvocationHandle.taken``).
    taken: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(eq=False, slots=True)
class _JobRun:
    """One admitted job as the router hands it to a harness (TASK-208.1)."""

    router: RouterComponent
    job: _Job

    @property
    def invocation_id(self) -> str:
        return self.job.id

    @property
    def agent(self) -> Agent:
        agent = self.job.agent
        assert agent is not None  # noqa: S101 - set in _admit
        return agent

    @property
    def request(self) -> InvocationRequest:
        return self.job.request

    @property
    def parent_guard(self) -> InvocationGuard | None:
        return self.job.parent_guard_run

    @property
    def deadline(self) -> datetime | None:
        return self.job.deadline

    async def finish(self, status: str, **fields: Any) -> InvocationResult:
        router = self.router
        return await router._finish(router._result(self.job, status, **fields))

    async def fallback(
        self, reason: FallbackReason, *, error: str | None = None, **fields: Any
    ) -> InvocationResult:
        return await self.router._fallback(self.job, reason, error=error, **fields)

    async def refuse(self, code: str, message: str) -> InvocationResult:
        router = self.router
        return await router._finish(router._refusal(self.job, code, message))

    def release(self) -> None:
        self.router._release(self.job)


@dataclass(eq=False, slots=True)
class _Lane:
    key: str
    # In the order of the start. A dict, because a set has no order.
    running: dict[_Job, None] = field(default_factory=dict)
    waiting: deque[_Job] = field(default_factory=deque)
    # ``_arrive`` decides now: no job of the lane starts.
    held: bool = False
    # The arrivals take their turns in the order of the calls of ``submit``.
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    arriving: int = 0

    @staticmethod
    def mergeable(job: _Job) -> bool:
        """True if ``job`` can merge with another waiting job of this lane
        (task-57)."""
        return (
            coalesce.merge_key(job.request) is not None
            and job.cancel_reason is None
            and not job.resumed
        )

    def merge_target(self, job: _Job) -> _Job | None:
        """The waiting job with the merge key of ``job``, or None.

        At most one job of each merge key waits, because each new one
        merges into it.
        """
        if not self.mergeable(job):
            return None
        key = coalesce.merge_key(job.request)
        return next(
            (
                w
                for w in self.waiting
                if self.mergeable(w) and coalesce.merge_key(w.request) == key
            ),
            None,
        )

    @property
    def active(self) -> list[_Job]:
        return [j for j in self.running if j.cancel_reason is None and not j.released]

    def unanswered(self, request: InvocationRequest, limit: _Limit) -> list[_Job]:
        """The jobs that count against ``limit`` for ``request``, the oldest
        first.

        The changes of inputs have a limit of their own (TASK-272). A message with
        the operator flag counts only the messages with the flag, so other held
        messages never refuse it (TASK-142)."""
        found = [
            j
            for j in (*self.running, *self.waiting)
            if j.cancel_reason is None
            and not j.ended
            and not _is_input(j)
            and (j.request.operator or not request.operator)
            and not (limit.replace and j.request.source in KEPT_SOURCES)
            and not (limit.kept_only and j.request.source not in KEPT_SOURCES)
        ]
        return sorted(found, key=lambda j: j.order)

    @property
    def busy(self) -> bool:
        return bool(self.active or self.waiting)


class InvocationHandle:
    """A submitted invocation. ``await handle.result()`` gives the result."""

    def __init__(
        self,
        invocation_id: str,
        future: asyncio.Future[InvocationResult],
        taken: asyncio.Event,
    ):
        self.invocation_id = invocation_id
        self._future = future
        self._taken = taken

    def done(self) -> bool:
        """True when the invocation has ended."""
        return self._future.done()

    async def result(self) -> InvocationResult:
        """Wait for the result. A cancelled wait does not stop the invocation.

        Use ``RouterComponent.cancel`` to stop it (``on_timeout: cancel``).
        """
        return await asyncio.shield(self._future)

    async def taken(self) -> InvocationResult | None:
        """Wait until the harness holds the invocation (its item is in the inbox
        of the agent), or until the invocation ended before that. Return
        ``None``, or the result."""
        event = asyncio.ensure_future(self._taken.wait())
        try:
            both: set[asyncio.Future[Any]] = {event, self._future}
            await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
        finally:
            event.cancel()
        return None if self._taken.is_set() else self._future.result()


class RetryingChatModels:
    """A chat model factory with retries.

    It wraps each ``MeteredModel`` in a ``RetryingModel``. The router sets
    ``policy`` from its options when it starts.
    """

    def __init__(self, factory: Callable[[Any, str], Any]) -> None:
        self._factory = factory
        self.policy = RetryPolicy()

    def __call__(self, ref: Any, agent_id: str, /) -> Any:
        return RetryingModel(self._factory(ref, agent_id), self.policy)


class RouterComponent:
    """The router.

    Task-15 (scheduler) and task-17 (``hagent.invoke``, AI Task, Assist)
    call ``submit`` or ``invoke``. The app binds the harness runtimes
    (``harnesses``) before it starts.
    """

    name = "router"

    def __init__(
        self,
        *,
        models: RetryingChatModels | None = None,
    ) -> None:
        self._models = models
        # The harness runtimes by kind (TASK-208.1). The router hands each
        # invocation to the harness of its agent and never checks the kind.
        # The app binds them (TASK-208.5).
        self.harnesses = HarnessRuntimes()
        self._ctx: AppContext | None = None
        self._reader: AgentReader | None = None
        self._config = RouterConfig()
        self._lanes: dict[str, _Lane] = {}
        self._lock = asyncio.Lock()
        # The number of the last arrival.
        self._arrivals = 0
        self._listeners: list[ResultListener] = []
        self._activity: list[ActivityListener] = []
        # The running calls of ``Harness.changed``.
        self._changes: set[asyncio.Task[None]] = set()
        # The change events of the agents, for ``Harness.changed``. Set by
        # the app.
        self.agent_events: ChangeEvents | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._stopping = False

    # ------------------------------------------------------------ lifecycle

    async def start(self, ctx: AppContext) -> None:
        """Recover the queue of the last run, then accept invocations."""
        self._config = _router_config(ctx.config)
        if self._models is not None:
            self._models.policy = RetryPolicy(
                attempts=self._config.retry_attempts,
                base_delay=self._config.retry_base_delay,
                max_delay=self._config.retry_max_delay,
                in_flight_attempts=self._config.retry_in_flight_attempts,
                in_flight_max_delay=self._config.retry_in_flight_max_delay,
            )
        self._ctx = ctx
        self._reader = AgentReader(ctx.db)
        self._lock = asyncio.Lock()
        self._stopping = False
        if self.agent_events is not None and self._unsubscribe is None:
            self._unsubscribe = self.agent_events.subscribe(self._on_agent_change)
        async with self._lock:
            await self._recover()

    async def stop(self) -> None:
        """Stop every running invocation and keep the queued ones.

        A running invocation records the fallback with the reason
        ``app_stopped``. A queued invocation stays in the table and runs
        after the next start. Its caller receives ``not_running``.
        """
        async with self._lock:
            self._stopping = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        jobs = [j for lane in self._lanes.values() for j in lane.running]
        for job in jobs:
            # A job that a cancel ends already, or that has its result, still
            # records its end: the stop only waits for it.
            if job.cancel_reason is None and not job.ended and job.task is not None:
                job.cancel_reason = "app_stopped"
                job.task.cancel()
        tasks = [j.task for j in jobs if j.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._changes:
            await asyncio.gather(*list(self._changes), return_exceptions=True)
        for lane in self._lanes.values():
            heads = [*lane.waiting, *jobs]
            # ``jobs`` too: the stop can cancel a task before its first step, and
            # then nothing else ends the job.
            for job in [*heads, *(p for j in heads for p in j.parts)]:
                if not job.future.done():
                    job.future.set_result(
                        self._refusal(job, NOT_RUNNING, "the app stops; it runs later")
                    )
        self._lanes.clear()
        self._ctx = None

    # ------------------------------------------------------------ interface

    def add_result_listener(self, listener: ResultListener) -> None:
        """Call ``listener`` with each final result, also of resumed runs.

        Task-17 uses it to fire ``hagent_result`` for invocations that no
        caller waits for. ``listener`` is a plain function. It must be fast.
        """
        self._listeners.append(listener)

    def add_activity_listener(self, listener: ActivityListener) -> None:
        """Call ``listener(agent_id, running)`` when an invocation starts or ends.

        ``running`` is ``running_count`` of the agent, also with its Assist
        lanes. The link
        uses it for the status sensor. ``listener`` is a plain function. It
        must be fast.
        """
        self._activity.append(listener)

    def running_count(self, agent_id: str) -> int:
        """The number of invocations of ``agent_id`` that run now. An invocation
        that a machine agent gets in another inbox than ``default`` does not
        count: it is work of a service, and the status of the agent does not
        show it either (TASK-266.3)."""
        return sum(
            job.request.inbox == DEFAULT_INBOX
            for key, lane in self._lanes.items()
            if key == agent_id or key.startswith(f"{agent_id}/")
            for job in lane.running
        )

    def _notify_activity(self, agent_id: str) -> None:
        running = self.running_count(agent_id)
        for listener in list(self._activity):
            try:
                listener(agent_id, running)
            except Exception:
                _LOG.exception("an activity listener failed")

    async def invoke(self, request: InvocationRequest) -> InvocationResult:
        """Submit the invocation and wait for its result."""
        handle = await self.submit(request, waits=True)
        return await handle.result()

    async def submit(
        self,
        request: InvocationRequest,
        *,
        parent_guard: InvocationGuard | None = None,
        invocation_id: str | None = None,
        waits: bool = False,
        claim: Claim | None = None,
    ) -> InvocationHandle:
        """Accept one invocation and return its handle at once.

        ``waits``: the caller waits for the result. A stop of the app then ends the
        invocation, because nobody would get a later result. Call ``detach`` when
        the caller stops waiting and the invocation goes on.

        ``parent_guard`` is the live guard of the parent invocation that
        sends an invocation to its sub-agent (task-51.5). The model calls of
        the sub-agent handlers then count toward it too.

        ``invocation_id`` is an ID that the caller stored before the call
        (TASK-268.2), so that it can find the invocation after a crash. It must
        be new.

        ``claim`` runs with the new invocation ID in the transaction that writes
        the invocation (TASK-292.41). When it returns ``False``, the router
        writes nothing and raises ``AlreadySentError``. A refused invocation
        does not call it.
        """
        return await self._submit(
            request,
            parent_guard=parent_guard,
            invocation_id=invocation_id,
            waits=waits,
            claim=claim,
        )

    async def detach(self, invocation_id: str) -> None:
        """The caller of the invocation waits no more, and the work goes on."""
        for lane in self._lanes.values():
            for job in (*lane.running, *lane.waiting):
                if job.id == invocation_id:
                    job.waits = False
        await self._db().run(lambda c: store.detach(c, invocation_id))

    def _waiting_trigger_turn(self, request: InvocationRequest) -> _Job | None:
        """The waiting job of the same conversation trigger, or ``None``
        (TASK-160). A conversation delivery to a pipeline agent is a review,
        and reviews never merge, so a further fire of the same trigger
        joins the job that waits: the agent gets one turn, not a stack of
        them. A running job does not take a new fire, so the fire runs after
        it."""
        caller = request.caller
        trigger_id = caller.get("trigger_id")
        if (
            request.source != WAKE_UP_SOURCE
            or caller.get(REVIEW_KEY) != TRIGGER_REVIEW
            or not isinstance(trigger_id, str)
        ):
            return None
        for lane in self._lanes.values():
            for job in lane.waiting:
                other = job.request
                if (
                    job.cancel_reason is None
                    and not job.resumed
                    and other.agent_id == request.agent_id
                    and other.source == WAKE_UP_SOURCE
                    and other.caller.get(REVIEW_KEY) == TRIGGER_REVIEW
                    and other.caller.get("trigger_id") == trigger_id
                    and other.inbox == request.inbox
                ):
                    return job
        return None

    async def _write_new(
        self, job: _Job, insert: Callable[[sqlite3.Connection], None]
    ) -> None:
        """Write the new invocation. A claim that fails leaves nothing."""
        claim = job.claim
        if claim is None:
            await self._db().run(insert)
        elif not await self._db().run(lambda c: _claimed(c, job.id, claim, insert)):
            msg = "another invocation has this message"
            raise AlreadySentError(msg)

    async def _submit(
        self,
        request: InvocationRequest,
        *,
        parent_guard: InvocationGuard | None = None,
        invocation_id: str | None = None,
        waits: bool = False,
        claim: Claim | None = None,
    ) -> InvocationHandle:
        if self._ctx is None:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        job = _Job(
            invocation_id or uuid.uuid4().hex,
            request,
            asyncio.get_running_loop().create_future(),
            parent_guard=parent_guard,
            waits=waits,
            claim=claim,
        )
        lane = self._lanes.setdefault(request.queue_key, _Lane(request.queue_key))
        lane.arriving += 1
        try:
            async with lane.turn:
                while True:
                    async with self._lock:
                        # A stop drops the lanes, so a later start has others.
                        dropped = self._lanes.get(lane.key) is not lane
                        if self._stopping or dropped:
                            msg = "the router is not running"
                            raise RouterNotRunningError(msg)
                        found = await self._arrive(lane, job)
                    if isinstance(found, InvocationHandle):
                        return found
                    # An earlier fire of the trigger goes into the inbox now, which
                    # takes some milliseconds. Outside the lock of the router, so
                    # that a stop and the other lanes go on.
                    await InvocationHandle(found.id, found.future, found.taken).taken()
        finally:
            lane.arriving -= 1
            self._forget(lane)

    async def _arrive(self, lane: _Lane, job: _Job) -> InvocationHandle | _Job:
        """Decide about one arrival. The caller holds the lock.

        This is the only place that gives an order number, and the only one that
        decides who waits and who goes. Return the job to wait for, when the
        arrival can merge into the item that this job puts into the inbox now. The
        second call for the same arrival keeps its number.
        """
        if not job.order:
            self._arrivals += 1
            job.order = self._arrivals
        request = job.request
        same = self._waiting_trigger_turn(request)
        if same is not None:
            # Synchronous, so the job cannot start between the look-up
            # and the merge.
            _join_trigger_fire(same, request)
            same.order = max(same.order, job.order)
            return InvocationHandle(same.id, same.future, same.taken)
        handle = InvocationHandle(job.id, job.future, job.taken)
        agent = await self._agents().get(request.agent_id)
        if agent is None:
            job.future.set_result(
                self._refusal(job, AGENT_NOT_FOUND, "the agent does not exist")
            )
            return handle
        job.parent_agent_id = agent.parent_agent_id
        if (refusal := _agent_refusal(agent, request)) is not None:
            await self._refuse(job, *refusal)
            return handle
        lane.held = True
        try:
            return await self._place(lane, agent, job) or handle
        finally:
            lane.held = False
            self._pump(lane)

    async def _place(self, lane: _Lane, agent: Agent, job: _Job) -> _Job | None:
        """Merge the arrival into a job or an item that waits, refuse it, or let
        it wait. Return the job to wait for (``_arrive``), or ``None``."""
        request = job.request
        if lane.merge_target(job) is None:
            key = self._merge_key(agent, request)
            if key is not None:
                for other in lane.active:
                    if self._merge_key(agent, other.request) == key:
                        return other
                if await self._merge_into_inbox(lane, agent, job):
                    return None
            limit = self._limit(agent, request)
            refusal = _limit_refusal(limit, lane, request)
            if refusal is not None:
                await self._refuse(job, *refusal)
                return None
        harness = self.harnesses.find(agent)
        job.deadline = None if harness is None else harness.deadline(agent, request)

        def insert(conn: sqlite3.Connection) -> None:
            store.insert(
                conn,
                job.id,
                request,
                status="queued",
                arrival=job.order,
                waits=job.waits,
                deadline=job.deadline,
            )

        await self._write_new(job, insert)
        # A cancel can end the target during the insert: look again.
        head = lane.merge_target(job)
        if head is not None:
            self._add_part(head, job)
            return None
        lane.waiting.append(job)
        self._trim(lane, self._limit(agent, request), request)
        return None

    def _merge_key(self, agent: Agent, request: InvocationRequest) -> str | None:
        """The key of the item in the inbox that ``request`` can merge into. The
        harness merges the changes of inputs itself: they have a limit of their
        own."""
        harness = self.harnesses.find(agent)
        if harness is None or request.source == INPUT_SOURCE:
            return None
        return harness.merge_key(agent, request)

    async def _merge_into_inbox(self, lane: _Lane, agent: Agent, job: _Job) -> bool:
        """Merge the arrival into the item of its trigger that waits in the inbox.
        False when there is none, for example because the agent has it already."""
        harness = self.harnesses.find(agent)
        if harness is None or (await self._admit(job))[1] is not None:
            # An invocation that the router refuses must not reach the agent. It
            # gets its refusal when it runs.
            return False
        gone = {j.id for j in lane.running if j.cancel_reason is not None}
        merged = await harness.merge(agent, job.request, gone)
        if merged is None:
            return False
        into = merged.invocation_id
        for other in (*lane.running, *lane.waiting):
            if other.id == into:
                other.order = max(other.order, job.order)
        result = self._result(job, "ok", path=merged.path)
        await self._db().run(
            lambda c: store.insert_merged(c, job.request, result, into, job.order)
        )
        self._deliver(job, result)
        return True

    def _trim(self, lane: _Lane, limit: _Limit, request: InvocationRequest) -> None:
        """With ``replace_oldest``, cancel the oldest invocations over the limit.
        The limit is 1 or more, so the arrival itself stays."""
        if limit.replace:
            found = lane.unanswered(request, limit)
            for job in found[: max(0, len(found) - limit.size)]:
                self._cancel_job(lane, job, "cancelled")

    @staticmethod
    def _add_part(head: _Job, part: _Job) -> None:
        """Merge ``part`` into the waiting job ``head`` (task-57).

        Only memory changes: the row of the part stays ``queued`` until the
        head ends (``_settle_parts``). Synchronous, so the head cannot start
        between the merge of its data and the record of the part.
        """
        head.request = coalesce.merge(head.request, part.request)
        head.parts += [part, *part.parts]
        head.order = max(head.order, part.order)
        part.parts = []

    async def _settle_parts(self, job: _Job, result: InvocationResult) -> None:
        """End the parts of a job that ended. Never raises.

        - The head stopped with the app: the rows stay ``queued`` and run
          again on the next start. The callers get ``not_running``.
        - The head was cancelled: the parts end ``cancelled`` too, also when the
          app stops now. The result listeners get each one.
        - Else the parts end ``coalesced``, with no cost.

        Each part keeps the link to the head in ``coalesced_into``.
        """
        parts, job.parts = job.parts, []
        if not parts:
            return
        status = "cancelled" if result.status == "cancelled" else "coalesced"
        stopped = status != "cancelled" and (
            job.cancel_reason == "app_stopped"
            or result.fallback_reason == "app_stopped"
            or self._stopping
        )
        ids = [p.id for p in parts]
        if not stopped:
            try:
                await self._db().run(
                    lambda c: store.settle_parts(c, ids, job.id, status)
                )
            except Exception:
                _LOG.exception("cannot record the merged parts of %s", job.id)
                stopped = True
        for part in parts:
            if part.future.done():
                continue
            if stopped:
                outcome = self._refusal(
                    part, NOT_RUNNING, "the app stops; it runs later"
                )
            elif status == "cancelled":
                outcome = self._result(
                    part,
                    "cancelled",
                    error_code=CANCELLED,
                    error="the invocation that it merged into was cancelled",
                    coalesced_into=job.id,
                )
                self._deliver(part, outcome)
                continue
            else:
                outcome = self._result(part, "coalesced", coalesced_into=job.id)
            part.future.set_result(outcome)

    async def cancel(self, invocation_id: str) -> bool:
        """Cancel a queued or running invocation. Return false if unknown.

        The invocation records ``cancelled`` and writes nothing more.
        """
        for lane in self._lanes.values():
            for job in [*lane.running, *lane.waiting]:
                if (
                    job.id == invocation_id
                    and job.cancel_reason is None
                    and not job.ended
                ):
                    self._cancel_job(lane, job, "cancelled")
                    self._pump(lane)
                    return True
        return False

    def _on_agent_change(self, event: ChangeEvent) -> None:
        """Tell the harness of the agent about its change
        (``Harness.changed``, TASK-210.3)."""
        if event.topic != "agents" or self._stopping:
            return
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._harness_changed(event.action, event.id))
        self._changes.add(task)
        task.add_done_callback(self._changes.discard)

    async def _harness_changed(self, action: str, agent_id: str) -> None:
        """Hand one agent change to the harness of the agent. A deleted
        agent has no kind any more, so each bound harness gets it."""
        try:
            agent: Agent | None = None
            if action == "deleted":
                targets = list(self.harnesses.kinds().values())
            else:
                agent = await self._agents().get(agent_id)
                found = None if agent is None else self.harnesses.find(agent)
                targets = [] if found is None else [found]
            change = AgentChange(action, agent_id, agent)
            for harness in targets:
                await harness.changed(change)
        except Exception:
            _LOG.exception("the harness of agent %s failed on %s", agent_id, action)

    # ------------------------------------------------------------ forks

    def _cancel_children(self, invocation_id: str) -> None:
        """Cancel the queued and running sub-agent invocations that an
        invocation sent (source ``parent``). Each cancelled running job
        cancels its own children in its task. Never raises."""
        try:
            for lane in list(self._lanes.values()):
                for job in [*lane.running, *lane.waiting]:
                    caller = job.request.caller
                    if (
                        job.cancel_reason is None
                        and job.request.source == "parent"
                        and caller.get("parent_invocation_id") == invocation_id
                    ):
                        self._cancel_job(lane, job, "cancelled")
                self._pump(lane)
        except Exception:
            _LOG.exception("cannot cancel the sub-agent jobs of %s", invocation_id)

    async def get(self, invocation_id: str) -> dict[str, Any] | None:
        """One invocation record, or ``None``."""
        db = self._db()
        return await db.run(lambda c: store.get(c, invocation_id))

    # ------------------------------------------------------------ lanes

    def _limit(self, agent: Agent, request: InvocationRequest) -> _Limit:
        """The limit for ``request`` in its lane (design section 9.6)."""
        if request.conversation_id:
            # A conversation has a limit of its own, outside the one of the
            # definition. The chat of an agent is one conversation.
            return _Limit(self._config.assist_queue_size)
        concurrency = agent.definition.concurrency
        if concurrency.when_full == "refuse":
            return _Limit(concurrency.max_unanswered)
        if request.source in KEPT_SOURCES:
            # A message never cancels the work of another agent (task-55), and a
            # newer invocation never cancels a message: its sender got "queued"
            # and does not learn of a loss.
            return _Limit(MAX_KEPT_MESSAGES, kept_only=True)
        return _Limit(concurrency.max_unanswered, replace=True)

    def _pump(self, lane: _Lane) -> None:
        """Start the next waiting job when no job is active."""
        if self._stopping or lane.held:
            return
        while lane.waiting and not lane.active:
            self._start(lane, lane.waiting.popleft())

    def _forget(self, lane: _Lane) -> None:
        """Drop a lane that nothing uses any more."""
        used = lane.arriving or lane.running or lane.waiting
        if not used and self._lanes.get(lane.key) is lane:
            del self._lanes[lane.key]

    def _release(self, job: _Job) -> None:
        """Free the lane of a running invocation that its harness holds
        (TASK-151, ``HarnessRun.release``), so the next message starts after
        it in the same order. The job stays in ``running``, so a stop or a
        cancel still finds it."""
        job.taken.set()
        if job.released or self._stopping:
            return
        job.released = True
        lane = self._lanes.get(job.request.queue_key)
        if lane is not None and job in lane.running:
            self._pump(lane)

    def _start(self, lane: _Lane, job: _Job) -> None:
        lane.running[job] = None
        job.task = asyncio.create_task(self._run(job), name=f"invocation-{job.id}")
        job.task.add_done_callback(lambda _t: self._done(lane, job))
        self._notify_activity(job.request.agent_id)

    def _done(self, lane: _Lane, job: _Job) -> None:
        lane.running.pop(job, None)
        if not self._stopping:
            self._pump(lane)
            self._forget(lane)
        self._notify_activity(job.request.agent_id)

    def _cancel_job(self, lane: _Lane, job: _Job, reason: str) -> None:
        if job.cancel_reason is not None or job.ended:
            return
        job.cancel_reason = reason
        if job in lane.waiting:
            lane.waiting.remove(job)
            # The job records "cancelled" in its own task.
            self._start(lane, job)
        elif job.task is not None and job.begun:
            job.task.cancel()
        # A task that did not begin reads ``cancel_reason`` first. A cancel of it
        # would skip ``_run``, and nothing would record the end.

    # ------------------------------------------------------------ one run

    async def _run(self, job: _Job) -> None:
        job.begun = True
        # Each task has its own context, so the value stays in this run and
        # in the tasks that it starts (for example the summary update).
        current_invocation.set(job.id)
        # Set explicitly for each job (TASK-142): a job that an operator
        # turn submits does not inherit the operator turn.
        current_operator.set(
            OperatorTurn(job.request.agent_id) if job.request.operator else None
        )
        # The task copied the context of the task that submitted the job,
        # which can be the handler stage of a parent agent: drop its guard.
        clear_context()
        try:
            if job.cancel_reason is not None:
                await self._drop(job)
                result = await self._cancelled(job)
            else:
                result = await self._execute(job)
        except asyncio.CancelledError:
            # The sub-agent invocations that this one sent stop too, and
            # theirs in turn (task-51.5).
            self._cancel_children(job.id)
            harness = self._harness_of(job)
            if job.cancel_reason == "app_stopped" and (
                harness is None
                or (not job.waits and harness.keeps_on_stop(_JobRun(self, job)))
            ):
                # Without a harness, the job did not start yet, and its row is still
                # queued. Else the harness keeps the invocation (a chat message
                # waits in the inbox of a machine agent). The row stays
                # running, so the next start resumes it (``_recover``) and
                # the reply reaches it.
                result = self._refusal(job, NOT_RUNNING, "the app stops; it runs later")
                await asyncio.shield(self._settle_parts(job, result))
                if not job.future.done():
                    job.future.set_result(result)
                return
            if job.cancel_reason == "app_stopped":
                if job.waits and harness is not None:
                    # The caller gets its result now, so the agent must not get
                    # the work after it.
                    await asyncio.shield(harness.expire(job.request.agent_id, job.id))
                result = await asyncio.shield(self._fallback(job, "app_stopped"))
            else:
                # The operator stops waiting: the harness drops the work
                # (TASK-68).
                await asyncio.shield(self._drop(job))
                result = await asyncio.shield(self._cancelled(job))
        except Exception as err:
            _LOG.exception("invocation %s failed", job.id)
            result = await asyncio.shield(
                self._fallback(job, "runtime_unavailable", error=repr(err))
            )
        job.ended = True
        await asyncio.shield(self._settle_parts(job, result))
        self._deliver(job, result)

    async def _drop(self, job: _Job) -> None:
        """Let the harness drop the work of a cancelled job. A job of the last app
        run can have work before the router admits it again."""
        if job.agent is None and job.resumed:
            job.agent = await self._agents().get(job.request.agent_id)
        harness = self._harness_of(job)
        if harness is not None:
            await harness.cancelled(_JobRun(self, job))

    async def _admit(
        self, job: _Job
    ) -> tuple[Agent | None, tuple[str, str] | None, InvocationGuard | None]:
        """The agent of the job, or the refusal. Also the parent guard."""
        agent = await self._agents().get(job.request.agent_id)
        if agent is None:
            return None, (AGENT_NOT_FOUND, "the agent does not exist"), None
        job.parent_agent_id = agent.parent_agent_id
        # The harness of the agent can refuse the invocation first
        # (TASK-208.1).
        harness_refusal = self._harness_refusal(agent, job)
        if harness_refusal is not None:
            return agent, harness_refusal, None
        # The agent and its definition can change while the job waits.
        refusal = _agent_refusal(agent, job.request)
        if refusal is not None:
            return agent, refusal, None
        job.agent = agent
        if job.request.source == PEER_SOURCE:
            # The link can change while the message waits (task-55 review
            # L1): the receiver pays for it only if it still holds.
            refusal = await self._peer_refusal(agent, job.request)
            if refusal is not None:
                return agent, refusal, None
        if agent.parent_agent_id is None:
            return agent, None, None
        # A sub-agent (task-51.5): its core must still stay inside the
        # current cores of its ancestors, and its calls pass their guards.
        refusal, parent_guard = await self._sub_agent_guard(agent, job)
        return agent, refusal, parent_guard

    async def _execute(self, job: _Job) -> InvocationResult:
        agent, refusal, parent_guard = await self._admit(job)
        if agent is None or refusal is not None:
            assert refusal is not None  # noqa: S101 - set with a missing agent
            return await self._finish(self._refusal(job, *refusal))
        # One guard for the invocation (task-51.4): the handler stage and the
        # model tools of the fallback share its call counter.
        start_invocation(agent.id, agent.definition, parent=parent_guard)
        # The trace shows the merged data that the head ran with.
        merged = (job.request, job.order) if job.parts else None
        await self._db().run(
            lambda c: store.mark_running(c, job.id, agent.version, merged)
        )
        job.parent_guard_run = parent_guard
        return await self.harnesses.of(agent).run(_JobRun(self, job))

    async def _peer_refusal(
        self, receiver: Agent, request: InvocationRequest
    ) -> tuple[str, str] | None:
        """The refusal of a peer message at its start, or ``None``.

        The sender must still be a live top-level agent that is on, with the
        peer group, and both current cores must still allow the link.
        """
        block = request.caller.get(PEER_KEY)
        sender_id = block.get("agent_id") if isinstance(block, Mapping) else None
        if not isinstance(sender_id, str):
            return "peer_not_found", "the peer message names no sender"
        sender = await self._agents().get(sender_id)
        refusal = sender_refusal(sender)
        if refusal is not None or sender is None:
            return refusal
        return link_refusal(sender, receiver)

    async def _sub_agent_guard(
        self, agent: Agent, job: _Job
    ) -> tuple[tuple[str, str] | None, InvocationGuard | None]:
        """The refusal of a sub-agent invocation, or the guard of its parent.

        The refusal codes: ``parent_not_found`` (an ancestor is deleted),
        ``parent_off`` (an ancestor is turned off) and ``exceeds_parent``
        (the core passes the current core of an ancestor, for example after
        the user narrowed the parent). The parent guard is the live guard of
        the waiting parent invocation, else check-only guards built from the
        current cores of the ancestors.
        """
        try:
            chain = await self._agents().ancestors(agent.id)
        except AgentNotFoundError as err:
            return (PARENT_NOT_FOUND, str(err)), None
        if not chain:
            return (PARENT_NOT_FOUND, "the parent of the sub-agent is deleted"), None
        if off := next((a for a in chain if not a.enabled), None):
            return (PARENT_OFF, f"the ancestor {off.name!r} is turned off"), None
        errors = ancestor_errors(chain, agent.definition)
        if errors:
            first = errors[0]
            path = ".".join(str(p) for p in first["loc"])
            message = (
                f"the core of the sub-agent passes the core of an ancestor "
                f"({path}: {first['msg']}); the parent or the user must narrow it"
            )
            return (EXCEEDS_PARENT, message), None
        live = job.parent_guard
        if live is not None and live.agent_id == chain[0].id:
            return None, live
        return None, ancestor_guards([(a.id, a.definition) for a in chain])

    # ------------------------------------------------------------ results

    def _result(self, job: _Job, status: Any, **fields: Any) -> InvocationResult:
        agent = job.agent
        return InvocationResult(
            invocation_id=job.id,
            agent_id=job.request.agent_id,
            status=status,
            agent_version=None if agent is None else agent.version,
            parent_agent_id=job.parent_agent_id,
            source=job.request.source,
            **fields,
        )

    def _refusal(self, job: _Job, code: str, message: str) -> InvocationResult:
        return self._result(job, "error", error_code=code, error=message)

    async def _refuse(self, job: _Job, code: str, message: str) -> None:
        """Record and return an invocation that never runs."""
        result = self._refusal(job, code, message)
        await self._db().run(lambda c: store.insert_finished(c, job.request, result))
        self._deliver(job, result)

    async def _cancelled(self, job: _Job) -> InvocationResult:
        return await self._finish(
            self._result(
                job,
                "cancelled",
                error_code=CANCELLED,
                error="the invocation was cancelled",
            )
        )

    async def _fallback(
        self, job: _Job, reason: FallbackReason, **fields: Any
    ) -> InvocationResult:
        agent = job.agent
        if agent is None:
            agent = await self._agents().get(job.request.agent_id)
        definition = None if agent is None else agent.definition
        result = await fallback_result(
            self._db(),
            self._result(job, "fallback", **fields),
            job.request,
            definition,
            reason,
        )
        return await self._finish(result)

    async def _finish(self, result: InvocationResult) -> InvocationResult:
        db = self._db()
        pusd = await db.run(lambda c: store.cost_pusd(c, result.invocation_id))
        result = replace(result, cost_usd=from_pusd(pusd))
        await db.run(lambda c: store.finish(c, result))
        return result

    def _deliver(self, job: _Job, result: InvocationResult) -> None:
        if not job.future.done():
            job.future.set_result(result)
        for listener in list(self._listeners):
            try:
                listener(result)
            except Exception:
                _LOG.exception("a result listener failed")

    # ------------------------------------------------------------ recovery

    async def _recover(self) -> None:
        """Run the queue of the last app run again (design section 9.6). Each
        invocation keeps its order number, and the limit applies again."""
        db = self._db()
        rows = await db.run(store.pending)
        reader = self._agents()
        resumed = 0
        for row in rows:
            # A fork or a test invocation of an earlier version never runs
            # again: it records the fallback with ``app_restart``, as a
            # running invocation does.
            old = row.dry_run or row.request.source in REMOVED_SOURCES
            self._arrivals = max(self._arrivals, row.arrival)
            # The harness can resume an invocation after a restart: its item still
            # waits in the inbox of the agent, or the agent has it.
            resume = (
                row.status == "running"
                and not old
                and not row.waits
                and await self._resumes(reader, row.request, row.id)
            )
            if row.waits:
                # The caller got an error, or it is gone after a crash.
                for harness in self.harnesses.kinds().values():
                    await harness.expire(row.request.agent_id, row.id)
            if (row.status == "running" and not resume) or old or row.waits:
                version = (
                    None
                    if row.agent_version is None
                    else await reader.get_version(
                        row.request.agent_id, row.agent_version
                    )
                )
                base = InvocationResult(
                    invocation_id=row.id,
                    agent_id=row.request.agent_id,
                    status="fallback",
                    agent_version=row.agent_version,
                    dry_run=row.dry_run,
                    source=row.request.source,
                )
                definition = None if version is None or old else version.definition
                result = await fallback_result(
                    db, base, row.request, definition, "app_restart"
                )
                result = await self._finish(result)
                for listener in list(self._listeners):
                    try:
                        listener(result)
                    except Exception:
                        _LOG.exception("a result listener failed")
                continue
            job = _Job(
                row.id,
                row.request,
                asyncio.get_running_loop().create_future(),
                order=row.arrival,
                resumed=resume,
                deadline=row.deadline,
            )
            lane = self._lanes.setdefault(
                row.request.queue_key, _Lane(row.request.queue_key)
            )
            if not self._add_to_head(lane, job):
                lane.waiting.append(job)
            resumed += 1
        if rows:
            _LOG.info(
                "router: %d invocations resumed, %d recorded as failed",
                resumed,
                len(rows) - resumed,
            )
        for lane in list(self._lanes.values()):
            for job in list(lane.waiting):
                agent = await reader.get(job.request.agent_id)
                if agent is not None:
                    self._trim(lane, self._limit(agent, job.request), job.request)
            self._pump(lane)

    def _add_to_head(self, lane: _Lane, job: _Job) -> bool:
        """Merge a queued job of the last app run into the job of its trigger."""
        key = coalesce.merge_key(job.request)
        if key is None or job.resumed:
            return False
        for head in lane.waiting:
            if coalesce.merge_key(head.request) != key:
                continue
            if len(head.parts) < coalesce.merged_count(head.request):
                # The stored data of the head has the data of this part already. The
                # rows come in the order of arrival, so its parts are the first ones.
                head.parts.append(job)
                head.order = max(head.order, job.order)
                return True
            if not head.resumed:
                self._add_part(head, job)
                return True
        return False

    # ------------------------------------------------------------ helpers

    async def _resumes(
        self, reader: AgentReader, request: InvocationRequest, invocation_id: str
    ) -> bool:
        """True if the harness of the agent resumes the running invocation
        after a restart."""
        agent = await reader.get(request.agent_id)
        if agent is None:
            return False
        harness = self.harnesses.find(agent)
        return harness is not None and await harness.resumes(request, invocation_id)

    def _harness_refusal(self, agent: Agent, job: _Job) -> tuple[str, str] | None:
        """The refusal of the harness of ``agent``. An install that binds no
        runtime for the kind refuses with ``harness_unavailable``."""
        kind = agent.definition.kind
        # A harness whose prerequisite check failed at start (TASK-208.3).
        # Its runtime is not bound (TASK-210.3), so the reason of the check
        # comes first.
        reason = DESCRIPTORS.unavailable_reason(kind)
        if reason is not None:
            return HARNESS_UNAVAILABLE, reason
        harness = self.harnesses.find(agent)
        if harness is None:
            return (
                HARNESS_UNAVAILABLE,
                f"no harness runs agents of the kind {kind!r} on this install",
            )
        return harness.refusal(agent, job.request)

    def _harness_of(self, job: _Job) -> Harness | None:
        """The harness of the admitted agent of ``job``, or ``None``."""
        return None if job.agent is None else self.harnesses.find(job.agent)

    def _db(self) -> Database:
        if self._ctx is None:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        return self._ctx.db

    def _agents(self) -> AgentReader:
        if self._reader is None:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        return self._reader


async def fallback_result(
    db: Database,
    base: InvocationResult,
    request: InvocationRequest,
    definition: AgentDefinition | None,
    reason: FallbackReason,
) -> InvocationResult:
    """Apply ``on_failure`` of the definition (design section 9.7).

    ``base`` holds the fields that the router already knows (turn, rule,
    version). The result has the path ``fallback`` and the reason.
    """
    base = replace(base, path="fallback", fallback_reason=reason, result=None)
    mode = "error" if definition is None else definition.on_failure.mode
    message = f"the agent could not answer ({reason})"
    if base.error:
        message += f": {base.error}"
    if mode == "last_result":
        found, value = await db.run(
            lambda c: store.last_result(c, request.agent_id, request.source_key)
        )
        if found:
            return replace(base, status="fallback", result=value)
        return replace(
            base,
            status="error",
            error_code=NO_LAST_RESULT,
            error=f"{message}; no earlier result exists",
        )
    if mode == "fixed":
        assert definition is not None  # noqa: S101 - mode comes from it
        return replace(base, status="fallback", result=definition.on_failure.value)
    if mode == "no_change":
        return replace(base, status="fallback", result=None)
    return replace(base, status="error", error_code=FALLBACK_ERROR, error=message)


__all__ = [
    "InvocationHandle",
    "RetryingChatModels",
    "RouterComponent",
    "RouterNotRunningError",
    "fallback_result",
]
