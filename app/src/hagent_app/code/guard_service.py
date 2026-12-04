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
import os
import secrets
import shutil
import stat
import tomllib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import SkipToolExecution
from pydantic_ai.messages import ToolCallPart, ToolReturn
from pydantic_ai.models import Model
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_ai_harness.tool_call_judge import ToolCallVerdict

from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.service import AgentReader
from hagent_app.agents.store import parse_definition
from hagent_app.code import guard
from hagent_app.code.goal import operator_sha as goal_operator_sha
from hagent_app.code.guard import Change, GuardConfig, Verdict
from hagent_app.repos.accepted import (
    MAX_FILES,
    AcceptedView,
    Snapshot,
    read_record,
    scan,
)
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    core_of,
    definition_data,
    operator_section,
)
from hagent_app.repos.tree import Refusal, read_file, remove_path, write_file
from hagent_app.skills_library import shadowed_name

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The sources of a record.
SOURCES = ("tool", "command", "commit", "turn_start", "reload")
# The largest guarded file that the guard reads.
MAX_READ = 4 * 1024 * 1024

# The definition checks of the app (``agents.component.DefinitionChecker``).
type DefinitionCheck = Callable[[AgentDefinition], list[dict[str, Any]]]
ENV_PYPROJECT = "env/pyproject.toml"
ENV_LOCK = "env/uv.lock"


@dataclass(frozen=True, slots=True)
class Applied:
    """The result of the application of an accepted change: a note (for
    example the new definition version), or the error that takes the
    change back."""

    note: str = ""
    error: str | None = None


# Called after an accepted change, outside the repository lock: the
# agent, the change and its flags. It applies the change, for example an
# accepted core as a new definition version.
type AfterAccept = Callable[[Agent, Change, tuple[str, ...]], Awaitable[Applied]]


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
    applied: str = ""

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
            "applied": self.applied,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _project(data: bytes) -> dict[str, Any]:
    return tomllib.loads(data.decode("utf-8"))


def env_problem(change: Change) -> str | None:
    """The reason that rejects a change of ``env/pyproject.toml``, or
    ``None``. Only the list ``[project].dependencies`` may change: the app
    takes it, locks it with the minimum package age, and builds it."""
    if change.new is None or change.old is None:
        return "env/pyproject.toml cannot go away"
    try:
        old = _project(change.old)
        new = _project(change.new)
    except UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError, RecursionError:
        return "env/pyproject.toml is not valid TOML"
    deps = new.get("project", {}).get("dependencies")
    if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
        return "[project].dependencies of env/pyproject.toml must be a list of texts"
    for data in (old, new):
        project = data.get("project")
        if isinstance(project, dict):
            project.pop("dependencies", None)
    if old != new:
        return (
            "only [project].dependencies of env/pyproject.toml can change; the "
            "app writes the rest"
        )
    return None


def restore(tree: Path, path: str, data: bytes | None, owner: int | None) -> None:
    """Write ``data`` to ``path`` of ``tree`` (``None``: remove the path).
    An entry in the way (a symlink or a file at a folder of the path, a
    folder at the path) goes first. Nothing follows a symlink."""
    parts = path.split("/")
    for index in range(1, len(parts)):
        prefix = "/".join(parts[:index])
        try:
            info = os.lstat(tree / prefix)
        except FileNotFoundError:
            break
        if not stat.S_ISDIR(info.st_mode):
            remove_path(tree, prefix)
            break
    if data is None:
        remove_path(tree, path)
        return
    try:
        info = os.lstat(tree / path)
    except FileNotFoundError:
        pass
    else:
        if stat.S_ISDIR(info.st_mode):
            remove_path(tree, path)
    write_file(tree, path, data, owner)


def _toml_problem(data: bytes) -> str | None:
    try:
        tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return "agent.toml is not UTF-8"
    except (tomllib.TOMLDecodeError, ValueError, RecursionError) as err:
        return f"agent.toml is not valid TOML: {str(err)[:200]}"
    return None


# The private skills of the accepted snapshot, outside the tree (TASK-109).
SKILLS_PREFIX = ".agents/skills/"
ACCEPTED_SKILLS = "accepted-skills"


def _publish(target: Path, files: Mapping[str, bytes]) -> None:
    """Make ``target`` hold ``files`` and nothing else. It writes a new
    folder and swaps it in, so a reader sees the old or the new set."""
    new = target.with_name(f"{target.name}.new-{secrets.token_hex(6)}")
    new.mkdir(mode=0o700)
    try:
        for rel, data in files.items():
            parts = rel.split("/")
            if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
                continue
            path = new.joinpath(*parts)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(data)
        old = target.with_name(f"{target.name}.old-{secrets.token_hex(6)}")
        if target.exists():
            target.rename(old)
        new.rename(target)
        shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise


class GuardCheckError(RuntimeError):
    """The diff check failed. Each gate after it (a commit, a reload, a test
    run) refuses until a check passes: a failed check never lets an
    unjudged change through."""


@dataclass
class GuardChecker:
    """The diff check of the guarded paths of each code agent.

    ``model`` gives the judge model of an agent (the installation setting
    ``guard_judge_model``, with the meter purpose ``guard_judge``). ``check_definition``
    holds the definition checks of the app. ``after_accept`` runs after
    each accepted change.
    """

    db: Database
    repos: RepoService
    model: Callable[[Agent], Model] | None = None
    check_definition: DefinitionCheck | None = None
    after_accept: AfterAccept | None = None
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _publish_locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    async def publish_skills(
        self, agent_id: str, view: AcceptedView | None = None
    ) -> Path:
        """Write the accepted private skills of ``agent_id`` to a folder of
        the app outside the tree and return it: the private skills of a
        turn come from it (``turn_skills``)."""
        if view is None:
            view = await self.view(agent_id)
        files = {p: d for p, d in view.files.items() if p.startswith(SKILLS_PREFIX)}
        target = self.repos.paths(agent_id).base / ACCEPTED_SKILLS
        async with self._publish_lock(agent_id):
            await asyncio.to_thread(_publish, target, files)
        return target

    def _publish_lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._publish_locks.get(agent_id)
        if lock is None:
            lock = self._publish_locks[agent_id] = asyncio.Lock()
        return lock

    async def view(self, agent_id: str) -> AcceptedView:
        """The accepted bytes of the guarded paths of ``agent_id``. It takes
        no lock: a caller may hold the repository lock."""
        snap, config = await self.snapshot(agent_id)
        files: dict[str, bytes] = {}
        for path in snap.record:
            if not config.guarded(path):
                continue
            data = await snap.read(path)
            if data is not None:
                files[path] = data
        return AcceptedView(config.guarded, files)

    async def snapshot(self, agent_id: str) -> tuple[Snapshot, GuardConfig]:
        """The accepted snapshot and the judge configuration of its
        ``agent.toml``."""
        paths = self.repos.paths(agent_id)
        git = self.repos.git(agent_id)
        main_toml = await git.blob(AGENT_TOML)
        first = guard.config_of(main_toml)
        snap = await Snapshot.load(git, paths.git_dir, first.guarded)
        return snap, guard.config_of(await snap.read(AGENT_TOML))

    def judge(self, agent: Agent) -> tuple[Model | None, str]:
        """The judge model of ``agent``, or ``None`` and the reason. A
        failure to build the model (for example a judge model that the
        allowed models do not allow) is no error of the caller: each
        guarded change is then rejected (fail closed)."""
        if self.model is None:
            return None, "no judge model"
        try:
            return self.model(agent), ""
        except Exception as err:
            _LOG.warning("code agent %s: no judge model: %s", agent.id, err)
            return None, f"the app cannot build the judge model: {err}"[:500]

    async def _operator_sha(self, agent_id: str) -> str | None:
        """The hash of the operator instructions of the live version of
        ``agent_id``, or ``None`` when the app cannot read them."""
        try:
            agent = await AgentReader(self.db).get(agent_id)
            if agent is None:
                return None
            return goal_operator_sha(await self.repos.operator_instructions(agent))
        except Exception:
            _LOG.exception("code agent %s: no operator hash", agent_id)
            return None

    async def current(self, agent: Agent) -> Agent:
        """The live version of ``agent``: an accepted change of ``[core]``
        or of the operator section makes a new definition version."""
        return await AgentReader(self.db).get(agent.id) or agent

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
    ) -> tuple[Snapshot, GuardConfig, list[Change | tuple[str, str]]]:
        """The changes of the guarded paths since the accepted snapshot. A
        refused change is a pair: the path and the reason. When the scan
        stops at ``MAX_FILES``, each changed file that it found is refused
        (the check fails closed), and a file past the stop is not
        removed."""
        snap, config = await self.snapshot(agent_id)
        tree = self.repos.paths(agent_id).tree
        found = await asyncio.to_thread(scan, tree, config.paths, config.guarded)
        full = len(found) >= MAX_FILES
        out: list[Change | tuple[str, str]] = []
        paths = set(found) if full else set(found) | set(snap.record)
        for path in sorted(p for p in paths if config.guarded(p)):
            if path == guard.GOAL_PATH:
                # The brain folder belongs to the app: no command writes it.
                continue
            new = found.get(path)
            if isinstance(new, Refusal):
                if new.reason != "missing":
                    reason = f"the app refused to read the file ({new.reason})"
                    out.append((path, reason))
                    continue
                new = None
            old = await snap.read(path)
            if old == new:
                continue
            if full:
                reason = f"the guarded paths hold more than {MAX_FILES} files"
                out.append((path, reason))
            else:
                out.append(Change(path, old, new))
        return snap, config, out

    def deterministic(self, agent: Agent, change: Change) -> str | None:
        """The reason that rejects ``change`` with no judge call, or
        ``None``."""
        reason: str | None = None
        if change.path == AGENT_TOML:
            reason = self._agent_toml_problem(agent, change)
        elif change.path == AGENTS_MD and change.new is None:
            reason = "AGENTS.md cannot go away"
        elif change.path == ENV_LOCK:
            reason = (
                "the app writes env/uv.lock: change the dependencies in "
                "env/pyproject.toml, and the app locks and builds them"
            )
        elif change.path == ENV_PYPROJECT:
            reason = env_problem(change)
        else:
            name = shadowed_name(change.path, change.new)
            if name is not None:
                # TASK-115: a private skill wins over a library or app skill
                # of the same name, so it could replace the advice of the
                # operator. Fail closed: no judge call.
                reason = (
                    f"the skill name {name!r} belongs to a library skill or an "
                    "app skill: give the private skill another name"
                )
        if reason is None and change.diff().endswith(guard.CUT_NOTE):
            reason = (
                f"the diff is longer than {guard.MAX_DIFF_CHARS} characters, "
                "so the judge cannot see all of it: make smaller changes"
            )
        return reason

    def _agent_toml_problem(self, agent: Agent, change: Change) -> str | None:  # noqa: PLR0911 - one return for each refusal
        if change.new is None:
            return "agent.toml cannot go away"
        problem = _toml_problem(change.new)
        if problem is not None:
            return problem
        core = core_of(change.new)
        if core == (core_of(change.old) if change.old is not None else None):
            return None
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
        ``self.model``). Return the records. Raise ``GuardCheckError`` when
        the check fails: the caller must block its gate."""
        if not self.repos.paths(agent.id).git_dir.exists():
            return []
        missing = ""
        if model is None:
            model, missing = self.judge(agent)
        async with self._lock(agent.id):
            try:
                return await self._check(agent, source, turn_id, model, missing)
            except Exception as err:
                _LOG.exception("code agent %s: the diff check failed", agent.id)
                msg = f"the diff check of the guarded files failed: {err}"[:500]
                raise GuardCheckError(msg) from err

    async def _check(
        self,
        agent: Agent,
        source: str,
        turn_id: int | None,
        model: Model | None,
        missing: str = "",
    ) -> list[GuardRecord]:
        snap, config, changes = await self.changes(agent.id)
        if not changes:
            return []
        operator = await self.operator(agent, snap)
        records: list[GuardRecord] = []
        calls = 0
        for item in changes:
            if isinstance(item, tuple):
                path, refused = item
                change = Change(path, await snap.read(path), None)
                record = GuardRecord(path, source, accepted=False, reason=refused)
                if await self._reject(agent, snap, change, None):
                    records.append(record)
                continue
            change = item
            marks = guard.flags(change, agent.definition)
            reason = self.deterministic(agent, change)
            verdict: Verdict
            if reason is not None:
                verdict = Verdict(accepted=False, reason=reason)
            elif model is None:
                verdict = Verdict(accepted=False, reason=missing or "no judge model")
            elif calls + len(config.questions) > guard.MAX_JUDGE_CALLS_PER_CHECK:
                verdict = Verdict(
                    accepted=False,
                    reason=(
                        "the check reached its limit of "
                        f"{guard.MAX_JUDGE_CALLS_PER_CHECK} judge calls"
                    ),
                )
            else:
                calls += len(config.questions)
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
            if verdict.accepted:
                done = await self._accept(agent, snap, change, record)
            else:
                done = (
                    record
                    if await self._reject(agent, snap, change, change.new)
                    else None
                )
            if done is None:
                done = await self._settle(agent, change.path, source, change.diff())
            if done is not None:
                records.append(done)
        await self.store(agent.id, records, turn_id)
        return records

    async def _settle(
        self, agent: Agent, path: str, source: str, diff: str
    ) -> GuardRecord | None:
        """The tree or the record of ``path`` changed during the judge call.
        Write the accepted bytes of the record now back, so that no
        unjudged bytes stay in the tree. Return the rejection record, or
        ``None`` when the tree already holds the accepted bytes (for example
        after a write of the app)."""
        async with self.repos.lock(agent.id):
            sha = (read_record(self.repos.paths(agent.id).git_dir) or {}).get(path)
            git = self.repos.git(agent.id)
            accepted = None if sha is None else await git.read_blob(sha)
            tree = self.repos.paths(agent.id).tree
            current = await asyncio.to_thread(
                read_file, tree, path, MAX_READ, any_mode=True
            )
            missing = isinstance(current, Refusal) and current.reason == "missing"
            if (accepted is None and missing) or current == accepted:
                return None
            await self._restore(agent, path, accepted)
        return GuardRecord(
            path,
            source,
            accepted=False,
            reason="the file changed during the judge call; the app wrote the "
            "accepted bytes back",
            diff=diff,
        )

    async def accept_tool_write(
        self, agent: Agent, record: GuardRecord, change: Change, turn_id: int | None
    ) -> GuardRecord | None:
        """After a judged file tool call that the judges let run: accept
        the change when the tree holds the bytes that the judges saw. Else
        the tree or the record changed meanwhile: the accepted bytes go back
        to the tree and the call gets a rejection record. Return the
        record, or ``None`` when the tree holds the accepted bytes."""
        async with self._lock(agent.id):
            snap, _config = await self.snapshot(agent.id)
            # The judges saw the diff from the tree. Accept only when the
            # tree held the accepted bytes then.
            done = None
            if await snap.read(change.path) == change.old:
                done = await self._accept(agent, snap, change, record)
            if done is None:
                done = await self._settle(agent, change.path, "tool", record.diff)
            if done is not None:
                await self.store(agent.id, [done], turn_id)
            return done

    async def _accept(
        self, agent: Agent, snap: Snapshot, change: Change, record: GuardRecord
    ) -> GuardRecord | None:
        """Accept ``change``: when the tree and the record still hold the
        bytes of the check, the new bytes become the accepted bytes. Then
        ``after_accept`` applies the change. A failure there takes the
        change back. Return the record, or ``None`` for a change that
        changed again since the check."""
        sha = snap.record.get(change.path)
        async with self.repos.lock(agent.id):
            if not await self._still(agent, snap, change, sha):
                return None
            await snap.accept(change.path, change.new)
        if self.after_accept is None:
            return record
        try:
            applied = await self.after_accept(
                await self.current(agent), change, record.flags
            )
        except Exception as err:
            _LOG.exception("code agent %s: cannot apply %s", agent.id, change.path)
            applied = Applied(error=f"the app cannot apply the change: {err}")
        if applied.error is None:
            return replace(record, applied=applied.note)
        async with self.repos.lock(agent.id):
            await self._restore(agent, change.path, change.old)
            await snap.accept(change.path, change.old)
        return replace(record, accepted=False, reason=applied.error)

    async def _reject(
        self, agent: Agent, snap: Snapshot, change: Change, seen: bytes | None
    ) -> bool:
        """Write the accepted bytes back, when the tree and the record
        still hold the bytes of the check (``seen``: the tree bytes, or
        ``None`` for a refused file, which is always written back)."""
        sha = snap.record.get(change.path)
        async with self.repos.lock(agent.id):
            if snap.sha(change.path) != sha:
                return False
            if seen is not None and not await self._still(
                agent, snap, Change(change.path, change.old, seen), sha
            ):
                return False
            await self._restore(agent, change.path, change.old)
        _LOG.warning(
            "code agent %s: rejected a change of %s; wrote the accepted bytes back",
            agent.id,
            change.path,
        )
        return True

    async def _still(
        self, agent: Agent, snap: Snapshot, change: Change, sha: str | None
    ) -> bool:
        """True when the record holds ``sha`` and the tree ``change.new``."""
        if snap.sha(change.path) != sha:
            return False
        tree = self.repos.paths(agent.id).tree
        current = await asyncio.to_thread(
            read_file, tree, change.path, MAX_READ, any_mode=True
        )
        if isinstance(current, Refusal):
            return current.reason == "missing" and change.new is None
        return current == change.new

    async def _restore(self, agent: Agent, path: str, data: bytes | None) -> None:
        """Write ``data`` to ``path`` (``None``: remove it). The caller
        holds the repository lock."""
        tree = self.repos.paths(agent.id).tree
        owner = await self.repos.owner_of(agent.id)
        await asyncio.to_thread(restore, tree, path, data, owner)

    async def store(
        self, agent_id: str, records: Sequence[GuardRecord], turn_id: int | None
    ) -> None:
        """Store ``records`` (table ``code_guarded_changes``) with the hash
        of the operator section in effect after the decision
        (``operator_sha``): the UI marks a change of the section."""
        if not records:
            return
        now = _now()
        sha = await self._operator_sha(agent_id)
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
                r.applied,
                turn_id,
                now,
                sha,
            )
            for r in records
        ]

        def insert(conn: Any) -> None:
            conn.executemany(
                "INSERT INTO code_guarded_changes (agent_id, path, source, verdict, "
                "flags, reason, answers, diff, applied, turn_id, created_at, "
                "operator_sha) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

        await self.db.run(insert)


# The tools after which the diff check runs: they can change the tree with
# no judged file tool call.
COMMAND_TOOLS = frozenset(
    {
        "run_command",
        "git__restore",
        "code__reload",
        "code__test_invoke",
        "create_directory",
    }
)
# The tools before which the diff check runs: a rejected change must not
# enter a commit or a one-off run. ``code__reload`` checks in the runtime.
# The tools that run the diff check before they run. A command runs in place
# on the tree (TASK-87), so it starts only on the accepted bytes of the
# guarded paths, as the copies of a commit and a one-off run do.
BEFORE_TOOLS = frozenset({"git__commit", "code__test_invoke", "run_command"})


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
    model: Model | None
    operator: str
    # Why there is no judge model (``model`` is ``None``): each guarded
    # file tool call is then refused.
    missing: str = ""
    # The accepted text of AGENTS.md for the instructions of the turn.
    accepted_agents: str | None = None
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
            flags=guard.flags(item.change, self.agent.definition),
            reason=reason,
            answers=tuple(item.answers),
            diff=item.change.diff(),
        )
        task = asyncio.get_running_loop().create_task(
            self.checker.store(self.agent.id, [record], self.turn_id)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _refuse(self, change: Change) -> None:
        """Skip a call whose change a deterministic check rejects (for
        example ``agent.toml`` that is not valid TOML), with no judge call.
        The record is stored."""
        if self.model is None:
            reason: str | None = self.missing or "no judge model"
        elif change.path == guard.GOAL_PATH:
            return
        else:
            reason = self.checker.deterministic(self.agent, change)
        if reason is None:
            return
        record = GuardRecord(
            change.path,
            "tool",
            accepted=False,
            flags=guard.flags(change, self.agent.definition),
            reason=reason,
            diff=change.diff(),
        )
        task = asyncio.get_running_loop().create_task(
            self.checker.store(self.agent.id, [record], self.turn_id)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        raise SkipToolExecution(
            ToolReturn(return_value=f"The app refused this change: {reason}")
        )

    async def _refresh(self, records: Sequence[GuardRecord]) -> None:
        """Read the agent again after an applied change: the next apply
        builds on the new definition version. Publish the accepted skills
        again after a change of a skill."""
        if any(r.accepted and r.applied for r in records):
            self.agent = await self.checker.current(self.agent)
        if any(r.path.startswith(SKILLS_PREFIX) for r in records):
            try:
                await self.checker.publish_skills(self.agent.id)
            except Exception:
                _LOG.exception(
                    "code agent %s: cannot publish the skills", self.agent.id
                )

    async def drain(self) -> None:
        """Wait for the records of the blocked calls."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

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
        if name in BEFORE_TOOLS:
            try:
                records = await self.checker.check(
                    self.agent,
                    source="commit" if name == "git__commit" else "command",
                    turn_id=self.turn_id,
                    model=self.model,
                )
            except GuardCheckError as err:
                # A failed check blocks the commit, the one-off run and the
                # command.
                raise SkipToolExecution(
                    ToolReturn(
                        return_value=f"Error (guard): {err}. The app runs the "
                        "check again at the next command, commit or turn."
                    )
                ) from err
            await self._refresh(records)
        elif name in guard.FILE_TOOLS:
            raw = args.get("path")
            if isinstance(raw, str):
                path = guard.clean_path(raw)
                if self.config.guarded(path):
                    old = await asyncio.to_thread(self.current, path)
                    new = guard.tool_new_bytes(name, old, args)
                    change = Change(path, old, new)
                    if old is not None or new is not None:
                        self._refuse(change)
                        self.pending[call.tool_call_id] = _Pending(path, change)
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
        if item is not None and item.path == guard.GOAL_PATH:
            # The app wrote the goal file (``GoalState.write_file``) or the
            # call failed; the brain folder has no accepted snapshot.
            if isinstance(result, str) and result.startswith("The app wrote"):
                await self.checker.store(
                    self.agent.id,
                    [
                        GuardRecord(
                            item.path,
                            "tool",
                            accepted=True,
                            flags=guard.flags(item.change, self.agent.definition),
                            answers=tuple(item.answers),
                            diff=item.change.diff(),
                        )
                    ],
                    self.turn_id,
                )
            return result
        if item is not None:
            record = GuardRecord(
                item.path,
                "tool",
                accepted=True,
                flags=guard.flags(item.change, self.agent.definition),
                answers=tuple(item.answers),
                diff=item.change.diff(),
            )
            done = await self.checker.accept_tool_write(
                self.agent, record, item.change, self.turn_id
            )
            if done is not None and not done.accepted:
                result = f"{result}\n\nThe app took this change back: {done.reason}"
            await self._refresh([] if done is None else [done])
        if name in COMMAND_TOOLS or name == "remove_path":
            # A removal of a folder changes each guarded file below it.
            try:
                records = await self.checker.check(
                    self.agent,
                    source="command",
                    turn_id=self.turn_id,
                    model=self.model,
                )
            except GuardCheckError as err:
                note = (
                    f"\n\nError (guard): {err}. Commits, reloads and test "
                    "runs wait until a check passes."
                )
                return f"{result}{note}" if isinstance(result, str) else result
            await self._refresh(records)
            rejected = [r for r in records if not r.accepted]
            if rejected and isinstance(result, str):
                notes = "\n".join(f"- {r.path}: {r.reason}" for r in rejected)
                return (
                    f"{result}\n\nThe judge rejected these changes to guarded "
                    f"paths, and the app wrote the accepted bytes back:\n{notes}"
                )
        return result
