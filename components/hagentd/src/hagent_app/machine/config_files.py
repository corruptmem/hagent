"""The changes of the config files of HA (TASK-300, design-machine section
5.20).

``ConfigFileChanges`` serves the channel. An agent with the switch
``tools.config_files`` sends a change of one or more files. It is a harness
request of the kind ``file_change``. A person sees the difference and decides
(``file_decisions.py``). No right and no setting lets an agent write with no
question, and nothing here approves.

The integration does the work on the files (``ha/config_files.py``,
``docs/link.md``). It writes all files of a change or none, and only when each
one still has the content that the person saw as the old one.

``finish`` ends each write. When the app does not learn the result (a lost
answer, a stop), the row keeps ``started``. ``settle`` then asks the
integration for the result with the ID of the operation. The integration keeps
the results on the disk, so it also knows them after a restart of HA.

The content can hold secrets. So no log line and no audit row holds it. The audit
row has the paths and the digests.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from hagent_app.ha.config_files import (
    MAX_CHANGE_BYTES,
    MAX_FILES,
    FileError,
    FilesLink,
    check_content,
    digest,
    parse_path,
)
from hagent_app.machine.file_change import FileChange, FileRow, needs_of
from hagent_app.machine.grants import RequestError, parse_reason
from hagent_app.machine.inbox import insert_item, iso
from hagent_app.machine.messages import Messages
from hagent_app.machine.operations import (
    audited,
    denied,
    end_operation,
    person_who,
)
from hagent_app.machine.request_kinds import FILE_KIND
from hagent_app.machine.requests import (
    OPERATOR,
    Requests,
    access_of,
    check_limits,
    end,
    find,
    insert_request,
    open_twin,
    parse_inbox,
    request_id,
    request_json,
    set_access,
    undo_row,
)
from hagent_app.storage.database import transaction
from hagent_app.tools.audit import MACHINE_ORIGIN
from hagent_app.tools.config_file_tools import GROUP, PROPOSE

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.agents.models import Agent
    from hagent_app.ha import HAClient
    from hagent_app.tools.audit import AuditLog

_LOG = logging.getLogger(__name__)

# The integration stops its check after 180 s. Another check can run first.
CHECK_SECONDS: Final = 240.0
STATUS_SECONDS: Final = 10.0
# The states of an operation with a known end. ``cut``: another program changed a file
# during the write, and the others have their old content.
ENDED: Final = frozenset({"done", "refused", "cut"})
UNDONE_EVENT: Final = "file_change_undone"
REFUSED_EVENT: Final = "file_change_refused"
_FIELDS: Final = frozenset({"files", "reason", "inbox"})
_FILE_FIELDS: Final = frozenset({"path", "base", "content"})
_NO_RIGHT: Final = (
    "the agent does not have the right to the config files; ask for it with a "
    "request of the kind config_files"
)
# The refusals that the agent can do something about. It gets an item then.
_FOR_AGENT: Final = frozenset(
    {"changed", "closed_include", "closed_path", "cut", "invalid", "too_large"}
)

# A file with its content before and after.
type Content = tuple[str, str | None, str | None]


class UnsureError(RequestError):
    """The app does not know if HA has the change."""

    def __init__(self) -> None:
        msg = (
            "Home Assistant did not answer the write. hagent asks for the result "
            "again and again, and records it. Until then, it starts no other "
            "change of the config files"
        )
        super().__init__("ha_unavailable", msg)


@dataclass(frozen=True, slots=True)
class FileParts:
    """The app services of the config files."""

    reader: AgentReader
    link: FilesLink
    ha: HAClient
    audit: Callable[[], AuditLog | None]
    messages: Messages
    requests: Requests
    # Count one HA call of the agent. Raise ``RequestError`` at the limit.
    count: Callable[[str], None]


def refusal(err: FileError) -> RequestError:
    return RequestError(err.channel_code, err.message)


def parse_files(value: Any) -> list[dict[str, Any]]:
    """Check the files of a proposal, with no look at HA. Raise
    ``RequestError``."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_FILES:
        msg = f"files must be a list of 1 to {MAX_FILES} files"
        raise RequestError("bad_request", msg)
    found: dict[str, dict[str, Any]] = {}
    total = 0
    for item in value:
        if not isinstance(item, Mapping) or set(item) != _FILE_FIELDS:
            msg = "each file is an object with the fields path, base and content"
            raise RequestError("bad_request", msg)
        base, content = item["base"], item["content"]
        if not isinstance(base, str | None) or not isinstance(content, str | None):
            msg = (
                "base is the digest that you read, or null for a new file. content is "
                "the whole new content, or null to delete the file"
            )
            raise RequestError("bad_request", msg)
        if base is None and content is None:
            msg = "a file with no base needs content"
            raise RequestError("bad_request", msg)
        if content is not None and not content.strip():
            msg = "content is empty; use null to delete the file"
            raise RequestError("bad_request", msg)
        try:
            parts = parse_path(item["path"], write=True)
            if content is not None:
                check_content(parts, content, None if base is None else content)
        except FileError as err:
            raise refusal(err) from None
        path = "/".join(parts)
        if found.setdefault(path.casefold(), {"path": path}) != {"path": path}:
            raise RequestError("bad_request", f"{path} is in the change two times")
        found[path.casefold()] = {"path": path, "base": base, "content": content}
        total += 0 if content is None else len(content.encode())
    if total > MAX_CHANGE_BYTES:
        msg = f"the change has {total} bytes; the limit is {MAX_CHANGE_BYTES}"
        raise RequestError("too_large", msg)
    return sorted(found.values(), key=lambda f: str(f["path"]))


def checked_contents(files: list[dict[str, Any]], answer: Any) -> list[Content]:
    """The files with their old content, from the answer of the integration. This
    side does not trust it: the old content must have the digest that the agent
    read, and the rules must hold. Raise ``FileError``."""
    rows = answer if isinstance(answer, list) else []
    old = {r.get("path"): r.get("old") for r in rows if isinstance(r, Mapping)}
    found = []
    total = 0
    for file in files:
        path, base, new = file["path"], file["base"], file["content"]
        before = old.get(path)
        if not isinstance(before, str | None) or digest(before) != base:
            msg = f"Home Assistant gave another content of {path} than the agent read"
            raise FileError("changed", msg)
        if new is not None:
            check_content(parse_path(path, write=True), new, before)
        if before is not None:
            total += len(before.encode())
            _way_back(path, before, new)
        found.append((path, before, new))
    if total > MAX_CHANGE_BYTES:
        msg = (
            f"an undo of this change would write {total} bytes; the limit is "
            f"{MAX_CHANGE_BYTES}. Send some smaller changes"
        )
        raise FileError("too_large", msg)
    return found


def _way_back(path: str, before: str, new: str | None) -> None:
    """Raise ``FileError`` when the rules would refuse the undo of the file. A broken
    old content is no error here: ``no_undo`` of the integration tells it."""
    try:
        check_content(parse_path(path, write=True), before, new)
    except FileError as err:
        if err.code != "invalid":
            msg = f"an undo could not put the old content of {path} back: {err.message}"
            raise FileError(err.code, msg) from None


def store_contents(
    conn: sqlite3.Connection, row_id: str, contents: list[Content]
) -> None:
    conn.executemany(
        "INSERT INTO machine_request_files (request_id, path, old, new)"
        " VALUES (?, ?, ?, ?)",
        [(row_id, *content) for content in contents],
    )


def contents_of(conn: sqlite3.Connection, row: sqlite3.Row) -> list[Content]:
    """The contents of a change. Raise ``conflict`` if they are not the ones of
    the digests in the row."""
    found: list[Content] = [
        (r["path"], r["old"], r["new"])
        for r in conn.execute(
            "SELECT path, old, new FROM machine_request_files"
            " WHERE request_id = ? ORDER BY path",
            (row["id"],),
        )
    ]
    change: FileChange = access_of(row)
    rows = {FileRow(path, digest(old), digest(new)) for path, old, new in found}
    if rows != set(change.files):
        raise RequestError("conflict", "the stored content of the change is damaged")
    return found


def may_send(agent: Agent) -> None:
    """Raise ``scope_denied``. ``admin`` does not have this right."""
    if not agent.definition.tools.config_files:
        raise RequestError("scope_denied", _NO_RIGHT)


class ConfigFileChanges:
    """The changes of the channel. It holds nothing that approves one."""

    def __init__(self, parts: FileParts) -> None:
        self.parts = parts
        # One write or undo at a time, for all agents.
        self.lock = asyncio.Lock()
        # The agents whose proposal HA checks now.
        self._checking: set[str] = set()
        # The start of HA whose changes are active already.
        self._boot: str | None = None

    # ------------------------------------------------------- the proposal

    async def submit(
        self, agent_id: str, body: Any, traceparent: str | None
    ) -> tuple[dict[str, Any], bool]:
        """``POST /config-files/changes``. Return the request, and True for a new
        one. Raise ``RequestError``."""
        parts = self.parts
        parts.count(agent_id)
        agent = await parts.reader.get(agent_id)
        if agent is None:
            raise RequestError("not_found", "the agent does not exist")
        try:
            may_send(agent)
        except RequestError as err:
            await denied(parts.audit, agent, PROPOSE, GROUP, {}, MACHINE_ORIGIN, err)
            raise
        if not isinstance(body, Mapping):
            raise RequestError("bad_request", "the body must be a JSON object")
        if unknown := sorted(set(body) - _FIELDS):
            msg = f"the body has the unknown field {str(unknown[0])[:80]!r}"
            raise RequestError("bad_request", msg)
        reason, inbox = parse_reason(body.get("reason")), parse_inbox(body.get("inbox"))
        files = await asyncio.to_thread(parse_files, body.get("files"))
        if agent_id in self._checking:
            msg = "Home Assistant checks another change of yours now; wait for it"
            raise RequestError("rate_limited", msg)
        self._checking.add(agent_id)
        try:
            return await self._submit(agent, files, reason, inbox, traceparent)
        finally:
            self._checking.discard(agent_id)

    async def _submit(
        self,
        agent: Agent,
        files: list[dict[str, Any]],
        reason: str,
        inbox: str,
        traceparent: str | None,
    ) -> tuple[dict[str, Any], bool]:
        requests, messages = self.parts.requests, self.parts.messages
        change = FileChange(
            tuple(FileRow(f["path"], f["base"], digest(f["content"])) for f in files)
        )
        if any(f.base == f.digest for f in change.files):
            raise RequestError("conflict", "a file of the change has no change")

        def look(conn: sqlite3.Connection) -> dict[str, Any] | None:
            """The open request for the same change, before the slow check."""
            now = requests.now()
            same = open_twin(conn, agent.id, iso(now), FILE_KIND, change)
            if same is not None:
                return request_json(same)
            check_limits(conn, agent.id, now)
            return None

        facts = {"files": [f.path for f in change.files], "digest": change.digest}
        level = GROUP
        async with audited(
            self.parts.audit, agent, PROPOSE, level, facts, MACHINE_ORIGIN
        ):
            if (twin := await requests.db.run(look)) is not None:
                return twin, False
            try:
                answer = await self.parts.link.ask_files(
                    "check", {"files": files}, CHECK_SECONDS
                )
                contents = await asyncio.to_thread(
                    checked_contents, files, answer.get("files")
                )
            except FileError as err:
                raise refusal(err) from None
            change = FileChange(change.files, needs_of(answer)).with_undo_state(
                answer.get("no_undo")
            )
            now = requests.now()

            def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None]:
                with transaction(conn):
                    # The agent still has the right, in the transaction of the row.
                    current = self.parts.reader.find(conn, agent.id)
                    if current is None:
                        raise RequestError("not_found", "the agent does not exist")
                    may_send(current)
                    same = open_twin(conn, agent.id, iso(now), FILE_KIND, change)
                    if same is not None:
                        return request_json(same), None
                    check_limits(conn, agent.id, now)
                    row, pin_id = insert_request(
                        conn,
                        messages,
                        agent.id,
                        FILE_KIND,
                        change,
                        reason=reason,
                        inbox=inbox,
                        text=FILE_KIND.card_text,
                        traceparent=traceparent,
                        now=now,
                    )
                    store_contents(conn, row["id"], contents)
                    return request_json(row), pin_id

            found, pin_id = await requests.db.run(run)
        if pin_id is None:
            return found, False
        await messages.card_posted(
            agent.id, found["message_id"], pin_id, FILE_KIND.notice_title(change)
        )
        return found, True

    # ------------------------------------------------- the end of a write

    async def finish(
        self, row: sqlite3.Row, change: FileChange, answer: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Record the answer of the integration about the pending operation of
        ``change``. Return the request. Raise ``RequestError`` when HA wrote
        nothing. The caller holds the lock."""
        if answer.get("state") == "done":
            boot = answer.get("written_at_boot")
            written = change.written(
                needs_of(answer), boot if isinstance(boot, str) else None
            )
            now = answer.get("boot") or self.parts.link.files_state().boot
            if written.boot is not None and now not in {None, written.boot}:
                # HA started again after the write, and before this answer.
                written = written.restarted()
            if change.undoing:
                return await self._undone(row, written)
            return await self._done(row, written)
        code, message = answer.get("code"), answer.get("message")
        err = FileError(
            code if isinstance(code, str) else "failed",
            message[:20_000]
            if isinstance(message, str)
            else "Home Assistant wrote nothing and gave no reason",
        )
        if err.code == "undo_changed":
            change = change.with_undo_state(answer.get("no_undo"))
        if err.code == "changed" and change.undoing:
            msg = (
                f"{err.message}. The files are not as this change left them, so hagent "
                "wrote nothing. Undo the later change first"
            )
            err = FileError(err.code, msg)
        elif err.code == "changed":
            msg = (
                f"{err.message}, so hagent wrote nothing. The agent must read the "
                "file again and send a new change"
            )
            err = FileError(err.code, msg)
        await self.refused(row, change, err)
        raise refusal(err)

    async def refused(
        self, row: sqlite3.Row, change: FileChange, err: FileError
    ) -> None:
        """HA wrote nothing: the request is as before the operation, and the card
        and the agent get the reason."""
        requests, agent_id = self.parts.requests, row["agent_id"]
        ident = request_id(row["id"])
        tell = err.code in _FOR_AGENT and not change.undoing

        def run(conn: sqlite3.Connection) -> None:
            now = requests.now()
            with transaction(conn):
                problem = change.with_problem(err.channel_code, err.message, iso(now))
                end_operation(conn, row, problem)
                if tell:
                    insert_item(
                        conn,
                        agent_id,
                        "wake",
                        "app",
                        "Home Assistant refused your change of the config files",
                        {
                            "event": REFUSED_EVENT,
                            "request_id": ident,
                            "code": err.channel_code,
                            "message": err.message,
                        },
                        now=now,
                        over_limit=True,
                        inbox=row["inbox"],
                    )

        await requests.db.run(run)
        if tell:
            requests.ended(agent_id, "posted", row["inbox"])
        else:
            self.parts.messages.card_changed(agent_id, "request_posted")

    async def _done(self, row: sqlite3.Row, change: FileChange) -> dict[str, Any]:
        requests, started = self.parts.requests, change.started or {}

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                return end(
                    conn,
                    end_operation(conn, row, change),
                    "approved",
                    by=started.get("by", OPERATOR),
                    person=person_who(started),
                    now=requests.now(),
                    note=started.get("note"),
                    extra={
                        "files": [f.path for f in change.files],
                        "active": change.active,
                        **change.needs,
                    },
                )

        found = await requests.db.run(run)
        requests.ended(row["agent_id"], "approved", found["inbox"])
        return found

    async def _undone(self, row: sqlite3.Row, change: FileChange) -> dict[str, Any]:
        requests, agent_id = self.parts.requests, row["agent_id"]
        started, ident = change.started or {}, request_id(row["id"])
        taken = [f"the change of {f.path}" for f in change.files]

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            now = requests.now()
            with transaction(conn):
                found = undo_row(
                    conn,
                    end_operation(conn, row, change),
                    by=started.get("by", OPERATOR),
                    person=person_who(started),
                    now=now,
                    version=None,
                    taken={"taken_back": taken, "kept": []},
                    again=False,
                )
                insert_item(
                    conn,
                    agent_id,
                    "wake",
                    "app",
                    "A person undid your change of the config files",
                    {
                        "event": UNDONE_EVENT,
                        "request_id": ident,
                        "files": [f.path for f in change.files],
                        "active": change.active,
                        **change.needs,
                    },
                    now=now,
                    over_limit=True,
                    inbox=row["inbox"],
                )
                return found

        found = await requests.db.run(run)
        requests.ended(agent_id, "undone", row["inbox"])
        return found

    # ----------------------------------------------------- the lost results

    async def settle(self) -> int:
        """Record the result of a pending operation that the integration knows
        now. Also record which changes a new start of HA made active. Return how
        many operations ended."""
        state = self.parts.link.files_state()
        if state.boot is None or self.lock.locked():
            # A write that runs holds the lock, and records its own result.
            return 0
        if state.boot != self._boot:
            await self._restarted(state.boot)
            self._boot = state.boot
        requests = self.parts.requests
        row = await requests.db.run(
            lambda c: c.execute(
                "SELECT agent_id, id FROM machine_requests"
                " WHERE kind = 'file_change'"
                " AND json_extract(access, '$.started') IS NOT NULL"
            ).fetchone()
        )
        if row is None:
            return 0
        async with self.lock:
            try:
                return int(
                    await self.settle_one(row["agent_id"], request_id(row["id"]))
                )
            except RequestError:
                # The integration does not answer, or a person ended the wait.
                return 0

    async def settle_one(self, agent_id: str, ident: str) -> bool:
        """End the pending operation of a request if the integration knows its
        result. The caller holds the lock. Raise ``RequestError``."""
        requests = self.parts.requests
        row = await requests.db.run(lambda c: find(c, agent_id, ident))
        change: FileChange = access_of(row)
        if change.started is None:
            return True
        try:
            answer = await self.parts.link.ask_files(
                "status", {"operation": change.operation}, STATUS_SECONDS
            )
        except FileError as err:
            raise refusal(err) from None
        state = answer.get("state")
        if state == "unknown":
            # The integration records an operation before it starts, so this one never
            # started.
            msg = "Home Assistant did not get the change, so it wrote nothing"
            await self.refused(row, change, FileError("failed", msg))
            return True
        if state not in ENDED:
            # It runs, or the disk of HA refuses a step and nobody knows the end.
            return False
        try:
            await self.finish(row, change, answer)
        except RequestError:
            _LOG.info("a write of config files changed nothing (%s)", ident)
        else:
            _LOG.info("recorded the result of a write of config files (%s)", ident)
        return True

    async def _restarted(self, boot: str) -> None:
        """HA started again after these writes, so it uses the content now."""
        requests = self.parts.requests

        def run(conn: sqlite3.Connection) -> set[str]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT * FROM machine_requests WHERE kind = 'file_change'"
                    " AND json_extract(access, '$.active') = 0"
                    " AND json_extract(access, '$.boot') != ?",
                    (boot,),
                ).fetchall()
                for row in rows:
                    set_access(conn, row, access_of(row).restarted())
                return {r["agent_id"] for r in rows}

        for agent_id in await requests.db.run(run):
            self.parts.messages.card_changed(agent_id, "request_posted")
