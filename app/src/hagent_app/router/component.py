"""The router: one entry point for every invocation (design 9.4, 9.6, 9.7).

``RouterComponent.submit(request)`` handles one invocation in this order:

1. If the agent does not exist or is turned off, refuse it with an error.
2. Apply the concurrency mode of the agent to its queue (section 9.6).
3. When the invocation starts, read the agent snapshot. The invocation
   keeps it to the end, so that a change takes effect only between
   invocations. Collect the input values.
4. Ask the rule stage (task-13). Until task-13, no rule matches.
5. Run an agent turn. If the turn cannot give a result, return the
   fallback (section 9.7).
6. Record the path, the result, the cost, the definition version and the
   rule version in ``invocations``.

The ``invocations`` table is also the persistent queue. After a restart,
the router runs the queued invocations again, and records the running ones
as failed with the fallback.

Terms:

- **Lane**: the queue of one agent, or of one Assist conversation.
- **Active job**: a running invocation that nobody cancelled.
- **Fork**: an invocation with the source ``fork`` that runs outside the
  lanes (task-58, ``router/forks.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from aiohttp import web

from hagent_app.agents import Agent, AgentDefinition, AgentReader
from hagent_app.agents.bounds import ancestor_errors
from hagent_app.agents.models import AgentNotFoundError, DefinitionInvalidError
from hagent_app.agents.prompts import PromptSettings, effective_prompt
from hagent_app.agents.service import DefinitionCheck
from hagent_app.code.contract import invocation_kind
from hagent_app.code.wakes import merge_trigger
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    ancestor_guards,
    clear_context,
    guarded,
    start_invocation,
    under,
)
from hagent_app.ha.state_cache import OUTAGE_CAUSES
from hagent_app.http.errors import ApiError
from hagent_app.peers.rules import link_refusal, sender_refusal
from hagent_app.providers.meter import (
    OperatorTurn,
    current_invocation,
    current_operator,
)
from hagent_app.providers.prices import from_pusd
from hagent_app.providers.retry import RetryingModel, RetryPolicy
from hagent_app.router import coalesce, store
from hagent_app.router.api import RouterApi
from hagent_app.router.config import REMOVED_OPTIONS, RouterConfig
from hagent_app.router.errors import RouterNotRunningError
from hagent_app.router.forks import (
    ForkBody,
    ForkError,
    ForkOrigin,
    ForkSlots,
    fork_block,
    fork_request,
    marker_text,
)
from hagent_app.router.models import (
    AGENT_NOT_FOUND,
    AGENT_OFF,
    ASSIST_OFF,
    BUSY,
    CANCELLED,
    CHAT_SOURCE,
    CODE_RUNTIME_MISSING,
    CODE_SOURCE_UNSUPPORTED,
    EXCEEDS_PARENT,
    FALLBACK_ERROR,
    FOLLOW_UP_FAILED,
    FORK_LIMIT,
    FORK_SOURCE,
    NO_LAST_RESULT,
    NO_RULE_SOURCES,
    NOT_RUNNING,
    PARENT_NOT_FOUND,
    PARENT_OFF,
    PEER_KEY,
    PEER_SOURCE,
    QUEUE_FULL,
    FallbackReason,
    InvocationRequest,
    InvocationResult,
)
from hagent_app.router.overlay import StateOverlay, sample_state
from hagent_app.router.rules import (
    HandlerStep,
    NoRules,
    RuleOutcome,
    RuleRequest,
    RuleStage,
)
from hagent_app.turns.epochs import review_epoch
from hagent_app.turns.models import (
    REVIEW_KEY,
    TRIGGER_REVIEW,
    WAKE_UP_SOURCE,
    FollowUp,
    TurnInput,
    TurnRecord,
    TurnResult,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.config import Config
    from hagent_app.ha import State
    from hagent_app.ha.state_cache import OutageView
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage import Database
    from hagent_app.tools import StateView, ToolsComponent

_LOG = logging.getLogger(__name__)

# The default limit of merged changes (task-57). The lane field ``coalesce``
# hides the module name inside the class body.
_MAX_CHANGES = coalesce.MAX_CHANGES

# The reserved key of the turn data for the handler chain (task-51.1).
PIPELINE_KEY = "_pipeline"
# The sources of code agent invocations that wait for the end of an HA
# outage before the handler runs (TASK-136). No caller waits for them.
HA_WAIT_SOURCES = frozenset({"event", "schedule", "input"})
# The longest wait for HA. HA Core usually starts again in 1 to 3 minutes.
HA_WAIT_SECONDS = 300.0


def _no_wait(states: OutageView) -> bool:
    """True when a handler need not wait for HA (TASK-136): the cache is
    current, or the outage episode expired."""
    return states.current or not states.masking


def _router_config(config: Config) -> RouterConfig:
    """The ``router`` options. Ignore an option that an earlier version had."""
    raw = config.options.get("router")
    if isinstance(raw, Mapping) and (old := REMOVED_OPTIONS & set(raw)):
        _LOG.warning("ignoring removed router options: %s", sorted(old))
        kept = {k: v for k, v in raw.items() if k not in REMOVED_OPTIONS}
        config = replace(config, options={**config.options, "router": kept})
    return config.section("router", RouterConfig)


def _mode_refusal(
    mode: Mode, size: int, lane: _Lane, *, operator: bool = False
) -> tuple[str, str] | None:
    """The refusal of the concurrency mode for a new invocation, or None.
    ``operator``: the typed operator flag of the invocation."""
    if mode == "single" and lane.busy:
        return BUSY, "the agent is busy (mode single)"
    # A chat message that the budget holds still counts (TASK-151): the
    # pending wake keeps a bounded number of chat messages. A flagged
    # message counts only the held flagged messages. So held unflagged
    # messages never refuse it while only the agent budget is spent
    # (TASK-142). Each kind has its own bound. With the default size
    # (10), the sum stays below the chat limit of the pending wake (50).
    held = lane.held(operator=operator)
    if mode == "queued" and (lane.busy or held) and len(lane.waiting) + held >= size:
        return QUEUE_FULL, f"the queue holds {size}"
    if mode == "parallel" and len(lane.active) >= size:
        return QUEUE_FULL, f"{size} invocations run"
    return None


def _set_merge(
    lane: _Lane, agent: Agent, request: InvocationRequest, mode: Mode
) -> None:
    """Set the merge settings of the lane of ``request`` (task-57).

    Only the agent lane in mode ``queued`` merges. A conversation lane and
    the other modes never merge.
    """
    concurrency = agent.definition.concurrency
    lane.max_changes = concurrency.coalesce_max_changes
    if (
        request.conversation_id
        or mode != "queued"
        or concurrency.mode != "queued"
        or not concurrency.coalesce
    ):
        lane.coalesce = frozenset()
        return
    lane.coalesce = frozenset(concurrency.coalesce_sources) & coalesce.MERGEABLE_SOURCES


def _join_trigger_fire(job: _Job, request: InvocationRequest) -> None:
    """Merge a further fire of a conversation trigger into the waiting
    review ``job`` (TASK-160): its changes or events, its count and its
    missed count join the trigger block, as a code agent merges them in
    its pending wake (``merge_trigger``). Only memory changes, as for a
    merge of the router (``_add_part``): the stored row of the waiting job
    keeps the first block, so a restart loses the joined fires."""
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


type Mode = Literal["queued", "single", "restart", "parallel"]
type ResultListener = Callable[[InvocationResult], None]


class FallbackNotices(Protocol):
    """Notices that the app gives the next fallback turn of an agent.

    The router puts ``pending`` into the turn data under ``_pipeline.<key>``
    (a reserved key that a caller cannot set). After a
    turn that ran (not a dry run, not failed), it calls ``delivered``.
    """

    key: str

    async def pending(self, agent_id: str) -> list[dict[str, Any]]:
        """The notices that wait for the agent."""
        ...

    async def delivered(
        self, agent_id: str, notices: list[dict[str, Any]], invocation_id: str
    ) -> None:
        """Record that the fallback turn of ``invocation_id`` got them."""
        ...


type ActivityListener = Callable[[str, int], None]

# Stop reasons of an agent turn -> fallback reasons (design section 9.7).
_REASONS: dict[str, FallbackReason] = {
    "budget": "budget",
    "provider_error": "provider_unreachable",
    "tool_call_limit": "tool_call_limit",
    "token_limit": "token_limit",
    "request_limit": "request_limit",
    "invalid_result": "invalid_result",
    "error": "turn_failed",
}


class _History(Protocol):
    async def get(self, turn_id: str) -> TurnRecord | None: ...


class CodeRunner(Protocol):
    """The code runtime as the router sees it (task-66.4)."""

    def enabled(self) -> bool: ...

    async def invoke(
        self, agent: Agent, invocation_id: str, request: InvocationRequest
    ) -> CodeOutcomeLike: ...

    async def chat(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        *,
        on_held: Callable[[], None] | None = None,
        on_taken: Callable[[], None] | None = None,
    ) -> CodeChatLike:
        """Wait for the reply of the turn. Call ``on_held`` each time the
        budget or a provider wait (TASK-169) holds the message in the
        pending wake, and ``on_taken`` each
        time a turn takes the held message (TASK-151)."""
        ...

    async def drop_chat(self, agent_id: str, invocation_id: str) -> None: ...

    async def test(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        states: StateView | None = None,
    ) -> CodeTestLike: ...


class CodeChatLike(Protocol):
    """The reply of a conversation turn to one chat message
    (``hagent_app.code.waker.ChatReply``, TASK-68)."""

    @property
    def ok(self) -> bool: ...

    @property
    def text(self) -> str | None: ...

    @property
    def error(self) -> str | None: ...

    @property
    def code(self) -> str | None: ...


class CodeTestLike(Protocol):
    """The outcome of a test run of a code agent
    (``hagent_app.code.test_invocation.CodeTestRun``, TASK-68)."""

    @property
    def ok(self) -> bool: ...

    @property
    def response(self) -> Any: ...

    @property
    def outcome(self) -> dict[str, Any]: ...

    @property
    def planned(self) -> list[dict[str, Any]]: ...

    @property
    def denied(self) -> list[dict[str, Any]]: ...

    @property
    def calls(self) -> list[dict[str, Any]]: ...

    def error(self) -> str: ...


class CodeOutcomeLike(Protocol):
    """The outcome of one code invocation (``hagent_app.code.CodeOutcome``)."""

    @property
    def ok(self) -> bool: ...

    @property
    def response(self) -> Any: ...

    @property
    def reason(self) -> FallbackReason | None: ...

    @property
    def error(self) -> str | None: ...


class TurnsLike(Protocol):
    """What the router needs from ``TurnsComponent``."""

    @property
    def history(self) -> _History: ...

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult: ...


@dataclass(eq=False, slots=True)
class _Job:
    """One invocation in a lane, or one test invocation."""

    id: str
    request: InvocationRequest
    future: asyncio.Future[InvocationResult]
    task: asyncio.Task[None] | None = None
    # "cancelled" (restart mode or ``cancel``) or "app_stopped".
    cancel_reason: str | None = None
    agent: Agent | None = None
    dry_run: bool = False
    # The start of the handler stage of a pipeline agent, for the HA
    # outage check (TASK-136).
    stage_start: datetime | None = None
    # A test invocation: the snapshot to use, and the sample states.
    agent_override: Agent | None = None
    samples: Mapping[str, State] = field(default_factory=dict)
    states: StateView | None = None
    turn: TurnResult | None = None
    # A follow-up of a turn (a review after a change of instructions). It
    # waits as in mode ``queued`` in every mode, and mode ``restart`` never
    # cancels it.
    follow_up: bool = False
    # The handler chain of the invocation (``HandlerStep.to_data``).
    chain: tuple[dict[str, Any], ...] = ()
    # The pipeline version that the rule stage read, if it ran.
    pipeline_version: int | None = None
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
    # A fork (task-58): it runs outside the lanes. ``fork_body`` runs a
    # handler fork; ``None`` runs an agent turn from the main history.
    fork: bool = False
    fork_body: ForkBody | None = None
    # The test run of a code agent (TASK-68).
    code_test: CodeTestLike | None = None
    # A chat message of a code agent that the budget holds in the pending
    # wake (TASK-151). It stays running, but it does not hold its lane. It
    # holds the lane again when a turn takes it (``_take_lane``).
    released: bool = False


@dataclass(eq=False, slots=True)
class _Lane:
    key: str
    mode: Mode = "queued"
    running: set[_Job] = field(default_factory=set)
    waiting: deque[_Job] = field(default_factory=deque)
    # The sources that merge in this lane (task-57). Empty: no merge.
    coalesce: frozenset[str] = frozenset()
    max_changes: int = _MAX_CHANGES

    def mergeable(self, job: _Job) -> bool:
        """True if ``job`` can merge with another job of this lane."""
        return (
            job.request.source in self.coalesce
            and coalesce.merge_key(job.request) is not None
            and not job.follow_up
            and not job.dry_run
            and job.cancel_reason is None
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

    def held(self, *, operator: bool = False) -> int:
        """The running chat messages that the budget holds (TASK-151).
        ``operator``: count only the messages with the operator flag."""
        return sum(
            1
            for j in self.running
            if j.released
            and j.cancel_reason is None
            and (j.request.operator or not operator)
        )

    @property
    def busy(self) -> bool:
        return bool(self.active or self.waiting)


class InvocationHandle:
    """A submitted invocation. ``await handle.result()`` gives the result."""

    def __init__(self, invocation_id: str, future: asyncio.Future[InvocationResult]):
        self.invocation_id = invocation_id
        self._future = future

    def done(self) -> bool:
        """True when the invocation has ended."""
        return self._future.done()

    async def result(self) -> InvocationResult:
        """Wait for the result. A cancelled wait does not stop the invocation.

        Use ``RouterComponent.cancel`` to stop it (``on_timeout: cancel``).
        """
        return await asyncio.shield(self._future)


@dataclass(frozen=True, slots=True)
class TestOutcome:
    """The result of a test invocation and the record of its turn."""

    result: InvocationResult
    turn: TurnResult | None
    record: TurnRecord | None
    # The test run of a code agent (TASK-68), or ``None``.
    code: CodeTestLike | None = None


class RetryingChatModels:
    """The chat model factory of ``TurnsComponent``, with retries.

    It wraps each ``MeteredModel`` in a ``RetryingModel``. The router sets
    ``policy`` from its options when it starts.
    """

    def __init__(self, factory: Callable[[Any, str, str | None], Any]) -> None:
        self._factory = factory
        self.policy = RetryPolicy()

    def __call__(
        self, ref: Any, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Any:
        return RetryingModel(self._factory(ref, agent_id, cache_lifetime), self.policy)


class RouterComponent:
    """The router. List it after ``turns`` in ``default_components``.

    Task-15 (scheduler) and task-17 (``hagent.invoke``, AI Task, Assist)
    call ``submit`` or ``invoke``. Task-13 sets ``rules`` before the app
    starts.
    """

    name = "router"

    def __init__(
        self,
        turns: TurnsLike,
        *,
        tools: ToolsComponent | None = None,
        rules: RuleStage | None = None,
        models: RetryingChatModels | None = None,
    ) -> None:
        self._turns = turns
        self._tools = tools
        self.rules: RuleStage = rules or NoRules()
        self._models = models
        # The stored prompt texts of the settings (task-26), or None.
        self.prompt_settings: PromptSettings | None = None
        # The outside check of a definition save (task-29: the cache
        # lifetime). A test invocation with a draft runs it too.
        self.definition_check: DefinitionCheck | None = None
        # The notices for the next fallback turn (task-51.4: the automatic
        # pipeline rollback), or None.
        self.fallback_notices: FallbackNotices | None = None
        # Ends the pending review of a history epoch (task-59): a handler
        # can answer the review after a change of instructions. Set by the
        # app (``TurnHistory.clear_review``), or None.
        self.clear_review: Callable[[str, int], Awaitable[None]] | None = None
        # The code runtime of code agents (task-66.4), or None. With the
        # setting code_agents off it is not enabled, and the router refuses
        # each invocation of a code agent as before.
        self.code: CodeRunner | None = None
        self._ctx: AppContext | None = None
        self._reader: AgentReader | None = None
        self._config = RouterConfig()
        self._lanes: dict[str, _Lane] = {}
        self._free: set[_Job] = set()
        self._lock = asyncio.Lock()
        self._listeners: list[ResultListener] = []
        self._activity: list[ActivityListener] = []
        self._follow_ups: set[asyncio.Task[None]] = set()
        self._forks: ForkSlots[_Job] = ForkSlots()
        # The change events of the agents (task-58): a fork stops when its
        # agent or an ancestor is turned off or deleted. Set by the app.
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
        self._forks = ForkSlots(self._config.max_forks_per_agent)
        self._stopping = False
        if self.agent_events is not None and self._unsubscribe is None:
            self._unsubscribe = self.agent_events.subscribe(self._on_agent_change)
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
        jobs += list(self._free)
        jobs += list(self._forks)
        for job in jobs:
            if job.task is not None and not job.task.done():
                job.cancel_reason = job.cancel_reason or "app_stopped"
                job.task.cancel()
        tasks = [j.task for j in jobs if j.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._follow_ups:
            await asyncio.gather(*list(self._follow_ups), return_exceptions=True)
        for lane in self._lanes.values():
            heads = [*lane.waiting, *jobs]
            for job in [*lane.waiting, *(p for j in heads for p in j.parts)]:
                if not job.future.done():
                    job.future.set_result(
                        self._refusal(job, NOT_RUNNING, "the app stops; it runs later")
                    )
        self._lanes.clear()
        self._free.clear()
        self._forks.clear()
        self._ctx = None

    # ------------------------------------------------------------ interface

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``: the test invocation."""
        return RouterApi(self._running).routes()

    def _running(self) -> RouterComponent:
        if self._ctx is None or self._stopping:
            raise ApiError(503, "not_ready", "the agent runtime is not running")
        return self

    def add_result_listener(self, listener: ResultListener) -> None:
        """Call ``listener`` with each final result, also of resumed runs.

        Task-17 uses it to fire ``hagent_result`` for invocations that no
        caller waits for. ``listener`` is a plain function. It must be fast.
        """
        self._listeners.append(listener)

    def add_activity_listener(self, listener: ActivityListener) -> None:
        """Call ``listener(agent_id, running)`` when an invocation starts or ends.

        ``running`` is the number of invocations of the agent that run now,
        in every lane of the agent (also Assist lanes). Test invocations do
        not count. Task-17 uses it for the status sensor. ``listener`` is a
        plain function. It must be fast.
        """
        self._activity.append(listener)

    def running_count(self, agent_id: str) -> int:
        """The number of invocations of ``agent_id`` that run now."""
        return sum(
            len(lane.running)
            for key, lane in self._lanes.items()
            if key == agent_id or key.startswith(f"{agent_id}/")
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
        handle = await self.submit(request)
        return await handle.result()

    async def submit(
        self,
        request: InvocationRequest,
        *,
        parent_guard: InvocationGuard | None = None,
    ) -> InvocationHandle:
        """Accept one invocation and return its handle at once.

        ``parent_guard`` is the live guard of the parent invocation that
        sends an invocation to its sub-agent (task-51.5). The model calls of
        the sub-agent handlers then count toward it too.
        """
        return await self._submit(request, parent_guard=parent_guard)

    async def submit_follow_up(
        self, agent_id: str, follow_up: FollowUp, *, after: str | None = None
    ) -> InvocationHandle:
        """Accept a follow-up invocation of a turn (design section 13.1).

        A follow-up waits as in mode ``queued`` in every concurrency mode: it
        never cancels other work, a busy lane never refuses it, and mode
        ``restart`` never cancels it. If the same follow-up is already queued
        or running for the agent, return the handle of that invocation.
        ``after`` names the invocation that asked for it.
        """
        caller = dict(follow_up.caller)
        if after is not None:
            caller["after_invocation"] = after
        request = InvocationRequest(
            agent_id, follow_up.source, data=follow_up.data, caller=caller
        )
        return await self._submit(request, follow_up=True)

    def _same_follow_up(self, request: InvocationRequest) -> _Job | None:
        # A review after a change of instructions is the same review when
        # it names the same epoch, also across sources: a queued row of an
        # earlier version has the source ``review`` (task-59 L2).
        epoch = review_epoch(request.data)
        for lane in self._lanes.values():
            for job in [*lane.running, *lane.waiting]:
                if (
                    not job.follow_up
                    or job.cancel_reason is not None
                    or job.request.agent_id != request.agent_id
                ):
                    continue
                if epoch is not None and review_epoch(job.request.data) == epoch:
                    return job
                if job.request.source == request.source and dict(
                    job.request.data
                ) == dict(request.data):
                    return job
        return None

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
                    and other.agent_id == request.agent_id
                    and other.source == WAKE_UP_SOURCE
                    and other.caller.get(REVIEW_KEY) == TRIGGER_REVIEW
                    and other.caller.get("trigger_id") == trigger_id
                ):
                    return job
        return None

    async def _submit(
        self,
        request: InvocationRequest,
        *,
        follow_up: bool = False,
        parent_guard: InvocationGuard | None = None,
    ) -> InvocationHandle:
        if self._ctx is None:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        db = self._ctx.db
        job = _Job(
            uuid.uuid4().hex,
            request,
            asyncio.get_running_loop().create_future(),
            follow_up=follow_up,
            parent_guard=parent_guard,
        )
        handle = InvocationHandle(job.id, job.future)
        async with self._lock:
            if self._stopping:
                msg = "the router is not running"
                raise RouterNotRunningError(msg)
            same = self._same_follow_up(request) if follow_up else None
            if same is None and (same := self._waiting_trigger_turn(request)):
                # Synchronous, so the job cannot start between the look-up
                # and the merge.
                _join_trigger_fire(same, request)
            if same is not None:
                return InvocationHandle(same.id, same.future)
            agent = await self._agents().get(request.agent_id)
            if agent is not None:
                job.parent_agent_id = agent.parent_agent_id
            if agent is None:
                job.future.set_result(
                    self._refusal(job, AGENT_NOT_FOUND, "the agent does not exist")
                )
                return handle
            if (refusal := _agent_refusal(agent, request)) is not None:
                await self._refuse(job, *refusal)
                return handle
            lane = self._lanes.setdefault(request.queue_key, _Lane(request.queue_key))
            mode, size = self._mode(agent, request)
            lane.mode = mode
            _set_merge(lane, agent, request, mode)
            # A mergeable invocation merges into the waiting one with the
            # same merge key (task-57). It takes no queue slot, so the queue
            # limit does not refuse it.
            merges = not follow_up and lane.merge_target(job) is not None
            # A follow-up waits as in mode queued, with no size limit (see
            # ``submit_follow_up``).
            refusal = (
                None
                if follow_up or merges
                else _mode_refusal(mode, size, lane, operator=request.operator)
            )
            if refusal is not None:
                await self._refuse(job, *refusal)
                return handle
            await db.run(lambda c: store.insert(c, job.id, request, status="queued"))
            # A job of this lane can end during the insert, and its done
            # callback then removes the empty lane. Only ``submit`` creates
            # lanes, under the lock, so the same lane object goes back.
            self._lanes[request.queue_key] = lane
            # The target can start during the insert: look again.
            target = None if follow_up else lane.merge_target(job)
            if target is not None:
                self._add_part(lane, target, job)
                return handle
            if mode == "restart" and not follow_up:
                # A follow-up (a review) is never cancelled by a restart.
                # Nor is a peer message (task-55 review L2): the sender got
                # "queued" and does not learn of a loss.
                for other in [*lane.running, *lane.waiting]:
                    if not other.follow_up and other.request.source != PEER_SOURCE:
                        self._cancel_job(lane, other, "cancelled")
            lane.waiting.append(job)
            self._pump(lane)
        return handle

    def _add_part(self, lane: _Lane, head: _Job, part: _Job) -> None:
        """Merge ``part`` into the waiting job ``head`` (task-57).

        Only memory changes: the row of the part stays ``queued`` until the
        head ends (``_settle_parts``). Synchronous, so the head cannot start
        between the merge of its data and the record of the part.
        """
        head.request = coalesce.merge(
            head.request, part.request, max_changes=lane.max_changes
        )
        head.parts += [part, *part.parts]
        part.parts = []

    def _absorb(self, lane: _Lane, head: _Job) -> None:
        """Merge the waiting jobs with the merge key of ``head`` into it.

        This finds work after a restart, or after a change of the setting:
        new jobs normally merge when they arrive.
        """
        if not lane.mergeable(head):
            return
        key = coalesce.merge_key(head.request)
        for other in [w for w in lane.waiting if lane.mergeable(w)]:
            if coalesce.merge_key(other.request) == key:
                lane.waiting.remove(other)
                self._add_part(lane, head, other)

    async def _settle_parts(self, job: _Job, result: InvocationResult) -> None:
        """End the parts of a job that ended. Never raises.

        - The head stopped with the app: the rows stay ``queued`` and run
          again on the next start. The callers get ``not_running``.
        - The head was cancelled: the parts end ``cancelled`` too.
        - Else the parts end ``coalesced``, with no cost.

        Each part keeps the link to the head in ``coalesced_into``.
        """
        parts, job.parts = job.parts, []
        if not parts:
            return
        stopped = (
            job.cancel_reason == "app_stopped"
            or result.fallback_reason == "app_stopped"
            or self._stopping
        )
        status = "cancelled" if result.status == "cancelled" else "coalesced"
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
            else:
                outcome = self._result(part, "coalesced", coalesced_into=job.id)
            part.future.set_result(outcome)

    async def cancel(self, invocation_id: str) -> bool:
        """Cancel a queued or running invocation. Return false if unknown.

        The invocation records ``cancelled`` and writes nothing more. A fork
        can be cancelled too.
        """
        for lane in self._lanes.values():
            for job in [*lane.running, *lane.waiting]:
                if job.id == invocation_id and job.cancel_reason is None:
                    self._cancel_job(lane, job, "cancelled")
                    self._pump(lane)
                    return True
        for job in self._forks:
            if job.id == invocation_id and job.cancel_reason is None:
                self._cancel_fork(job)
                return True
        return False

    def _cancel_fork(self, job: _Job) -> None:
        job.cancel_reason = "cancelled"
        if job.task is not None:
            job.task.cancel()

    def _cancel_forks_of(self, invocation_id: str) -> None:
        """Cancel the forks that a sub-agent invocation started. Never raises.

        A fork of a main invocation is independent of it, but the work of a
        sub-agent belongs to the call of its parent (task-58 review L3).
        """
        for job in list(self._forks):
            if (
                job.cancel_reason is None
                and fork_block(job.request).get("started_by") == invocation_id
            ):
                self._cancel_fork(job)

    def _on_agent_change(self, event: ChangeEvent) -> None:
        """Check the running forks when an agent changes (task-58)."""
        if event.topic != "agents" or not any(True for _ in self._forks):
            return
        task = asyncio.get_running_loop().create_task(self._check_forks())
        self._follow_ups.add(task)
        task.add_done_callback(self._follow_ups.discard)

    async def _check_forks(self) -> None:
        """Cancel each fork whose agent or an ancestor is off or deleted."""
        try:
            reader = self._agents()
            for job in list(self._forks):
                if job.cancel_reason is not None:
                    continue
                agent = await reader.get(job.request.agent_id)
                if agent is None or not agent.enabled:
                    self._cancel_fork(job)
                    continue
                if agent.parent_agent_id is None:
                    continue
                try:
                    chain = await reader.ancestors(agent.id)
                except AgentNotFoundError:
                    self._cancel_fork(job)
                    continue
                if not chain or any(not a.enabled for a in chain):
                    self._cancel_fork(job)
        except Exception:
            _LOG.exception("cannot check the running forks")

    # ------------------------------------------------------------ forks

    def fork_count(self, agent_id: str) -> int:
        """The number of forks of ``agent_id`` that run now (task-58)."""
        return self._forks.count(agent_id)

    def fork_room(self, agent_id: str) -> tuple[int, int]:
        """The running forks of the agent and the limit (``ForkAccess``)."""
        return self._forks.count(agent_id), self._forks.limit

    async def start_fork(
        self, agent_id: str, task: str, *, started_by: str | None
    ) -> dict[str, Any]:
        """Start a fork for ``self.fork`` (``ForkAccess``). Raise ``ForkError``."""
        handle = await self.fork(agent_id, task, origin="tool", started_by=started_by)
        return {
            "fork_id": handle.invocation_id,
            "status": "started",
            "note": (
                "The fork runs off your main thread. Its full result does not "
                "come back to you; your history gets a short marker with the "
                "start of the result when it ends."
            ),
        }

    async def fork(  # noqa: PLR0913 - one fork, described by its parts
        self,
        agent_id: str,
        task: str,
        *,
        origin: ForkOrigin = "tool",
        started_by: str | None = None,
        handler: Mapping[str, Any] | None = None,
        source: str | None = None,
        body: ForkBody | None = None,
    ) -> InvocationHandle:
        """Start a fork of the agent and return its handle at once (task-58).

        The fork runs outside the lanes of the agent: it never waits for,
        blocks or cancels a main invocation, and mode ``restart`` never
        cancels it. Each agent runs at most ``router.max_forks_per_agent``
        forks. ``body`` runs a handler fork; without it the fork is an
        agent turn that starts from a snapshot of the main history. When the
        fork ends, the router adds one short marker to the main history.
        Raise ``ForkError`` if the fork cannot start. The fork ID is the
        invocation ID of the handle.
        """
        if self._ctx is None:
            raise ForkError(NOT_RUNNING, "the router is not running")
        request = fork_request(
            agent_id,
            task,
            origin=origin,
            started_by=started_by,
            handler=handler,
            source=source,
        )
        job = _Job(
            uuid.uuid4().hex,
            request,
            asyncio.get_running_loop().create_future(),
            fork=True,
            fork_body=body,
        )
        async with self._lock:
            if self._stopping:
                raise ForkError(NOT_RUNNING, "the router is not running")
            agent = await self._agents().get(agent_id)
            if agent is None:
                raise ForkError(AGENT_NOT_FOUND, "the agent does not exist")
            if not agent.enabled:
                raise ForkError(AGENT_OFF, "the agent is turned off")
            if not self._forks.take(agent_id, job):
                limit = self._forks.limit
                raise ForkError(
                    FORK_LIMIT,
                    f"the agent runs {limit} forks; the limit is "
                    f"router.max_forks_per_agent ({limit}). Wait for a fork "
                    "to end",
                )
            job.parent_agent_id = agent.parent_agent_id
            try:
                await self._db().run(
                    lambda c: store.insert(c, job.id, request, status="queued")
                )
            except BaseException:
                self._forks.release(agent_id, job)
                raise
            job.task = asyncio.create_task(self._run(job), name=f"fork-{job.id}")
            job.task.add_done_callback(lambda _t: self._forks.release(agent_id, job))
        # The count of the status sensor stays that of the main thread, but
        # the event tells the management UI that a new invocation exists.
        self._notify_activity(agent_id)
        return InvocationHandle(job.id, job.future)

    async def _run_fork_body(
        self, job: _Job, agent: Agent, parent_guard: InvocationGuard | None
    ) -> InvocationResult:
        """Run the body of a handler fork under the guardrails of the core."""
        assert job.fork_body is not None  # noqa: S101 - checked by the caller
        handler = fork_block(job.request).get("handler") or {}
        rule_id = handler.get("id") if isinstance(handler, Mapping) else None
        rule_version = handler.get("version") if isinstance(handler, Mapping) else None
        ancestors = None if parent_guard is None else parent_guard.checks_only()
        try:
            with under(ancestors), guarded(agent.id, agent.definition):
                outcome = await job.fork_body(agent, job.id)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            code = getattr(err, "code", None) or type(err).__name__
            message = getattr(err, "message", None) or str(err)
            return await self._finish(
                self._result(
                    job,
                    "error",
                    error_code="fork_failed",
                    error=f"{code}: {message}",
                    turn_id=getattr(err, "turn_id", None),
                    rule_id=rule_id,
                    rule_version=rule_version,
                )
            )
        if not outcome.answered:
            return await self._finish(
                self._result(
                    job,
                    "error",
                    error_code="fork_declined",
                    error=outcome.reason,
                    turn_id=outcome.turn_id,
                    rule_id=rule_id,
                    rule_version=rule_version,
                )
            )
        await self._fork_answered(agent.id, job)
        return await self._finish(
            self._result(
                job,
                "ok",
                path="rule",
                result=outcome.result,
                turn_id=outcome.turn_id,
                rule_id=rule_id,
                rule_version=rule_version,
            )
        )

    async def _fork_marker(
        self, request: InvocationRequest, result: InvocationResult
    ) -> None:
        """Add the marker of an ended fork to the main history. Never raises.

        A handler fork adds no marker (task-58 review M4): a handler on a
        frequent event would fill the main history. Its outcome goes to the
        rule statistics and the handler chain of the invocation that started
        it (``rules/stage.py``).
        """
        add = getattr(self._turns, "add_fork_marker", None)
        if add is None or fork_block(request).get("origin") == "handler":
            return
        fork_id = result.invocation_id
        try:
            text = marker_text(fork_id, fork_block(request), result)
            await add(request.agent_id, text, result.turn_id)
        except Exception:
            _LOG.exception("cannot add the marker of fork %s", fork_id)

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

    async def test(
        self,
        agent_id: str,
        *,
        definition: AgentDefinition | None = None,
        text: str | None = None,
        data: Mapping[str, Any] | None = None,
        states: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> TestOutcome:
        """Run a test invocation: one dry-run agent turn with sample data.

        The test does not use the queue, so it never waits for, or cancels,
        real work. Tools check the scope as usual, but do not change HA or a
        store. ``states`` replace the state cache for this turn.
        """
        if self._ctx is None or self._stopping:
            msg = "the router is not running"
            raise RouterNotRunningError(msg)
        reader = self._agents()
        if definition is not None:
            agent = await reader.check_draft(agent_id, definition)
            errors = self.definition_check(definition) if self.definition_check else []
            if errors:
                msg = "the agent definition is not valid"
                raise DefinitionInvalidError(msg, errors)
            agent = replace(agent, definition=definition)
        else:
            found = await reader.get(agent_id)
            if found is None:
                msg = f"no agent with ID {agent_id!r}"
                raise AgentNotFoundError(msg)
            agent = found
        # A draft test ran a definition that no version holds. The marker
        # tells history readers that agent_version is only the base.
        caller = {"draft": True} if definition is not None else {}
        request = InvocationRequest(
            agent_id, "test", text=text, data=data or {}, caller=caller
        )
        samples = {
            eid: sample_state(eid, value) for eid, value in (states or {}).items()
        }
        job = _Job(
            uuid.uuid4().hex,
            request,
            asyncio.get_running_loop().create_future(),
            dry_run=True,
            agent_override=agent,
            samples=samples,
            states=StateOverlay(self._ctx.states, samples) if samples else None,
        )
        await self._db().run(
            lambda c: store.insert(c, job.id, request, status="queued", dry_run=True)
        )
        self._free.add(job)
        job.task = asyncio.create_task(self._run(job))
        job.task.add_done_callback(lambda _t: self._free.discard(job))
        result = await asyncio.shield(job.future)
        record = None
        if job.turn is not None:
            record = await self._turns.history.get(job.turn.turn_id)
        return TestOutcome(result, job.turn, record, job.code_test)

    # ------------------------------------------------------------ lanes

    def _mode(self, agent: Agent, request: InvocationRequest) -> tuple[Mode, int]:
        if request.conversation_id:
            # Assist runs the messages of one conversation in order. The
            # chat of an agent is one conversation, so its messages run one
            # at a time, outside the concurrency mode of the agent. A chat
            # message of a code agent that the budget holds frees the
            # queue (TASK-151, ``_release``).
            return "queued", self._config.assist_queue_size
        concurrency = agent.definition.concurrency
        if request.source == PEER_SOURCE and concurrency.mode == "restart":
            # A peer message never cancels the work of another agent
            # (task-55): it waits as in mode queued.
            return "queued", concurrency.queue_size
        return concurrency.mode, concurrency.queue_size

    def _pump(self, lane: _Lane) -> None:
        """Start waiting jobs while the mode permits it."""
        if self._stopping:
            return
        while lane.waiting and (lane.mode == "parallel" or not lane.active):
            job = lane.waiting.popleft()
            self._absorb(lane, job)
            self._start(lane, job)

    def _release(self, job: _Job) -> None:
        """Free the lane of a running chat message of a code agent that the
        budget or a provider wait holds (TASK-151, TASK-169). The message
        keeps its place in the pending wake of the agent, so the next
        message starts after it in the same order. In a budget hold, a
        flagged message can then start an operator turn. The job
        stays in ``running``, so a stop or a cancel still finds it."""
        if job.released or self._stopping:
            return
        job.released = True
        lane = self._lanes.get(job.request.queue_key)
        if lane is not None and job in lane.running:
            self._pump(lane)

    def _take_lane(self, job: _Job) -> None:
        """A turn takes the held chat message ``job`` (TASK-151). The job
        holds its lane again, so the router sends no other chat message
        until the turn ends: no unheld message joins the turn. Other jobs of
        the lane that started while the job was held keep running."""
        job.released = False

    def _start(self, lane: _Lane, job: _Job) -> None:
        lane.running.add(job)
        job.task = asyncio.create_task(self._run(job), name=f"invocation-{job.id}")
        job.task.add_done_callback(lambda _t: self._done(lane, job))
        self._notify_activity(job.request.agent_id)

    def _done(self, lane: _Lane, job: _Job) -> None:
        lane.running.discard(job)
        if not self._stopping:
            self._pump(lane)
            if not lane.running and not lane.waiting:
                self._lanes.pop(lane.key, None)
        self._notify_activity(job.request.agent_id)
        self._start_follow_ups(job)

    def _start_follow_ups(self, job: _Job) -> None:
        """Submit the follow-up invocations of the turn of a finished job.

        The lane has freed the job, so a follow-up never cancels or waits
        for the turn that asked for it. It goes through ``submit`` like any
        other invocation: in mode ``restart`` it cancels the next running
        job, in mode ``single`` a busy lane refuses it. Never raises.
        """
        try:
            if job.turn is None or job.dry_run or self._stopping:
                return
            for follow_up in job.turn.follow_ups:
                task = asyncio.create_task(self._submit_follow_up(job, follow_up))
                self._follow_ups.add(task)
                task.add_done_callback(self._follow_ups.discard)
        except Exception:
            _LOG.exception("cannot start the follow-ups of invocation %s", job.id)

    async def _submit_follow_up(self, job: _Job, follow_up: FollowUp) -> None:
        """Submit one follow-up. Log and record a failure; never raise."""
        try:
            handle = await self.submit_follow_up(
                job.request.agent_id, follow_up, after=job.id
            )
        except Exception as err:
            _LOG.exception("cannot submit a follow-up of invocation %s", job.id)
            try:
                request = InvocationRequest(
                    job.request.agent_id,
                    follow_up.source,
                    data=follow_up.data,
                    caller={**follow_up.caller, "after_invocation": job.id},
                )
            except ValueError:
                return
            await self._record_failed_follow_up(request, err)
            return
        if handle.done():
            result = await handle.result()
            if result.status == "error":
                _LOG.warning(
                    "the %s follow-up of invocation %s was refused: %s",
                    follow_up.source,
                    job.id,
                    result.error_code,
                )

    async def _record_failed_follow_up(
        self, request: InvocationRequest, err: Exception
    ) -> None:
        """Record a follow-up that ``submit`` could not take, as an error."""
        try:
            failed = _Job(
                uuid.uuid4().hex, request, asyncio.get_running_loop().create_future()
            )
            await self._refuse(failed, FOLLOW_UP_FAILED, f"{type(err).__name__}: {err}")
        except Exception:
            _LOG.exception("cannot record a failed follow-up of %s", request.agent_id)

    def _cancel_job(self, lane: _Lane, job: _Job, reason: str) -> None:
        job.cancel_reason = reason
        if job in lane.waiting:
            lane.waiting.remove(job)
            # The job records "cancelled" in its own task.
            self._start(lane, job)
        elif job.task is not None:
            job.task.cancel()

    # ------------------------------------------------------------ one run

    async def _run(self, job: _Job) -> None:
        # Each task has its own context, so the value stays in this run and
        # in the tasks that it starts (for example the summary update).
        current_invocation.set(job.id)
        # Set explicitly for each job (TASK-142): a job that an operator
        # turn submits (a follow-up, a sub-agent message) does not inherit
        # the operator turn.
        current_operator.set(
            OperatorTurn(job.request.agent_id) if job.request.operator else None
        )
        # The task copied the context of the task that submitted the job,
        # which can be the handler stage of a parent agent: drop its guard.
        clear_context()
        try:
            if job.parts and job.cancel_reason is None:
                # The trace shows the merged data that the head ran with.
                merged = job.request
                await self._db().run(lambda c: store.set_request(c, job.id, merged))
            if job.cancel_reason is not None:
                result = await self._cancelled(job)
            else:
                result = await self._execute(job)
        except asyncio.CancelledError:
            # The sub-agent invocations that this one sent stop too, and
            # theirs in turn (task-51.5).
            self._cancel_children(job.id)
            if job.request.source == "parent":
                self._cancel_forks_of(job.id)
            if job.cancel_reason == "app_stopped" and _code_chat(job):
                # The message waits in the pending wake of the code agent
                # (TASK-68). The row stays running, so the next start
                # resumes it (``_recover``) and the reply reaches it.
                if not job.future.done():
                    job.future.set_result(
                        self._refusal(job, NOT_RUNNING, "the app stops; it runs later")
                    )
                return
            if job.cancel_reason == "app_stopped":
                result = await asyncio.shield(self._fallback(job, "app_stopped"))
            else:
                if _code_chat(job) and self.code is not None:
                    # The operator stops waiting: no later turn acts on the
                    # message (TASK-68).
                    await asyncio.shield(
                        self.code.drop_chat(job.request.agent_id, job.id)
                    )
                result = await asyncio.shield(self._cancelled(job))
        except Exception as err:
            _LOG.exception("invocation %s failed", job.id)
            result = await asyncio.shield(
                self._fallback(job, "runtime_unavailable", error=repr(err))
            )
        if job.fork:
            await asyncio.shield(self._fork_marker(job.request, result))
        await asyncio.shield(self._settle_parts(job, result))
        self._deliver(job, result)

    async def _admit(
        self, job: _Job
    ) -> tuple[Agent | None, tuple[str, str] | None, InvocationGuard | None]:
        """The agent of the job, or the refusal. Also the parent guard."""
        agent = job.agent_override or await self._agents().get(job.request.agent_id)
        if agent is None:
            return None, (AGENT_NOT_FOUND, "the agent does not exist"), None
        job.parent_agent_id = agent.parent_agent_id
        if agent.definition.kind == "code":
            # A code agent never runs as a pipeline agent, also not in a test
            # invocation. It runs on the code runtime when code_agents is on.
            code_refusal = self._code_refusal(job)
            if code_refusal is not None:
                return agent, code_refusal, None
        # The agent and its definition can change while the job waits.
        refusal = None if job.dry_run else _agent_refusal(agent, job.request)
        if refusal is not None:
            return agent, refusal, None
        job.agent = agent
        if job.request.source == PEER_SOURCE and not job.dry_run:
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

    def _code_refusal(self, job: _Job) -> tuple[str, str] | None:
        """The refusal of an invocation of a code agent, or ``None``."""
        code = self.code
        if code is None or not code.enabled():
            msg = "code agents do not run: the setting code_agents is off"
            return CODE_RUNTIME_MISSING, msg
        source = job.request.source
        if job.dry_run or source == CHAT_SOURCE:
            # A test runs on a one-off worker, and a chat message goes to
            # the conversation of the agent (TASK-68).
            return None
        if invocation_kind(source) is None:
            msg = f"code agents do not run {source} invocations in this version"
            return CODE_SOURCE_UNSUPPORTED, msg
        return None

    async def _run_other(
        self, job: _Job, agent: Agent, parent_guard: InvocationGuard | None
    ) -> InvocationResult:
        """Run a fork body (task-58) or an invocation of a code agent."""
        if job.fork_body is not None:
            return await self._run_fork_body(job, agent, parent_guard)
        return await self._run_code(job, agent)

    async def _run_code(self, job: _Job, agent: Agent) -> InvocationResult:
        """Run the invocation on the worker of the code agent. A test runs
        on a one-off worker and a chat message in a conversation turn: they
        never reach the warm worker."""
        code = self.code
        assert code is not None  # noqa: S101 - checked in _admit
        if job.dry_run:
            return await self._test_code(job, agent, code)
        if job.request.source == CHAT_SOURCE:
            return await self._chat_code(job, agent, code)
        if not await self._wait_for_ha(job):
            return await self._fallback(
                job,
                "ha_unavailable",
                error=(
                    f"HA was not reachable for {HA_WAIT_SECONDS:g} s; the "
                    "handler did not run"
                ),
            )
        try:
            outcome = await code.invoke(agent, job.id, job.request)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.exception("the code runtime failed for invocation %s", job.id)
            return await self._fallback(
                job, "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        if outcome.ok:
            return await self._finish(
                self._result(job, "ok", path="code", result=outcome.response)
            )
        return await self._fallback(
            job, outcome.reason or "code_failed", error=outcome.error
        )

    async def _wait_for_ha(self, job: _Job) -> bool:
        """Wait for the end of an HA outage before a handler that reads HA
        state runs (TASK-136). Return False if HA is still not current after
        ``HA_WAIT_SECONDS``.

        Only the sources in ``HA_WAIT_SOURCES`` wait: no caller waits for
        them. The lane of the agent waits too, so the invocations that
        arrive in this time merge by the concurrency mode of the agent. An
        app stop cancels the wait. After the outage episode expired
        (``OUTAGE_BOUND``), nothing waits: the handler runs, and a failure
        counts as an agent error.
        """
        states = self._outages()
        if states is None or job.request.source not in HA_WAIT_SOURCES:
            return True
        if _no_wait(states):
            return True
        _LOG.info("invocation %s waits for HA", job.id)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(HA_WAIT_SECONDS):
                await states.wait_current()
        if not _no_wait(states):
            _LOG.warning(
                "invocation %s: HA was not reachable for %g s",
                job.id,
                HA_WAIT_SECONDS,
            )
            return False
        return True

    def _outages(self) -> OutageView | None:
        """The HA outage view of the state cache, or ``None``."""
        ctx = self._ctx
        states: OutageView | None = None if ctx is None else ctx.states
        return states

    async def _handler_end(
        self, agent_id: str, job: _Job, outcome: RuleOutcome
    ) -> InvocationResult | None:
        """The result of the handler stage of a pipeline agent, or ``None``
        when the fallback turn runs.

        A handler that failed because of an HA outage (TASK-136) ends the
        invocation with the fallback reason ``ha_unavailable``: the outage
        is no cause for a paid fallback turn. That is so when a step failed
        and the handler stage touched an outage (``outage_overlaps``), and
        either the cache is not current now or a failed step names an
        outage cause (``OUTAGE_CAUSES``). In the grace time, with HA up, a
        failure for another cause still gets the fallback turn.
        """
        if outcome.answered or outcome.final:
            return await self._handler_answered(agent_id, job, outcome)
        states = self._outages()
        failed = [step for step in outcome.chain if step.outcome == "failed"]
        if (
            states is not None
            and not job.dry_run
            and failed
            and states.outage_overlaps(
                job.stage_start or datetime.now(UTC), datetime.now(UTC)
            )
            and (
                not states.current
                or any(
                    part in (step.reason or "")
                    for step in failed
                    for part in OUTAGE_CAUSES
                )
            )
        ):
            return await self._fallback(
                job, "ha_unavailable", error="a handler failed during an HA outage"
            )
        return None

    async def _handler_stage(
        self, job: _Job, agent: Agent, inputs: dict[str, Any]
    ) -> RuleOutcome:
        """Run the handler stage of a pipeline agent."""
        # The stage start, for the HA outage check (TASK-136).
        job.stage_start = datetime.now(UTC)
        try:
            # The guardrails of the core check each model call of the
            # handlers (task-51.4). The fallback turn runs without them.
            with guarded(agent.id, agent.definition):
                return await self.rules.try_rules(
                    RuleRequest(job.id, agent, job.request, inputs)
                )
        except Exception as err:
            _LOG.exception("the rule stage failed for invocation %s", job.id)
            # One failed step, so that the trace, the fallback and the
            # automatic rollback (task-51.4) see the handler-stage error.
            return RuleOutcome(
                answered=False,
                reason="rule_error",
                chain=(
                    HandlerStep(
                        "handler_stage",
                        None,
                        "failed",
                        f"the handler stage failed ({type(err).__name__})",
                        type="stage",
                    ),
                ),
            )

    async def _test_code(
        self, job: _Job, agent: Agent, code: CodeRunner
    ) -> InvocationResult:
        """Run a test invocation of a code agent as a dry run (TASK-68)."""
        from hagent_app.code.oneoff import OneOffError  # noqa: PLC0415 - cycle

        try:
            run = await code.test(agent, job.id, job.request, job.states)
        except asyncio.CancelledError:
            raise
        except OneOffError as err:
            return await self._finish(
                self._result(
                    job, "error", path="code", error_code=err.code, error=err.message
                )
            )
        except Exception as err:
            _LOG.exception("the test run of invocation %s failed", job.id)
            return await self._fallback(
                job, "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        job.code_test = run
        if run.ok:
            return await self._finish(
                self._result(job, "ok", path="code", result=run.response)
            )
        reason: FallbackReason = (
            "invalid_result"
            if run.outcome.get("status") == "invalid"
            else "code_failed"
        )
        return await self._fallback(job, reason, error=run.error())

    async def _chat_code(
        self, job: _Job, agent: Agent, code: CodeRunner
    ) -> InvocationResult:
        """Send a chat message to the conversation of a code agent and wait
        for the reply of its turn (TASK-68)."""
        from hagent_app.code.waker import ChatRefusedError  # noqa: PLC0415 - cycle

        try:
            reply = await code.chat(
                agent,
                job.id,
                job.request,
                on_held=lambda: self._release(job),
                on_taken=lambda: self._take_lane(job),
            )
        except asyncio.CancelledError:
            raise
        except ChatRefusedError as err:
            return await self._finish(self._refusal(job, err.code, err.message))
        # The path ``conversation`` (TASK-71): a conversation turn answered
        # the message. The turn rows hold the cost (``code/turn_rows.py``).
        if reply.ok:
            return await self._finish(
                self._result(job, "ok", path="conversation", result=reply.text)
            )
        return await self._finish(
            self._result(
                job,
                "error",
                path="conversation",
                error_code=reply.code or "turn_failed",
                error=reply.error or "the conversation turn failed",
            )
        )

    async def _execute(self, job: _Job) -> InvocationResult:
        request = job.request
        agent, refusal, parent_guard = await self._admit(job)
        if agent is None or refusal is not None:
            assert refusal is not None  # noqa: S101 - set with a missing agent
            return await self._finish(self._refusal(job, *refusal))
        # One guard for the invocation (task-51.4): the handler stage and the
        # model tools of the fallback share its call counter.
        start_invocation(agent.id, agent.definition, parent=parent_guard)
        await self._db().run(lambda c: store.mark_running(c, job.id, agent.version))
        if job.fork_body is not None or agent.definition.kind == "code":
            return await self._run_other(job, agent, parent_guard)
        inputs, input_times = await self._inputs(agent, job.samples)

        outcome: RuleOutcome | None = None
        if request.source not in NO_RULE_SOURCES:
            outcome = await self._handler_stage(job, agent, inputs)
            job.chain = tuple(step.to_data() for step in outcome.chain)
            # The pipeline version that the stage read with the rules.
            job.pipeline_version = outcome.rules_version
            if (ended := await self._handler_end(agent.id, job, outcome)) is not None:
                return ended

        rule_id = outcome.rule_id if outcome else None
        rule_version = outcome.rule_version if outcome else None
        # Why the rule declined or failed, for the trace (design 10.4).
        rule_detail = outcome.detail if outcome else None
        data = self._turn_data(agent, request)
        # The fallback receives the reason of each handler that declined or
        # failed (ADR 2026-11-22), under the reserved key ``_pipeline``. A
        # caller cannot supply that key. A reason can quote rule output, so
        # it passes the approval-secret redaction first.
        from hagent_app.scheduler.redact import redact  # noqa: PLC0415 - cycle

        data.pop(PIPELINE_KEY, None)
        unanswered = [
            redact(step)
            for step in job.chain
            if step["outcome"] in {"declined", "failed", "skipped"}
        ]
        pipeline: dict[str, Any] = {}
        if unanswered:
            pipeline["handlers"] = unanswered
        # Pending automatic rollbacks of the pipeline (task-51.4).
        notices = await self._notices(agent.id, job)
        if notices and self.fallback_notices is not None:
            pipeline[self.fallback_notices.key] = notices
        if pipeline:
            data[PIPELINE_KEY] = pipeline
        # The fallback turn of a sub-agent runs under the guards of its
        # ancestors, with no count.
        ancestors = None if parent_guard is None else parent_guard.checks_only()
        try:
            with under(ancestors):
                turn = await self._turns.run_turn(
                    agent,
                    TurnInput(
                        source=request.source,
                        inputs=inputs,
                        input_times=input_times,
                        data=data,
                        invocation_id=job.id,
                        conversation_id=request.conversation_id,
                        result_schema=request.result_schema,
                        dry_run=job.dry_run,
                        attachments=request.attachments,
                        fork=job.fork,
                    ),
                    states=job.states,
                )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.exception("cannot run an agent turn for invocation %s", job.id)
            self._turn_finished(job, None)
            return await self._fallback(
                job,
                "runtime_unavailable",
                error=f"{type(err).__name__}: {err}",
                rule_id=rule_id,
                rule_version=rule_version,
                rule_detail=rule_detail,
            )
        job.turn = turn
        self._turn_finished(job, turn)
        if turn.ok and notices:
            await self._notices_delivered(agent.id, notices, job.id)
        if turn.ok:
            return await self._finish(
                self._result(
                    job,
                    "ok",
                    path="agent_turn",
                    result=turn.result,
                    turn_id=turn.turn_id,
                    rule_id=rule_id,
                    rule_version=rule_version,
                    rule_detail=rule_detail,
                )
            )
        reason = _REASONS.get(turn.stop_reason or "error", "turn_failed")
        return await self._fallback(
            job,
            reason,
            error=turn.error,
            turn_id=turn.turn_id,
            rule_id=rule_id,
            rule_version=rule_version,
            rule_detail=rule_detail,
        )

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
        if not job.dry_run and (off := next((a for a in chain if not a.enabled), None)):
            return (PARENT_OFF, f"the ancestor {off.name!r} is turned off"), None
        store_id = agent.private_store.id if agent.private_store else None
        errors = ancestor_errors(chain, agent.definition, store_id)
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

    async def _notices(self, agent_id: str, job: _Job) -> list[dict[str, Any]]:
        """The pending notices for the fallback turn.

        None for a dry run, and none for a fork (task-58): the fork turn
        never enters the main history, so the main thread must get them.
        """
        if self.fallback_notices is None or job.dry_run or job.fork:
            return []
        try:
            return await self.fallback_notices.pending(agent_id)
        except Exception:
            _LOG.exception("cannot read the fallback notices of %s", agent_id)
            return []

    async def _notices_delivered(
        self, agent_id: str, notices: list[dict[str, Any]], invocation_id: str
    ) -> None:
        assert self.fallback_notices is not None  # noqa: S101 - notices came from it
        try:
            await self.fallback_notices.delivered(agent_id, notices, invocation_id)
        except Exception:
            _LOG.exception("cannot mark the fallback notices of %s", agent_id)

    def _turn_finished(self, job: _Job, turn: TurnResult | None) -> None:
        """Tell the rule stage that the agent turn ended (design 10.9).

        A stage with shadow rules starts them in its own tasks, so the
        delivery of the result never waits. A dry run and a failed turn
        start no shadow run.
        """
        hook = getattr(self.rules, "turn_finished", None)
        if hook is None:
            return
        ok = turn is not None and turn.ok and not job.dry_run
        try:
            hook(
                job.id,
                ok=ok,
                result=None if turn is None else turn.result,
                turn_id=None if turn is None else turn.turn_id,
            )
        except Exception:
            _LOG.exception("the rule stage failed after the turn of %s", job.id)

    async def _handler_answered(
        self, agent_id: str, job: _Job, outcome: RuleOutcome
    ) -> InvocationResult:
        """Finish an invocation that a handler answered.

        A review after a change of instructions goes through the handlers
        (task-59). When a handler answers it, the review is done, as after
        a review turn: the pending review of the epoch ends. Else each later
        turn would queue it again. A fork handler answers at once, but the
        review ends only when its fork answers (``_run_fork_body``).

        A handler can also end the invocation with no answer
        (``outcome.final``): see ``_handler_final``.
        """
        if not outcome.answered:
            return await self._handler_final(job, outcome)
        if not job.dry_run and not outcome.forked:
            await self._end_review(agent_id, job.request)
        return await self._finish(
            self._result(
                job,
                "ok",
                path="rule",
                result=outcome.result,
                rule_id=outcome.rule_id,
                rule_version=outcome.rule_version,
            )
        )

    async def _handler_final(self, job: _Job, outcome: RuleOutcome) -> InvocationResult:
        """Finish an invocation that a handler ended with no fallback.

        A rule write past the managed-output write-rate bound ends the
        invocation with the error ``rate_limited`` (review R1). The result
        has no ``path``, so the automatic rollback (task-51.4) does not
        count it: the cause is the load of a sensor, not the pipeline
        version. The rule statistics record the error.
        """
        return await self._finish(
            self._result(
                job,
                "error",
                error_code=outcome.reason or "rule_error",
                error=outcome.detail,
                rule_id=outcome.rule_id,
                rule_version=outcome.rule_version,
            )
        )

    async def _end_review(self, agent_id: str, request: InvocationRequest) -> None:
        """End the pending instruction-change review of ``request``, if any."""
        epoch = None if request.review is None else review_epoch(request.data)
        if epoch is None or self.clear_review is None:
            return
        try:
            await self.clear_review(agent_id, epoch)
        except Exception:
            _LOG.exception("cannot end the pending review of %s", agent_id)

    async def _fork_answered(self, agent_id: str, job: _Job) -> None:
        """End the review that a handler fork answered (task-59 L1).

        A fork that fails, declines or is lost leaves the review pending,
        so a later turn queues it again.
        """
        started_by = fork_block(job.request).get("started_by")
        if not isinstance(started_by, str) or self._ctx is None:
            return
        row = await self._ctx.db.run(lambda c: store.get(c, started_by))
        if row is None or row.get("dry_run"):
            return
        try:
            request = InvocationRequest.from_json(json.dumps(row["request"]))
        except KeyError, TypeError, ValueError:
            return
        await self._end_review(agent_id, request)

    def _turn_data(self, agent: Agent, request: InvocationRequest) -> dict[str, Any]:
        """The caller data of the turn.

        A review invocation (``InvocationRequest.review``) with no text gets
        the effective wake-up note of the agent as its request text (design
        section 14). This covers a conversation trigger without instructions
        (TASK-160), the manual review and the review after a change of
        instructions. The trigger data and the reason stay in the data.
        """
        data = request.turn_data
        if request.review is not None and request.text is None:
            data["text"] = effective_prompt(
                agent.definition, "review_prompt", self.prompt_settings
            ).text
        return data

    async def _inputs(
        self, agent: Agent, samples: Mapping[str, State]
    ) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        """The current values of the input entities (design section 9.4).

        The second item holds ``last_changed`` and ``last_reported`` of each
        known input entity. Only the prompt shows it: rules keep the plain
        values.
        """
        ctx = self._ctx
        assert ctx is not None  # noqa: S101 - only called while running
        if not ctx.states.ready:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._config.state_wait_seconds):
                    await ctx.states.wait_ready()
        ids = list(agent.definition.inputs.entities)
        ids += self._device_entities(agent.definition.inputs.devices)
        values: dict[str, Any] = {}
        times: dict[str, dict[str, str]] = {}
        for entity_id in [*ids, *samples]:
            state = samples.get(entity_id) or ctx.states.get(entity_id)
            values[entity_id] = None if state is None else state.state
            if state is not None:
                times[entity_id] = {
                    "last_changed": state.last_changed.isoformat(),
                    "last_reported": state.last_reported.isoformat(),
                }
        return values, times

    def _device_entities(self, devices: Iterable[str]) -> list[str]:
        devices = list(devices)
        if not devices or self._tools is None or self._tools.registry is None:
            return []
        snapshot = self._tools.registry.last()
        if snapshot is None:
            return []
        found: set[str] = set()
        for device_id in devices:
            found |= snapshot.all_entities_of_device(device_id)
        return sorted(found)

    # ------------------------------------------------------------ results

    def _result(self, job: _Job, status: Any, **fields: Any) -> InvocationResult:
        agent = job.agent
        return InvocationResult(
            invocation_id=job.id,
            agent_id=job.request.agent_id,
            status=status,
            agent_version=None if agent is None else agent.version,
            dry_run=job.dry_run,
            pipeline_version=(
                job.pipeline_version
                if job.pipeline_version is not None
                else (None if agent is None else agent.pipeline_version)
            ),
            handler_chain=job.chain,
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
                turn_id=None if job.turn is None else job.turn.turn_id,
            )
        )

    async def _fallback(
        self, job: _Job, reason: FallbackReason, **fields: Any
    ) -> InvocationResult:
        agent = job.agent or job.agent_override
        if agent is None:
            agent = await self._agents().get(job.request.agent_id)
        # No caller waits for a fork (task-58), so ``on_failure`` does not
        # apply: a failed fork never shows the result of another one.
        definition = None if agent is None or job.fork else agent.definition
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
        """Run the queue of the last app run again (design section 9.6)."""
        db = self._db()
        rows = await db.run(store.pending)
        reader = self._agents()
        resumed = 0
        for row in rows:
            # A fork never resumes in a lane (task-58): it records the
            # fallback with ``app_restart``, as a running invocation does.
            fork = row.request.source == FORK_SOURCE
            # A chat message of a code agent waits in the pending wake of
            # its agent through a restart (TASK-68): it runs again, and its
            # wait finds the same message.
            resume = (
                row.status == "running"
                and not row.dry_run
                and row.request.source == CHAT_SOURCE
                and await self._is_code_agent(reader, row.request.agent_id)
            )
            if (row.status == "running" and not resume) or row.dry_run or fork:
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
                result = await fallback_result(
                    db,
                    base,
                    row.request,
                    None if version is None or fork else version.definition,
                    "app_restart",
                )
                result = await self._finish(result)
                if fork:
                    # The main history learns that the fork ended.
                    await self._fork_marker(row.request, result)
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
                # A follow-up keeps its queued semantics after a restart.
                follow_up="after_invocation" in row.request.caller,
            )
            lane = self._lanes.setdefault(
                row.request.queue_key, _Lane(row.request.queue_key)
            )
            lane.waiting.append(job)
            resumed += 1
        if rows:
            _LOG.info(
                "router: %d invocations resumed, %d recorded as failed",
                resumed,
                len(rows) - resumed,
            )
        for lane in list(self._lanes.values()):
            agent = None if "/" in lane.key else await reader.get(lane.key)
            if agent is not None:
                mode, _ = self._mode(agent, lane.waiting[0].request)
                _set_merge(lane, agent, lane.waiting[0].request, mode)
            self._pump(lane)

    # ------------------------------------------------------------ helpers

    @staticmethod
    async def _is_code_agent(reader: AgentReader, agent_id: str) -> bool:
        agent = await reader.get(agent_id)
        return agent is not None and agent.definition.kind == "code"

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


def _code_chat(job: _Job) -> bool:
    """True for a chat message of a code agent (TASK-68)."""
    agent = job.agent
    return (
        agent is not None
        and agent.definition.kind == "code"
        and job.request.source == CHAT_SOURCE
        and not job.dry_run
        and not job.fork
    )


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
    "TestOutcome",
    "TurnsLike",
    "fallback_result",
]
