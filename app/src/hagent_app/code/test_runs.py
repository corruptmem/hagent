"""Test runs of code agents (design-code-first 9.5).

A **test run** is a one-off sandbox process on the working tree of a code
agent, in the mode ``test``. The ``run_command`` tool of the conversation
(``pytest``, ``python``, ``rg``) uses it, and ``code.test_invoke``
(TASK-66.8.4) uses the same runner. A test run never touches the live
worker:

- It is a new process with the launch chain of a one-off run (nice 19 and
  SCHED_IDLE), not the worker. It can start child processes.
- A command of a turn (``run_command``, TASK-87) runs **in place**: the
  sandbox mounts the working tree read-write at ``/repo``, as the worker
  sandbox does (``Sandbox.run_in_tree``). So a formatter, a code generator
  or a script that writes results changes the tree. The brain folder
  ``.hagent/`` gets a read-only bind over ``/repo/.hagent``: only the app
  writes it. The diff check of the guarded paths (TASK-109,
  ``code/guard_service.py``) runs after each command, and the app writes
  the accepted bytes back over a rejected change. The run tree and the live
  worker change only at the next reload point.
- The command runs as the outer UID of the worker, which owns the tree
  (operator decision 2026-12-01). RLIMIT_NPROC counts each task of that UID,
  also the threads of a live worker, so the process limit of the command is
  its own limit plus the tasks of the UID at the start. The PID namespace
  ends each process of the command when the command ends or times out.
- The result names the changed files. The tree stays untrusted: the app
  reads it with the rules of design-code-first 5.4.
- The caches of Python, pytest, ruff and mypy go to the private ``/tmp`` of
  the run (``CACHE_ENV``), so they use none of the tree quota that the
  live worker shares.
- ``code.test_invoke`` (``code/oneoff.py``) still runs on a **copy** of the
  tree (``copy_tree_for_test``), as the outer UID ``<agent ID>/test``
  (``uid_key_of_test_runs``): its writes stay in the copy.
- The run of a command of a turn gets a channel to the app: it inherits
  a control socket (``code/cli_channel.py``, TASK-84). The ``hagent``
  program and the client library call the tools through it, with the rules
  of a call from code: scope check, audit row, dry-run writes
  unless the process asks for ``live``, and shadow stays shadow. A run
  without it has no channel: a call of the client library fails with
  ``no_channel``. ``HAGENT_MODE`` is ``test``.
- The stdout and the stderr of a command with a channel hold text of HA,
  of the logs and of model replies. So ``command`` puts each one in a
  ``hagent_data`` frame for the model (``frame_streams``). The notes of
  the app go after the frames.
- A raw command (``raw=True``) gives the stdout and the stderr as the
  command wrote them, with no frame and no note. A harness tool that reads
  the output, for example ``smart_search`` with ``rg``, needs this: the
  harness reads the exit status of ``rg`` from the last line of the
  stderr (TASK-206). Only ``Shell`` shows a command to the model.
- A raw command has the output limit ``RAW_OUTPUT_KB`` (1 MiB on each
  stream), not ``output_kb`` of the definition (64 KiB by default). The
  file listing of ``smart_search`` is one ``rg --files`` run. Paths in
  real trees have 30 to 70 bytes on average, so a tree at the default
  entry limit (10,000) gives up to about 0.7 MiB. The model never sees
  this output. A raw run that stops at a limit other than the wall time
  raises ``WorkspaceError`` with the name of the limit, so the harness
  fails the call and never reads cut output as a full listing.
- ``hagent`` in ``BIN_DIR`` runs ``python -m hagent``: the scripts of
  ``/env/bin`` do not work in the sandbox.
- ``/env`` is the current environment build, read-only. ``python`` and
  ``python3`` are the Python of the sandbox, with ``/repo/src`` and the
  site packages of ``/env`` on ``PYTHONPATH``. So ``python -m pytest``
  imports the code of the tree and the libraries of the environment.
- The limits are the sandbox limits of the definition. The wall time of a
  run is at most the wall time of the definition. Each run counts toward
  ``runs_per_turn`` of the turn.
- The thread pools of common libraries are small (``THREAD_ENV`` of the
  launcher), and ``rg`` uses 2 threads (``RG_CONFIG``, TASK-187). A
  variable of the call or of the command wins, and ``rg -j N`` wins over
  the config file.
- A command reserves the full process allowance of the live worker
  (``worker_tasks``), and the commands of one agent take turns
  (``Sandbox.uid_lock``). A command waits at most its wall time for its
  turn, then fails with ``sandbox_busy``. A run that hit a limit gets a note that names
  the limit (``sandbox/notes.py``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import math
import os
import shlex
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.framing import register_tag, wrap
from pydantic_ai.workspaces import (
    CommandResult,
    WorkspaceError,
    WorkspaceTimeoutError,
)

from hagent_app.code.cli_channel import CHANNEL_ENV, open_channel
from hagent_app.code.runtree import MAX_FILES, allow_group_search, allow_search
from hagent_app.code.worker import worker_tasks
from hagent_app.repos.accepted import AcceptedView, read_accepted
from hagent_app.repos.brain import BRAIN_DIR, BrainError, is_brain_path
from hagent_app.repos.render import PROTECTED_PATHS
from hagent_app.repos.tree import Refusal
from hagent_app.sandbox.launcher import (
    ENV_MOUNT,
    REPO_MOUNT,
    SANDBOX_PATH,
    SANDBOX_PYTHON,
    WORKER_ENV,
)
from hagent_app.sandbox.notes import NOTED_LIMITS
from hagent_app.sandbox.service import SandboxBusyError, SandboxUnavailableError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.code.cli_channel import CallHandler
    from hagent_app.repos.service import RepoService
    from hagent_app.sandbox.service import EffectiveLimits, Sandbox

# The ``sandbox_uids`` key suffix of the outer UID of test runs.
TEST_UID_SUFFIX = "/test"
# The mode of the code of a test run (design-code-first 9.1 and 16).
TEST_MODE = "test"
# The most bytes of one file in the copy.
MAX_FILE_BYTES = 4 * 1024 * 1024
# The folder of the ``python`` links in the private /tmp of the run.
BIN_DIR = "/tmp/hagent-bin"  # noqa: S108 - a private tmpfs inside the sandbox
ENV_SITE = f"{ENV_MOUNT}/lib/python3.14/site-packages"
# The ripgrep config of a test run (TASK-187). ripgrep has no variable for
# its thread count and starts one thread for each CPU of the host. The
# prelude writes this file. Without the file, rg still runs, but it writes
# a warning to stderr in each run. So only test runs, which write the file,
# set ``RIPGREP_CONFIG_PATH``.
RG_CONFIG = f"{BIN_DIR}/ripgreprc"
RG_THREADS = 2
# The most changed paths that a note names.
MAX_NOTED = 20

# The output limit of a raw command, on each stream (KiB). See the module
# docstring for the size.
RAW_OUTPUT_KB = 1024
# The data frame of the output of a command (the same tag as in
# ``code/conversation.py``; a second registration returns the same tag).
DATA = register_tag("hagent_data")
# The most characters of the framed stdout and stderr of one command, with
# the notes of the app. The ``run_command`` tool keeps the last
# ``MAX_OUTPUT_CHARS`` (7 000) characters of its output (``code/repo_tools.py``),
# so the frames stay under that limit with room for the labels and the exit
# code: the tool never cuts the start of a frame.
MAX_FRAMED_CHARS = 6_300
# The least characters that the frames keep when the notes are long.
MIN_FRAMED_CHARS = 1_000
_DIR_MODE = 0o700
_FILE_MODE = 0o600
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


# The cache folders of the tools of a command, in the private /tmp of the
# run (TASK-87). A command runs in place, so a cache in the tree would use
# up the tree quota and the entry limit, which the live worker shares, and
# fill the list of changed files.
CACHE_DIR = "/tmp/hagent-cache"  # noqa: S108 - a private tmpfs inside the sandbox
CACHE_ENV: dict[str, str] = {
    "PYTHONPYCACHEPREFIX": f"{CACHE_DIR}/pycache",
    "RUFF_CACHE_DIR": f"{CACHE_DIR}/ruff",
    "MYPY_CACHE_DIR": f"{CACHE_DIR}/mypy",
    "PYTEST_ADDOPTS": f"-o cache_dir={CACHE_DIR}/pytest",
}


def uid_key_of_test_runs(agent_id: str) -> str:
    """The ``sandbox_uids`` key of the outer UID of the test runs of an
    agent. It is not the key of the worker (the agent ID)."""
    return f"{agent_id}{TEST_UID_SUFFIX}"


def env_of_test_runs(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The variables of the code of a test run."""
    env = dict(WORKER_ENV)
    env |= {
        "HAGENT_MODE": TEST_MODE,
        "PATH": f"{BIN_DIR}:{SANDBOX_PATH}",
        "PYTHONPATH": f"{REPO_MOUNT}/src:{ENV_SITE}",
    }
    for name, value in (extra or {}).items():
        # The variables of the app win: a caller cannot move the paths.
        env.setdefault(name, value)
    for name, value in CACHE_ENV.items():
        # A default: a command can set its own cache folder.
        env.setdefault(name, value)
    # A default: an empty value turns the config file off.
    env.setdefault("RIPGREP_CONFIG_PATH", RG_CONFIG)
    return env


# The ``hagent`` program in ``BIN_DIR``. An environment with an older client
# library has no ``hagent.__main__``: the program then says so.
HAGENT_SCRIPT = f"""#!/bin/sh
if [ ! -f {ENV_SITE}/hagent/__main__.py ]; then
  echo 'hagent: the client library of this environment has no hagent CLI;' \\
    'the app updates it at its next start' >&2
  exit 127
fi
exec python -m hagent "$@"
"""


def script_of_test_run(command: str, interpreter: str) -> str:
    """The bash code of one test run: the ``python`` links and the
    ``hagent`` program, then the command, from ``/repo``."""
    python = shlex.quote(interpreter)
    hagent = shlex.quote(HAGENT_SCRIPT)
    return (
        f"mkdir -p {BIN_DIR} && ln -sf {python} {BIN_DIR}/python "
        f"&& ln -sf {python} {BIN_DIR}/python3 "
        f"&& printf '%s' {hagent} > {BIN_DIR}/hagent "
        f"&& chmod 755 {BIN_DIR}/hagent "
        f"&& printf -- '--threads={RG_THREADS}\\n' > {RG_CONFIG} || exit 125\n"
        f"cd {REPO_MOUNT} || exit 125\n"
        f"{command}\n"
    )


@dataclass(slots=True)
class TreeCopy:
    """What the copy of a test run holds: the count and the bytes of the
    copied files, and each file that the copy left out, with the reason."""

    files: int = 0
    bytes: int = 0
    refused: list[tuple[str, str]] = dataclasses.field(default_factory=list)


def _path_of(raw: bytes) -> str | None:
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    parts = path.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        return None
    return path


def _write_new(root: Path, path: str, data: bytes) -> None:
    """Write a new file below ``root``. The scratch folder is new and
    belongs to the app, so plain paths are safe here."""
    target = root
    for part in path.split("/")[:-1]:
        target = target / part
        if not target.is_dir():
            target.mkdir(mode=_DIR_MODE)
    fd = os.open(root / path, _NEW, _FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def copy_tree_for_test(  # noqa: PLR0913 - one argument for each part of the copy
    tree: Path,
    names: list[bytes],
    approved: Mapping[str, bytes],
    folder: Path,
    *,
    max_bytes: int,
    max_files: int = MAX_FILES,
    accepted: AcceptedView | None = None,
) -> TreeCopy:
    """Copy the files ``names`` of ``tree`` into the new folder ``folder``.

    It runs in a worker thread. The protected files get the approved
    content, and each guarded path its accepted bytes (``accepted``,
    TASK-109). A refused file stays out (design-code-first 5.4).
    """
    result = TreeCopy()
    protected = set(PROTECTED_PATHS)
    for raw in sorted(set(names)):
        path = _path_of(raw)
        if path is None:
            result.refused.append((raw.decode("utf-8", "replace")[:200], "path"))
            continue
        if path in protected or path.split("/", 1)[0] == "env":
            continue
        if is_brain_path(path):
            # The history stays out of the copy (TASK-66.18): it would use
            # up the size and file limits of the copy before src/.
            continue
        if result.files >= max_files:
            result.refused.append((path, "too_many_files"))
            continue
        data = read_accepted(tree, path, MAX_FILE_BYTES, accepted)
        if isinstance(data, Refusal):
            # A tracked file that the tree no longer has is a deletion.
            if data.reason != "missing":
                result.refused.append((path, data.reason))
            continue
        if result.bytes + len(data) > max_bytes:
            result.refused.append((path, "total_size"))
            continue
        _write_new(folder, path, data)
        result.files += 1
        result.bytes += len(data)
    for path, data in approved.items():
        _write_new(folder, path, data)
    return result


def _frame_one(text: str, source: str, limit: int) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return wrap(DATA, text, source=source)
    tail = text[-limit:] if limit > 0 else ""
    return (
        f"[hagent] the {source} was cut: the last {len(tail)} characters follow\n"
        + wrap(DATA, tail, source=source)
    )


def frame_streams(stdout: str, stderr: str, budget: int) -> tuple[str, str]:
    """The stdout and the stderr of a command, each in a ``hagent_data``
    frame, with at most ``budget`` characters in all. Each stream keeps its
    end. The stderr keeps at least a third of the budget when both are
    long. ``wrap`` escapes each tag in a body, so a body can grow: the cut
    is made again on the framed length."""
    if len(stdout) + len(stderr) <= budget:
        out_limit, err_limit = len(stdout), len(stderr)
    else:
        err_limit = min(len(stderr), max(budget // 3, budget - len(stdout)))
        out_limit = budget - err_limit
    out = _frame_one(stdout, "stdout", out_limit)
    err = _frame_one(stderr, "stderr", err_limit)
    for _ in range(8):
        size = len(out) + len(err)
        if size <= budget:
            break
        scale = budget / size
        out_limit = max(0, int(out_limit * scale) - 100)
        err_limit = max(0, int(err_limit * scale) - 100)
        out = _frame_one(stdout, "stdout", out_limit)
        err = _frame_one(stderr, "stderr", err_limit)
    return out, err


def _notes(data: Mapping[str, Any]) -> list[str]:
    notes = [str(n) for n in data.get("notes") or []]
    found = data.get("changed") or {}
    changed = [
        f"{key} {item.get('path')}"
        for key in ("created", "modified", "deleted")
        for item in found.get(key) or []
        if isinstance(item, Mapping) and item.get("kind") != "dir"
    ]
    if changed:
        shown = ", ".join(changed[:MAX_NOTED])
        extra = len(changed) - MAX_NOTED
        more = f" and {extra} more" if extra > 0 else ""
        notes.append(
            "the command ran in the working tree. These files changed during "
            f"the command: {shown}{more}. The live code changes only at the "
            "next reload point."
        )
    limit = data.get("limit")
    if limit and limit not in NOTED_LIMITS:
        # The sandbox notes name the other limits with their values.
        notes.append(f"the run stopped at the limit {limit}")
    if limit in {"workspace_quota", "workspace_entries"}:
        notes.append(
            "the live worker shares the limits of the tree, so it stops at "
            "its next check of the tree, and no new worker starts until you "
            "remove files with remove_path"
        )
    return notes


def raw_limit_error(limit: str, notes: Sequence[object]) -> WorkspaceError:
    """The error of a raw run that stopped at ``limit``. Its output can be
    cut, so the caller must not read it. The message names the limit. For
    ``output``, it tells the model to search a smaller folder. For another
    limit, it holds the sandbox note of the limit, if there is one."""
    msg = f"the command stopped at the sandbox limit {limit}"
    if limit == "output":
        return WorkspaceError(
            f"{msg}: its output passed {RAW_OUTPUT_KB} KiB. The file list of "
            "the search is too large. Set `directory` to a smaller folder."
        )
    note = next((str(n) for n in notes if str(n).startswith(f"limit {limit}:")), None)
    return WorkspaceError(msg if note is None else f"{msg} ({note})")


@dataclass(frozen=True, slots=True)
class TestRunParts:
    """The parts of the app that test runs use.

    - ``sandbox``: the sandbox service, or ``None`` before it starts.
    - ``repos``: the repository service.
    - ``build``: the current environment build of an agent, or ``None``.
    - ``ensure_build``: builds a missing environment and returns the new
      build, or ``None`` (TASK-178).
    - ``limits_for``: the sandbox limits of a definition.
    - ``quota``: the quota and the most entries of the tree of a definition.
    - ``interpreter``: the Python of the sandbox root.
    """

    # Not a test class of pytest.
    __test__ = False

    sandbox: Callable[[], Sandbox | None]
    repos: Callable[[], RepoService | None]
    build: Callable[[str], Path | None]
    limits_for: Callable[[AgentDefinition], EffectiveLimits]
    quota: Callable[[AgentDefinition], tuple[int, int]]
    interpreter: str = SANDBOX_PYTHON
    ensure_build: Callable[[str], Awaitable[Path | None]] | None = None


class TestRunError(RuntimeError):
    """A test run could not start. ``code`` is stable."""

    __test__ = False

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TestRunner:
    """Runs commands of code agents in new sandbox processes (test mode)."""

    __test__ = False

    def __init__(self, parts: TestRunParts) -> None:
        self.parts = parts

    def _sandbox(self) -> Sandbox:
        sandbox = self.parts.sandbox()
        if sandbox is None:
            raise TestRunError("unavailable", "the sandbox is not running")
        try:
            sandbox.require_available()
        except SandboxUnavailableError as err:
            raise TestRunError("unavailable", str(err)) from err
        return sandbox

    def runs_left(self, agent: Agent, invocation_id: str | None) -> int:
        """The test runs that the turn ``invocation_id`` can still make."""
        sandbox = self.parts.sandbox()
        if sandbox is None:
            return 0
        limits = self.parts.limits_for(agent.definition)
        return max(0, limits.runs_per_turn - sandbox.runs_in(invocation_id))

    async def run(  # noqa: PLR0913 - keyword-only options
        self,
        agent: Agent,
        command: str,
        *,
        invocation_id: str | None,
        timeout: float | None = None,  # noqa: ASYNC109 - a wall time, not a wait
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        channel: CallHandler | None = None,
        output_kb: int | None = None,
    ) -> dict[str, Any]:
        """Run the bash code ``command`` in a new sandbox process in place on
        the working tree. Return the sandbox result with the notes. Raise
        ``TestRunError``.

        With ``channel``, the run inherits the control socket of a channel
        whose calls go to ``channel`` (``code/cli_channel.py``). With
        ``output_kb``, the run has this output limit, not the limit of the
        definition."""
        sandbox = self._sandbox()
        repos = self.parts.repos()
        if repos is None:
            raise TestRunError("unavailable", "the repository service is not running")
        build = self.parts.build(agent.id)
        if build is None and self.parts.ensure_build is not None:
            build = await self.parts.ensure_build(agent.id)
        if build is None:
            raise TestRunError(
                "environment_missing",
                "the Python environment of the agent is not built yet",
            )
        definition = agent.definition
        limits = self.parts.limits_for(definition)
        if sandbox.runs_in(invocation_id) >= limits.runs_per_turn:
            raise TestRunError(
                "sandbox_run_limit",
                f"this turn has used its {limits.runs_per_turn} sandbox runs",
            )
        # Count at once, with no await after the check: the calls of one
        # model response run at the same time.
        sandbox.count_run(invocation_id)
        if timeout is not None:
            wall = max(1, min(limits.wall_seconds, math.ceil(timeout)))
            limits = dataclasses.replace(limits, wall_seconds=wall)
        if output_kb is not None:
            limits = dataclasses.replace(limits, output_kb=output_kb)
        quota, entries = self.parts.quota(definition)
        tree = await self._prepare_tree(repos, agent)

        async def launch(
            fds: tuple[int, ...], extra: Mapping[str, str]
        ) -> dict[str, Any]:
            return await sandbox.run_in_tree(
                agent.id,
                tree,
                limits,
                script_of_test_run(command, self.parts.interpreter),
                quota_bytes=quota,
                max_entries=entries,
                app_folders=(BRAIN_DIR,),
                stdin=stdin,
                ro_binds=((build, ENV_MOUNT),),
                workspace_mount=REPO_MOUNT,
                extra_env=env_of_test_runs(extra),
                inherit_fds=fds,
                reserve_tasks=worker_tasks(definition.worker.processes),
            )

        try:
            if channel is None:
                data = await launch((), env or {})
            else:
                async with open_channel(channel) as fd:
                    # The variable of the app wins over a variable of the model.
                    extra = {**(env or {}), CHANNEL_ENV: str(fd)}
                    data = await launch((fd,), extra)
        except SandboxBusyError as err:
            raise TestRunError(err.code, err.message) from err
        data["notes"] = _notes(data)
        data["mode"] = TEST_MODE
        return data

    async def _prepare_tree(self, repos: RepoService, agent: Agent) -> Path:
        """The working tree of ``agent``, ready for a command: the brain
        folder is a real folder of the app (it gets a read-only bind), and
        as root the outer UID of the worker can reach the tree, as at a
        worker start (``code/runtime.py``). Raise ``TestRunError``."""
        paths = repos.paths(agent.id)
        tree = paths.tree
        owner = await repos.owner_of(agent.id)
        try:
            if not await asyncio.to_thread(tree.is_dir):
                msg = "the working tree of the agent does not exist yet"
                raise TestRunError("repository", msg)
            await repos.ensure_brain(agent.id)
            if owner is not None:

                def reach() -> None:
                    allow_search(repos.root)
                    allow_group_search(paths.base, owner)

                await asyncio.to_thread(reach)
        except (OSError, BrainError) as err:
            msg = f"the working tree is not ready for a command: {err}"
            raise TestRunError("repository", msg) from err
        return tree

    async def command(  # noqa: PLR0913 - keyword-only options
        self,
        agent: Agent,
        command: str,
        *,
        invocation_id: str | None,
        timeout: float | None = None,  # noqa: ASYNC109 - a wall time, not a wait
        env: Mapping[str, str] | None = None,
        channel: CallHandler | None = None,
        raw: bool = False,
    ) -> CommandResult:
        """Run ``command`` for the ``Shell`` tool. A run past its wall time
        raises ``WorkspaceTimeoutError``. The notes go after the error
        output. With ``channel``, the stdout and the stderr are in
        ``hagent_data`` frames (``frame_streams``). With ``raw``, the
        stdout and the stderr are as the command wrote them: no frame and
        no note, for a harness tool that reads the output. A raw run has
        the output limit ``RAW_OUTPUT_KB``. A raw run that stops at another
        limit raises ``WorkspaceError`` (``raw_limit_error``)."""
        data = await self.run(
            agent,
            command,
            invocation_id=invocation_id,
            timeout=timeout,
            env=env,
            channel=channel,
            output_kb=RAW_OUTPUT_KB if raw else None,
        )
        stdout = str(data.get("stdout", ""))
        stderr = str(data.get("stderr", ""))
        if raw:
            limit = data.get("limit")
            if limit == "wall_time":
                msg = "the command passed its wall time"
                raise WorkspaceTimeoutError(msg, stdout=stdout, stderr=stderr)
            if limit:
                raise raw_limit_error(str(limit), data.get("notes") or [])
            return CommandResult(
                exit_code=int(data.get("exit_code", 1)), stdout=stdout, stderr=stderr
            )
        notes = data.get("notes") or []
        tail = "\n".join(f"[hagent] {n}" for n in notes)
        if channel is not None:
            if len(tail) > MAX_FRAMED_CHARS - MIN_FRAMED_CHARS:
                tail = tail[: MAX_FRAMED_CHARS - MIN_FRAMED_CHARS] + " [cut]"
            budget = max(MIN_FRAMED_CHARS, MAX_FRAMED_CHARS - len(tail))
            stdout, stderr = frame_streams(stdout, stderr, budget)
        if notes:
            stderr = f"{stderr.rstrip()}\n{tail}" if stderr.strip() else tail
        if data.get("limit") == "wall_time":
            msg = "the command passed its wall time"
            raise WorkspaceTimeoutError(msg, stdout=stdout, stderr=stderr)
        return CommandResult(
            exit_code=int(data.get("exit_code", 1)), stdout=stdout, stderr=stderr
        )
