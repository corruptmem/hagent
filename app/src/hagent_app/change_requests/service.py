"""The change requests of code agents (design-code-first 7.3).

Terms:

- **Request**: one row of ``code_requests``. It holds the text of one
  request file at one commit (``change_requests/parse.py``).
- **Intake**: the step after each agent commit. It reads the three request
  files from the new commit, never from the working tree. Each new or
  changed file becomes a request.
- **Decision**: the answer of the operator: ``approved`` or ``rejected``.
  The app writes it to ``requests/decisions/<request ID>.toml``, removes the
  request file, commits both with the author ``operator``, and gives the
  decision to the wake service (wake reason ``request_decision``).

Rules:

- The intake reads a request file only as a blob of the commit, with the
  mode of a regular file (``100644`` or ``100755``) and at most
  ``MAX_REQUEST_BYTES``. A symlink of the commit (mode ``120000``) is
  refused. The commit of the agent holds only bytes that the app read with
  the rules of section 5.4 (``repos/agent_git.py``). So no request reads a
  file outside the tree.
- A file with the same blob as the last request of its kind adds nothing,
  unless the decision commit of that request removed the file. A changed
  file replaces the pending request (``superseded``). A file that a commit
  removes withdraws the pending request (``withdrawn``).
- An invalid request gets the status ``invalid`` and its problems. The
  commit result of the agent names them. The app sends no notice.
- No request changes a setting before the operator approves it. An
  approved core or ``OPERATOR.md`` request makes a new definition version
  through the agents service, as a change in the management UI does. The
  repository sync then renders ``core.toml`` or ``OPERATOR.md`` and commits
  it with the author ``operator``.
- An approved package request becomes ``applying``. The environment
  service merges, locks, builds and checks it in the background
  (``EnvService.apply_packages``). The lock diff goes into ``detail`` before
  the build. The approved files change only after the check passes; a
  failed step rejects the request with the error.
- The operator can edit a pending request. The edit gets the same
  validation, and the decision file holds the edited text.
- With the setting ``code_agents`` off, the intake reads nothing, and each
  route refuses with ``code_agents_off``.
"""

from __future__ import annotations

import asyncio
import difflib
import functools
import json
import logging
import secrets
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.agents.models import (
    AgentError,
    DefinitionInvalidError,
    VersionConflictError,
)
from hagent_app.agents.service import AgentReader
from hagent_app.agents.store import diff_definitions
from hagent_app.change_requests.parse import (
    DECISIONS_DIR,
    KINDS,
    MAX_REQUEST_BYTES,
    PATHS,
    PackagesRequest,
    RequestInvalidError,
    apply_core,
    apply_operator,
    decode,
    parse_core,
    parse_operator,
    parse_packages,
    problems_of,
)
from hagent_app.envs.builder import BuildError
from hagent_app.repos.agent_git import blob_id
from hagent_app.repos.git import BRANCH_REF, OPERATOR, GitError
from hagent_app.repos.render import toml_document
from hagent_app.repos.tree import Refusal, read_file, remove_path, write_file

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.models import Agent
    from hagent_app.agents.service import AgentService, DefinitionCheck
    from hagent_app.code.waker import Waker
    from hagent_app.envs.service import EnvService
    from hagent_app.http.events import ChangeEvents
    from hagent_app.repos.git import Git
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

TOPIC = "code_requests"
PENDING = "pending"
DECIDED = frozenset({"approved", "rejected"})
APPLYING = "applying"
STATUSES = (
    PENDING,
    APPLYING,
    "approved",
    "rejected",
    "superseded",
    "withdrawn",
    "invalid",
)
# The error of a package request that an app stop interrupted.
INTERRUPTED = "the app stopped before the package change ended; ask again"
# The git modes of a regular file. A symlink has 120000, a submodule 160000.
FILE_MODES = frozenset({"100644", "100755"})
MAX_NOTE_CHARS = 4000
# The longest reason in a notice.
NOTICE_REASON_CHARS = 200
MAX_LIST = 200
# The columns of a request row, in order.
_COLUMNS = (
    "id, agent_id, kind, status, commit_sha, blob, text, edited, reason, "
    "base_version, result_version, note, error, detail, created_at, "
    "updated_at, decided_at, decision_commit"
)

# Send one notice to the approvers: a tag (the request ID), the title and
# the text. It must not raise.
type Notify = Callable[[str, str, str], Awaitable[Any]]


class RequestError(Exception):
    """A refused action on a request. ``status`` is the HTTP status of the
    route, ``code`` a stable identifier."""

    def __init__(
        self, status: int, code: str, message: str, details: Any = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class RequestRow:
    """One row of ``code_requests``."""

    id: str
    agent_id: str
    kind: str
    status: str
    commit_sha: str
    blob: str
    text: str
    edited: str | None
    reason: str
    base_version: int | None
    result_version: int | None
    note: str | None
    error: str | None
    detail: dict[str, Any]
    created_at: str
    updated_at: str
    decided_at: str | None
    decision_commit: str | None

    @classmethod
    def from_row(cls, row: tuple[Any, ...]) -> RequestRow:
        """The request of one database row (``_COLUMNS``)."""
        values = list(row)
        values[13] = json.loads(values[13] or "{}")
        return cls(*values)

    @property
    def current_text(self) -> str:
        """The text that an approval applies: the edit, or the file text."""
        return self.edited if self.edited is not None else self.text

    @property
    def path(self) -> str:
        """The request file of the kind."""
        return PATHS[self.kind]

    def to_json(self) -> dict[str, Any]:
        """The request as JSON data for the management API."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "kind": self.kind,
            "path": self.path,
            "status": self.status,
            "commit": self.commit_sha,
            "text": self.text,
            "edited": self.edited,
            "reason": self.reason,
            "base_version": self.base_version,
            "result_version": self.result_version,
            "note": self.note,
            "error": self.error,
            "detail": self.detail,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "decided_at": self.decided_at,
            "decision_commit": self.decision_commit,
        }


@dataclass(frozen=True, slots=True)
class Parsed:
    """A validated request: the reason, and the new definition for a core
    or ``OPERATOR.md`` request (``None`` for packages)."""

    reason: str
    definition: AgentDefinition | None
    packages: PackagesRequest | None = None


def decision_path(request_id: str) -> str:
    """The decision file of a request."""
    return f"{DECISIONS_DIR}/{request_id}.toml"


_DECISION_HEADER = """\
# The decision of the operator on a change request (design-code-first 7.3).
# hagent writes this file. The request file is gone; write a new one to ask
# again.

"""


def decision_file(row: RequestRow) -> bytes:
    """The content of the decision file of a decided request."""
    data: dict[str, Any] = {
        "id": row.id,
        "kind": row.kind,
        "path": row.path,
        "status": row.status,
        "request_commit": row.commit_sha,
        "decided_at": row.decided_at,
        "reason": row.reason,
        "note": row.note,
        "error": row.error,
        "definition_version": row.result_version,
        "edited": row.edited is not None,
        "applied_text": row.edited if row.status == "approved" else None,
    }
    return (_DECISION_HEADER + toml_document(data)).encode()


def decision_wake(row: RequestRow) -> dict[str, Any]:
    """The data of the ``request_decision`` wake reason of a decision."""
    return {
        "request_id": row.id,
        "kind": row.kind,
        "status": row.status,
        "note": row.note,
        "error": row.error,
        "edited": row.edited is not None,
        "definition_version": row.result_version,
        "file": decision_path(row.id),
    }


class ChangeRequestService:
    """The intake, the reads and the edits of change requests."""

    def __init__(  # noqa: PLR0913 - keyword-only parts
        self,
        db: Database,
        repos: RepoService,
        *,
        enabled: Callable[[], bool],
        check: DefinitionCheck | None = None,
        notify: Notify | None = None,
        events: ChangeEvents | None = None,
    ) -> None:
        # The service reads agents only (AgentReader) and checks a
        # definition with the outside check of the agents area. The agent
        # tools reach it through the commit hook, so it must hold no
        # definition writer: ``RequestDecisions`` holds the writer.
        self._db = db
        self._repos = repos
        self._reader = AgentReader(db)
        self._check = check
        self._enabled = enabled
        self.notify = notify
        self._events = events
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def database(self) -> Database:
        """The app database."""
        return self._db

    def enabled(self) -> bool:
        """True when the setting ``code_agents`` is on."""
        return self._enabled()

    def lock(self, agent_id: str) -> asyncio.Lock:
        """The request lock of ``agent_id``: one intake or decision at a
        time."""
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    def publish(self, action: str, row: RequestRow) -> None:
        """Publish a change event of ``row``."""
        if self._events is not None:
            self._events.publish(
                TOPIC,
                action,
                row.id,
                {"agent_id": row.agent_id, "kind": row.kind, "status": row.status},
            )

    @property
    def repos(self) -> RepoService:
        """The repository service."""
        return self._repos

    async def code_agent(self, agent_id: str) -> Agent | None:
        """The live code agent ``agent_id``, or ``None``."""
        agent = await self._reader.get(agent_id)
        return agent if agent is not None and agent.definition.kind == "code" else None

    def _check_definition(self, definition: AgentDefinition) -> None:
        errors = self._check(definition) if self._check is not None else []
        if errors:
            msg = "the agent definition is not valid"
            raise DefinitionInvalidError(msg, errors)

    # ------------------------------------------------------------ intake

    async def intake(self, agent_id: str, commit: str) -> list[dict[str, Any]]:
        """Read the request files of ``commit`` of ``agent_id``. Return one
        entry for each new, changed or withdrawn request, for the commit
        result of the agent. Never raise: a failure is logged."""
        if not self._enabled():
            return []
        try:
            async with self.lock(agent_id):
                return await self._intake(agent_id, commit)
        except Exception:
            _LOG.exception("code agent %s: the request intake failed", agent_id)
            return []

    async def _intake(self, agent_id: str, commit: str) -> list[dict[str, Any]]:
        agent = await self.code_agent(agent_id)
        if agent is None:
            return []
        git = self._repos.git(agent_id)
        await self._retry_decisions(agent_id)
        entries = await _request_entries(git, commit)
        out: list[dict[str, Any]] = []
        for kind in KINDS:
            last = await self._db.run(
                functools.partial(_last, agent_id=agent_id, kind=kind)
            )
            entry = entries.get(PATHS[kind])
            if entry is None:
                if last is not None and last.status == PENDING:
                    row = await self._set_status(last.id, "withdrawn")
                    self.publish("withdrawn", row)
                    out.append(_entry(row))
                continue
            mode, blob = entry
            if (
                last is not None
                and last.blob == blob
                and not (last.status in DECIDED and last.decision_commit)
            ):
                continue
            row = await self._take(
                agent=agent,
                git=git,
                kind=kind,
                commit=commit,
                mode=mode,
                blob=blob,
                last=last,
            )
            out.append(_entry(row))
        return out

    async def _take(  # noqa: PLR0913 - one argument for each part of a file
        self,
        *,
        agent: Agent,
        git: Git,
        kind: str,
        commit: str,
        mode: str,
        blob: str,
        last: RequestRow | None,
    ) -> RequestRow:
        text = ""
        error: str | None = None
        reason = ""
        try:
            data = await _read_blob(git, mode, blob)
            text = decode(data)
            reason = self._parse(agent, kind, text).reason
        except RequestInvalidError as err:
            error = "; ".join(err.problems)
        except DefinitionInvalidError as err:
            error = "; ".join(problems_of(err))
        status = PENDING if error is None else "invalid"
        now = _now()
        row = RequestRow(
            id=secrets.token_hex(16),
            agent_id=agent.id,
            kind=kind,
            status=status,
            commit_sha=commit,
            blob=blob,
            text=text,
            edited=None,
            reason=reason,
            base_version=agent.version,
            result_version=None,
            note=None,
            error=error[:4000] if error is not None else None,
            detail={},
            created_at=now,
            updated_at=now,
            decided_at=None,
            decision_commit=None,
        )

        def insert(conn: sqlite3.Connection) -> None:
            if last is not None and last.status == PENDING and status == PENDING:
                conn.execute(
                    "UPDATE code_requests SET status = 'superseded', "
                    "updated_at = ? WHERE id = ? AND status = 'pending'",
                    (now, last.id),
                )
            conn.execute(
                f"INSERT INTO code_requests ({_COLUMNS}) VALUES "  # noqa: S608 - fixed columns
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*_values(row),),
            )

        await self._db.run(insert)
        if last is not None and last.status == PENDING and status == PENDING:
            self.publish("superseded", await self.row(last.id))
        self.publish("created", row)
        if status == PENDING:
            await self._send_notice(agent, row)
        return row

    async def _send_notice(self, agent: Agent, row: RequestRow) -> None:
        if self.notify is None:
            return
        what = {
            "core": "a change of its core settings",
            "operator": "a change of its operator instructions",
            "packages": "new Python packages",
        }[row.kind]
        title = "hagent: change request"
        cut = NOTICE_REASON_CHARS
        reason = row.reason if len(row.reason) <= cut else row.reason[: cut - 1] + "…"
        message = (
            f"The agent {agent.definition.name} asks for {what}. Reason: {reason} "
            "Open the Requests tab of the agent in hagent to decide."
        )
        try:
            await self.notify(row.id, title, message)
        except Exception:
            _LOG.exception("cannot send the notice of change request %s", row.id)

    def _parse(self, agent: Agent, kind: str, text: str) -> Parsed:
        """Validate the text of a request against the current definition,
        with the checks of the management API. Raise ``RequestInvalidError``
        or ``DefinitionInvalidError``."""
        if kind == "core":
            core = parse_core(text)
            new = apply_core(agent.definition, core.patch)
            self._check_definition(new)
            return Parsed(core.reason, new)
        if kind == "operator":
            operator = parse_operator(text)
            new = apply_operator(agent.definition, operator.text)
            self._check_definition(new)
            return Parsed(operator.reason, new)
        packages = parse_packages(text)
        return Parsed(packages.reason, None, packages)

    # ------------------------------------------------------------- reads

    async def row(self, request_id: str) -> RequestRow:
        """One request. Raise ``RequestError``."""
        row = await self._db.run(lambda c: _get(c, request_id))
        if row is None:
            raise RequestError(404, "request_not_found", "no request with this ID")
        return row

    async def get(self, agent_id: str, request_id: str) -> dict[str, Any]:
        """One request of ``agent_id`` with its change preview. Raise
        ``RequestError``."""
        row = await self.row(request_id)
        if row.agent_id != agent_id:
            raise RequestError(404, "request_not_found", "no request with this ID")
        agent = await self.code_agent(agent_id)
        data = row.to_json()
        data["preview"] = None if agent is None else self._preview(agent, row)
        return data

    def _preview(self, agent: Agent, row: RequestRow) -> dict[str, Any]:
        """The change that an approval makes now, against the current
        definition: the changed fields of a core request, the old and new
        text of an ``OPERATOR.md`` request, the packages of a package
        request. ``error`` says why the request does not apply now."""
        out: dict[str, Any] = {"version": agent.version}
        try:
            if row.kind == "core":
                new = apply_core(agent.definition, parse_core(row.current_text).patch)
                out["changes"] = [
                    {"path": c.path, "old": c.old, "new": c.new}
                    for c in diff_definitions(agent.definition, new)
                ]
            elif row.kind == "operator":
                old_text = agent.definition.operator_instructions or ""
                new_text = parse_operator(row.current_text).text
                out["old_text"] = old_text
                out["new_text"] = new_text
                out["diff"] = list(
                    difflib.unified_diff(
                        old_text.splitlines(),
                        new_text.splitlines(),
                        "OPERATOR.md (current)",
                        "OPERATOR.md (request)",
                        lineterm="",
                    )
                )
            else:
                parsed = parse_packages(row.current_text)
                out["packages"] = [p.to_json() for p in parsed.packages]
        except RequestInvalidError as err:
            out["error"] = "; ".join(err.problems)
        return out

    async def list(
        self, agent_id: str, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """The requests of ``agent_id``, newest first."""

        def run(conn: sqlite3.Connection) -> list[RequestRow]:
            where = "agent_id = ?"
            args: list[Any] = [agent_id]
            if status is not None:
                where += " AND status = ?"
                args.append(status)
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM code_requests WHERE {where} "  # noqa: S608 - fixed parts
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (*args, min(limit, MAX_LIST)),
            ).fetchall()
            return [RequestRow.from_row(r) for r in rows]

        return [r.to_json() for r in await self._db.run(run)]

    async def pending_count(self, agent_id: str) -> int:
        """The count of pending requests of ``agent_id``."""
        return int(
            await self._db.run(
                lambda c: c.execute(
                    "SELECT count(*) FROM code_requests WHERE agent_id = ? "
                    "AND status = 'pending'",
                    (agent_id,),
                ).fetchone()[0]
            )
        )

    # ------------------------------------------------------------- edits

    async def pending(self, agent_id: str, request_id: str) -> tuple[Agent, RequestRow]:
        """A pending request of ``agent_id`` and the agent. Raise
        ``RequestError``."""
        row = await self.row(request_id)
        if row.agent_id != agent_id:
            raise RequestError(404, "request_not_found", "no request with this ID")
        if row.status != PENDING:
            raise RequestError(
                409, "not_pending", f"the request is {row.status}, not pending"
            )
        agent = await self.code_agent(agent_id)
        if agent is None:
            raise RequestError(409, "not_code_agent", "the agent is not a code agent")
        return agent, row

    async def edit(self, agent_id: str, request_id: str, text: str) -> dict[str, Any]:
        """Replace the text of a pending request. The new text gets the
        validation of the intake. Raise ``RequestError``."""
        if len(text.encode()) > MAX_REQUEST_BYTES:
            raise RequestError(
                400,
                "invalid_body",
                f"the text is larger than {MAX_REQUEST_BYTES} bytes",
            )
        async with self.lock(agent_id):
            agent, row = await self.pending(agent_id, request_id)
            parsed = self.checked(agent, row.kind, text)
            now = _now()
            edited = None if text == row.text else text

            def run(conn: sqlite3.Connection) -> None:
                conn.execute(
                    "UPDATE code_requests SET edited = ?, reason = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'pending'",
                    (edited, parsed.reason, now, row.id),
                )

            await self._db.run(run)
            new = await self.row(row.id)
        self.publish("edited", new)
        return await self.get(agent_id, request_id)

    def checked(self, agent: Agent, kind: str, text: str) -> Parsed:
        """Validate a request text. Raise ``RequestError`` (422)."""
        try:
            return self._parse(agent, kind, text)
        except RequestInvalidError as err:
            raise RequestError(
                422, "request_invalid", "the request is not valid", err.problems
            ) from err
        except DefinitionInvalidError as err:
            raise RequestError(
                422, "request_invalid", "the request is not valid", problems_of(err)
            ) from err

    async def commit_decision(self, row: RequestRow) -> RequestRow:
        """Write the decision file, remove the request file when it still
        holds the decided request, and commit both as ``operator``. A
        failure is logged; the next intake tries again."""
        repos = self._repos
        paths = repos.paths(row.agent_id)
        if not paths.git_dir.is_dir():
            return row
        git = repos.git(row.agent_id)
        content = decision_file(row)
        target = decision_path(row.id)
        try:
            owner = await repos.owner_of(row.agent_id)
            async with repos.lock(row.agent_id):
                entries = await _request_entries(git, BRANCH_REF)
                held = entries.get(row.path, ("", ""))[1] == row.blob
                removed = [row.path] if held else []
                sha = await git.commit_files(
                    OPERATOR,
                    f"Decide the change request {row.id} ({row.status})",
                    {target: content},
                    removed=removed,
                )
                await asyncio.to_thread(
                    _update_tree, paths.tree, row, target, content, owner
                )
        except (GitError, OSError) as err:
            _LOG.warning(
                "code agent %s: cannot commit the decision of request %s: %s",
                row.agent_id,
                row.id,
                err,
            )
            return row
        commit = sha or await git.head() or ""

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE code_requests SET decision_commit = ? WHERE id = ?",
                (commit, row.id),
            )

        await self._db.run(run)
        return await self.row(row.id)

    async def _retry_decisions(self, agent_id: str) -> None:
        """Commit each decision of ``agent_id`` that has no decision commit
        yet (a failure before)."""
        rows = await self._db.run(
            lambda c: [
                RequestRow.from_row(r)
                for r in c.execute(
                    f"SELECT {_COLUMNS} FROM code_requests WHERE agent_id = ? "  # noqa: S608 - fixed columns
                    "AND status IN ('approved', 'rejected') "
                    "AND decision_commit IS NULL",
                    (agent_id,),
                ).fetchall()
            ]
        )
        for row in rows:
            await self.commit_decision(row)

    async def _set_status(self, request_id: str, status: str) -> RequestRow:
        now = _now()
        await self._db.run(
            lambda c: c.execute(
                "UPDATE code_requests SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, request_id),
            )
        )
        return await self.row(request_id)

    async def scan(self) -> int:
        """Run the intake on ``main`` of each code agent (at start). Return
        the count of new entries."""
        if not self._enabled():
            return 0
        count = 0
        for agent in await self._reader.list_agents():
            if agent.definition.kind != "code":
                continue
            paths = self._repos.paths(agent.id)
            if not paths.git_dir.is_dir():
                continue
            head = await self._repos.git(agent.id).head()
            if head is not None:
                count += len(await self.intake(agent.id, head))
        return count


class RequestDecisions:
    """The decisions of the operator: approve and reject.

    It holds the agents service (a definition writer), the wake service and
    the environment service. Only the management routes reach it, never an
    agent tool.
    """

    def __init__(
        self,
        requests: ChangeRequestService,
        agents: AgentService,
        *,
        waker: Callable[[], Waker | None] = lambda: None,
        envs: EnvService | None = None,
    ) -> None:
        self._requests = requests
        self._agents = agents
        self.waker = waker
        # The environment service: it applies an approved package request
        # (TASK-66.9.2). Without it, the app approves no package request.
        self.envs = envs
        self._tasks: set[asyncio.Task[None]] = set()

    async def approve(
        self, agent_id: str, request_id: str, *, base_version: int | None, note: str
    ) -> dict[str, Any]:
        """Approve a pending request and apply it. Raise ``RequestError``.

        ``base_version`` is the definition version that the operator saw in
        the preview: another version refuses the approval
        (``version_conflict``).
        """
        async with self._requests.lock(agent_id):
            agent, row = await self._requests.pending(agent_id, request_id)
            if base_version is not None and base_version != agent.version:
                raise RequestError(
                    409,
                    "version_conflict",
                    "the definition changed since the preview: check it again",
                    {"current_version": agent.version},
                )
            parsed = self._requests.checked(agent, row.kind, row.current_text)
            version: int | None = None
            if parsed.definition is not None:
                try:
                    updated = await self._agents.update(
                        agent_id, parsed.definition, base_version=agent.version
                    )
                except VersionConflictError as err:
                    raise RequestError(
                        409, "version_conflict", err.message, err.details
                    ) from err
                except DefinitionInvalidError as err:
                    raise RequestError(
                        422, "request_invalid", err.message, problems_of(err)
                    ) from err
                except AgentError as err:
                    # For example another agent has the requested name.
                    raise RequestError(409, err.code, err.message, err.details) from err
                version = updated.version
                # Render core.toml and OPERATOR.md now. The sync of the
                # change event does the same again and finds no change.
                await self._requests.repos.sync(agent_id)
            else:
                assert parsed.packages is not None  # noqa: S101 - packages kind
                return await self._start_packages(row, parsed.packages, note)
            decided = await self._decide(row, "approved", note, version=version)
        return decided.to_json()

    async def _start_packages(
        self, row: RequestRow, packages: PackagesRequest, note: str
    ) -> dict[str, Any]:
        """Mark an approved package request ``applying`` and start the
        change in the background: lock, lock diff, build, check, render.
        The caller holds the agent lock."""
        envs = self.envs
        if envs is None:
            raise RequestError(
                409, "not_supported", "the app cannot apply package requests now"
            )
        now = _now()
        await self._requests.database.run(
            lambda c: c.execute(
                "UPDATE code_requests SET status = 'applying', note = ?, "
                "updated_at = ? WHERE id = ? AND status = 'pending'",
                (note or None, now, row.id),
            )
        )
        started = await self._requests.row(row.id)
        self._requests.publish("applying", started)
        task = asyncio.get_running_loop().create_task(
            self._apply_packages(envs, started, packages)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return started.to_json()

    async def _apply_packages(
        self, envs: EnvService, row: RequestRow, packages: PackagesRequest
    ) -> None:
        """The change of an approved package request (design-code-first
        8.3). A failed lock or build rejects the request with the error."""

        async def locked(diff: dict[str, Any]) -> None:
            # The lock diff shows before the build starts.
            await self._set_detail(row.id, {"lock_diff": diff})

        try:
            diff = await envs.apply_packages(row.agent_id, packages.packages, locked)
        except BuildError as err:
            text = f"{err.stage}: {err.text}"[-4000:]
            async with self._requests.lock(row.agent_id):
                await self._decide(
                    await self._requests.row(row.id),
                    "rejected",
                    row.note or "",
                    error=text,
                    detail={"stage": err.stage},
                )
            return
        except Exception as err:
            _LOG.exception("code agent %s: the package change failed", row.agent_id)
            async with self._requests.lock(row.agent_id):
                await self._decide(
                    await self._requests.row(row.id),
                    "rejected",
                    row.note or "",
                    error=f"the package change failed: {type(err).__name__}",
                )
            return
        # Render env/pyproject.toml and env/uv.lock as operator.
        await self._requests.repos.sync(row.agent_id)
        async with self._requests.lock(row.agent_id):
            await self._decide(
                await self._requests.row(row.id),
                "approved",
                row.note or "",
                detail={"lock_diff": diff},
            )

    async def _set_detail(self, request_id: str, detail: dict[str, Any]) -> None:
        row = await self._requests.row(request_id)
        merged = {**row.detail, **detail}
        now = _now()
        await self._requests.database.run(
            lambda c: c.execute(
                "UPDATE code_requests SET detail = ?, updated_at = ? WHERE id = ?",
                (json.dumps(merged), now, request_id),
            )
        )
        self._requests.publish("locked", await self._requests.row(request_id))

    async def idle(self) -> None:
        """Wait until no package change runs. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)

    async def close(self) -> None:
        """Stop each running package change. Its request stays
        ``applying``; the next start rejects it (``INTERRUPTED``)."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _interrupted(self) -> None:
        """Reject each package request that an app stop left ``applying``."""
        rows = await self._requests.database.run(
            lambda c: [
                RequestRow.from_row(r)
                for r in c.execute(
                    f"SELECT {_COLUMNS} FROM code_requests "  # noqa: S608 - fixed columns
                    "WHERE status = 'applying'"
                ).fetchall()
            ]
        )
        for row in rows:
            async with self._requests.lock(row.agent_id):
                await self._decide(row, "rejected", row.note or "", error=INTERRUPTED)

    async def reject(
        self, agent_id: str, request_id: str, *, note: str
    ) -> dict[str, Any]:
        """Reject a pending request. Raise ``RequestError``."""
        async with self._requests.lock(agent_id):
            _agent, row = await self._requests.pending(agent_id, request_id)
            decided = await self._decide(row, "rejected", note)
        return decided.to_json()

    async def _decide(  # noqa: PLR0913 - keyword-only parts of a decision
        self,
        row: RequestRow,
        status: str,
        note: str,
        *,
        version: int | None = None,
        error: str | None = None,
        detail: Any = None,
    ) -> RequestRow:
        now = _now()
        merged = dict(row.detail)
        if isinstance(detail, dict):
            merged.update(detail)

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE code_requests SET status = ?, note = ?, error = ?, "
                "result_version = ?, detail = ?, decided_at = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('pending', 'applying')",
                (
                    status,
                    note or None,
                    error[:4000] if error else None,
                    version,
                    json.dumps(merged),
                    now,
                    now,
                    row.id,
                ),
            )

        await self._requests.database.run(run)
        decided = await self._requests.row(row.id)
        self._requests.publish("decided", decided)
        decided = await self._requests.commit_decision(decided)
        waker = self.waker()
        if waker is not None:
            await waker.request_decision(decided.agent_id, decision_wake(decided))
        return decided

    async def interrupted(self) -> None:
        """Reject each package request that an app stop left ``applying``."""
        await self._interrupted()


def _entry(row: RequestRow) -> dict[str, Any]:
    """The entry of a request for the commit result of the agent."""
    out: dict[str, Any] = {
        "id": row.id,
        "path": row.path,
        "status": row.status,
    }
    if row.error is not None:
        out["problems"] = row.error
    return out


def _values(row: RequestRow) -> tuple[Any, ...]:
    return (
        row.id,
        row.agent_id,
        row.kind,
        row.status,
        row.commit_sha,
        row.blob,
        row.text,
        row.edited,
        row.reason,
        row.base_version,
        row.result_version,
        row.note,
        row.error,
        json.dumps(row.detail),
        row.created_at,
        row.updated_at,
        row.decided_at,
        row.decision_commit,
    )


def _get(conn: sqlite3.Connection, request_id: str) -> RequestRow | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM code_requests WHERE id = ?",  # noqa: S608 - fixed columns
        (request_id,),
    ).fetchone()
    return None if row is None else RequestRow.from_row(row)


def _last(conn: sqlite3.Connection, *, agent_id: str, kind: str) -> RequestRow | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM code_requests WHERE agent_id = ? AND kind = ? "  # noqa: S608 - fixed columns
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (agent_id, kind),
    ).fetchone()
    return None if row is None else RequestRow.from_row(row)


async def _request_entries(git: Git, commit: str) -> dict[str, tuple[str, str]]:
    """The entries of the request files at ``commit``: path to git mode and
    object name. ``ls-tree`` reads the commit, never the working tree."""
    out = await git.run(
        "ls-tree",
        "-z",
        "--full-tree",
        commit,
        "--",
        *(f":(literal){p}" for p in PATHS.values()),
    )
    found: dict[str, tuple[str, str]] = {}
    for record in out.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        parts = meta.decode().split(" ")
        if len(parts) != 3:  # noqa: PLR2004 - mode, type and object name
            continue
        mode, _kind, sha = parts
        found[name.decode("utf-8", "surrogateescape")] = (mode, sha)
    return found


async def _read_blob(git: Git, mode: str, blob: str) -> bytes:
    """The bytes of a request blob. Raise ``RequestInvalidError`` for an
    entry that is not a regular file or that is too large."""
    if mode not in FILE_MODES:
        msg = "the request file is not a regular file (a symlink or a folder)"
        raise RequestInvalidError([msg])
    size = int((await git.text("cat-file", "-s", blob)).strip() or 0)
    if size > MAX_REQUEST_BYTES:
        msg = f"the file is larger than {MAX_REQUEST_BYTES // 1024} KiB"
        raise RequestInvalidError([msg])
    return await git.run("cat-file", "blob", blob, max_output=MAX_REQUEST_BYTES)


def _update_tree(
    tree: Path, row: RequestRow, target: str, content: bytes, owner: int | None
) -> None:
    """Write the decision file into the working tree, and remove the
    request file when it still holds the decided bytes. The read follows
    the rules of section 5.4."""
    write_file(tree, target, content, owner)
    current = read_file(tree, row.path, MAX_REQUEST_BYTES, any_mode=True)
    if isinstance(current, Refusal):
        return
    if blob_id(current, len(row.blob)) == row.blob:
        remove_path(tree, row.path)
