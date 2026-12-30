"""The decisions of a person on new and changed automations (TASK-290).

Only ``RequestDecisions`` holds this object, so only the management API reaches
it: an agent has no path to a decision.

An approval names the digest of the content that the person saw. The app writes
exactly this content, or nothing (``automations.py``, ``AutomationWriter``). An
undo puts the content before the change back, or removes a new automation. It
stops with ``conflict`` when HA does not have the content of the change any
more. HA has no write with a condition, so an edit in HA in the milliseconds
before the write can still be lost.

The approval of a person is itself the permission. So it also works after the
agent lost the right to propose. The card says so.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from hagent_app.ha.config_items import diff, digest, names, shows_change, visible
from hagent_app.machine.automations import (
    ChangedError,
    UnsureError,
    check_free,
    end_operation,
    may_send,
    started_by,
)
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import iso
from hagent_app.machine.request_kinds import CHANGE_KIND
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
from hagent_app.tools.automation_tools import CHANGE, UNDO

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.common.people import Person
    from hagent_app.machine.automation_change import Change
    from hagent_app.machine.automations import Automations

_LOG = logging.getLogger(__name__)

# A person can end the wait for HA after this time.
RELEASE_AFTER: Final = timedelta(seconds=60)


def is_change(row: sqlite3.Row) -> bool:
    return bool(row["kind"] == CHANGE_KIND.name)


class AutomationDecisions:
    """Approve, undo and show one change."""

    def __init__(self, automations: Automations) -> None:
        self._a = automations
        self._requests = automations.parts.requests

    async def shown(self, agent_id: str, ident: str) -> dict[str, Any]:
        """What the card shows: the difference in YAML, and what the new
        content and its filled blueprint name. A hidden character shows as its
        number."""
        row = await self._requests.db.run(lambda c: find(c, agent_id, ident))
        change = _change(row)
        states = self._a.parts.states
        # The set of now: a worker thread must not read the live cache.
        known = frozenset(s.entity_id for s in states)

        def build() -> dict[str, Any]:
            return {
                "digest": digest(change.new),
                "name": visible(change.name or ""),
                "diff": [
                    {"mark": mark, "text": text}
                    for mark, text in diff(change.base, change.new)
                ],
                "names": _joined(
                    names(change.new, known.__contains__), change.expansion
                ),
            }

        return await asyncio.to_thread(build)

    def facts_for_ui(self, agent: Agent, facts: Mapping[str, Any]) -> dict[str, Any]:
        """The facts of a change for the card: the name with no hidden
        character, the entity that has the ID in HA now, and ``right_off``,
        true when the agent could not send this change now."""
        try:
            may_send(agent, edit=facts["action"] == "edit")
            off = False
        except RequestError:
            off = True
        return {
            **facts,
            "name": visible(facts["name"] or ""),
            "target": self._a.writer.target(facts["automation_id"]),
            "right_off": off,
        }

    async def approve(
        self,
        agent: Agent,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        seen: str,
    ) -> dict[str, Any]:
        """Write the automation and decide the request. ``seen`` is the digest
        of the content that the person saw. Raise ``RequestError``; then the
        request stays open. The rights of the agent do not matter here."""
        requests, writer = self._requests, self._a.writer
        async with writer.lock:
            row = await requests.db.run(
                lambda c: find_open(c, agent.id, ident, iso(requests.now()))
            )
            if not is_change(row):
                msg = "a digest is only for a request with an automation"
                raise RequestError("bad_request", msg)
            change = _change(row)
            if digest(change.new) != seen:
                msg = "the digest is not the one of this request; reload the chat"
                raise RequestError("conflict", msg)
            lines = await asyncio.to_thread(diff, change.base, change.new)
            if not shows_change(lines):
                msg = "the card cannot show this change, so nobody can approve it"
                raise RequestError("conflict", msg)
            row, change = await self._run(agent, change, row, person, note)
            return await self._a.done(row, change, item=True)

    async def _run(  # noqa: PLR0913, PLR0917 - the parts of one decision
        self,
        agent: Agent,
        change: Change,
        row: sqlite3.Row,
        person: Person | None,
        note: str | None,
        undo: Undo | None = None,
    ) -> tuple[sqlite3.Row, Change]:
        """Bring HA to the new content, or with ``undo`` to the content before.
        Return the row and the change with its pending operation. The caller
        holds the lock and records the result."""
        requests, writer = self._requests, self._a.writer
        ident = request_id(row["id"])
        begun = change

        def mark(conn: sqlite3.Connection) -> Change:
            """The start of the pending operation, with the time of now."""
            with transaction(conn):
                now = requests.now()
                # The agent can take the request back until now, and the
                # request can expire.
                current = (
                    find_open(conn, agent.id, ident, iso(now))
                    if undo is None
                    else undo.decided(conn)
                )
                not_writing(current)
                check_free(conn, change.automation_id)
                started = started_by(person, OPERATOR, note, now, undo=undo is not None)
                found = change.with_started(started)
                set_access(conn, current, found)
                return found

        async def start() -> None:
            nonlocal begun
            begun = await requests.db.run(mark)

        contents = (change.base, change.new)
        before, after = contents if undo is None else contents[::-1]
        entity_id = change.entity_id if undo is None else undo.seen
        facts = {
            "request_id": ident,
            "by": OPERATOR,
            "entity_id": entity_id,
            "automation_id": change.automation_id,
            "base": digest(before),
            "digest": digest(after),
        }
        async with writer.audited(agent, CHANGE if undo is None else UNDO, facts):
            try:
                await writer.move(
                    change.automation_id, before, after, seen=entity_id, start=start
                )
            except UnsureError:
                self._a.parts.messages.card_changed(agent.id, "request_posted")
                raise
            except RequestError:
                if begun.started is not None:
                    await requests.db.run(lambda c: _stop(c, row, begun))
                raise
        return row, begun

    async def undo(
        self,
        agent: Agent,
        decided: Callable[[sqlite3.Connection], sqlite3.Row],
        *,
        person: Person | None,
        target: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Put the content before the change back. ``decided`` reads the row
        and checks that its decision is the one that the person saw.
        ``target`` can hold ``entity_id``: the entity that the card showed for
        the undo, by default the one of the change. Raise ``RequestError``;
        then the decision stays."""
        async with self._a.writer.lock:
            row = await self._requests.db.run(decided)
            not_writing(row)
            change = _change(row)
            seen = target.get("entity_id", change.entity_id)
            try:
                row, change = await self._run(
                    agent, change, row, person, None, Undo(decided, seen)
                )
            except ChangedError:
                msg = (
                    "Home Assistant does not have the content of this change any "
                    "more, so hagent wrote nothing. Undo the later change first, or "
                    "edit the automation in Home Assistant"
                )
                raise RequestError("conflict", msg) from None
            return await self._a.undone(row, change)

    async def release(
        self, agent_id: str, ident: str, operation: str
    ) -> dict[str, Any]:
        """End the wait of a pending operation, because a person says so.
        ``operation`` is the ID of the one that the card showed. If
        HA shows the result, record it. Else the change is as before the
        operation: a proposal is open, and an approval stays. A change with no
        question ends as not made. HA can still do the operation later, and
        the app does not know it. Raise ``RequestError``."""
        requests, writer = self._requests, self._a.writer
        async with writer.lock:
            row = await requests.db.run(lambda c: find(c, agent_id, ident))
            change = _change(row)
            if change.started is None:
                msg = f"the request {ident} does not wait for Home Assistant"
                raise RequestError("conflict", msg)
            if change.operation != operation:
                msg = f"the request {ident} waits for another answer; reload the chat"
                raise RequestError("conflict", msg)
            begun = datetime.fromisoformat(change.started["at"])
            if requests.now() - begun < RELEASE_AFTER:
                msg = "Home Assistant can still answer; try again in a minute"
                raise RequestError("conflict", msg)
            try:
                found = await self._a.recorded(row)
            except RequestError:
                # HA gives no answer. That is why the person ends the wait.
                found = None
            if found is not None:
                return found
            if change.direct and not change.undoing:
                await self._a.give_up(row)
            else:
                await requests.db.run(lambda c: _stop(c, row, change))
                self._a.parts.messages.card_changed(agent_id, "request_posted")
            _LOG.warning("a person ended the wait for an automation write (%s)", ident)
            return await requests.db.run(
                lambda c: request_json(find(c, agent_id, ident))
            )


@dataclass(frozen=True, slots=True)
class Undo:
    """An undo: the check of the decision, and the entity that the person saw."""

    decided: Callable[[sqlite3.Connection], sqlite3.Row]
    seen: str | None


def _stop(conn: sqlite3.Connection, row: sqlite3.Row, change: Change) -> None:
    """End the operation with no result: the request is as before it."""
    with transaction(conn):
        end_operation(conn, row, change)


def _change(row: sqlite3.Row) -> Change:
    if not is_change(row):
        ident = request_id(row["id"])
        raise RequestError("not_found", f"the request {ident} has no automation")
    change: Change = access_of(row)
    return change


def _joined(found: Mapping[str, Any], more: Mapping[str, Any] | None) -> dict[str, Any]:
    """The names of the content and of its filled blueprint."""
    if more is None:
        return dict(found)
    return {
        key: sorted({*value, *more[key]})
        if isinstance(value, list)
        else (value or more[key])
        for key, value in found.items()
    }
