"""The decisions of a person on changes of the config files of HA (TASK-300).

Only ``RequestDecisions`` holds this object, so only the management API reaches
it: an agent has no path to a decision, to a reload or to a restart.

An approval names the digest of the change that the person saw
(``FileChange.digest``). The integration writes exactly this content over exactly
the old content, or nothing. An undo is the same write in the other direction.
It has the same check of HA, and it writes nothing when a file is not as the
change left it.

A write reloads nothing. ``activate`` runs the reload actions that the change
needs, or restarts HA. Each one is a decision of its own.

A check of a large configuration takes a minute or more. So an answer that does
not come in ``ANSWER_SECONDS`` gives the request with ``writing``, and the card
shows the result later.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from hagent_app.common.people import person_fields
from hagent_app.ha.client import HACommandError, HAError
from hagent_app.ha.config_files import FileError, file_diff
from hagent_app.ha.config_items import visible
from hagent_app.machine.config_files import (
    ENDED,
    ConfigFileChanges,
    Content,
    UnsureError,
    contents_of,
    may_send,
    refusal,
)
from hagent_app.machine.file_change import FileChange
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import iso
from hagent_app.machine.operations import audited, started_by, stop_operation
from hagent_app.machine.request_kinds import FILE_KIND
from hagent_app.machine.requests import (
    OPERATOR,
    access_of,
    find,
    find_open,
    not_writing,
    request_id,
    request_json,
    set_access,
)
from hagent_app.storage.database import transaction
from hagent_app.tools.config_file_tools import CHANGE, GROUP, RELOAD, RESTART, UNDO

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.common.people import Person

_LOG = logging.getLogger(__name__)

# The integration stops its check after 180 s. A write of another app can run
# first.
WRITE_SECONDS: Final = 420.0
# How long a person waits for the answer before the card shows ``writing``.
ANSWER_SECONDS: Final = 20.0
# A person can end the wait for HA after this time.
RELEASE_AFTER: Final = timedelta(seconds=WRITE_SECONDS)
_BUSY: Final = (
    "hagent writes another change of the config files now. Try again when it ends"
)


class FileDecisions:
    """Approve, undo, activate and show one change."""

    def __init__(self, changes: ConfigFileChanges) -> None:
        self._c = changes
        self._ha = changes.parts.ha
        self._requests = changes.parts.requests

    async def shown(self, agent_id: str, ident: str) -> dict[str, Any]:
        """What the card shows: the difference of each file."""

        def read(conn: sqlite3.Connection) -> tuple[FileChange, list[Content]]:
            row = find(conn, agent_id, ident)
            return _change(row), contents_of(conn, row)

        change, contents = await self._requests.db.run(read)

        def build() -> dict[str, Any]:
            return {
                "digest": change.digest,
                "files": [
                    # The card finds the file by its path, and shows the name.
                    {
                        "path": path,
                        "name": visible(path),
                        "diff": file_diff(old, new),
                    }
                    for path, old, new in contents
                ],
            }

        return await asyncio.to_thread(build)

    def facts_for_ui(self, agent: Agent, facts: Mapping[str, Any]) -> dict[str, Any]:
        """The facts for the card. ``right_off`` is true when the agent could not
        send this change now. ``link_problem`` says why HA would refuse each write
        now, for example the option of HA that is off."""
        try:
            may_send(agent)
            off = False
        except RequestError:
            off = True
        problem = self._c.parts.link.files_state().problem
        return {
            **facts,
            "right_off": off,
            "link_problem": None if problem is None else problem.message,
        }

    # --------------------------------------------------- approve and undo

    async def approve(
        self,
        agent: Agent,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        seen: str,
    ) -> dict[str, Any]:
        """Write the change and decide the request. ``seen`` is the digest of the
        change that the person saw. Raise ``RequestError``; then the request stays
        open. The rights of the agent do not matter here."""

        def row_of(conn: sqlite3.Connection) -> sqlite3.Row:
            row = find_open(conn, agent.id, ident, iso(self._requests.now()))
            if _change(row).digest != seen:
                msg = "the digest is not the one of this request; reload the chat"
                raise RequestError("conflict", msg)
            return row

        return await self._start(agent, row_of, person, note, undo=False)

    async def undo(
        self,
        agent: Agent,
        decided: Callable[[sqlite3.Connection], sqlite3.Row],
        *,
        person: Person | None,
        target: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Put the old content back. ``decided`` reads the row and checks that its
        decision is the one that the person saw. Raise ``RequestError``; then the
        decision stays."""
        if target:
            msg = "entity_id is only for the undo of an automation"
            raise RequestError("bad_request", msg)
        return await self._start(agent, decided, person, None, undo=True)

    async def _start(
        self,
        agent: Agent,
        row_of: Callable[[sqlite3.Connection], sqlite3.Row],
        person: Person | None,
        note: str | None,
        *,
        undo: bool,
    ) -> dict[str, Any]:
        """Record the pending operation, then write in a task of its own: a
        person who closes the page does not stop it."""
        requests, changes = self._requests, self._c
        if (problem := changes.parts.link.files_state().problem) is not None:
            raise refusal(problem)
        if changes.lock.locked():
            raise RequestError("conflict", _BUSY)

        def mark(
            conn: sqlite3.Connection,
        ) -> tuple[sqlite3.Row, FileChange, list[Content]]:
            with transaction(conn):
                row = row_of(conn)
                not_writing(row)
                if undo and (reason := _change(row).no_undo) is not None:
                    msg = f"this change has no undo: {reason}"
                    raise RequestError("conflict", msg)
                contents = contents_of(conn, row)
                other = conn.execute(
                    "SELECT id FROM machine_requests WHERE kind = 'file_change'"
                    " AND json_extract(access, '$.started') IS NOT NULL"
                ).fetchone()
                if other is not None:
                    msg = (
                        "hagent waits for the answer of Home Assistant about another "
                        f"change ({request_id(other['id'])}). A person can end the "
                        "wait on its card"
                    )
                    raise RequestError("conflict", msg)
                started = started_by(person, OPERATOR, note, requests.now(), undo=undo)
                change = _change(row).with_started(started)
                set_access(conn, row, change)
                return row, change, contents

        await changes.lock.acquire()
        try:
            row, change, contents = await requests.db.run(mark)
            task = asyncio.create_task(self._write(agent, row, change, contents))
        except BaseException:
            changes.lock.release()
            raise
        task.add_done_callback(self._ended)
        done, _ = await asyncio.wait({task}, timeout=ANSWER_SECONDS)
        if done:
            return task.result()
        changes.parts.messages.card_changed(agent.id, "request_posted")
        ident = request_id(row["id"])
        return await requests.db.run(lambda c: request_json(find(c, agent.id, ident)))

    def _ended(self, task: asyncio.Task[dict[str, Any]]) -> None:
        self._c.lock.release()
        err = None if task.cancelled() else task.exception()
        if err is not None and not isinstance(err, RequestError):
            _LOG.error("a write of config files failed", exc_info=err)

    async def _write(
        self,
        agent: Agent,
        row: sqlite3.Row,
        change: FileChange,
        contents: list[Content],
    ) -> dict[str, Any]:
        """The write. ``_ended`` releases the lock after it."""
        undo = change.undoing
        digests = {f.path: (f.base, f.digest) for f in change.files}
        files = [
            {
                "path": path,
                "base": digests[path][1 if undo else 0],
                "content": old if undo else new,
            }
            for path, old, new in contents
        ]
        facts = {
            "request_id": request_id(row["id"]),
            "by": OPERATOR,
            "files": sorted(digests),
            "digest": change.digest,
        }
        audit, tool = self._c.parts.audit, UNDO if undo else CHANGE
        try:
            async with audited(audit, agent, tool, GROUP, facts):
                try:
                    answer = await self._c.parts.link.ask_files(
                        "write",
                        {
                            "operation": change.operation,
                            "files": files,
                            "undo": undo,
                            "no_undo": change.no_undo,
                        },
                        WRITE_SECONDS,
                    )
                except FileError as err:
                    if err.unsure:
                        raise UnsureError from None
                    await self._c.refused(row, change, err)
                    raise refusal(err) from None
                return await self._c.finish(row, change, _sure(answer))
        except UnsureError:
            self._c.parts.messages.card_changed(agent.id, "request_posted")
            raise
        except RequestError:
            # The audit log failed before the write: nothing runs in HA.
            await self._requests.db.run(lambda c: _stop_unended(c, row, change))
            raise

    async def release(
        self, agent_id: str, ident: str, operation: str
    ) -> dict[str, Any]:
        """End the wait of a pending operation, because a person says so. If the
        integration knows the result, record it. Else the request is as before the
        operation. Raise ``RequestError``."""
        requests = self._requests
        if self._c.lock.locked():
            raise RequestError("conflict", _BUSY)
        async with self._c.lock:
            row = await requests.db.run(lambda c: find(c, agent_id, ident))
            change = _change(row)
            if change.started is None or change.operation != operation:
                msg = f"the request {ident} waits for no such answer; reload the chat"
                raise RequestError("conflict", msg)
            begun = datetime.fromisoformat(change.started["at"])
            if requests.now() - begun < RELEASE_AFTER:
                msg = "Home Assistant can still answer; try again in some minutes"
                raise RequestError("conflict", msg)
            try:
                ended = await self._c.settle_one(agent_id, ident)
            except RequestError:
                # HA gives no answer. That is why the person ends the wait.
                ended = None
            if ended is False:
                msg = (
                    "Home Assistant did not end this change yet. Wait for it, and look "
                    "at its log if this stays: its disk can refuse a step"
                )
                raise RequestError("conflict", msg)
            if ended is None:
                await requests.db.run(lambda c: stop_operation(c, row, change))
                self._c.parts.messages.card_changed(agent_id, "request_posted")
                _LOG.warning("a person ended the wait for config files (%s)", ident)
            return await requests.db.run(
                lambda c: request_json(find(c, agent_id, ident))
            )

    # -------------------------------------------------- reload and restart

    async def activate(
        self, agent: Agent, ident: str, *, person: Person | None, restart: bool
    ) -> dict[str, Any]:
        """Run the reload actions that the change needs, or restart HA. Raise
        ``RequestError``."""
        requests = self._requests
        row = await requests.db.run(lambda c: find(c, agent.id, ident))
        not_writing(row)
        change = _change(row)
        if change.active is not False:
            msg = "Home Assistant uses the files of this change already"
            raise RequestError("conflict", msg)
        actions = ["homeassistant.restart"] if restart else change.needs["reload"]
        if not actions:
            msg = "only a restart of Home Assistant makes this change active"
            raise RequestError("conflict", msg)
        facts = {
            "request_id": ident,
            "by": OPERATOR,
            "actions": list(actions),
            **person_fields(person),
        }
        tool = RESTART if restart else RELOAD
        async with audited(self._c.parts.audit, agent, tool, GROUP, facts):
            for action in actions:
                domain, service = action.split(".", 1)
                try:
                    await self._ha.call_service(domain, service)
                except (HAError, TimeoutError) as err:
                    if restart and not isinstance(err, HACommandError):
                        # HA stopped before it answered.
                        break
                    msg = f"Home Assistant refused {action}: {err or 'no answer'}"
                    raise RequestError("upstream_error", msg[:2000]) from None
        if not restart:

            def run(conn: sqlite3.Connection) -> None:
                with transaction(conn):
                    now = find(conn, agent.id, ident)
                    if _change(now) == change:
                        set_access(conn, now, change.reloaded())

            await requests.db.run(run)
        self._c.parts.messages.card_changed(agent.id, "request_posted")
        return await requests.db.run(lambda c: request_json(find(c, agent.id, ident)))


def _sure(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    """Raise ``UnsureError`` when HA answers, but does not know the end either."""
    if answer.get("state") not in ENDED:
        raise UnsureError
    return answer


def _stop_unended(
    conn: sqlite3.Connection, row: sqlite3.Row, change: FileChange
) -> None:
    """End the operation if it is still there."""
    current = _change(find(conn, row["agent_id"], request_id(row["id"])))
    if current.operation is not None and current.operation == change.operation:
        stop_operation(conn, row, change)


def _change(row: sqlite3.Row) -> FileChange:
    if row["kind"] != FILE_KIND.name:
        ident = request_id(row["id"])
        raise RequestError("not_found", f"the request {ident} has no config files")
    change: FileChange = access_of(row)
    return change
