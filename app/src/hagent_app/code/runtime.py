"""The code runtime: one warm worker for each code agent (design-code-first 9).

The router sends each invocation of a code agent here (``CodeRuntime.invoke``)
when the setting ``code_agents`` is on. The runtime:

- keeps at most one worker for each agent, and runs one invocation at a
  time on it. The concurrency mode of the core applies before, in the router
  queue.
- starts a worker on the first invocation, after a stop at a limit, after an
  idle stop, and at app start (``prestart``).
- makes a **reload** (``reload``): a new run tree and a new worker. The old
  worker keeps running until the new one has imported the entry function.
  Then the runtime switches and stops the old worker. If the import fails,
  the old worker stays, and the runtime records the event ``import_failed``
  in the repository events.
- keeps the installation cap ``max_workers``. A start at the cap stops the
  least recently used idle worker of another agent first. Starts run one at
  a time.
- stops a worker after the idle time of the core, and replaces a worker at
  the end of its life (time or count) at the next idle moment
  (``check_idle``).
- checks each result (``contract.check_result``), sets the managed outputs
  of a valid result, and stores the record of each invocation. The outputs
  are the agent's own entities, so shadow mode (design-code-first 16) sets
  them too (TASK-150).
- serves the calls of the client library during each invocation
  (``code/calls.py``) through the tool executor of ``for_code``.

The environment build in force comes from the link ``current``
(``EnvBuilder.current``), never from the database. The builder keeps each
build that a live worker uses (``builds_in_use``), and the runtime reloads
the worker of an agent after a new build.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.agents.service import AgentReader
from hagent_app.code import records
from hagent_app.code.calls import CodeCalls
from hagent_app.code.channel import ErrorFrame, ResultFrame
from hagent_app.code.contract import (
    AGENT_TOML_FINGERPRINT,
    NON_FINITE,
    Checked,
    InvocationKind,
    ReturnedValue,
    check_result_async,
    exception_fingerprint,
    fingerprint_part,
    import_fingerprint,
    invalid_fingerprint,
    invocation_data,
    invocation_kind,
    limit_fingerprint,
)
from hagent_app.code.records import CodeRecord
from hagent_app.code.runtree import (
    RunTree,
    allow_group_search,
    allow_search,
    copy_tree,
    ensure_run_root,
    new_folder,
    remove,
    remove_others,
)
from hagent_app.code.wakes import Failure
from hagent_app.code.worker import (
    START_SECONDS,
    InvokeOutcome,
    Worker,
    WorkerConfig,
    WorkerStartError,
)
from hagent_app.harness.kinds import CODE
from hagent_app.providers.chat import current_shapes
from hagent_app.providers.meter import current_operator
from hagent_app.repos.brain import BRAIN_DIR, BrainError
from hagent_app.repos.git import GitError
from hagent_app.repos.render import PROTECTED_PATHS
from hagent_app.repos.service import RepoService, SyncReport
from hagent_app.sandbox.launcher import BWRAP_PROCESSES, MIB, SANDBOX_PYTHON, Runtime
from hagent_app.sandbox.service import UID_BASE, effective_limits

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.code.declarations import DeclarationSync, Plan
    from hagent_app.code.waker import Waker
    from hagent_app.ha.state_cache import OutageView
    from hagent_app.outputs.spec import OutputSpec
    from hagent_app.router.models import InvocationRequest
    from hagent_app.storage import Database
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)

IMPORT_FAILED = "import_failed"
START_FAILED = "worker_start_failed"
# How often a start that waits for a free worker slot checks again.
_ROOM_SECONDS = 0.1
_ERROR_CHARS = 16_000

# ``ha_unavailable``: the handler failed during an HA outage (TASK-136).
type FailureReason = Literal["code_failed", "invalid_result", "ha_unavailable"]


@dataclass(frozen=True, slots=True)
class RuntimeParts:
    """The parts of the app that the runtime uses. Each is a callable, so
    that a component can hand over the current value.

    - ``runtime``: the sandbox runtime, or ``None`` when the sandbox does
      not work. ``unavailable`` says why.
    - ``repos``: the repository service.
    - ``build``: the environment build in force of an agent
      (``EnvBuilder.current``), or ``None``.
    - ``ensure_build``: builds the environment of an agent that has no
      build in force and returns the new build, or ``None`` (TASK-178).
      The backup holds no environment, so after a restore a worker start
      waits for the build and does not fail. ``None``: no build on demand.
    - ``specs`` and ``set_outputs``: the managed outputs of an agent.
      ``set_outputs`` takes the agent ID, the values and the invocation ID.
    - ``inputs``: the current values of the declared inputs of an agent
      (TASK-83), for the invocation data.
    - ``uid_for``: the outer UID of an agent. ``None``: the app does not run
      as root, and each worker uses ``UID_BASE`` (development only).
    - ``quota``: the quota in bytes and the most entries of the tree.
    - ``executor``: the tool executor of the app, or ``None`` before the
      tools component starts. Each call of the client library goes through
      its copy of ``for_code``.
    - ``declarations``: the sync of ``agent.toml`` (``declarations.py``), or
      ``None``: each worker then starts with the default entry function and
      no declaration is applied.
    - ``wakes``: the wake service (``waker.py``), or ``None``. The runtime
      reports each record, each failed reload point, each invalid
      ``agent.toml`` and each restored protected file. A report never
      starts a turn and never fails an invocation.
    - ``outages``: the HA outage view of the state cache, or ``None``
      (TASK-136). A failure or an invalid result of an invocation that
      touches an HA outage or its grace time gets the failure
      ``ha_unavailable``: the wake service takes no reason from it, and
      the router ends it with the fallback reason ``ha_unavailable``.
    """

    db: Database
    runtime: Callable[[], Runtime | None]
    repos: Callable[[], RepoService | None]
    build: Callable[[str], Path | None]
    enabled: Callable[[], bool]
    max_workers: Callable[[], int]
    settings_limits: Callable[[], Mapping[str, Any]]
    quota: Callable[[AgentDefinition], tuple[int, int]]
    min_free_disk_bytes: Callable[[], int]
    specs: Callable[[str], Awaitable[Mapping[str, OutputSpec]]] | None = None
    set_outputs: Callable[[str, Mapping[str, Any], str], Awaitable[Any]] | None = None
    inputs: Callable[[str], Awaitable[Mapping[str, Any]]] | None = None
    uid_for: Callable[[str], Awaitable[int]] | None = None
    # The diff check of the guarded paths before a reload point (TASK-109).
    # It returns False when the check failed: the reload then waits and the
    # old worker stays ("guard_blocked").
    before_reload: Callable[[Agent], Awaitable[bool]] | None = None
    unavailable: Callable[[], str | None] = lambda: None
    executor: Callable[[], ToolExecutor | None] = lambda: None
    declarations: Callable[[], DeclarationSync | None] = lambda: None
    wakes: Callable[[], Waker | None] = lambda: None
    outages: Callable[[], OutageView | None] = lambda: None
    time_zone: Callable[[], tzinfo] = lambda: UTC
    interpreter: str = SANDBOX_PYTHON
    clock: Callable[[], float] = time.monotonic
    start_seconds: float = START_SECONDS
    ensure_build: Callable[[str], Awaitable[Path | None]] | None = None


@dataclass(frozen=True, slots=True)
class CodeOutcome:
    """The outcome of one invocation for the router.

    ``ok`` True: a valid result; ``response`` is the answer of a call.
    ``ok`` False: the invocation ends with the on-failure result of the
    core; ``reason`` is the fallback reason and ``error`` the text.
    """

    ok: bool
    record: CodeRecord
    response: Any = None
    reason: FailureReason | None = None
    error: str | None = None


class _StartFailedError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        fingerprint: str,
        traceback: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.fingerprint = fingerprint
        self.traceback = traceback


@dataclass(slots=True)
class _Slot:
    """The worker state of one agent."""

    worker: Worker | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    reload_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    starting: set[Worker] = field(default_factory=set)
    # The count of starts that make a run tree and have no worker in
    # ``starting`` yet. A cleanup then removes no run folder (TASK-178): the
    # reload after a build on demand runs during such a start.
    making: int = 0

    def live(self) -> Worker | None:
        worker = self.worker
        return worker if worker is not None and worker.alive else None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


class CodeRuntime:
    """The workers of all code agents."""

    def __init__(self, parts: RuntimeParts) -> None:
        self.parts = parts
        self._reader = AgentReader(parts.db)
        self._slots: dict[str, _Slot] = {}
        self._start_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    # ------------------------------------------------------------ state

    def enabled(self) -> bool:
        """True when the setting ``code_agents`` is on."""
        return self.parts.enabled() and not self._closed

    def _slot(self, agent_id: str) -> _Slot:
        slot = self._slots.get(agent_id)
        if slot is None:
            slot = self._slots[agent_id] = _Slot()
        return slot

    def worker(self, agent_id: str) -> Worker | None:
        """The live worker of an agent, or ``None``."""
        slot = self._slots.get(agent_id)
        return None if slot is None else slot.live()

    def live_workers(self) -> dict[str, Worker]:
        """The live worker of each agent that has one."""
        return {
            agent_id: worker
            for agent_id, slot in self._slots.items()
            if (worker := slot.live()) is not None
        }

    def builds_in_use(self, agent_id: str) -> set[str]:
        """The names of the environment builds that the live or starting
        workers of an agent use. The builder keeps them (TASK-66.3 note N7)."""
        slot = self._slots.get(agent_id)
        if slot is None:
            return set()
        workers = [*slot.starting]
        if (worker := slot.live()) is not None:
            workers.append(worker)
        return {w.build.name for w in workers}

    def _run_trees_in_use(self, agent_id: str) -> set[str]:
        slot = self._slots.get(agent_id)
        if slot is None:
            return set()
        workers = [*slot.starting]
        if (worker := slot.live()) is not None:
            workers.append(worker)
        return {w.config.run_tree.name for w in workers}

    async def _inputs(self, agent_id: str) -> Mapping[str, Any]:
        """The current input values of the agent. A read failure gives no
        values: the invocation still runs."""
        if self.parts.inputs is None:
            return {}
        try:
            return await self.parts.inputs(agent_id)
        except Exception:
            _LOG.warning("code agent %s: no input values", agent_id, exc_info=True)
            return {}

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run ``coro`` as a background task. The task does not inherit
        ``current_operator``: it outlives the invocation that starts it, and
        a reload can apply an accepted ``[core]`` (TASK-142). It does not
        inherit ``current_shapes`` of a turn either (TASK-164)."""
        context = contextvars.copy_context()
        context.run(current_operator.set, None)
        context.run(current_shapes.set, None)
        task = asyncio.get_running_loop().create_task(coro, context=context)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def idle(self) -> None:
        """Wait until no background task runs. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)

    # ------------------------------------------------------------ invoke

    async def invoke(
        self, agent: Agent, invocation_id: str, request: InvocationRequest
    ) -> CodeOutcome:
        """Run one invocation of a code agent on its worker."""
        kind = invocation_kind(request.source)
        if kind is None:
            msg = f"the code runtime does not run {request.source} invocations"
            raise ValueError(msg)
        slot = self._slot(agent.id)
        worker: Worker | None = None
        async with slot.lock:
            started_at = _now()
            started = time.monotonic()
            worker = slot.live()
            if worker is None:
                try:
                    worker = await self._start(agent)
                except _StartFailedError as err:
                    base = self._base(agent, invocation_id, kind, None)
                    return await self._start_failure(base, started_at, started, err)
                self._adopt(agent.id, worker)
                # A cold start also brings in the current code: an open fix
                # attempt counts the failures of this invocation on.
                await self._adopted(agent.id, started_at)
                # The run folder of a worker that stopped at a limit goes.
                await self._clean(agent.id)
            run_tree = worker.config.run_tree
            data = invocation_data(
                invocation_id=invocation_id,
                agent_id=agent.id,
                kind=kind,
                now=datetime.now(self.parts.time_zone()),
                # Shadow mode is invisible to the agent (TASK-146): the
                # invocation data of a shadow agent says live.
                mode="live",
                commit=run_tree.commit,
                dirty=run_tree.dirty,
                text=request.text,
                data=request.turn_data,
                caller=request.caller,
                result_schema=request.result_schema,
                inputs=await self._inputs(agent.id),
            )
            executor = self.parts.executor()
            calls = CodeCalls(
                executor.for_code() if executor is not None else None,
                agent,
                invocation_id,
                request.source,
                shadow=agent.definition.mode == "shadow",
                shadow_now=lambda: self._shadow_now(agent.id),
            )
            if executor is not None and calls.shadow:
                data["data"] = await _shadow_latest(executor, calls, data["data"])
            try:
                out = await worker.invoke(invocation_id, data, calls)
            except asyncio.CancelledError:
                await asyncio.shield(
                    self._store(
                        self._base(agent, invocation_id, kind, worker)
                        | {
                            "started_at": started_at,
                            "ended_at": _now(),
                            "wall_ms": (time.monotonic() - started) * 1000,
                            "status": "failed",
                            "failure": "cancelled",
                            "error": "the invocation was cancelled",
                        }
                    )
                )
                raise
            base = self._base(agent, invocation_id, kind, worker)
            outcome = await self._finish(agent, request, base, out)
        if worker.alive and worker.due(self.parts.clock()):
            self._spawn(self.reload(agent.id, "life", start_if_idle=True))
        return outcome

    async def _shadow_now(self, agent_id: str) -> bool:
        """True if the current definition says ``shadow`` (fail closed).

        A missing agent counts as shadow: no write of a deleted agent runs.
        """
        current = await self._reader.get(agent_id)
        return current is None or current.definition.mode == "shadow"

    def _base(
        self, agent: Agent, invocation_id: str, kind: str, worker: Worker | None
    ) -> dict[str, Any]:
        tree = None if worker is None else worker.config.run_tree
        return {
            "invocation_id": invocation_id,
            "agent_id": agent.id,
            "kind": kind,
            "mode": agent.definition.mode,
            "commit_sha": None if tree is None else tree.commit,
            "dirty": None if tree is None else tree.dirty,
            "build": None if worker is None else worker.build.name,
            "worker_id": None if worker is None else worker.id,
        }

    async def _store(self, fields: dict[str, Any]) -> CodeRecord:
        record = CodeRecord(**fields)
        await self.parts.db.run(lambda conn: records.insert(conn, record))
        wakes = self.parts.wakes()
        if wakes is not None:
            try:
                await wakes.record(record)
            except Exception:
                _LOG.exception(
                    "code agent %s: cannot merge the wake reasons of %s",
                    record.agent_id,
                    record.invocation_id,
                )
        return record

    async def _reload_point(self, agent_id: str, reason: str) -> None:
        """Tell the wake service that a reload point starts now: a reload of
        a running turn then starts its fix attempts."""
        wakes = self.parts.wakes()
        if wakes is None:
            return
        try:
            await wakes.reload_point(agent_id, reason)
        except Exception:
            _LOG.exception("code agent %s: cannot mark the reload point", agent_id)

    async def _adopted(self, agent_id: str, at: str) -> None:
        """Tell the wake service that the new worker of a reload took over
        at ``at``."""
        wakes = self.parts.wakes()
        if wakes is None:
            return
        try:
            await wakes.adopted(agent_id, at)
        except Exception:
            _LOG.exception("code agent %s: cannot mark the new worker", agent_id)

    async def _report(self, agent_id: str, failure: Failure) -> None:
        """Merge a failure outside an invocation into the pending wake."""
        wakes = self.parts.wakes()
        if wakes is None:
            return
        try:
            await wakes.failure(agent_id, failure)
        except Exception:
            _LOG.exception("code agent %s: cannot merge a wake reason", agent_id)

    async def _start_failure(
        self,
        base: dict[str, Any],
        started_at: str,
        started: float,
        err: _StartFailedError,
    ) -> CodeOutcome:
        record = await self._store(
            base
            | {
                "started_at": started_at,
                "ended_at": _now(),
                "wall_ms": (time.monotonic() - started) * 1000,
                "status": "failed",
                "failure": "start",
                "limit_name": err.code,
                "fingerprint": err.fingerprint,
                "error": (err.traceback or str(err))[-_ERROR_CHARS:],
            }
        )
        return CodeOutcome(False, record, reason="code_failed", error=str(err))

    async def _finish(
        self,
        agent: Agent,
        request: InvocationRequest,
        base: dict[str, Any],
        out: InvokeOutcome,
    ) -> CodeOutcome:
        """The record and the outcome of one invocation that reached the
        worker. ``base`` holds the record fields of ``_base``."""
        kind: InvocationKind = base["kind"]
        fields = base | {
            "started_at": out.started_at,
            "ended_at": out.ended_at,
            "wall_ms": out.wall_ms,
            "cpu_ms": out.cpu_ms,
            "stdout": _text(out.stdout),
            "stderr": _text(out.stderr),
            "stdout_bytes": out.stdout_bytes,
            "stderr_bytes": out.stderr_bytes,
            "output_cut": out.output_cut,
        }
        frame = out.frame
        if isinstance(frame, (ErrorFrame, ResultFrame)) and frame.warnings:
            fields["warnings"] = [w.model_dump() for w in frame.warnings]
        if frame is None:
            limit = out.limit or "stopped"
            fields |= {
                "status": "failed",
                "failure": "limit",
                "limit_name": limit,
                "fingerprint": limit_fingerprint(limit, kind, out.stderr),
                "error": f"the worker stopped at the limit {limit}",
            }
            return await self._failed(fields, "code_failed", fields["error"])
        if isinstance(frame, ErrorFrame):
            fields |= {
                "status": "failed",
                "failure": "exception",
                "fingerprint": exception_fingerprint(
                    frame.exc_type, frame.frames, kind
                ),
                "error": frame.traceback[-_ERROR_CHARS:]
                or f"{frame.exc_type}: {frame.message}",
            }
            message = f"{frame.exc_type}: {frame.message}"[:2000]
            return await self._failed(fields, "code_failed", message)
        return await self._checked(agent, kind, request, frame, fields)

    async def _failed(
        self, fields: dict[str, Any], reason: FailureReason, error: str
    ) -> CodeOutcome:
        """Store the record of a failed or invalid invocation.

        An invocation that touches an HA outage or its grace time (TASK-136)
        gets the status ``failed`` and the failure ``ha_unavailable``. The
        record keeps the fingerprint and the error text. The wake service
        takes no wake reason from it.
        """
        if self._in_outage(fields["started_at"], fields["ended_at"]):
            fields |= {"status": "failed", "failure": "ha_unavailable"}
            reason = "ha_unavailable"
            error = f"HA outage: {error}"[:2000]
        record = await self._store(fields)
        return CodeOutcome(False, record, reason=reason, error=error)

    def _in_outage(self, started_at: str, ended_at: str) -> bool:
        outages = self.parts.outages()
        if outages is None:
            return False
        try:
            start = datetime.fromisoformat(started_at)
            end = datetime.fromisoformat(ended_at)
            return outages.outage_overlaps(start, end)
        except ValueError, TypeError:
            # A time that the app cannot read or compare: no outage, so
            # the failure counts as before.
            return False

    async def _checked(
        self,
        agent: Agent,
        kind: InvocationKind,
        request: InvocationRequest,
        frame: ResultFrame,
        fields: dict[str, Any],
    ) -> CodeOutcome:
        specs = await self.parts.specs(agent.id) if self.parts.specs else {}
        definition = agent.definition
        checked: Checked = await check_result_async(
            ReturnedValue(
                frame.value, frame.value_type, frame.unserialisable, frame.size
            ),
            specs=specs,
            kind=kind,
            request_schema=request.result_schema,
            result_type=definition.result.type,
            schema=definition.result.schema_,
        )
        raw = None if frame.unserialisable or frame.size is not None else frame.value
        if any(e.code == NON_FINITE for e in checked.errors):
            # NaN is not JSON: the record keeps no copy of the value.
            raw = None
        if checked.result is None:
            errors = [e.to_data() for e in checked.errors]
            fields |= {
                "status": "invalid",
                "failure": "invalid_result",
                "fingerprint": invalid_fingerprint(checked.errors),
                "validation_errors": errors,
                "result": raw,
                "error": "; ".join(e.msg for e in checked.errors)[:2000],
            }
            return await self._failed(fields, "invalid_result", fields["error"])
        result = checked.result
        fields |= {
            "status": "ok",
            "result": result.model_dump(mode="json"),
            "outputs": dict(result.outputs) or None,
            "attention": result.attention,
            "log": result.log,
        }
        # The outputs are the agent's own entities (TASK-150): a valid result
        # sets them in live and in shadow mode.
        if result.outputs and self.parts.set_outputs is not None:
            try:
                await self.parts.set_outputs(
                    agent.id, result.outputs, fields["invocation_id"]
                )
            except Exception as err:
                # The code returned a valid result, so the status stays ok
                # and the caller gets the response. The failure is on the app
                # or HA side: a structured mark and a warning make it visible
                # (review-66.4 S4).
                fields |= {
                    "failure": "outputs",
                    "fingerprint": f"outputs:{fingerprint_part(type(err).__name__)}",
                    "error": f"the outputs were not set: {err}"[:2000],
                }
                _LOG.warning(
                    "code agent %s: invocation %s: the outputs were not set: %s",
                    agent.id,
                    fields["invocation_id"],
                    str(err)[:500],
                )
        record = await self._store(fields)
        # The status stays ok: the caller gets the response, and the router
        # gives no fallback.
        return CodeOutcome(True, record, response=result.response)

    # ------------------------------------------------------------ start

    async def _build_of(self, agent_id: str) -> Path:
        """The build in force of ``agent_id``. Without one, build it first
        (``ensure_build``, TASK-178). Raise ``_StartFailedError``."""
        build = self.parts.build(agent_id)
        if build is None and self.parts.ensure_build is not None:
            build = await self.parts.ensure_build(agent_id)
        if build is None:
            raise _StartFailedError(
                "environment_missing",
                "the Python environment of the agent is not built yet",
                fingerprint="start:environment_missing",
            )
        return build

    async def _sync_run_tree(
        self, repos: RepoService, agent: Agent, group: int | None
    ) -> RunTree:
        """Sync the protected files and make a new run tree. Report each
        protected file that the sync wrote back. Raise
        ``_StartFailedError``."""
        try:
            # The sync writes back each changed protected file.
            report = await repos.sync(agent.id)
            # The worker binds the brain folder read-only, so it must be a
            # real folder of the app first (TASK-66.18).
            await repos.ensure_brain(agent.id)
            run_tree = await self._make_run_tree(repos, agent, group)
        except (GitError, OSError, BrainError) as err:
            raise _StartFailedError(
                "repository",
                f"the run tree cannot be made: {err}",
                fingerprint="start:repository",
            ) from err
        await self._report_restored(agent.id, report, run_tree)
        return run_tree

    async def _report_restored(
        self, agent_id: str, report: SyncReport | None, run_tree: RunTree
    ) -> None:
        """Report each protected file that the sync wrote back."""
        if report is None:
            return
        for item in report.restored:
            await self._report(
                agent_id,
                Failure(
                    fingerprint=f"protected_file:{fingerprint_part(str(item.path))}",
                    kind="error",
                    at=_now(),
                    source="protected_file",
                    commit=run_tree.commit,
                    dirty=run_tree.dirty,
                    case=f"the app restored the protected file {item.path} "
                    f"(reason {item.reason})",
                ),
            )

    async def _start(self, agent: Agent) -> Worker:
        """Start a worker for ``agent`` on a new run tree. One start runs at a
        time. Raise ``_StartFailedError``."""
        parts = self.parts
        if not self.enabled():
            raise _StartFailedError(
                "code_agents_off", "code agents are off", fingerprint="start:off"
            )
        runtime = parts.runtime()
        if runtime is None:
            reason = parts.unavailable() or "not started"
            raise _StartFailedError(
                "sandbox_unavailable",
                f"the sandbox is not available: {reason}",
                fingerprint="start:sandbox_unavailable",
            )
        repos = parts.repos()
        if repos is None:
            raise _StartFailedError(
                "repository",
                "the repository service is not running",
                fingerprint="start:repository",
            )
        build = await self._build_of(agent.id)
        limits = effective_limits(agent.definition, parts.settings_limits())
        async with self._start_lock:
            await self._make_room(agent.id, float(limits.wall_seconds))
            uid = UID_BASE
            group: int | None = None
            if parts.uid_for is not None:
                uid = await parts.uid_for(agent.id)
                group = uid
            slot = self._slot(agent.id)
            slot.making += 1
            try:
                run_tree = await self._sync_run_tree(repos, agent, group)
                plan = await self._plan(agent, run_tree)
                config = self._config(agent, uid, repos, run_tree, build)
                if plan is not None:
                    config = dataclasses.replace(
                        config, entry=plan.entry, invocation=plan.invocation
                    )
                worker = Worker(runtime, config, clock=parts.clock)
                # The worker stays in ``starting`` until the caller assigns it
                # (``_adopt``), so a cleanup in between keeps its run folder.
                slot.starting.add(worker)
            finally:
                slot.making -= 1
            try:
                await worker.start()
            except (WorkerStartError, OSError) as err:
                slot.starting.discard(worker)
                await asyncio.to_thread(remove, run_tree.folder)
                raise await self._record_start_failure(agent.id, run_tree, err) from err
            except BaseException:
                slot.starting.discard(worker)
                await asyncio.shield(worker.stop("cancelled"))
                await asyncio.to_thread(remove, run_tree.folder)
                raise
            # The code and the declarations switch together: only after the
            # new worker imported the entry function.
            await self._apply(agent, plan, run_tree)
        return worker

    async def _plan(self, agent: Agent, run_tree: RunTree) -> Plan | None:
        """Check ``agent.toml`` of a new run tree, and record its events.
        ``None`` without a sync.

        An unexpected error of the check gives an invalid plan with a
        generic message: the worker starts with the last valid version, and
        the error never stops the start.
        """
        sync = self.parts.declarations()
        if sync is None:
            return None
        try:
            plan = await sync.prepare(agent, run_tree)
        except Exception:
            _LOG.exception("code agent %s: the check of agent.toml failed", agent.id)
            plan = await sync.failed_plan(agent, run_tree)
        try:
            await sync.record(agent, plan, run_tree)
        except Exception:
            _LOG.exception(
                "code agent %s: the events of agent.toml cannot be recorded", agent.id
            )
        if plan.invalid is not None:
            text = "; ".join(f"{m.loc}: {m.msg}" for m in plan.invalid.messages)
            await self._report(
                agent.id,
                Failure(
                    fingerprint=AGENT_TOML_FINGERPRINT,
                    kind="error",
                    at=_now(),
                    source="agent_toml",
                    commit=run_tree.commit,
                    dirty=run_tree.dirty,
                    case=f"agent.toml is not valid: {text}",
                ),
            )
        return plan

    async def _apply(self, agent: Agent, plan: Plan | None, run_tree: RunTree) -> None:
        """Apply the declarations of a plan. A failure keeps the worker: the
        next reload point tries again."""
        sync = self.parts.declarations()
        if sync is None or plan is None or plan.declarations is None:
            return
        try:
            await sync.apply(agent, plan.declarations, run_tree)
        except Exception:
            _LOG.exception("code agent %s: the sync of agent.toml failed", agent.id)

    def _adopt(self, agent_id: str, worker: Worker) -> Worker | None:
        """Make ``worker`` the worker of the agent. Return the old live one.

        The caller holds the slot lock.
        """
        slot = self._slot(agent_id)
        old = slot.live()
        slot.worker = worker
        slot.starting.discard(worker)
        return old

    def _config(
        self,
        agent: Agent,
        uid: int,
        repos: RepoService,
        run_tree: RunTree,
        build: Path,
    ) -> WorkerConfig:
        parts = self.parts
        definition = agent.definition
        limits = effective_limits(definition, parts.settings_limits())
        quota, entries = parts.quota(definition)
        own = definition.worker
        return WorkerConfig(
            agent_id=agent.id,
            uid=uid,
            tree=repos.paths(agent.id).tree,
            run_tree=run_tree,
            build=build,
            protected=PROTECTED_PATHS,
            app_folders=(BRAIN_DIR,),
            wall_seconds=float(limits.wall_seconds),
            cpu_seconds=float(limits.cpu_seconds),
            # One process: the memory per run is the address space limit.
            memory_mb=limits.run_memory_mb,
            processes=own.processes,
            idle_cpu_seconds=float(own.idle_cpu_seconds),
            output_bytes=own.output_kb * 1024,
            quota_bytes=quota,
            max_entries=entries,
            min_free_disk_bytes=parts.min_free_disk_bytes(),
            idle_seconds=own.idle_minutes * 60.0,
            life_seconds=own.life_hours * 3600.0,
            life_invocations=own.life_invocations,
            interpreter=parts.interpreter,
            start_seconds=parts.start_seconds,
            # Room for one command of a turn on the same outer UID: the
            # commands of one agent take turns (``Sandbox.uid_lock``).
            command_room=limits.processes + BWRAP_PROCESSES,
        )

    async def _make_run_tree(
        self, repos: RepoService, agent: Agent, group: int | None
    ) -> RunTree:
        paths = repos.paths(agent.id)
        approved = await repos.approved_files(agent)
        # The accepted bytes of the guarded paths (TASK-109). A failure to
        # read them fails the start closed (an OSError).
        accepted = await repos.accepted_view(agent.id)
        async with repos.lock(agent.id):
            git = repos.git(agent.id)
            out = await git.run(
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "src",
                "agent.toml",
            )
            head = await git.head()
            dirty = await git.dirty()
            names = [n for n in out.split(b"\0") if n]
            if accepted is not None:
                names += accepted.names(
                    lambda p: p == "agent.toml" or p.startswith("src/")
                )

            def copy() -> RunTree:
                if group is not None:
                    allow_search(repos.root)
                    allow_group_search(paths.base, group)
                ensure_run_root(paths.base, group)
                return copy_tree(
                    paths.tree,
                    names,
                    approved,
                    new_folder(paths.base),
                    group=group,
                    commit=head,
                    dirty=dirty,
                    accepted=accepted,
                )

            return await asyncio.to_thread(copy)

    async def _record_start_failure(
        self, agent_id: str, run_tree: RunTree, err: Exception
    ) -> _StartFailedError:
        """Store the repository event of a failed start. Return the error."""
        if isinstance(err, WorkerStartError) and err.frame is not None:
            frame = err.frame
            fingerprint = import_fingerprint(frame.exc_type, frame.frames)
            kind = IMPORT_FAILED
            text = frame.traceback or f"{frame.exc_type}: {frame.message}"
            message = (
                f"the entry function does not import: {frame.exc_type}: {frame.message}"
            )
            code = "import_error"
        else:
            limit = err.limit if isinstance(err, WorkerStartError) else None
            # A limit that stopped the start (for example the quota or the
            # CPU time of the import) names the failure.
            fingerprint = f"start:{limit}" if limit else "start:worker"
            kind = START_FAILED
            text = str(err)
            message = f"the worker did not start: {err}"
            code = limit or "worker_start"
        detail = {
            "fingerprint": fingerprint,
            "commit": run_tree.commit,
            "dirty": run_tree.dirty,
            "error": text[-_ERROR_CHARS:],
        }
        path = fingerprint.rsplit(":", 1)[-1] if kind == IMPORT_FAILED else None
        await self.parts.db.run(
            lambda conn: records.insert_event(conn, agent_id, kind, path, detail)
        )
        _LOG.warning("code agent %s: %s", agent_id, message[:500])
        return _StartFailedError(
            code, message[:2000], fingerprint=fingerprint, traceback=text
        )

    async def _make_room(self, agent_id: str, wait_seconds: float) -> None:
        """Make room for one more worker under ``max_workers``.

        An agent that has a live worker already holds its room (a reload).
        Otherwise the least recently used idle worker of another agent stops.
        When each worker is busy, wait at most ``wait_seconds``.
        """
        deadline = time.monotonic() + wait_seconds
        while True:
            if self.worker(agent_id) is not None:
                return
            others = {a: w for a, w in self.live_workers().items() if a != agent_id}
            if len(others) < max(self.parts.max_workers(), 1):
                return
            idle = sorted(
                (
                    (w.last_used, a, w)
                    for a, w in others.items()
                    if not w.busy and not self._slot(a).lock.locked()
                ),
                key=lambda item: item[0],
            )
            if idle:
                _, other, _worker = idle[0]
                _LOG.info("code agent %s: worker stops for room (max_workers)", other)
                await self.stop_worker(other, "max_workers")
                continue
            if time.monotonic() >= deadline:
                raise _StartFailedError(
                    "max_workers",
                    "each worker slot is busy (max_workers)",
                    fingerprint="start:max_workers",
                )
            await asyncio.sleep(_ROOM_SECONDS)

    # ------------------------------------------------------------ reload

    async def reload(
        self, agent_id: str, reason: str, *, start_if_idle: bool = False
    ) -> str:
        """A reload point: a new run tree and a new worker.

        Without a live worker, it starts one only with ``start_if_idle``.
        Return ``reloaded``, ``failed``, ``no_worker``, ``stopped`` or
        ``guard_blocked`` (the diff check of the guarded files failed, so the
        old worker stays, TASK-109).
        """
        slot = self._slot(agent_id)
        async with slot.reload_lock:
            agent = await self._reader.get(agent_id)
            if (
                agent is None
                or not CODE.owns(agent.definition)
                or not agent.enabled
                or not self.enabled()
            ):
                await self.stop_worker(agent_id, "stopped")
                return "stopped"
            if slot.live() is None and not start_if_idle:
                await self._clean(agent_id)
                return "no_worker"
            if self.parts.before_reload is not None:
                if not await self.parts.before_reload(agent):
                    return "guard_blocked"
                # An accepted core is a new definition version.
                agent = await self._reader.get(agent_id) or agent
            await self._reload_point(agent_id, reason)
            try:
                new = await self._start(agent)
            except _StartFailedError as err:
                _LOG.warning(
                    "code agent %s: the reload (%s) failed; the old worker stays: %s",
                    agent_id,
                    reason,
                    err,
                )
                await self._report(
                    agent_id,
                    Failure(
                        fingerprint=err.fingerprint,
                        kind="error",
                        at=_now(),
                        source="reload",
                        case=err.traceback or str(err),
                    ),
                )
                return "failed"
            async with slot.lock:
                old = self._adopt(agent_id, new)
                # Each invocation takes its start time under this lock, so an
                # invocation that starts after this time runs on ``new``.
                adopted_at = _now()
            await self._adopted(agent_id, adopted_at)
            if old is not None:
                await old.stop("replaced")
            await self._clean(agent_id)
            _LOG.info("code agent %s: reloaded (%s)", agent_id, reason)
            return "reloaded"

    async def stop_worker(self, agent_id: str, reason: str) -> None:
        """Stop the worker of an agent, if it has one."""
        slot = self._slots.get(agent_id)
        if slot is None:
            return
        worker = slot.worker
        if worker is not None:
            await worker.stop(reason)
        await self._clean(agent_id)

    async def _clean(self, agent_id: str) -> None:
        repos = self.parts.repos()
        slot = self._slots.get(agent_id)
        if repos is None or (slot is not None and slot.making):
            return
        keep = self._run_trees_in_use(agent_id)
        base = repos.paths(agent_id).base
        with contextlib.suppress(OSError):
            await asyncio.to_thread(remove_others, base, keep)

    async def stop_all(self, reason: str = "stopped") -> None:
        """Stop each worker."""
        for agent_id in list(self._slots):
            await self.stop_worker(agent_id, reason)

    async def close(self) -> None:
        """Stop each worker and each background task. The runtime stays shut.
        The run folders stay: the next app start removes them."""
        self._closed = True
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
        # The workers stop at the same time, so that the app stop stays
        # short (TASK-135). The next start removes the run folders.
        workers = [s.worker for s in self._slots.values() if s.worker is not None]
        await asyncio.gather(
            *(w.stop("stopped") for w in workers), return_exceptions=True
        )

    # ------------------------------------------------------------ timers

    async def check_idle(self) -> None:
        """Stop each worker that was idle for its idle time, and replace each
        worker at the end of its life. Busy workers wait."""
        now = self.parts.clock()
        for agent_id, worker in list(self.live_workers().items()):
            slot = self._slot(agent_id)
            if worker.busy or slot.lock.locked():
                continue
            if now - worker.last_used >= worker.config.idle_seconds:
                await self.stop_worker(agent_id, "idle")
            elif worker.due(now) and not slot.reload_lock.locked():
                self._spawn(self.reload(agent_id, "life", start_if_idle=True))

    async def prestart(self) -> int:
        """Start workers at app start (design-code-first 9.2).

        At most ``max_workers`` workers start, one at a time, the agents with
        the most recent invocations first. An agent with no current build or
        no earlier invocation starts on its first invocation. Return the count.
        """
        if not self.enabled():
            return 0
        order = await self.parts.db.run(records.recent_agents)
        started = 0
        for agent_id in order:
            if started >= self.parts.max_workers() or not self.enabled():
                break
            agent = await self._reader.get(agent_id)
            if (
                agent is None
                or not CODE.owns(agent.definition)
                or not agent.enabled
                or self.parts.build(agent_id) is None
            ):
                continue
            # One agent cannot stop the prestart of the others.
            try:
                outcome = await self.reload(agent_id, "app_start", start_if_idle=True)
            except Exception:
                _LOG.exception("code agent %s: the prestart failed", agent_id)
                continue
            if outcome == "reloaded":
                started += 1
        return started


async def _shadow_latest(
    executor: ToolExecutor, calls: CodeCalls, data: dict[str, Any]
) -> dict[str, Any]:
    """The invocation data with the shadow overlay in ``latest`` (TASK-79).

    The same overlay as ``ha.get_state``. A failure keeps the live values
    and goes to the log: the invocation still runs, and a read of
    ``ha.get_state`` in the invocation fails on the same cause.
    """
    try:
        return await executor.shadow_latest(calls.context, data)
    except Exception:
        _LOG.exception("cannot read the shadow overlay of agent %s", calls.agent.id)
        return data


def quota_of(
    definition: AgentDefinition, default_mb: int, max_entries: int
) -> tuple[int, int]:
    """The quota in bytes and the most entries of the working tree. The tree
    quota of the current workspace applies (design-code-first 23)."""
    quota_mb = definition.workspace.quota_mb
    return (quota_mb if quota_mb is not None else default_mb) * MIB, max_entries
