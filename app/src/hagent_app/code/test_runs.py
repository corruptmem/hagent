"""Test runs of code agents (design-code-first 9.5).

A **test run** is a one-off sandbox process on the working tree of a code
agent, in the mode ``test``. The ``run_command`` tool of the conversation
(``pytest``, ``python``, ``rg``) uses it, and ``code.test_invoke``
(TASK-66.8.4) uses the same runner. A test run never touches the live
worker:

- It is a new process with the launch chain of a one-off run (nice 19 and
  SCHED_IDLE), not the worker. It can start child processes.
- It runs as an outer UID of its own: the ``sandbox_uids`` key
  ``<agent ID>/test`` (``uid_key_of_test_runs``). RLIMIT_NPROC counts every task of
  a UID, so the tasks of a test run never count toward the process limit of
  the worker.
- The tree files belong to the outer UID of the worker, with mode 0600. A
  process on another UID cannot read them. So the run works on a **copy**:
  a new scratch folder with the tracked and the untracked, not ignored,
  files of the tree (``git ls-files``, as the reload copy lists them). The
  copy reads with the rules of design-code-first 5.4 in any mode. The
  protected files in the copy hold the approved content, not the content
  of the tree. The copy holds at most the tree quota, and each file at most
  ``MAX_FILE_BYTES``. The sandbox mounts it at ``/repo``.
- The writes of the command stay in the copy, and the copy goes away after
  the run. The result names the changed files. The file tools change the
  tree.
- The run of a command of a turn gets a channel to the app: it inherits
  a control socket (``code/cli_channel.py``, TASK-84). The ``hagent``
  program and the client library call the tools through it, with the rules
  of a call from code: scope check, audit row, no approval, dry-run writes
  unless the process asks for ``live``, and shadow stays shadow. A run
  without it has no channel: a call of the client library fails with
  ``no_channel``. ``HAGENT_MODE`` is ``test``.
- The stdout and the stderr of a command with a channel hold text of HA,
  of the logs and of model replies. So ``command`` puts each one in a
  ``hagent_data`` frame for the model (``frame_streams``). The notes of
  the app go after the frames.
- ``hagent`` in ``BIN_DIR`` runs ``python -m hagent``: the scripts of
  ``/env/bin`` do not work in the sandbox.
- ``/env`` is the current environment build, read-only. ``python`` and
  ``python3`` are the Python of the sandbox, with ``/repo/src`` and the
  site packages of ``/env`` on ``PYTHONPATH``. So ``python -m pytest``
  imports the code of the tree and the libraries of the environment.
- The limits are the sandbox limits of the definition. The wall time of a
  run is at most the wall time of the definition. Each run counts toward
  ``runs_per_turn`` of the turn.
"""

from __future__ import annotations

import dataclasses
import math
import os
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.framing import register_tag, wrap
from pydantic_ai.workspaces import CommandResult, WorkspaceTimeoutError

from hagent_app.code.cli_channel import CHANNEL_ENV, open_channel
from hagent_app.code.runtree import MAX_FILES
from hagent_app.repos.accepted import AcceptedView, read_accepted
from hagent_app.repos.brain import is_brain_path
from hagent_app.repos.render import PROTECTED_PATHS
from hagent_app.repos.tree import Refusal
from hagent_app.sandbox.launcher import (
    ENV_MOUNT,
    REPO_MOUNT,
    SANDBOX_PATH,
    SANDBOX_PYTHON,
    WORKER_ENV,
)
from hagent_app.sandbox.service import SandboxUnavailableError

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
# The most changed paths that a note names.
MAX_NOTED = 20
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
    return env


# The ``hagent`` program in ``BIN_DIR``. An environment with an older client
# library has no ``hagent.__main__``: the program then says so.
HAGENT_SCRIPT = f"""#!/bin/sh
if [ ! -f {ENV_SITE}/hagent/__main__.py ]; then
  echo 'hagent: the client library of this environment has no hagent CLI;' \\
    'ask the operator to approve the new environment lock' >&2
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
        f"&& chmod 755 {BIN_DIR}/hagent || exit 125\n"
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


def _notes(data: Mapping[str, Any], copy: TreeCopy) -> list[str]:
    notes = [str(n) for n in data.get("notes") or []]
    found = data.get("changed") or {}
    changed = [
        str(item.get("path"))
        for key in ("created", "modified", "deleted")
        for item in found.get(key) or []
        if isinstance(item, Mapping)
    ]
    if changed:
        shown = ", ".join(changed[:MAX_NOTED])
        extra = len(changed) - MAX_NOTED
        more = f" and {extra} more" if extra > 0 else ""
        notes.append(
            "the command ran on a copy of the working tree, so its file "
            f"changes stay out of the tree: {shown}{more}. Use the file tools "
            "to change the tree."
        )
    if copy.refused:
        shown = ", ".join(f"{p} ({r})" for p, r in copy.refused[:MAX_NOTED])
        notes.append(f"the copy of the tree left out these files: {shown}")
    limit = data.get("limit")
    if limit:
        notes.append(f"the run stopped at the limit {limit}")
    return notes


@dataclass(frozen=True, slots=True)
class TestRunParts:
    """The parts of the app that test runs use.

    - ``sandbox``: the sandbox service, or ``None`` before it starts.
    - ``repos``: the repository service.
    - ``build``: the current environment build of an agent, or ``None``.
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
    ) -> dict[str, Any]:
        """Run the bash code ``command`` in a new sandbox process on a copy
        of the tree. Return the sandbox result with the notes of the copy.
        Raise ``TestRunError``.

        With ``channel``, the run inherits the control socket of a channel
        whose calls go to ``channel`` (``code/cli_channel.py``)."""
        sandbox = self._sandbox()
        repos = self.parts.repos()
        if repos is None:
            raise TestRunError("unavailable", "the repository service is not running")
        build = self.parts.build(agent.id)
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
        quota, entries = self.parts.quota(definition)
        names, approved = await self._listing(repos, agent)
        tree = repos.paths(agent.id).tree
        copy = TreeCopy()

        def fill(folder: Path) -> None:
            found = copy_tree_for_test(
                tree, names, approved, folder, max_bytes=quota, max_files=entries
            )
            copy.files = found.files
            copy.bytes = found.bytes
            copy.refused = found.refused

        uid_key = uid_key_of_test_runs(agent.id)

        async def launch(
            fds: tuple[int, ...], extra: Mapping[str, str]
        ) -> dict[str, Any]:
            return await sandbox.run_scratch(
                agent.id,
                limits,
                "bash",
                script_of_test_run(command, self.parts.interpreter),
                stdin=stdin,
                ro_binds=((build, ENV_MOUNT),),
                uid_key=uid_key,
                fill=fill,
                # The copy and the new files of the command share the quota.
                quota_bytes=2 * quota,
                max_entries=2 * entries,
                workspace_mount=REPO_MOUNT,
                extra_env=env_of_test_runs(extra),
                inherit_fds=fds,
            )

        if channel is None:
            data = await launch((), env or {})
        else:
            async with open_channel(channel) as fd:
                # The variable of the app wins over a variable of the model.
                extra = {**(env or {}), CHANNEL_ENV: str(fd)}
                data = await launch((fd,), extra)
        data["notes"] = _notes(data, copy)
        data["copied_files"] = copy.files
        data["mode"] = TEST_MODE
        return data

    async def _listing(
        self, repos: RepoService, agent: Agent
    ) -> tuple[list[bytes], dict[str, bytes]]:
        """The files of the tree that git does not ignore, and the approved
        protected files."""
        approved = await repos.approved_files(agent)
        names: list[bytes] = []
        if repos.paths(agent.id).git_dir.exists():
            async with repos.lock(agent.id):
                out = await repos.git(agent.id).run(
                    "ls-files", "-z", "--cached", "--others", "--exclude-standard"
                )
            names = [n for n in out.split(b"\0") if n]
        return names, approved

    async def command(  # noqa: PLR0913 - keyword-only options
        self,
        agent: Agent,
        command: str,
        *,
        invocation_id: str | None,
        timeout: float | None = None,  # noqa: ASYNC109 - a wall time, not a wait
        env: Mapping[str, str] | None = None,
        channel: CallHandler | None = None,
    ) -> CommandResult:
        """Run ``command`` for the ``Shell`` tool. A run past its wall time
        raises ``WorkspaceTimeoutError``. The notes go after the error
        output. With ``channel``, the stdout and the stderr are in
        ``hagent_data`` frames (``frame_streams``)."""
        data = await self.run(
            agent,
            command,
            invocation_id=invocation_id,
            timeout=timeout,
            env=env,
            channel=channel,
        )
        stdout = str(data.get("stdout", ""))
        stderr = str(data.get("stderr", ""))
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
