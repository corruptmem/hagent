"""The code component: the warm workers of code agents (design-code-first 9).

Code agents are always on (TASK-82.1: the setting ``code_agents`` is
gone). The component reads the harness settings of the code harness
(TASK-208.4):

- At start, after the HA connection is up, it starts the workers of the
  most recently invoked agents, one at a time, at most
  ``PRESTART_WORKERS`` (``CodeRuntime.prestart``). It reads the HA time
  zone for the ``now`` of each invocation.
- A changed code agent gets a reload point: a new definition can change
  the limits and the protected files. A deleted or turned-off agent loses
  its worker.
- A new environment build gets a reload point. The builder keeps each build
  that a live worker uses.
- A timer stops idle workers and replaces old ones (``check_idle``).
- At stop it stops each worker.
- Each call of the client library goes through the tool executor of the
  tools component (``code/calls.py``).
- At each worker start, the runtime checks ``agent.toml`` of the new run
  tree and syncs its declarations into the scheduler and the managed
  outputs (``code/declarations.py``).
- The wake service (``code/waker.py``) collects the wake reasons of each
  agent. Three timers drive it: the pending wakes against the rate limits,
  the cache checks, and the commit reminders. The scheduler delivers the
  conversation triggers of ``agent.toml`` to it (TASK-160). The conversation
  runner (``code/conversation.py``) binds to ``waker.starter`` at start,
  when the app gives the component its model factory (``models``). With
  the flag off, each timer does nothing, so no turn runs and the runner
  opens no step store.
- A chat message of a code agent (TASK-68) goes to the wake service as a
  chat ticket (``chat``): the router invocation waits until a turn answers
  it. A test invocation (``test``) runs on a one-off worker as a dry run
  (``code/test_invocation.py``), never on the warm worker. The one-off
  runner does not need the chat models.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import sqlite3
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from hagent_app.agents.service import AgentReader
from hagent_app.chat.queries import REPLY_TO
from hagent_app.code.api import CodeApi
from hagent_app.code.guard_apply import GuardApplier
from hagent_app.code.guard_service import (
    DefinitionCheck,
    GuardChecker,
    GuardCheckError,
)
from hagent_app.code.message_model import MODEL_KEY
from hagent_app.code.runtime import CodeOutcome, CodeRuntime, RuntimeParts, quota_of
from hagent_app.code.runtree import remove_others
from hagent_app.code.spill_store import SPILL_FOLDER, clear_all
from hagent_app.code.waker import (
    DIRTY_CHECK_SECONDS,
    SCHEDULE_CHECK_SECONDS,
    TICK_SECONDS,
    BudgetHolds,
    ChatRefusedError,
    ChatReply,
    WakeParts,
    Waker,
)
from hagent_app.harness.kinds import CODE
from hagent_app.outputs.store import new_context_id
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.chat import current_shapes
from hagent_app.providers.meter import BudgetWait, current_operator
from hagent_app.sandbox.service import SandboxUids, effective_limits
from hagent_app.settings.model import (
    DEFAULT_COMMIT_REMINDER_HOURS,
    DEFAULT_WORKSPACE_MAX_ENTRIES,
    DEFAULT_WORKSPACE_QUOTA_MB,
)
from hagent_app.tools.component import ToolsUnavailableError

if TYPE_CHECKING:
    from hagent_app.agents.definition import DefaultJob, ModelRef
    from hagent_app.agents.models import Agent
    from hagent_app.app import AppContext
    from hagent_app.code.conversation import StallPins
    from hagent_app.code.declarations import Scheduler
    from hagent_app.code.definition_writer import AcceptedDefinitionWriter
    from hagent_app.code.oneoff import OneOffRunner
    from hagent_app.code.test_invocation import CodeTestRun
    from hagent_app.common.models import ModelFactory
    from hagent_app.envs.component import EnvsComponent
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.inputs.component import InputsComponent
    from hagent_app.outputs.component import OutputsComponent
    from hagent_app.repos.component import ReposComponent
    from hagent_app.router.models import InvocationRequest
    from hagent_app.sandbox.component import SandboxHandle
    from hagent_app.skills.workspace import SharedSkills
    from hagent_app.tools.base import StateView
    from hagent_app.tools.component import ToolsComponent
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)


def _reply_to(value: object) -> dict[str, Any] | None:
    """The pin reference of a chat message (TASK-158), or ``None``."""
    return dict(value) if isinstance(value, Mapping) else None


def _model_choice(value: object) -> dict[str, Any] | None:
    """The model choice of a chat message (TASK-161), or ``None``."""
    return dict(value) if isinstance(value, Mapping) else None


async def _reload_for_build(runtime: CodeRuntime, agent_id: str) -> str:
    """Reload the worker of ``agent_id`` after a new build. Skip the reload
    when the live worker already runs on the new build: a start that built
    on demand (TASK-178) can adopt its worker before this task runs."""
    worker = runtime.worker(agent_id)
    build = runtime.parts.build(agent_id)
    if worker is not None and build is not None and worker.build == build:
        return "current"
    return await runtime.reload(agent_id, "environment")


IDLE_CHECK_SECONDS = 15.0
# The longest wait for HA to finish its boot before the first starts.
RUNNING_WAIT_SECONDS = 600.0
RUNNING_POLL_SECONDS = 5.0
_RELOAD_ACTIONS = frozenset({"updated", "enabled", "disabled"})
# The most test invocations of one agent that run at the same time
# (TASK-68). Each one starts a sandbox process.
MAX_PARALLEL_TESTS = 2


class CodeComponent:
    """The code runtime of the app."""

    name = "code"

    def __init__(  # noqa: PLR0913 - one argument for each part of the app
        self,
        events: ChangeEvents | None,
        *,
        sandbox_limits: Callable[[], Mapping[str, Any]],
        workspace_quota_mb: Callable[[], int | None],
        workspace_max_entries: Callable[[], int | None],
        refusal_fallback: Callable[[], ModelRef | None] = lambda: None,
        sandbox_min_free_disk_mb: Callable[[], int | None] = lambda: None,
        commit_reminder_hours: Callable[[], int] = lambda: (
            DEFAULT_COMMIT_REMINDER_HOURS
        ),
        sandbox: SandboxHandle | None = None,
        repos: ReposComponent | None = None,
        envs: EnvsComponent | None = None,
        outputs: OutputsComponent | None = None,
        tools: ToolsComponent | None = None,
        inputs: InputsComponent | None = None,
        idle_check_seconds: float = IDLE_CHECK_SECONDS,
        running_poll_seconds: float = RUNNING_POLL_SECONDS,
        wake_seconds: tuple[float, float, float] = (
            TICK_SECONDS,
            SCHEDULE_CHECK_SECONDS,
            DIRTY_CHECK_SECONDS,
        ),
    ) -> None:
        self._events = events
        # Code agents are always on (TASK-82.1). The runtime and the waker
        # keep their ``enabled`` check for a closed runtime.
        self._code_agents: Callable[[], bool] = lambda: True
        self._sandbox_limits = sandbox_limits
        self._min_free_mb = sandbox_min_free_disk_mb
        self._commit_reminder_hours = commit_reminder_hours
        self._quota_mb = workspace_quota_mb
        self._max_entries = workspace_max_entries
        self._refusal_fallback = refusal_fallback
        # True when the app knows a model and allows it (TASK-161): the
        # check of the model choice of a chat message at the turn start.
        self.model_usable: Callable[[str, str], bool] | None = None
        # The installation default of each job model (TASK-168,
        # ``agents/job_models.py``). The default: no default, so each unset
        # job uses the chat model.
        self.job_default: Callable[[DefaultJob], ModelRef | None] = lambda _job: None
        # The selected skills of the shared library (TASK-230,
        # ``ConversationParts.shared_skills``).
        self.shared_skills: SharedSkills | None = None
        # The facts of the menu notes of delegate_task (TASK-222,
        # ``ConversationParts.menu_facts``).
        self.menu_facts: (
            Callable[[], Awaitable[Callable[[str, str], str | None]]] | None
        ) = None
        # The reasoning efforts that the catalogue lists for a model.
        self.model_efforts: Callable[[str, str], Sequence[str]] | None = None
        self._sandbox = sandbox
        self._repos = repos
        self._envs = envs
        self._outputs = outputs
        self._inputs = inputs
        self._tools = tools
        self._idle_check_seconds = idle_check_seconds
        self._running_poll_seconds = running_poll_seconds
        self._runtime: CodeRuntime | None = None
        self._waker: Waker | None = None
        # The definition checks of the app, for an accepted core (TASK-109).
        self.definition_check: DefinitionCheck | None = None
        # The agents service, for an accepted core (TASK-109).
        # The narrow writer of judge-accepted definition changes (TASK-109):
        # the one path from the code component to a definition writer.
        self.definitions: AcceptedDefinitionWriter | None = None
        self._guard: GuardChecker | None = None
        self._wake_seconds = wake_seconds
        self._unsubscribe: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._time_zone: tzinfo = UTC
        self._ctx: AppContext | None = None
        # The scheduler of the declared triggers. The app
        # builds it after this component, so it binds here later.
        self.scheduler: Scheduler | None = None
        # The chat models of the conversation turns (TASK-66.8.2), and the
        # cost of an agent today in USD. Without models, no runner binds.
        self.models: ModelFactory | None = None
        self.cost: Callable[[str], Awaitable[Decimal | None]] | None = None
        # The rest of the daily budget of an agent in USD (TASK-68): no turn
        # starts while it is spent.
        self.budget_left: Callable[[str], Awaitable[Decimal | None]] | None = None
        # The rest of the budget that an operator turn of an agent pays from
        # (TASK-142): the installation budget only.
        self.operator_left: Callable[[str], Awaitable[Decimal | None]] | None = None
        # The holds of the meter, for the budget check (TASK-164).
        self.holds: BudgetHolds | None = None
        # The lifetime table of the providers, for the cost model of the
        # cache expiry compaction (TASK-99). Without it, the built-in table.
        self.cache_table: CacheTable | None = None
        # The pins: the stall pause of a goal asks the operator in a pin
        # (TASK-159). The app binds it.
        self.pins: StallPins | None = None
        self._oneoff_runner: OneOffRunner | None = None
        # The test invocations that run now, per agent (at most
        # MAX_PARALLEL_TESTS each).
        self._tests: dict[str, int] = {}
        # The values that a transcript response and a brain file must never
        # show (API keys, the HA token, the link secret). The app binds it
        # after the start of the settings and the link.
        self.secrets: Callable[[], list[str]] = list
        # The spent budget that blocks a waiting chat message of an agent,
        # in its JSON form, or ``None`` (TASK-199). The arguments are the
        # agent ID and the operator flag of the message. The app binds it.
        self.budget_wait: BudgetWait | None = None

    def routes(self) -> list[web.RouteDef]:
        """The management routes of code agents (``code/api.py``) and the
        conversation transcript (``code/transcript.py``)."""
        # Imported here: the transcript imports the runner (import cycle).
        from hagent_app.code.transcript import TranscriptApi  # noqa: PLC0415

        db = lambda: None if self._ctx is None else self._ctx.db  # noqa: E731
        repos = self._repos
        transcript = TranscriptApi(
            db,
            lambda: None if repos is None else repos.service,
            lambda: self._waker,
            self._code_agents,
            # The app binds ``secrets`` after this call.
            lambda: self.secrets(),  # noqa: PLW0108
        )
        transcript.budget_wait = lambda: self.budget_wait
        return [*CodeApi(db, lambda: self._waker).routes(), *transcript.routes()]

    @property
    def runtime(self) -> CodeRuntime | None:
        """The running runtime, or ``None`` before start."""
        return self._runtime

    async def wake_trigger(self, agent: Agent, block: dict[str, Any]) -> None:
        """The conversation delivery of a trigger (TASK-160): a ``trigger``
        wake reason. The scheduler calls it."""
        waker = self._waker
        if waker is None:
            msg = "the wake service does not run"
            raise RuntimeError(msg)
        await waker.trigger(agent.id, block)

    @property
    def waker(self) -> Waker | None:
        """The wake service, or ``None`` before start."""
        return self._waker

    async def blocked(self, agent_id: str) -> tuple[str, ...]:
        """The blocked fingerprints of an agent, for the link. None with the
        flag off or before start."""
        waker = self._waker
        return () if waker is None else waker.blocked(agent_id)

    # ------------------------------------------------------------ router

    def enabled(self) -> bool:
        """True when the router may send code invocations here."""
        return self._runtime is not None and self._runtime.enabled()

    async def invoke(
        self, agent: Agent, invocation_id: str, request: InvocationRequest
    ) -> CodeOutcome:
        """Run one invocation of a code agent (``CodeRuntime.invoke``)."""
        if self._runtime is None:
            msg = "the code runtime is not running"
            raise RuntimeError(msg)
        return await self._runtime.invoke(agent, invocation_id, request)

    async def chat(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        *,
        on_held: Callable[[], None] | None = None,
        on_taken: Callable[[], None] | None = None,
    ) -> ChatReply:
        """Send one chat message to the conversation of a code agent and
        wait until a turn answers it (``Waker.send_chat``). Raise
        ``ChatRefusedError`` when no turn can answer it now. ``on_held``
        runs each time the budget holds the message, and ``on_taken`` each
        time a turn takes the held message (TASK-151)."""
        waker = self._waker
        if waker is None or not self.enabled():
            raise ChatRefusedError(
                "code_runtime_missing", "the code runtime is not running"
            )
        future = await waker.send_chat(
            agent.id,
            invocation_id,
            request.text or "",
            operator=request.operator,
            reply_to=_reply_to(request.caller.get(REPLY_TO)),
            model=_model_choice(request.caller.get(MODEL_KEY)),
            on_held=on_held,
            on_taken=on_taken,
        )
        try:
            return await future
        finally:
            waker.forget_chat(invocation_id)

    async def drop_chat(self, agent_id: str, invocation_id: str) -> None:
        """Drop a chat message that its caller cancelled: no later turn acts
        on it (``Waker.drop_chat``)."""
        waker = self._waker
        if waker is not None:
            await waker.drop_chat(agent_id, invocation_id)

    def chat_state(self, invocation_id: str) -> dict[str, Any] | None:
        """The state of a chat message that waits for a turn, or ``None``."""
        waker = self._waker
        return None if waker is None else waker.chat_state(invocation_id)

    def chat_operator(self, invocation_id: str) -> bool:
        """True when the waiting chat message carries the operator flag."""
        waker = self._waker
        return waker is not None and waker.chat_operator(invocation_id)

    async def test(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        states: StateView | None = None,
    ) -> CodeTestRun:
        """Run a test invocation on a one-off worker as a dry run. Raise
        ``OneOffError`` when the run cannot start."""
        from hagent_app.code.oneoff import OneOffError  # noqa: PLC0415
        from hagent_app.code.test_invocation import run_test  # noqa: PLC0415

        runner = self._oneoff_runner
        if runner is None or not self.enabled():
            raise OneOffError("unavailable", "the code runtime is not running")
        executor = self._executor()
        if executor is None:
            raise OneOffError("unavailable", "the tools do not run yet")
        running = self._tests.get(agent.id, 0)
        if running >= MAX_PARALLEL_TESTS:
            raise OneOffError(
                "test_busy",
                f"{running} test invocations of this agent run now; "
                f"at most {MAX_PARALLEL_TESTS} run at the same time",
            )
        self._tests[agent.id] = running + 1
        try:
            return await run_test(
                runner,
                executor,
                agent,
                invocation_id,
                request,
                states=states,
                time_zone=self._time_zone,
            )
        finally:
            left = self._tests.get(agent.id, 1) - 1
            if left > 0:
                self._tests[agent.id] = left
            else:
                self._tests.pop(agent.id, None)

    def _executor(self) -> ToolExecutor | None:
        tools = self._tools
        if tools is None:
            return None
        try:
            return tools.executor()
        except ToolsUnavailableError:
            return None

    # ------------------------------------------------------------ lifecycle

    def _parts(self, ctx: AppContext) -> RuntimeParts:
        handle = self._sandbox

        def sandbox_runtime() -> Any:
            sandbox = handle.sandbox if handle is not None else None
            if sandbox is None or not sandbox.status.available:
                return None
            return sandbox.runtime

        def unavailable() -> str | None:
            sandbox = handle.sandbox if handle is not None else None
            return "not started" if sandbox is None else sandbox.status.reason

        def min_free() -> int:
            # The setting of the code harness (TASK-208.4), else the
            # default of the sandbox.
            own = self._min_free_mb()
            if own is not None:
                return own * 1024 * 1024
            sandbox = handle.sandbox if handle is not None else None
            return sandbox.min_free_disk_bytes() if sandbox is not None else 0

        def build(agent_id: str) -> Any:
            service = self._envs.service if self._envs is not None else None
            return None if service is None else service.builder.current(agent_id)

        async def ensure_build(agent_id: str) -> Any:
            # After a restore the backup holds no environment (TASK-178).
            # The build waits for the build lock, so a build of the start
            # that is in progress completes first.
            service = self._envs.service if self._envs is not None else None
            if service is None:
                return None
            try:
                await service.build(agent_id)
            except Exception:
                _LOG.exception("code agent %s: the environment build failed", agent_id)
            return service.builder.current(agent_id)

        outputs = self._outputs
        inputs = self._inputs

        async def set_outputs(
            agent_id: str, values: Mapping[str, Any], invocation_id: str
        ) -> Any:
            assert outputs is not None  # noqa: S101 - set only with outputs
            return await outputs.set_values(
                agent_id,
                values,
                context_id=new_context_id(),
                invocation_id=invocation_id,
            )

        def quota(definition: Any) -> tuple[int, int]:
            return quota_of(
                definition,
                self._quota_mb() or DEFAULT_WORKSPACE_QUOTA_MB,
                self._max_entries() or DEFAULT_WORKSPACE_MAX_ENTRIES,
            )

        tools = self._tools

        def executor() -> ToolExecutor | None:
            if tools is None:
                return None
            try:
                return tools.executor()
            except ToolsUnavailableError:
                return None

        def tool_names(agent: Agent) -> frozenset[str] | None:
            found = executor()
            if found is None:
                return None
            return frozenset(t.name for t in found.tools_for(agent.definition))

        # Imported here: the declarations import the tools, and the tools
        # import packages that import this package (import cycle).
        from hagent_app.code.declarations import DeclarationSync  # noqa: PLC0415

        declarations = DeclarationSync(
            ctx.db,
            scheduler=lambda: self.scheduler,
            outputs=lambda: outputs,
            tool_names=tool_names,
            time_zone=lambda: self._time_zone,
            inputs=lambda: inputs,
            definition_check=lambda: self.definition_check,
            events=self._events,
        )

        return RuntimeParts(
            db=ctx.db,
            wakes=lambda: self._waker,
            executor=executor,
            declarations=lambda: declarations,
            runtime=sandbox_runtime,
            unavailable=unavailable,
            repos=lambda: self._repos.service if self._repos is not None else None,
            build=build,
            ensure_build=ensure_build,
            enabled=self._code_agents,
            settings_limits=self._sandbox_limits,
            quota=quota,
            min_free_disk_bytes=min_free,
            specs=outputs.output_specs if outputs is not None else None,
            set_outputs=set_outputs if outputs is not None else None,
            inputs=inputs.values if inputs is not None else None,
            # As root, each worker runs as the outer UID of its agent, which
            # owns the working tree (design-code-first 5.1).
            uid_for=SandboxUids(ctx.db).uid_for if os.geteuid() == 0 else None,
            time_zone=lambda: self._time_zone,
            before_reload=self._check_guarded,
            outages=lambda: ctx.states,
        )

    async def start(self, ctx: AppContext) -> None:
        """Build the runtime, listen for changes and start the timers."""
        self._ctx = ctx
        self._waker = await self._make_waker(ctx)
        runtime = CodeRuntime(self._parts(ctx))
        self._runtime = runtime
        self._oneoff_runner = self._oneoff(ctx)()
        # The guard of the guarded paths (TASK-109) before the first start.
        self.guard_checker(ctx)
        service = self._envs.service if self._envs is not None else None
        if service is not None:
            service.builder.in_use = runtime.builds_in_use
            service.on_built.append(self._on_built)
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_change)
        await self._clear_run_folders(ctx)
        self._track(self._idle_loop())
        self._track(self._after_connect(ctx))
        waker = self._waker
        runner = self._make_runner(ctx)
        if runner is not None and runner.parts.spill_root is not None:
            # The spill folders of the last app run (TASK-173): no turn runs
            # before the waker has its starter.
            with contextlib.suppress(OSError):
                await asyncio.to_thread(clear_all, runner.parts.spill_root)
        if runner is not None:
            # The reasons that arrive during a turn join it (TASK-80.3).
            runner.parts.inbox = waker.deliver
        waker.starter = runner
        # The cache expiry compactions (TASK-99).
        waker.compactor = runner
        # The estimate of the budget check of the holds (TASK-164).
        waker.estimator = runner
        await self._prepare_histories(ctx, waker.starter)
        tick, schedule, dirty = self._wake_seconds
        self._track(self._every(tick, waker.tick, "the wake check"))
        self._track(self._every(schedule, waker.check_attempts, "the attempt check"))
        self._track(self._every(dirty, waker.check_dirty, "the commit reminders"))
        self._track(
            self._every(schedule, waker.check_stale_outputs, "the stale output check")
        )
        self._track(
            self._every(
                schedule, waker.check_cache_expiry, "the cache expiry compactions"
            )
        )

    async def _make_waker(self, ctx: AppContext) -> Waker:
        from hagent_app.code.declarations import get_last_valid  # noqa: PLC0415
        from hagent_app.outputs.staleness import (  # noqa: PLC0415
            StaleOutput,
            stale_outputs,
        )

        async def next_conversation(agent_id: str) -> datetime | None:
            scheduler = self.scheduler
            if scheduler is None:
                return None
            return await scheduler.next_conversation(agent_id)

        async def stale(agent: Agent, now: datetime) -> list[StaleOutput]:
            """The stale required outputs of the last valid ``agent.toml``
            (TASK-126), in live and in shadow mode (TASK-150). The count starts
            no earlier than the recovery from the last HA outage
            (TASK-136)."""
            recovery = ctx.states.last_recovery() if ctx.states else None
            floor = None if recovery is None else recovery.isoformat()

            def run(conn: sqlite3.Connection) -> list[StaleOutput]:
                found = get_last_valid(conn, agent.id)
                if found is None or not found.required_outputs:
                    return []
                return stale_outputs(
                    conn,
                    agent.id,
                    found.required_outputs,
                    now=now,
                    floor=floor,
                )

            return await ctx.db.run(run)

        waker = Waker(
            WakeParts(
                db=ctx.db,
                enabled=self._code_agents,
                commit_reminder_hours=self._commit_reminder_hours,
                repos=lambda: self._repos.service if self._repos is not None else None,
                next_conversation=next_conversation,
                time_zone=lambda: self._time_zone,
                events=self._events,
                budget_left=self.budget_left,
                operator_left=self.operator_left,
                holds=self.holds,
                stale_outputs=stale,
                outages=lambda: ctx.states,
            )
        )
        await waker.load()
        return waker

    def _make_runner(self, ctx: AppContext) -> Any:
        """The conversation runner of the turns, or ``None`` without models."""
        models = self.models
        if models is None:
            return None
        # Imported here: the runner imports the tools (import cycle).
        from hagent_app.code.conversation import (  # noqa: PLC0415
            ConversationParts,
            ConversationRunner,
        )
        from hagent_app.code.history import (  # noqa: PLC0415
            has_legacy_tables,
            history_store,
            legacy_store,
            migrate,
        )

        tools = self._tools

        def executor() -> ToolExecutor | None:
            if tools is None:
                return None
            try:
                return tools.executor()
            except ToolsUnavailableError:
                return None

        path = ctx.config.database_path
        legacy: list[Any] = []

        async def migrate_history(agent_id: str, store: Any, root: Path) -> None:
            if not legacy:
                # Open the legacy store only when its tables exist: it makes
                # them when it opens.
                found = str(path) != ":memory:" and await ctx.db.run(has_legacy_tables)
                legacy.append(legacy_store(path) if found else None)
            # The runner prunes and commits after the copy (``prepare``).
            await migrate(ctx.db, agent_id, legacy=legacy[0], target=store, root=root)

        return ConversationRunner(
            ConversationParts(
                db=ctx.db,
                model_for=models,
                # The app binds ``secrets`` after this call (TASK-176).
                store=lambda _agent_id, root: history_store(
                    root,
                    secrets=lambda: self.secrets(),  # noqa: PLW0108
                ),
                secrets=lambda: self.secrets(),  # noqa: PLW0108
                migrate=migrate_history,
                executor=executor,
                repos=lambda: self._repos.service if self._repos is not None else None,
                runtime=lambda: self._runtime,
                cost=self.cost,
                files=self._file_tools(ctx),
                oneoff=lambda: self._oneoff_runner,
                refusal_fallback=self._refusal_fallback,
                job_default=self.job_default,
                cache_table=lambda: self.cache_table or CacheTable(),
                guard=lambda: self.guard_checker(ctx),
                pins=self.pins,
                model_usable=self.model_usable,
                model_efforts=self.model_efforts,
                menu_facts=self.menu_facts,
                shared_skills=self.shared_skills,
                spill_root=ctx.config.data_dir / SPILL_FOLDER,
            )
        )

    async def _check_guarded(self, agent: Agent) -> bool:
        """The diff check before each reload point (TASK-109): the worker
        and the commands write the tree outside of the judged tools. False
        when the check failed: the reload waits."""
        ctx = self._ctx
        checker = None if ctx is None else self.guard_checker(ctx)
        if checker is None:
            return True
        try:
            await checker.check(agent, source="reload")
        except GuardCheckError:
            return False
        return True

    def guard_checker(self, ctx: AppContext) -> GuardChecker | None:
        """The diff check of the guarded paths (TASK-109), or ``None``
        before the repositories start."""
        service = self._repos.service if self._repos is not None else None
        if service is None:
            return None
        if self._guard is None or self._guard.repos is not service:
            envs = self._envs
            self._guard = GuardChecker(
                ctx.db,
                service,
                check_definition=self.definition_check,
                after_accept=GuardApplier(
                    definitions=lambda: self.definitions,
                    envs=lambda: envs.service if envs is not None else None,
                    repos=lambda: service,
                ),
            )
            # Each consumer of a guarded path reads the accepted bytes.
            service.accepted = self._guard.view
        return self._guard

    def _oneoff(self, ctx: AppContext) -> Any:
        """The runner of the one-off workers of ``code.test_invoke``
        (design-code-first 9.5 and 11.4)."""
        from hagent_app.code.oneoff import OneOffParts, OneOffRunner  # noqa: PLC0415

        runtime = self._runtime
        if runtime is None:
            return lambda: None
        parts = runtime.parts
        handle = self._sandbox

        def sandbox() -> Any:
            return handle.sandbox if handle is not None else None

        runner = OneOffRunner(
            OneOffParts(
                db=ctx.db,
                sandbox=sandbox,
                repos=parts.repos,
                build=parts.build,
                ensure_build=parts.ensure_build,
                settings_limits=parts.settings_limits,
                quota=parts.quota,
                specs=parts.specs,
                min_free_disk_bytes=parts.min_free_disk_bytes,
                interpreter=parts.interpreter,
            )
        )
        return lambda: runner

    def _file_tools(self, ctx: AppContext) -> Any:
        """The parts of the file and shell tools of the turns: the outer UID
        of the agent for its files, and the test runner of the commands
        (design-code-first 9.5)."""
        from hagent_app.code.conversation import FileToolParts  # noqa: PLC0415
        from hagent_app.code.test_runs import TestRunner, TestRunParts  # noqa: PLC0415

        runtime = self._runtime
        if runtime is None:
            return None
        parts = runtime.parts
        handle = self._sandbox

        def sandbox() -> Any:
            return handle.sandbox if handle is not None else None

        def limits_for(definition: Any) -> Any:
            return effective_limits(definition, parts.settings_limits())

        tests = TestRunner(
            TestRunParts(
                sandbox=sandbox,
                repos=parts.repos,
                build=parts.build,
                ensure_build=parts.ensure_build,
                limits_for=limits_for,
                quota=parts.quota,
                interpreter=parts.interpreter,
            )
        )
        return FileToolParts(
            owner=parts.uid_for, tests=lambda: tests, quota=parts.quota
        )

    async def _every(self, seconds: float, step: Callable[[], Any], what: str) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                await step()
            except Exception:
                _LOG.exception("%s of code agents failed", what)

    async def stop(self) -> None:
        """Stop listening, stop the timers and stop each worker."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        service = self._envs.service if self._envs is not None else None
        if service is not None:
            with contextlib.suppress(ValueError):
                service.on_built.remove(self._on_built)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if self._waker is not None:
            await self._waker.close()
        if self._runtime is not None:
            await self._runtime.close()
        self._runtime = None
        self._waker = None
        self._oneoff_runner = None
        self._ctx = None

    async def idle(self) -> None:
        """Wait until no reload and no turn runs. For tests."""
        runtime = self._runtime
        if runtime is not None:
            await runtime.idle()
        if self._waker is not None:
            await self._waker.idle()

    def _track(self, coro: Any) -> None:
        """Run ``coro`` as a background task of the component. The task does
        not inherit ``current_operator``: an event listener can start it
        inside an operator turn, and the task outlives the turn (TASK-142).
        It does not inherit ``current_shapes`` of a turn either (TASK-164)."""
        context = contextvars.copy_context()
        context.run(current_operator.set, None)
        context.run(current_shapes.set, None)
        task = asyncio.get_running_loop().create_task(coro, context=context)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _prepare_histories(self, ctx: AppContext, runner: Any) -> None:
        """Prepare the history of each code agent in its tree: the brain
        folder, and the migration of the legacy history once (TASK-66.18).
        The app logs each failure and starts. The first turn of the agent
        tries again, and fails while the migration fails."""
        repos = self._repos.service if self._repos is not None else None
        if runner is None or repos is None or not self._code_agents():
            return
        for agent in await AgentReader(ctx.db).list_agents():
            if not CODE.owns(agent.definition):
                continue
            if not repos.paths(agent.id).git_dir.exists():
                continue
            try:
                await runner.prepare(agent.id)
            except Exception:
                _LOG.exception(
                    "code agent %s: the history in the tree is not ready", agent.id
                )

    async def _clear_run_folders(self, ctx: AppContext) -> None:
        """Remove the run folders of the last app run: no worker uses them."""
        repos = self._repos.service if self._repos is not None else None
        if repos is None:
            return
        for agent in await AgentReader(ctx.db).list_agents():
            if CODE.owns(agent.definition):
                base = repos.paths(agent.id).base
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(remove_others, base, set())

    async def _after_connect(self, ctx: AppContext) -> None:
        """When HA is up, read the time zone, then start the workers of the
        most recent agents (design-code-first 9.2).

        "Up" means the HA connection works and HA reports the state
        ``RUNNING``: the HA boot is over, so the imports of the workers do
        not slow it down. With the flag off, the component sends nothing.
        """
        await ctx.ha.wait_connected()
        runtime = self._runtime
        if runtime is None or not runtime.enabled():
            return
        await self._wait_running(ctx)
        await self._load_time_zone(ctx)
        if not runtime.enabled():
            return
        try:
            count = await runtime.prestart()
        except Exception:
            _LOG.exception("cannot start the workers of code agents")
            return
        if count:
            _LOG.info("started %d workers of code agents", count)

    async def _wait_running(self, ctx: AppContext) -> None:
        """Wait until HA reports the state ``RUNNING``, at most
        ``RUNNING_WAIT_SECONDS``. HA versions without the field count as
        running."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + RUNNING_WAIT_SECONDS
        while loop.time() < deadline:
            try:
                config = await ctx.ha.command({"type": "get_config"})
            except Exception:
                config = None
            state = config.get("state") if isinstance(config, dict) else None
            if config is not None and state in {None, "RUNNING"}:
                return
            await asyncio.sleep(self._running_poll_seconds)

    async def _load_time_zone(self, ctx: AppContext) -> None:
        try:
            config = await ctx.ha.command({"type": "get_config"})
            name = config.get("time_zone") if isinstance(config, dict) else None
            if isinstance(name, str):
                self._time_zone = ZoneInfo(name)
        except ZoneInfoNotFoundError, ValueError:
            _LOG.warning("HA reports an unknown time zone")
        except Exception:
            _LOG.warning("cannot read the HA time zone", exc_info=True)

    async def _idle_loop(self) -> None:
        while True:
            await asyncio.sleep(self._idle_check_seconds)
            runtime = self._runtime
            if runtime is None:
                return
            try:
                await runtime.check_idle()
            except Exception:
                _LOG.exception("the idle check of the code workers failed")

    # ------------------------------------------------------------ events

    def _on_change(self, event: ChangeEvent) -> None:
        runtime = self._runtime
        if runtime is None:
            return
        waker = self._waker
        if waker is not None and event.topic in {"settings", "agents"}:
            # A chat message that waits for a turn of an agent that went
            # off ends now (TASK-68), not at the next tick. A new budget
            # can free a held wake (TASK-131): it starts now, not at the
            # next tick.
            self._track(waker.tick())
        if event.topic == "settings":
            return
        if event.topic != "agents":
            return
        if waker is not None and event.action == "deleted":
            self._track(waker.stop_turn(event.id, "deleted"))
            if waker.estimator is not None:
                waker.estimator.forget(event.id)
        elif waker is not None and event.data.get("enabled") is False:
            self._track(waker.stop_turn(event.id, "disabled"))
        if event.action == "deleted":
            self._track(runtime.stop_worker(event.id, "deleted"))
        elif event.action in _RELOAD_ACTIONS and runtime.enabled():
            self._track(runtime.reload(event.id, "core_change"))

    def _on_built(self, agent_id: str) -> None:
        runtime = self._runtime
        if runtime is not None and runtime.enabled():
            self._track(_reload_for_build(runtime, agent_id))
