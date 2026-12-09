"""One-off workers of code agents: ``code.test_invoke`` (design-code-first
9.5, 11.4 and 16).

A **one-off worker** is a worker (``code/worker.py``) that runs one
invocation and then stops. It has the channel of a worker, so the code can
call the client library, and each call goes through the tool executor
(``code/calls.py``). It never touches the live worker:

- It is a new process with the priority of a one-off run (nice 19 and
  SCHED_IDLE). It keeps the seccomp rule of a worker: no child process.
- It runs as the outer UID of the test runs: the ``sandbox_uids`` key
  ``<agent ID>/test`` (``uid_key_of_test_runs``). So its threads never count
  toward RLIMIT_NPROC of the live worker.
- ``/repo`` is a copy of the working tree (``copy_tree_for_test``; a
  command of ``run_command`` runs in place since TASK-87), and ``/code`` is
  a new run tree of the working tree.
  The copies are in a new scratch folder, which goes away after the run.
  The file changes of the code stay in the copy.
- The run counts toward ``runs_per_turn`` of the turn. The count comes
  directly after the limit check, before any await, so the parallel calls
  of one model response keep the limit.
- It stores no invocation record, adds no wake reason and fails no fix
  attempt: the outcome goes back to the conversation only. It reads
  ``agent.toml`` of the copy for the entry function and applies nothing.

The caller gives the call handler (``CodeCalls``) with the mode of the run:
``dry_run`` for ``code.test_invoke``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.code.channel import ErrorFrame
from hagent_app.code.contract import (
    ReturnedValue,
    check_result_async,
)
from hagent_app.code.declarations import entry_of, get_last_valid
from hagent_app.code.fixed import worker_limits_of
from hagent_app.code.runtree import RunTree, copy_tree
from hagent_app.code.test_runs import copy_tree_for_test, uid_key_of_test_runs
from hagent_app.code.worker import (
    FILE_LIMIT,
    Worker,
    WorkerConfig,
    WorkerStartError,
)
from hagent_app.repos.accepted import AcceptedUnavailableError
from hagent_app.sandbox.launcher import SANDBOX_PYTHON
from hagent_app.sandbox.notes import NoteValues, wait_note, worker_limit_note
from hagent_app.sandbox.service import (
    WAIT_NOTE_SECONDS,
    EffectiveLimits,
    SandboxBusyError,
    SandboxUnavailableError,
    allow_search,
    effective_limits,
    give_to,
)

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.code.calls import CodeCalls
    from hagent_app.code.contract import InvocationKind
    from hagent_app.outputs.spec import OutputSpec
    from hagent_app.repos.service import RepoService
    from hagent_app.sandbox.service import Sandbox
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The most characters of stdout and of stderr that a tool returns.
MAX_OUTPUT_CHARS = 3_000
_RUN_MODE = 0o640


class OneOffError(RuntimeError):
    """A one-off run could not start. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _tail(data: bytes, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = data.decode("utf-8", "replace")
    return text if len(text) <= limit else text[-limit:]


def _note_values(limits: EffectiveLimits, config: WorkerConfig) -> NoteValues:
    """The values of the limit notes of a one-off worker (TASK-190).

    The worker is one process: its address space limit is
    ``sandbox.run_memory_mb``, and its thread limit ``worker.processes``.
    """
    return NoteValues(
        processes=config.processes,
        memory_mb=config.memory_mb,
        run_memory_mb=config.memory_mb,
        cpu_seconds=limits.cpu_seconds,
        wall_seconds=limits.wall_seconds,
        output_kb=config.output_bytes // 1024,
        file_bytes=min(FILE_LIMIT, max(config.quota_bytes, 0)),
        memory_setting="sandbox.run_memory_mb",
        processes_setting="worker.processes",
    )


def _add_limit_note(data: dict[str, Any], values: NoteValues) -> None:
    """Add the note of the limit that stopped the worker, if any."""
    note = worker_limit_note(data.get("limit"), values)
    if note is not None:
        data.setdefault("notes", []).append(note)


@dataclass(frozen=True, slots=True)
class OneOffParts:
    """The parts of the app that one-off runs use.

    - ``sandbox``: the sandbox service, or ``None`` before it starts.
    - ``repos``: the repository service.
    - ``build``: the current environment build of an agent, or ``None``.
    - ``ensure_build``: builds a missing environment and returns the new
      build, or ``None`` (TASK-178).
    - ``settings_limits``: the sandbox limits of the settings.
    - ``quota``: the quota and the most entries of the tree of a definition.
    - ``specs``: the output specs of an agent, for the result check.
    - ``min_free_disk_bytes``: the disk guard of the worker.
    """

    db: Database
    sandbox: Callable[[], Sandbox | None]
    repos: Callable[[], RepoService | None]
    build: Callable[[str], Path | None]
    settings_limits: Callable[[], Mapping[str, Any]]
    quota: Callable[[AgentDefinition], tuple[int, int]]
    specs: Callable[[str], Awaitable[Mapping[str, OutputSpec]]] | None = None
    min_free_disk_bytes: Callable[[], int] = lambda: 0
    interpreter: str = SANDBOX_PYTHON
    ensure_build: Callable[[str], Awaitable[Path | None]] | None = None


@dataclass(slots=True)
class _Folders:
    root: Path
    repo: Path
    run: RunTree


class OneOffRunner:
    """Runs one invocation on a new one-off worker."""

    def __init__(self, parts: OneOffParts) -> None:
        self.parts = parts

    def _sandbox(self) -> Sandbox:
        sandbox = self.parts.sandbox()
        if sandbox is None:
            raise OneOffError("unavailable", "the sandbox is not running")
        try:
            sandbox.require_available()
        except SandboxUnavailableError as err:
            raise OneOffError("unavailable", str(err)) from err
        return sandbox

    def runs_left(self, agent: Agent, turn_id: str) -> int:
        """The sandbox runs that the turn ``turn_id`` can still make."""
        sandbox = self.parts.sandbox()
        if sandbox is None:
            return 0
        limits = effective_limits(agent.definition, self.parts.settings_limits())
        return max(0, limits.runs_per_turn - sandbox.runs_in(turn_id))

    async def run(  # noqa: PLR0913 - keyword-only options
        self,
        agent: Agent,
        *,
        turn_id: str,
        invocation_id: str,
        invocation: dict[str, Any],
        calls: CodeCalls,
        kind: InvocationKind,
        result_schema: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run ``invocation`` once. Return the outcome for the caller. Raise
        ``OneOffError`` when the run cannot start."""
        sandbox = self._sandbox()
        repos = self.parts.repos()
        if repos is None:
            raise OneOffError("unavailable", "the repository service is not running")
        build = self.parts.build(agent.id)
        if build is None and self.parts.ensure_build is not None:
            build = await self.parts.ensure_build(agent.id)
        if build is None:
            raise OneOffError(
                "environment_missing",
                "the Python environment of the agent is not built yet",
            )
        definition = agent.definition
        limits = effective_limits(definition, self.parts.settings_limits())
        if sandbox.runs_in(turn_id) >= limits.runs_per_turn:
            raise OneOffError(
                "sandbox_run_limit",
                f"this turn has used its {limits.runs_per_turn} sandbox runs",
            )
        # Count at once, with no await after the check.
        sandbox.count_run(turn_id)
        uid = await sandbox.uid_of(uid_key_of_test_runs(agent.id))
        root_mode = sandbox.runtime.as_root
        folders = await self._folders(sandbox, repos, agent, uid if root_mode else None)
        try:
            last = await self.parts.db.run(lambda c: get_last_valid(c, agent.id))
            run_decl = await asyncio.to_thread(entry_of, folders.run, last)
            invocation["commit"] = {
                "sha": folders.run.commit,
                "dirty": folders.run.dirty,
            }
            quota, entries = self.parts.quota(definition)
            own = worker_limits_of(agent.id)
            config = WorkerConfig(
                agent_id=agent.id,
                uid=uid,
                tree=folders.repo,
                run_tree=folders.run,
                build=build,
                wall_seconds=float(limits.wall_seconds),
                cpu_seconds=float(limits.cpu_seconds),
                memory_mb=limits.run_memory_mb,
                processes=own.processes,
                idle_cpu_seconds=float(own.idle_cpu_seconds),
                output_bytes=own.output_kb * 1024,
                # The copy and the new files of the code share the quota.
                quota_bytes=2 * quota,
                max_entries=2 * entries,
                min_free_disk_bytes=self.parts.min_free_disk_bytes(),
                idle_seconds=float(limits.wall_seconds) + 60.0,
                life_seconds=86_400.0,
                life_invocations=1,
                entry=run_decl.entry,
                invocation=run_decl.invocation,
                one_off=True,
                interpreter=self.parts.interpreter,
                memory_guard=sandbox.memory_guard,
            )
            # The one-off workers of one agent share the outer UID of its
            # test runs, so they take turns (TASK-187). A run waits at most
            # its wall time for the turn.
            try:
                async with sandbox.uid_lock(
                    uid_key_of_test_runs(agent.id), limits.wall_seconds
                ) as waited:
                    data = await self._invoke(
                        agent,
                        sandbox,
                        config,
                        invocation_id,
                        invocation,
                        calls,
                        kind,
                        result_schema,
                        folders,
                    )
            except SandboxBusyError as err:
                raise OneOffError(err.code, err.message) from err
            _add_limit_note(data, _note_values(limits, config))
            if waited > WAIT_NOTE_SECONDS:
                data.setdefault("notes", []).append(wait_note(waited))
            return data
        finally:
            await asyncio.shield(self._remove(sandbox, folders))

    async def _invoke(  # noqa: PLR0913, PLR0917 - one argument for each part of the run
        self,
        agent: Agent,
        sandbox: Sandbox,
        config: WorkerConfig,
        invocation_id: str,
        invocation: dict[str, Any],
        calls: CodeCalls,
        kind: InvocationKind,
        result_schema: Mapping[str, Any] | None,
        folders: _Folders,
    ) -> dict[str, Any]:
        worker = Worker(sandbox.runtime, config)
        notes: list[str] = []
        if folders.run.refused:
            shown = ", ".join(f"{p} ({r})" for p, r in folders.run.refused[:20])
            notes.append(f"the run tree left out these files: {shown}")
        try:
            try:
                await worker.start()
            except WorkerStartError as err:
                data: dict[str, Any] = {
                    "status": "start_failed",
                    "kind": err.kind,
                    "limit": err.limit,
                    "error": str(err)[:2000],
                    "stderr": _tail(err.stderr),
                }
                if err.frame is not None:
                    data["traceback"] = err.frame.traceback[-MAX_OUTPUT_CHARS:]
                return data | {"notes": notes}
            out = await worker.invoke(invocation_id, invocation, calls)
        finally:
            await asyncio.shield(worker.stop("stopped"))
        data = {
            "wall_ms": round(out.wall_ms, 1),
            "cpu_ms": None if out.cpu_ms is None else round(out.cpu_ms, 1),
            "stdout": _tail(out.stdout),
            "stderr": _tail(out.stderr),
            "output_cut": out.output_cut
            or len(out.stdout) > MAX_OUTPUT_CHARS
            or len(out.stderr) > MAX_OUTPUT_CHARS,
            "notes": notes,
        }
        frame = out.frame
        if frame is None:
            return data | {"status": "failed", "limit": out.limit}
        if isinstance(frame, ErrorFrame):
            return data | {
                "status": "failed",
                "exception": f"{frame.exc_type}: {frame.message}"[:2000],
                "traceback": frame.traceback[-MAX_OUTPUT_CHARS:],
            }
        specs = await self.parts.specs(agent.id) if self.parts.specs else {}
        definition = agent.definition
        checked = await check_result_async(
            ReturnedValue(
                frame.value, frame.value_type, frame.unserialisable, frame.size
            ),
            specs=specs,
            kind=kind,
            request_schema=result_schema,
            result_type=definition.result.type,
            schema=definition.result.schema_,
        )
        if checked.result is None:
            return data | {
                "status": "invalid",
                "validation_errors": [e.to_data() for e in checked.errors][:20],
            }
        result = checked.result
        return data | {"status": "ok", "result": result.model_dump(mode="json")}

    async def _folders(
        self, sandbox: Sandbox, repos: RepoService, agent: Agent, group: int | None
    ) -> _Folders:
        """The scratch folder with the copy of the tree and the run tree."""
        definition = agent.definition
        quota, entries = self.parts.quota(definition)
        approved = await repos.approved_files(agent)
        # The accepted bytes of the guarded paths (TASK-109): the copy runs
        # outside the repository lock, so it must not read them from the
        # tree.
        try:
            accepted = await repos.accepted_view(agent.id)
        except AcceptedUnavailableError as err:
            raise OneOffError("guard", str(err)) from err
        paths = repos.paths(agent.id)
        names: list[bytes] = []
        head: str | None = None
        dirty = False
        if paths.git_dir.exists():
            async with repos.lock(agent.id):
                git = repos.git(agent.id)
                out = await git.run(
                    "ls-files", "-z", "--cached", "--others", "--exclude-standard"
                )
                head = await git.head()
                dirty = await git.dirty()
            names = [n for n in out.split(b"\0") if n]
        if accepted is not None:
            names += accepted.names(lambda _p: True)
        root = sandbox.scratch_root / f"{agent.id}-o-{secrets.token_hex(8)}"

        def make() -> _Folders:
            sandbox.scratch_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            root.mkdir(mode=0o711)
            repo = root / "repo"
            repo.mkdir(mode=0o700)
            copy_tree_for_test(
                paths.tree,
                names,
                approved,
                repo,
                max_bytes=quota,
                max_files=entries,
                accepted=accepted,
            )
            run = copy_tree(
                paths.tree,
                [n for n in names if n == b"agent.toml" or n.startswith(b"src/")],
                approved,
                root / "run",
                group=group,
                commit=head,
                dirty=dirty,
                accepted=accepted,
            )
            if group is not None:
                # bwrap runs as the test UID and must reach both folders.
                allow_search(root, sandbox.scratch_root.parent)
                give_to(repo, group)
            return _Folders(root, repo, run)

        try:
            return await asyncio.to_thread(make)
        except BaseException:
            # A failed copy (for example ENOSPC, or an OSError on an entry of
            # the tree) must not leave the folder below scratch_root.
            await asyncio.shield(self._remove_root(sandbox, root))
            raise

    @staticmethod
    async def _remove_root(sandbox: Sandbox, root: Path) -> None:
        if not await asyncio.to_thread(root.exists):
            return
        try:
            await sandbox.remove_scratch(root)
        except Exception:
            _LOG.warning("cannot remove the one-off folder %s", root)

    @classmethod
    async def _remove(cls, sandbox: Sandbox, folders: _Folders) -> None:
        await cls._remove_root(sandbox, folders.root)
