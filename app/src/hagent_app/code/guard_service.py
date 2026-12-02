"""The diff check of the guarded paths and the record of each verdict
(TASK-109).

The **diff check** compares the guarded files of the working tree with
the accepted snapshot (``repos/accepted.py``). It sends each change to the
judge (``code/guard.py``). An accepted change becomes the new accepted
bytes. A rejected change goes back to the accepted bytes. The app records
each change with the verdict (table ``code_guarded_changes``).

The app runs the diff check after each command of a turn, before each
commit, at the start of each turn and at each reload point. The code of
the agent can change the tree with no file tool: a command, the worker
(it runs on the live tree) or ``git__restore``.

Deterministic checks run before the judge, and a failure rejects the
change with no model call:

- A file that the read rules refuse (a link, a folder, a large file).
- ``agent.toml`` that is not valid TOML, or a ``[core]`` that is not a
  valid definition, or that the definition checks refuse (for example a
  model that the installation list does not allow).
- ``.hagent/goal.json`` that ``goal.load`` refuses.

The check never holds the repository lock during a judge call. It holds
the lock for the compare and the write of each verdict: a path whose bytes
changed during the judge call waits for the next check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tomllib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_ai_harness.tool_call_judge import ToolCallVerdict

from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.store import parse_definition
from hagent_app.code import guard
from hagent_app.code.guard import Change, GuardConfig, Verdict
from hagent_app.repos.accepted import Snapshot, scan
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    core_of,
    definition_data,
    operator_section,
)
from hagent_app.repos.tree import Refusal, read_file, remove_path, write_file

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The sources of a record.
SOURCES = ("tool", "command", "commit", "turn_start", "reload")
MAX_LIST = 200
# The largest guarded file that the guard reads.
MAX_READ = 4 * 1024 * 1024

# The definition checks of the app (``agents.component.DefinitionChecker``).
type DefinitionCheck = Callable[[AgentDefinition], list[dict[str, Any]]]
# Called after an accepted change, under the repository lock: the agent,
# the change and its flags. 3b applies an accepted core here.
type AfterAccept = Callable[[Agent, Change, tuple[str, ...]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class GuardRecord:
    """One change of a guarded path and its verdict."""

    path: str
    source: str
    accepted: bool
    flags: tuple[str, ...] = ()
    reason: str = ""
    answers: tuple[dict[str, Any], ...] = ()
    diff: str = ""

    def to_json(self) -> dict[str, Any]:
        """The record as JSON data."""
        return {
            "path": self.path,
            "source": self.source,
            "verdict": "accepted" if self.accepted else "rejected",
            "flags": list(self.flags),
            "reason": self.reason,
            "answers": list(self.answers),
            "diff": self.diff,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _toml_problem(data: bytes) -> str | None:
    try:
        tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return "agent.toml is not UTF-8"
    except (tomllib.TOMLDecodeError, ValueError, RecursionError) as err:
        return f"agent.toml is not valid TOML: {str(err)[:200]}"
    return None


@dataclass
class GuardChecker:
    """The diff check of the guarded paths of each code agent.

    ``model`` gives the judge model of an agent (the summary model of the
    core, with the meter purpose ``guard_judge``). ``check_definition``
    holds the definition checks of the app. ``after_accept`` runs after
    each accepted change.
    """

    db: Database
    repos: RepoService
    model: Callable[[Agent], Model] | None = None
    check_definition: DefinitionCheck | None = None
    after_accept: AfterAccept | None = None
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    async def snapshot(self, agent_id: str) -> tuple[Snapshot, GuardConfig]:
        """The accepted snapshot and the judge configuration of its
        ``agent.toml``."""
        paths = self.repos.paths(agent_id)
        git = self.repos.git(agent_id)
        main_toml = await git.blob(AGENT_TOML)
        first = guard.config_of(main_toml)
        snap = await Snapshot.load(git, paths.git_dir, first.guarded)
        return snap, guard.config_of(await snap.read(AGENT_TOML))

    async def operator(self, agent: Agent, snap: Snapshot) -> str:
        """The accepted operator instructions: the operator section of the
        accepted ``AGENTS.md``, or the text of the definition."""
        data = await snap.read(AGENTS_MD)
        text = None if data is None else operator_section(data)
        if text is None:
            return agent.definition.operator_instructions or ""
        return text

    async def changes(
        self, agent_id: str
    ) -> tuple[Snapshot, GuardConfig, list[Change | tuple[str, Refusal]]]:
        """The changes of the guarded paths since the accepted snapshot."""
        snap, config = await self.snapshot(agent_id)
        tree = self.repos.paths(agent_id).tree
        found = await asyncio.to_thread(scan, tree, config.paths, config.guarded)
        out: list[Change | tuple[str, Refusal]] = []
        for path in sorted(set(found) | {p for p in snap.record if config.guarded(p)}):
            if path == guard.GOAL_PATH:
                # The brain folder belongs to the app: no command writes it.
                continue
            new = found.get(path)
            if isinstance(new, Refusal):
                if new.reason == "missing":
                    new = None
                else:
                    out.append((path, new))
                    continue
            old = await snap.read(path)
            if old != new:
                out.append(Change(path, old, new))
        return snap, config, out

    def deterministic(self, agent: Agent, change: Change) -> str | None:  # noqa: PLR0911 - one return for each refusal
        """The reason that rejects ``change`` with no judge call, or
        ``None``."""
        if change.path == AGENT_TOML:
            if change.new is None:
                return "agent.toml cannot go away"
            problem = _toml_problem(change.new)
            if problem is not None:
                return problem
            core = core_of(change.new)
            if core != (core_of(change.old) if change.old is not None else None):
                if core is None:
                    return "agent.toml has no [core] table"
                try:
                    definition = parse_definition(
                        json.dumps(definition_data(agent.definition, core))
                    )
                except (DefinitionInvalidError, ValueError) as err:
                    return f"the core is not a valid definition: {str(err)[:300]}"
                if self.check_definition is not None:
                    errors = self.check_definition(definition)
                    if errors:
                        loc = ".".join(str(p) for p in errors[0].get("loc") or [])
                        return f"the core fails a check: {loc}: {errors[0].get('msg')}"
        if change.path == AGENTS_MD and change.new is None:
            return "AGENTS.md cannot go away"
        return None

    async def check(
        self,
        agent: Agent,
        *,
        source: str,
        turn_id: int | None = None,
        model: Model | None = None,
    ) -> list[GuardRecord]:
        """Run the diff check of ``agent`` with the judge ``model`` (else
        ``self.model``). Return the records."""
        if not self.repos.paths(agent.id).git_dir.exists():
            return []
        if model is None and self.model is not None:
            model = self.model(agent)
        async with self._lock(agent.id):
            return await self._check(agent, source, turn_id, model)

    async def _check(
        self, agent: Agent, source: str, turn_id: int | None, model: Model | None
    ) -> list[GuardRecord]:
        snap, config, changes = await self.changes(agent.id)
        if not changes:
            return []
        operator = await self.operator(agent, snap)
        records: list[GuardRecord] = []
        for item in changes:
            if isinstance(item, tuple):
                path, refusal = item
                old = await snap.read(path)
                await self._revert(agent, path, old)
                records.append(
                    GuardRecord(
                        path,
                        source,
                        accepted=False,
                        reason=f"the app refused to read the file ({refusal.reason})",
                    )
                )
                continue
            change = item
            marks = guard.flags(change)
            reason = self.deterministic(agent, change)
            verdict: Verdict
            if reason is not None:
                verdict = Verdict(accepted=False, reason=reason)
            elif model is None:
                verdict = Verdict(accepted=False, reason="no judge model")
            else:
                verdict = await guard.judge_change(model, config, change, operator)
            record = GuardRecord(
                change.path,
                source,
                verdict.accepted,
                marks,
                verdict.reason,
                tuple(verdict.to_json(config.questions)),
                change.diff(),
            )
            await self._apply(agent, snap, change, record)
            records.append(record)
        await self.store(agent.id, records, turn_id)
        return records

    async def accept_tool_write(
        self, agent: Agent, path: str, expected: bytes | None
    ) -> None:
        """After a judged file tool call that the judges let run: make the
        bytes of the tree the accepted bytes, when they are the bytes that
        the judges saw. Else the next diff check judges them."""
        async with self._lock(agent.id):
            snap, _config = await self.snapshot(agent.id)
            tree = self.repos.paths(agent.id).tree
            current = await asyncio.to_thread(
                read_file, tree, path, MAX_READ, any_mode=True
            )
            data = None if isinstance(current, Refusal) else current
            if data is not None and data == expected:
                old = await snap.read(path)
                await snap.accept(path, data)
                if self.after_accept is not None:
                    change = Change(path, old, data)
                    await self.after_accept(agent, change, guard.flags(change))

    async def _apply(
        self, agent: Agent, snap: Snapshot, change: Change, record: GuardRecord
    ) -> None:
        if record.accepted:
            await snap.accept(change.path, change.new)
            if self.after_accept is not None:
                await self.after_accept(agent, change, record.flags)
            return
        await self._revert(agent, change.path, change.old)

    async def _revert(self, agent: Agent, path: str, old: bytes | None) -> None:
        """Write the accepted bytes of ``path`` back, or remove the path
        when it has no accepted file. The writes follow no symlink."""
        tree = self.repos.paths(agent.id).tree
        owner = await self.repos.owner_of(agent.id)
        async with self.repos.lock(agent.id):
            if old is None:
                await asyncio.to_thread(remove_path, tree, path)
            else:
                await asyncio.to_thread(write_file, tree, path, old, owner)
        _LOG.warning(
            "code agent %s: the judge rejected a change of %s; wrote the accepted "
            "bytes back",
            agent.id,
            path,
        )

    async def store(
        self, agent_id: str, records: Sequence[GuardRecord], turn_id: int | None
    ) -> None:
        """Store ``records`` (table ``code_guarded_changes``)."""
        if not records:
            return
        now = _now()
        rows = [
            (
                agent_id,
                r.path,
                r.source,
                "accepted" if r.accepted else "rejected",
                json.dumps(list(r.flags)),
                r.reason,
                json.dumps(list(r.answers)),
                r.diff,
                turn_id,
                now,
            )
            for r in records
        ]

        def insert(conn: Any) -> None:
            conn.executemany(
                "INSERT INTO code_guarded_changes (agent_id, path, source, verdict, "
                "flags, reason, answers, diff, turn_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

        await self.db.run(insert)


async def guarded_changes(
    db: Database, agent_id: str, *, limit: int = MAX_LIST
) -> list[dict[str, Any]]:
    """The records of ``agent_id``, newest first. A change with a flag
    (``reach``, ``core``, ``operator_section``, ``judge``, ``goal``) keeps
    the flags, so the UI shows it first."""

    def select(conn: Any) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT id, path, source, verdict, flags, reason, answers, diff, "
            "turn_id, created_at FROM code_guarded_changes WHERE agent_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        return [
            {
                "id": r[0],
                "path": r[1],
                "source": r[2],
                "verdict": r[3],
                "flags": json.loads(r[4]),
                "reason": r[5],
                "answers": json.loads(r[6]),
                "diff": r[7],
                "turn_id": r[8],
                "created_at": r[9],
            }
            for r in rows
        ]

    return list(await db.run(select))


# The tools after which the diff check runs: they can change the tree with
# no judged file tool call.
COMMAND_TOOLS = frozenset(
    {"run_command", "git__restore", "code__reload", "code__test_invoke"}
)
# The tool before which the diff check runs: a rejected change must not
# enter a commit.
COMMIT_TOOLS = frozenset({"git__commit"})


@dataclass
class _Pending:
    path: str
    change: Change
    answers: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class GuardHooks(AbstractCapability[None]):
    """The guard of one turn (TASK-109).

    - Before a file tool call on a guarded path, it notes the change. The
      ``GuardJudge`` capabilities then judge it, and ``on_verdict`` adds
      each answer. A blocked call gets a record at once.
    - After a file tool call that the judges let run, the bytes of the
      tree become the accepted bytes, and the call gets a record.
    - After a command (``run_command``, ``git__restore``) and before a
      commit, the diff check runs. The result of a command names each
      rejected change.
    """

    checker: GuardChecker
    agent: Agent
    turn_id: int | None
    config: GuardConfig
    model: Model
    operator: str
    pending: dict[str, _Pending] = field(default_factory=dict)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def current(self, path: str) -> bytes | None:
        """The bytes of ``path`` in the tree, or ``None``."""
        tree = self.checker.repos.paths(self.agent.id).tree
        data = read_file(tree, path, MAX_READ, any_mode=True)
        return None if isinstance(data, Refusal) else data

    def on_verdict(self, verdict: ToolCallVerdict, question: str) -> None:
        """Note the answer of one judge. A block stores the record."""
        item = self.pending.get(verdict.tool_call_id)
        if item is None:
            return
        item.answers.append({"question": question, "answer": verdict.answer})
        if verdict.verdict == "allow":
            return
        self.pending.pop(verdict.tool_call_id, None)
        reason = (
            f"the judge answered yes: {question}"
            if verdict.answer == "yes"
            else f"the judge was not sure or failed: {question}"
        )
        record = GuardRecord(
            item.path,
            "tool",
            accepted=False,
            flags=guard.flags(item.change),
            reason=reason,
            answers=tuple(item.answers),
            diff=item.change.diff(),
        )
        task = asyncio.get_running_loop().create_task(
            self.checker.store(self.agent.id, [record], self.turn_id)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def before_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Note a guarded file change; run the diff check before a commit."""
        name = tool_def.name
        if name in COMMIT_TOOLS:
            await self.checker.check(
                self.agent, source="commit", turn_id=self.turn_id, model=self.model
            )
        elif name in guard.FILE_TOOLS:
            raw = args.get("path")
            if isinstance(raw, str):
                path = guard.clean_path(raw)
                if self.config.guarded(path):
                    old = await asyncio.to_thread(self.current, path)
                    new = guard.tool_new_bytes(name, old, args)
                    self.pending[call.tool_call_id] = _Pending(
                        path, Change(path, old, new)
                    )
        return args

    async def after_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        """Accept a judged file change; run the diff check after a command."""
        name = tool_def.name
        item = self.pending.pop(call.tool_call_id, None)
        if item is not None:
            await self.checker.accept_tool_write(self.agent, item.path, item.change.new)
            await self.checker.store(
                self.agent.id,
                [
                    GuardRecord(
                        item.path,
                        "tool",
                        accepted=True,
                        flags=guard.flags(item.change),
                        answers=tuple(item.answers),
                        diff=item.change.diff(),
                    )
                ],
                self.turn_id,
            )
            return result
        if name in COMMAND_TOOLS:
            records = await self.checker.check(
                self.agent, source="command", turn_id=self.turn_id, model=self.model
            )
            rejected = [r for r in records if not r.accepted]
            if rejected and isinstance(result, str):
                notes = "\n".join(f"- {r.path}: {r.reason}" for r in rejected)
                return (
                    f"{result}\n\nThe judge rejected these changes to guarded "
                    f"paths, and the app wrote the accepted bytes back:\n{notes}"
                )
        return result
