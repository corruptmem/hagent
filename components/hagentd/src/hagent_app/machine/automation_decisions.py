"""The decisions of a person on new and changed automations (TASK-290).

Only ``RequestDecisions`` holds this object, so only the management API reaches
it: an agent has no path to a decision.

An approval names the digest of the content that the person saw. The app writes
exactly this content, or nothing (``automations.py``, ``AutomationWriter``). An
undo puts the content before the change back, or removes a new automation. It
stops with ``conflict`` when HA does not have the content of the change any
more, so it never removes a later edit.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from hagent_app.ha.config_items import diff, digest, names, visible
from hagent_app.machine.automations import UnsureError, started_by
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import insert_item, iso
from hagent_app.machine.request_kinds import CHANGE_KIND
from hagent_app.machine.requests import (
    OPERATOR,
    access_of,
    find,
    find_open,
    request_id,
    set_access,
    undo_row,
)
from hagent_app.storage.database import transaction
from hagent_app.tools.automation_tools import CHANGE, UNDO

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.common.people import Person
    from hagent_app.machine.automation_change import Change
    from hagent_app.machine.automations import Automations

UNDONE_EVENT = "automation_change_undone"


def is_change(row: sqlite3.Row) -> bool:
    return bool(row["kind"] == CHANGE_KIND.name)


class AutomationDecisions:
    """Approve, undo and show one change."""

    def __init__(self, automations: Automations) -> None:
        self._a = automations
        self._requests = automations.parts.requests

    async def shown(self, agent_id: str, ident: str) -> dict[str, Any]:
        """What the card shows: the difference in YAML, and what the new
        content names. A hidden character shows as its number."""
        row = await self._requests.db.run(lambda c: find(c, agent_id, ident))
        if not is_change(row):
            raise RequestError("not_found", f"the request {ident} has no automation")
        change: Change = access_of(row)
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
                "names": names(change.new, known.__contains__),
            }

        return await asyncio.to_thread(build)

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
        request stays open."""
        requests, writer = self._requests, self._a.writer
        async with writer.lock:
            now = requests.now()
            row = await requests.db.run(
                lambda c: find_open(c, agent.id, ident, iso(now))
            )
            if not is_change(row):
                msg = "a digest is only for a request with an automation"
                raise RequestError("bad_request", msg)
            change: Change = access_of(row)
            if digest(change.new) != seen:
                msg = "the digest is not the one of this request; reload the chat"
                raise RequestError("conflict", msg)
            change = change.with_started(started_by(person, OPERATOR, note, now))

            def mark(conn: sqlite3.Connection) -> None:
                with transaction(conn):
                    # The agent can take the request back until now.
                    set_access(conn, find_open(conn, agent.id, ident, iso(now)), change)

            async def start() -> None:
                await requests.db.run(mark)

            facts = {
                "request_id": ident,
                "by": OPERATOR,
                "entity_id": change.entity_id,
                "automation_id": change.automation_id,
                "base": digest(change.base),
                "digest": digest(change.new),
            }
            async with writer.audited(agent, CHANGE, facts):
                try:
                    await writer.move(
                        change.automation_id, change.base, change.new, start=start
                    )
                except UnsureError:
                    raise
                except RequestError:
                    plain = change.with_started(None)
                    await requests.db.run(lambda c: set_access(c, row, plain))
                    raise
                return await self._a.done(row, change, item=True)

    async def undo(
        self,
        agent: Agent,
        decided: Callable[[sqlite3.Connection], sqlite3.Row],
        *,
        person: Person | None,
    ) -> dict[str, Any]:
        """Put the content before the change back. ``decided`` reads the row
        and checks that its decision is the one that the person saw. Raise
        ``RequestError``; then the decision stays."""
        requests, writer = self._requests, self._a.writer
        async with writer.lock:
            row = await requests.db.run(decided)
            change: Change = access_of(row)
            ident = request_id(row["id"])
            facts = {
                "request_id": ident,
                "by": OPERATOR,
                "entity_id": change.entity_id,
                "automation_id": change.automation_id,
                "base": digest(change.new),
                "digest": digest(change.base),
            }
            async with writer.audited(agent, UNDO, facts):
                try:
                    await writer.move(change.automation_id, change.new, change.base)
                except RequestError as err:
                    if err.code == "conflict":
                        msg = (
                            "the automation changed in Home Assistant after this "
                            "change, so the undo would lose the later edit. hagent "
                            "wrote nothing. Undo the later change first, or edit "
                            "the automation in Home Assistant"
                        )
                        raise RequestError("conflict", msg) from None
                    raise
            what = change.entity_id or "the new automation"
            taken = (
                f"the new automation {change.entity_id or ''}".strip()
                if change.adds
                else f"the change of {what}"
            )

            def run(conn: sqlite3.Connection) -> dict[str, Any]:
                with transaction(conn):
                    now = requests.now()
                    found = undo_row(
                        conn,
                        decided(conn),
                        by=OPERATOR,
                        person=person,
                        now=now,
                        version=None,
                        taken={"taken_back": [taken], "kept": []},
                        again=False,
                    )
                    insert_item(
                        conn,
                        agent.id,
                        "wake",
                        "app",
                        "A person undid your change of an automation",
                        {
                            "event": UNDONE_EVENT,
                            "request_id": ident,
                            "action": "add" if change.adds else "edit",
                            "entity_id": change.entity_id,
                            "automation_id": change.automation_id,
                        },
                        now=now,
                        over_limit=True,
                        inbox=row["inbox"],
                    )
                    return found

            return await requests.db.run(run)
