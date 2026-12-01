"""The hagent tools of the conversation of a code agent (design-code-first
11.4): ``git.*``, ``logs.*``, ``code.reload``, ``code.test_invoke`` and
``python.run``.

Each tool is an executor tool, so each call gets the scope check, the
approval check, the audit log and the shadow step (``ToolExecutor``):

- **Scope.** The services of the turn (``TurnServices``) come from the
  runner of the turn, never from the arguments, and name one agent.
  ``authorize`` refuses a call whose context names another agent
  (``out_of_scope``). Each path must stay in the working tree, and each ref
  must be a commit name (``repos/agent_git.py``). Each query of the logs has
  the agent ID of the context, so an invocation ID of another agent is
  ``not_found``, as a missing one is.
- **Git.** No argument of the model reaches git as an option. The commit
  reads the files with the rules of design-code-first 5.4 and refuses a
  changed protected file (``repos/agent_git.py``). A commit is a reload
  point (design-code-first 9.3, reason ``commit``).
- **Runs.** ``code.test_invoke`` and ``python.run`` run the code on a
  one-off worker (``code/oneoff.py``): a new process as the outer UID
  ``<agent ID>/test`` on a copy of the tree, counted toward
  ``runs_per_turn``.

  - ``code.test_invoke`` has the mode ``test``: each write of the code is a
    dry run (``CodeCalls`` with ``dry_run``), and LLM calls do not run. The
    result lists the would-be writes. No output is set.
  - ``python.run`` changes no data by default: reads and LLM calls run,
    and the executor records each write and does not carry it out, also a
    write to the agent's own private store (``ToolContext.record_own``).
    With ``live``, the writes are real, under the normal checks. A shadow
    agent stays in shadow mode: the context of the turn says ``shadow``, and
    the current mode is read before each call (fail closed). A call that
    needs approval fails with ``approval_required``, as each call from code.
    The would-be writes go back to the conversation, not into
    ``code_shadow_writes``: a run of the conversation is no invocation.
- **Shadow mode.** The write tools here act on the agent's own repository
  and worker, or they run code whose calls get the shadow step themselves.
  So each one runs in shadow mode (``shadow_action`` ``run``).
- **Text of the agent.** The output of each tool that holds text of the
  agent code (diffs, files, file names, commit messages, logs, results,
  tracebacks) is in a ``hagent_data`` frame. The details of an error are in
  a frame too (``framed_error``).
- **Schemas.** The model gives no result schema to ``code.test_invoke``.
  Each schema check uses the safe validator (``json_schema.py``).

Only code agents have these tools (``available``). They are not in
``ALL_TOOLS`` and not in ``CODE_TOOL_NAMES``: a pipeline agent never sees
them, and the code of an agent cannot call them through the client library.
A call outside a turn has no services and fails with ``unavailable``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import Field
from pydantic_ai.framing import register_tag, wrap

from hagent_app.code.contract import invocation_data, invocation_kind
from hagent_app.code.oneoff import OneOffError
from hagent_app.inputs.component import current_values
from hagent_app.repos import agent_git
from hagent_app.repos.agent_git import AgentGitError
from hagent_app.repos.git import GitError
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowEntry,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.code.channel import CallFrame
    from hagent_app.code.oneoff import OneOffRunner
    from hagent_app.code.runtime import CodeRuntime
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database
    from hagent_app.tools.base import ShadowAction
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)

# The data frame of text that the agent code controls (the same tag as in
# ``code/conversation.py``; a second registration returns the same tag).
DATA = register_tag("hagent_data")
# The most characters of the JSON of one tool result. It stays under the
# band of ``ToolOutputLimits`` in ``code/conversation.py``.
MAX_RESULT_CHARS = 7_000
MAX_SNIPPET_CHARS = 20_000
MAX_ROWS = 50
MAX_TEXT = 300
# The most characters of the details of a failure.
MAX_ERROR_CHARS = 2_000
# The reload reason of a commit and of ``code.reload`` (``waker.TURN_RELOADS``).
COMMIT_RELOAD = "commit"
CODE_RELOAD = "code_reload"


@dataclass(slots=True)
class TurnServices:
    """The services of the hagent tools for one turn.

    ``agent_id`` names the agent of the turn and ``turn_id`` its run ID.
    ``owner`` gives the outer UID of the agent for the files that
    ``git.restore`` writes. ``quota`` holds the quota and the most entries
    of the tree, or ``None`` for no room check. ``executor`` is the tool
    executor of the app: the calls of a one-off run go through its copy of
    ``for_code``. ``shadow_now`` tells if the current definition says
    ``shadow``.
    """

    agent_id: str
    turn_id: str
    db: Database
    repos: RepoService
    executor: ToolExecutor
    owner: Callable[[], Awaitable[int | None]]
    runtime: Callable[[], CodeRuntime | None] = lambda: None
    oneoff: OneOffRunner | None = None
    quota: tuple[int, int] | None = None
    shadow_now: Callable[[], Awaitable[bool]] | None = None
    time_zone: Callable[[], tzinfo] = lambda: UTC
    # The reload outcomes of the turn, for the runner and the tests.
    reloads: list[tuple[str, str]] = field(default_factory=list)


# The services of the current executor call. ``code/conversation.py`` sets
# it around ``ToolExecutor.execute``.
SERVICES: ContextVar[TurnServices | None] = ContextVar(
    "hagent_turn_services", default=None
)


def _services(ctx: ToolContext) -> TurnServices:
    services = SERVICES.get()
    if services is None:
        msg = "only the conversation of a code agent can call this tool"
        raise ToolUnavailableError(msg)
    if services.agent_id != ctx.agent.id:
        raise ScopeDeniedError(
            "out_of_scope", "the repository belongs to another agent"
        )
    return services


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def fit(data: dict[str, Any], limit: int = MAX_RESULT_CHARS) -> dict[str, Any]:
    """``data`` with its longest text values cut until its JSON has at most
    ``limit`` characters."""
    data = dict(data)
    for _ in range(20):
        size = len(_json(data))
        if size <= limit:
            return data
        texts = [(len(v), k) for k, v in data.items() if isinstance(v, str)]
        lists = [
            (len(_json(v)), k) for k, v in data.items() if isinstance(v, list) and v
        ]
        if texts and (not lists or max(texts)[0] >= max(lists)[0]):
            length, key = max(texts)
            keep = max(0, length - (size - limit) - 40)
            data[key] = data[key][:keep] + " [cut]"
        elif lists:
            _, key = max(lists)
            data[key] = data[key][: max(0, len(data[key]) // 2)]
            data["cut"] = True
        else:
            break
    return {"cut": True, "chars": len(_json(data))}


def framed(source: str, data: dict[str, Any]) -> str:
    """The JSON of ``data`` in a ``hagent_data`` frame. The frame is a text
    value of the tool result, so the model tool encodes it as JSON once more:
    each quote and line end grows. The frame is cut until that encoded form
    has at most ``MAX_RESULT_CHARS`` characters."""
    limit = MAX_RESULT_CHARS
    text = wrap(DATA, _json(fit(data, limit)), source=source)
    for _ in range(8):
        size = len(_json(text))
        if size <= MAX_RESULT_CHARS:
            break
        limit = max(200, int(limit * MAX_RESULT_CHARS / size) - 100)
        text = wrap(DATA, _json(fit(data, limit)), source=source)
    return text


def framed_error(source: str, code: str, text: str) -> StoreError:
    """The ``StoreError`` of a failure whose text can hold names or text of
    the agent code (file names, git output, tracebacks). The text is in a
    ``hagent_data`` frame after a fixed sentence of the app, so that a file
    name cannot speak as the app (design-code-first 11.4)."""
    body = wrap(DATA, text[:MAX_ERROR_CHARS], source=source)
    return StoreError(
        code, f"the call failed ({code}). The details are data of the tree: {body}"
    )


def _cut(value: Any, limit: int = MAX_TEXT) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + " [cut]"
    return value


class _TurnTool(Tool):
    """The parts of each tool of this module."""

    # The output holds text of the agent code: frame it.
    frame_output: ClassVar[bool] = True

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # The own repository and worker of the agent, or code whose calls
        # get the shadow step themselves.
        return "run"

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        _services(ctx)
        payload = self.check(args)
        request = self.audit_request(args.model_dump()) or {}
        return Prepared(request, payload=payload)

    def check(self, args: Any) -> Any:
        """Check the arguments. Raise ``ScopeDeniedError``. Return the payload."""
        return args

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        services = _services(ctx)
        try:
            data = await self.act(ctx, services, prepared.payload)
        except AgentGitError as err:
            raise framed_error(self.name, err.code, str(err)) from err
        except GitError as err:
            raise framed_error(self.name, err.code, str(err)) from err
        except OneOffError as err:
            raise framed_error(self.name, err.code, err.message) from err
        except OSError as err:
            # The text of an OSError names the file, and the agent code
            # chooses the file names.
            raise framed_error(self.name, "os_error", str(err)) from err
        except StoreError, ScopeDeniedError, ToolUnavailableError:
            raise
        except Exception as err:
            # Any other failure (for example a TreeError of a write, which
            # names the path) gets the frame too.
            _LOG.exception("the turn tool %s failed", self.name)
            raise framed_error(self.name, "tool_error", str(err)) from err
        if self.frame_output:
            return framed(self.name, data)
        return fit(data)

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        """Act on the checked arguments. Return the data."""
        raise NotImplementedError


def _paths(paths: Sequence[str]) -> list[str]:
    try:
        return agent_git.check_paths(paths)
    except AgentGitError as err:
        raise ScopeDeniedError(err.code, str(err)) from err


def _ref(ref: str) -> str:
    if not agent_git.REF_PATTERN.fullmatch(ref):
        raise ScopeDeniedError(
            "invalid_ref",
            f"{ref[:100]!r} is not a commit name: use a SHA, main or HEAD",
        )
    return ref


# ------------------------------------------------------------------ git

GIT_GROUP = "git"


class GitStatusArgs(Args):
    pass


class GitStatus(_TurnTool):
    name = "git.status"
    group = GIT_GROUP
    description = (
        "The commit of main and each change of the working tree that no "
        "commit holds (two status letters and the path)."
    )
    args_model = GitStatusArgs

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        repos = services.repos
        git = repos.git(services.agent_id)
        async with repos.lock(services.agent_id):
            head = await git.head()
            changes = await git.changes()
        return {
            "commit": head,
            "changes": [f"{s} {p}" for s, p in changes[:200]],
            "count": len(changes),
        }


class GitDiffArgs(Args):
    base: str = Field(default="main", max_length=100)
    target: str | None = Field(default=None, max_length=100)
    paths: list[str] = Field(default_factory=list, max_length=agent_git.MAX_PATHS)
    stat: bool = False


class GitDiff(_TurnTool):
    name = "git.diff"
    group = GIT_GROUP
    description = (
        "The diff of a commit (base, default main) against another commit "
        "(target), or against the working tree when target is empty. paths "
        "limits it; stat gives the summary only. A file that the app does "
        "not read (a symlink, a hard link, a large file) is listed in refused."
    )
    args_model = GitDiffArgs

    def check(self, args: GitDiffArgs) -> Any:
        _ref(args.base)
        if args.target is not None:
            _ref(args.target)
        return (args, _paths(args.paths))

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args, paths = payload
        repos = services.repos
        git = repos.git(services.agent_id)
        async with repos.lock(services.agent_id):
            return await agent_git.diff(
                git,
                repos.paths(services.agent_id).tree,
                base=args.base,
                target=args.target,
                paths=paths,
                stat=args.stat,
            )


class GitLogArgs(Args):
    ref: str = Field(default="main", max_length=100)
    paths: list[str] = Field(default_factory=list, max_length=agent_git.MAX_PATHS)
    max_count: int = Field(default=20, ge=1, le=agent_git.MAX_LOG)


class GitLog(_TurnTool):
    name = "git.log"
    group = GIT_GROUP
    description = "The newest commits of a ref (default main), at most 50."
    args_model = GitLogArgs

    def check(self, args: GitLogArgs) -> Any:
        _ref(args.ref)
        return (args, _paths(args.paths))

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args, paths = payload
        repos = services.repos
        async with repos.lock(services.agent_id):
            rows = await agent_git.log(
                repos.git(services.agent_id),
                ref=args.ref,
                paths=paths,
                count=args.max_count,
            )
        return {"commits": rows}


class GitShowArgs(Args):
    ref: str = Field(max_length=100)
    path: str | None = Field(default=None, max_length=1000)
    patch: bool = False


class GitShow(_TurnTool):
    name = "git.show"
    group = GIT_GROUP
    description = (
        "One commit with its message and changed files (patch adds the "
        "diff), or the content of path at the commit."
    )
    args_model = GitShowArgs

    def check(self, args: GitShowArgs) -> Any:
        _ref(args.ref)
        path = None if args.path is None else _paths([args.path])[0]
        return (args, path)

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args, path = payload
        repos = services.repos
        async with repos.lock(services.agent_id):
            return await agent_git.show(
                repos.git(services.agent_id), ref=args.ref, path=path, patch=args.patch
            )


class GitCommitArgs(Args):
    message: str = Field(min_length=1, max_length=agent_git.MAX_MESSAGE_CHARS)
    paths: list[str] = Field(default_factory=list, max_length=agent_git.MAX_PATHS)


async def _reload(services: TurnServices, reason: str, *, start: bool) -> str:
    runtime = services.runtime()
    if runtime is None:
        return "no_runtime"
    outcome = await runtime.reload(services.agent_id, reason, start_if_idle=start)
    services.reloads.append((reason, outcome))
    return outcome


class GitCommit(_TurnTool):
    name = "git.commit"
    group = GIT_GROUP
    description = (
        "Commit the changes of the working tree (or of paths only) with a "
        "message. The commit refuses a changed protected file, a symlink, a "
        "hard link, a file that is not regular, a file above 4 MiB and an "
        "embedded repository. Each commit is a reload point."
    )
    args_model = GitCommitArgs
    writes = True
    audited = True

    def check(self, args: GitCommitArgs) -> Any:
        return (args.message, _paths(args.paths))

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        message = arguments.get("message")
        paths = arguments.get("paths")
        return {
            "message": _cut(message, 500) if isinstance(message, str) else None,
            "paths": [_cut(p, 200) for p in paths[:20]]
            if isinstance(paths, list)
            else None,
        }

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        message, paths = payload
        result = await agent_git.commit(services.repos, ctx.agent, message, paths)
        if result.sha is None:
            return {"commit": None, "note": "nothing to commit"}
        reload = await _reload(services, COMMIT_RELOAD, start=False)
        out: dict[str, Any] = {
            "commit": result.sha,
            "files": result.files,
            "removed": result.removed,
            "reload": reload,
        }
        if result.requests:
            # Each change request of the commit: pending (the operator
            # decides it), invalid (with its problems) or withdrawn.
            out["requests"] = list(result.requests)
        return out


class GitRestoreArgs(Args):
    ref: str = Field(max_length=100)
    paths: list[str] = Field(min_length=1, max_length=agent_git.MAX_PATHS)
    # The current hash of each existing state file that the restore writes.
    expected_hashes: dict[str, str] = Field(
        default_factory=dict, max_length=agent_git.MAX_PATHS
    )


class GitRestore(_TurnTool):
    name = "git.restore"
    group = GIT_GROUP
    description = (
        "Write files or folders (paths) from a commit into the working tree. "
        "Files below a folder that the commit does not have stay. Protected "
        "paths cannot be restored. An existing file below state/ needs its "
        "current hash (from tree.read_file) in expected_hashes, because the "
        "code can change it at any time."
    )
    args_model = GitRestoreArgs
    writes = True
    audited = True

    def check(self, args: GitRestoreArgs) -> Any:
        _ref(args.ref)
        paths = _paths(args.paths)
        for path in paths:
            if not path:
                raise ScopeDeniedError(
                    "invalid_path", "name a file or a folder, not the whole tree"
                )
            if agent_git.is_protected(path):
                raise ScopeDeniedError(
                    "protected_file",
                    f"{path} is a protected file of the operator. Write a change "
                    "request in requests/ to ask for a change.",
                )
        names = list(args.expected_hashes)
        hashes = dict(zip(_paths(names), args.expected_hashes.values(), strict=True))
        return (args.ref, paths, hashes)

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        ref, paths, hashes = payload
        from hagent_app.code.repo_workspace import room_error  # noqa: PLC0415 - cycle

        tree = services.repos.paths(services.agent_id).tree
        quota = services.quota

        async def room(parts: list[str], size: int) -> tuple[str, str] | None:
            if quota is None:
                return None
            return await asyncio.to_thread(room_error, tree, parts, size, quota)

        return await agent_git.restore(
            services.repos,
            ctx.agent,
            ref=ref,
            paths=paths,
            owner=await services.owner(),
            room=room,
            expected_hashes=hashes,
        )


GIT_TOOLS: tuple[_TurnTool, ...] = (
    GitStatus(),
    GitDiff(),
    GitLog(),
    GitShow(),
    GitCommit(),
    GitRestore(),
)


# ------------------------------------------------------------------ logs

LOGS_GROUP = "logs"
_LIST_COLUMNS = (
    "invocation_id, kind, mode, status, started_at, wall_ms, failure, "
    "limit_name, fingerprint, error"
)


class LogsInvocationsArgs(Args):
    status: Literal["ok", "invalid", "failed"] | None = None
    kind: Literal["event", "schedule", "call", "peer"] | None = None
    fingerprint: str | None = Field(default=None, max_length=1000)
    since: datetime | None = None
    limit: int = Field(default=20, ge=1, le=MAX_ROWS)


class LogsInvocations(_TurnTool):
    name = "logs.invocations"
    group = LOGS_GROUP
    description = (
        "List the invocations of the agent, newest first, with filters: "
        "status, kind, fingerprint and since (a time)."
    )
    args_model = LogsInvocationsArgs

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args: LogsInvocationsArgs = payload
        agent_id = services.agent_id
        where = ["agent_id = ?"]
        values: list[Any] = [agent_id]
        for column, value in (
            ("status", args.status),
            ("kind", args.kind),
            ("fingerprint", args.fingerprint),
        ):
            if value is not None:
                where.append(f"{column} = ?")
                values.append(value)
        if args.since is not None:
            where.append("started_at >= ?")
            since = args.since if args.since.tzinfo else args.since.replace(tzinfo=UTC)
            values.append(since.astimezone(UTC).isoformat())

        def select(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                f"SELECT {_LIST_COLUMNS} FROM code_invocations "  # noqa: S608 - fixed names
                f"WHERE {' AND '.join(where)} ORDER BY started_at DESC LIMIT ?",
                (*values, args.limit),
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "kind": r[1],
                    "mode": r[2],
                    "status": r[3],
                    "started_at": r[4],
                    "wall_ms": r[5],
                    "failure": r[6],
                    "limit": r[7],
                    "fingerprint": r[8],
                    "error": _cut(r[9], 200),
                }
                for r in rows
            ]

        rows = await services.db.run(select)
        return {"invocations": rows}


class LogsReadArgs(Args):
    invocation_id: str = Field(min_length=1, max_length=200)


class LogsRead(_TurnTool):
    name = "logs.read"
    group = LOGS_GROUP
    description = (
        "Read one invocation of the agent in full: the result, the error, "
        "the output and its tool calls."
    )
    args_model = LogsReadArgs

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args: LogsReadArgs = payload
        from hagent_app.code import records  # noqa: PLC0415 - cycle

        agent_id = services.agent_id

        def select(conn: sqlite3.Connection) -> tuple[Any, list[dict[str, Any]]]:
            record = records.get(conn, args.invocation_id)
            if record is None or record.agent_id != agent_id:
                return None, []
            rows = conn.execute(
                "SELECT tool, decision, status, reason_code, created_at, request "
                "FROM tool_audit WHERE agent_id = ? AND invocation_id = ? "
                "ORDER BY id LIMIT ?",
                (agent_id, args.invocation_id, MAX_ROWS),
            ).fetchall()
            calls = [
                {
                    "tool": r[0],
                    "decision": r[1],
                    "status": r[2],
                    "reason": r[3],
                    "at": r[4],
                    "request": _cut(r[5], 200),
                }
                for r in rows
            ]
            return record, calls

        record, calls = await services.db.run(select)
        if record is None:
            raise StoreError("not_found", f"no invocation {args.invocation_id[:100]!r}")
        data: dict[str, Any] = dict(record.to_data())
        data.pop("agent_id", None)
        for key in ("stdout", "stderr", "error"):
            data[key] = _cut(data.get(key), 2000)
        for key in ("result", "log", "outputs", "validation_errors"):
            if data.get(key) is not None:
                data[key] = _cut(_json(data[key]), 1500)
        data["tool_calls"] = calls
        return data


class LogsErrorsArgs(Args):
    pass


class LogsErrors(_TurnTool):
    name = "logs.errors"
    group = LOGS_GROUP
    description = (
        "The error fingerprints of the agent: the failures of the last 7 "
        "days with counts, and the fix attempts and blocks."
    )
    args_model = LogsErrorsArgs

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        from hagent_app.code import wake_store  # noqa: PLC0415 - cycle

        agent_id = services.agent_id
        since = datetime.now(UTC).timestamp() - 7 * 86_400
        since_text = datetime.fromtimestamp(since, UTC).isoformat()

        def select(conn: sqlite3.Connection) -> dict[str, Any]:
            counts = conn.execute(
                "SELECT fingerprint, count(*), min(started_at), max(started_at) "
                "FROM code_invocations WHERE agent_id = ? AND fingerprint IS NOT NULL "
                "AND started_at >= ? GROUP BY fingerprint "
                "ORDER BY count(*) DESC LIMIT ?",
                (agent_id, since_text, MAX_ROWS),
            ).fetchall()
            attempts = wake_store.fingerprints(conn, agent_id)
            return {
                "failures": [
                    {
                        "fingerprint": r[0],
                        "count": r[1],
                        "first_at": r[2],
                        "last_at": r[3],
                    }
                    for r in counts
                ],
                "fix_attempts": [row.to_data() for row in attempts[:MAX_ROWS]],
            }

        return await services.db.run(select)


LOGS_TOOLS: tuple[_TurnTool, ...] = (LogsInvocations(), LogsRead(), LogsErrors())


# ------------------------------------------------------------------ code

CODE_GROUP = "code"
PYTHON_GROUP = "python"


class CodeReloadArgs(Args):
    pass


class CodeReload(_TurnTool):
    name = "code.reload"
    group = CODE_GROUP
    description = (
        "Make a reload point now: a new run tree of the working tree and a "
        "new worker. The old worker stays when the new one does not start."
    )
    args_model = CodeReloadArgs
    writes = True
    audited = True
    frame_output = False

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        return {"reload": await _reload(services, CODE_RELOAD, start=True)}


@dataclass(slots=True)
class CallCapture:
    """A call handler that keeps a short list of the calls of a one-off run
    and of its would-be writes."""

    inner: Callable[[CallFrame], Awaitable[dict[str, Any]]]
    calls: list[dict[str, Any]] = field(default_factory=list)
    writes: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, frame: CallFrame) -> dict[str, Any]:
        reply = await self.inner(frame)
        ok = bool(reply.get("ok"))
        data = reply.get("data") if ok else None
        error = reply.get("error") if not ok else None
        if len(self.calls) < MAX_ROWS:
            self.calls.append(
                {
                    "tool": frame.tool,
                    "ok": ok,
                    "error": error.get("code") if isinstance(error, Mapping) else None,
                }
            )
        recorded = isinstance(data, Mapping) and (
            data.get("dry_run") or data.get("shadow")
        )
        if recorded and isinstance(data, Mapping) and len(self.writes) < MAX_ROWS:
            self.writes.append(
                {
                    "tool": frame.tool,
                    "request": _cut(_json(data.get("request")), 500),
                }
            )
        return reply


class MemoryShadow:
    """A shadow recorder that keeps nothing: the would-be writes of a
    conversation run go back to the conversation (``CallCapture``), not
    into ``code_shadow_writes``."""

    async def record(
        self,
        ctx: ToolContext,
        tool: str,
        entries: Sequence[ShadowEntry],
        audit_id: int | None,
    ) -> None:
        return None


def _calls(  # noqa: PLR0913 - one argument for each part of the call mode
    services: TurnServices,
    agent: Agent,
    invocation_id: str,
    *,
    dry_run: bool,
    shadow: bool,
    record_own: bool = False,
) -> CallCapture:
    from hagent_app.code.calls import CodeCalls  # noqa: PLC0415 - cycle

    executor = services.executor.for_code().with_shadow(MemoryShadow())
    calls = CodeCalls(
        executor,
        agent,
        invocation_id,
        "code_turn",
        dry_run=dry_run,
        shadow=shadow,
        shadow_now=services.shadow_now,
        record_own=record_own,
    )
    return CallCapture(calls)


def _runner(services: TurnServices) -> OneOffRunner:
    if services.oneoff is None:
        raise StoreError("unavailable", "one-off runs are not available")
    return services.oneoff


class TestInvokeArgs(Args):
    """A synthetic invocation (``kind`` and its data) or a recorded one."""

    __test__ = False

    invocation_id: str | None = Field(default=None, max_length=200)
    kind: Literal["event", "schedule", "call", "peer"] = "call"
    text: str | None = Field(default=None, max_length=20_000)
    data: dict[str, Any] = Field(default_factory=dict)
    caller: dict[str, Any] = Field(default_factory=dict)


class CodeTestInvoke(_TurnTool):
    __test__ = False

    name = "code.test_invoke"
    group = CODE_GROUP
    description = (
        "Run the entry function of the working tree once, in test mode, on a "
        "synthetic invocation (kind, text, data, caller) or on a recorded "
        "invocation of the agent (invocation_id). A call result is checked "
        "against the result type of the definition, or against the schema of "
        "the recorded request. It runs in a new sandbox process on a "
        "copy of the tree. Each write is a dry run, and LLM calls do not "
        "run. Returns the result, the would-be writes, the calls, the output "
        "and the time."
    )
    args_model = TestInvokeArgs
    writes = True
    audited = True

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "invocation_id": _cut(arguments.get("invocation_id"), 200),
            "kind": _cut(arguments.get("kind"), 50),
            "data_sha256": hashlib.sha256(
                _json(arguments.get("data")).encode()
            ).hexdigest(),
        }

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args: TestInvokeArgs = payload
        from hagent_app.router.models import InvocationRequest  # noqa: PLC0415 - cycle

        agent = ctx.agent
        kind: Any = args.kind
        # The model gives no result schema: a synthetic call checks against
        # the result type of the definition, as a live call does, and a
        # recorded call against the schema of its request. Each schema goes
        # through the safe validator (``json_schema.py``).
        text, data, caller = args.text, args.data, args.caller
        schema: dict[str, Any] | None = None
        if args.invocation_id is not None:
            ident = args.invocation_id

            def select(conn: sqlite3.Connection) -> str | None:
                row = conn.execute(
                    "SELECT request FROM invocations WHERE id = ? AND agent_id = ?",
                    (ident, services.agent_id),
                ).fetchone()
                return None if row is None else str(row[0])

            raw = await services.db.run(select)
            if raw is None:
                raise StoreError("not_found", f"no invocation {ident[:100]!r}")
            try:
                request = InvocationRequest.from_json(raw)
            except ValueError as err:
                # The row of a conversation turn (TASK-71) has a source that
                # no request can have.
                raise StoreError(
                    "unsupported_invocation",
                    f"invocation {ident[:100]!r} does not run on code",
                ) from err
            kind = invocation_kind(request.source)
            if kind is None:
                raise StoreError(
                    "unsupported_invocation",
                    f"a {request.source} invocation does not run on code",
                )
            text, data = request.text, dict(request.turn_data)
            caller = dict(request.caller)
            schema = (
                None if request.result_schema is None else dict(request.result_schema)
            )
        test_id = f"test-{secrets.token_hex(8)}"
        invocation = invocation_data(
            invocation_id=test_id,
            agent_id=agent.id,
            kind=kind,
            now=datetime.now(services.time_zone()),
            mode="test",
            commit=None,
            dirty=False,
            text=text,
            data=data,
            caller=caller,
            result_schema=schema,
            inputs=await services.db.run(lambda c: current_values(c, agent.id)),
        )
        capture = _calls(services, agent, test_id, dry_run=True, shadow=ctx.shadow)
        outcome = await _runner(services).run(
            agent,
            turn_id=services.turn_id,
            invocation_id=test_id,
            invocation=invocation,
            calls=capture,  # type: ignore[arg-type]
            kind=kind,
            result_schema=schema,
        )
        return outcome | {
            "invocation_id": test_id,
            "mode": "test",
            "would_be_writes": capture.writes,
            "calls": capture.calls,
        }


class PythonRunArgs(Args):
    code: str = Field(min_length=1, max_length=MAX_SNIPPET_CHARS)
    live: bool = False


class PythonRun(_TurnTool):
    name = "python.run"
    group = PYTHON_GROUP
    description = (
        "Run a short Python snippet with the client library hagent (for "
        "example a tool that agent.toml hides from you) in a new sandbox "
        "process on a copy of the tree. By default it changes no data: reads "
        "and LLM calls run, and each write is only recorded. State files are "
        "in the copy, which goes away. live true makes the writes real, under "
        "the normal checks (a shadow agent stays in shadow mode); a call that "
        "needs approval fails. print() goes to stdout."
    )
    args_model = PythonRunArgs
    writes = True
    audited = True

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        code = arguments.get("code")
        text = code if isinstance(code, str) else ""
        return {
            "chars": len(text),
            "sha256": hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
            "live": arguments.get("live") is True,
        }

    async def act(
        self, ctx: ToolContext, services: TurnServices, payload: Any
    ) -> dict[str, Any]:
        args: PythonRunArgs = payload
        agent = ctx.agent
        run_id = f"pyrun-{secrets.token_hex(8)}"
        # Shadow by default. With live, the turn keeps its own mode: a
        # shadow agent stays in shadow mode (fail closed).
        shadow = ctx.shadow or not args.live
        mode: Literal["live", "shadow"] = "shadow" if shadow else "live"
        invocation = invocation_data(
            invocation_id=run_id,
            agent_id=agent.id,
            kind="call",
            now=datetime.now(services.time_zone()),
            mode=mode,
            commit=None,
            dirty=False,
            text=None,
            data={},
            caller={"source": "python.run"},
            result_schema=None,
            inputs=await services.db.run(lambda c: current_values(c, agent.id)),
        )
        # The default run changes no data: a write to the agent's own private
        # store is recorded too. State files are in the copy of the tree,
        # which goes away after the run.
        capture = _calls(
            services,
            agent,
            run_id,
            dry_run=False,
            shadow=shadow,
            record_own=not args.live,
        )
        outcome = await _runner(services).run(
            agent,
            turn_id=services.turn_id,
            invocation_id=run_id,
            invocation=invocation,
            calls=capture,  # type: ignore[arg-type]
            kind="call",
            snippet=args.code,
        )
        outcome.pop("result", None)
        return outcome | {
            "run_id": run_id,
            "mode": mode,
            "would_be_writes": capture.writes,
            "calls": capture.calls,
        }


CODE_TOOLS: tuple[_TurnTool, ...] = (CodeReload(), CodeTestInvoke(), PythonRun())
TURN_TOOLS: tuple[_TurnTool, ...] = GIT_TOOLS + LOGS_TOOLS + CODE_TOOLS
TURN_TOOL_NAMES: frozenset[str] = frozenset(t.name for t in TURN_TOOLS)


def model_name(name: str) -> str:
    """The provider-safe name of a tool: ``git.commit`` -> ``git__commit``."""
    return name.replace(".", "__")
