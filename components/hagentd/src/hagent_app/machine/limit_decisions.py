"""The approval and the undo of a request for limits (TASK-301, design-machine section
5.10). Only ``decisions.py`` uses it: an agent has no path to a decision.

Incus gets the limits first, and only then does the app save the decision. So a saved
decision is always true for the machine. When Incus fails, the app saves nothing. When
the app stops between the two steps, the machine keeps the live limits, and the person
still has the old card.

An approval can change only Incus and not the definition, for example when a person
set another limit there before. So the undo reads the old values from the decision
and not from the versions of the definition."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from hagent_app.agents.models import Agent, Amendment
from hagent_app.machine import undo
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import insert_item
from hagent_app.machine.limit_grants import undo_plan
from hagent_app.machine.request_kinds import LimitsRequest
from hagent_app.machine.requests import OPERATOR, request_id, undo_row

if TYPE_CHECKING:
    from hagent_app.agents import AgentService
    from hagent_app.common.people import Person
    from hagent_app.machine.component import MachineComponent

LIMITS = LimitsRequest.name


class _Checked(Exception):  # noqa: N818 - it is the good end
    """Each check of the save passed."""


async def _check(amend: Callable[..., Awaitable[Any]]) -> None:
    """Run ``AgentService.amend`` with all its checks and save nothing."""

    def end(_conn: sqlite3.Connection, _version: int | None) -> None:
        raise _Checked

    try:
        await amend(end)
    except _Checked:
        return


async def write_first(
    machine: MachineComponent,
    agent_id: str,
    amend: Callable[..., Awaitable[Any]],
    parts: Mapping[str, Any],
    *,
    seen: Any,
) -> None:
    """Check an approval, and give Incus its limits. ``amend`` fills ``parts``.
    ``seen`` holds the live limits that the person saw. Raise ``RequestError`` or an
    ``AgentError``: then the caller saves nothing."""
    if not isinstance(seen, Mapping):
        msg = (
            "base_limits is required: the base_limits of the grant that the operator"
            " saw"
        )
        raise RequestError("bad_request", msg)
    await _check(amend)
    facts = parts["facts"]
    now = {name: old["machine"] for name, old in facts["before"].items()}
    if now != seen:
        msg = "the limits of the machine changed; look at the request again"
        raise RequestError("conflict", msg)
    if now:
        await machine.write_limits(agent_id, parts["definition"], now, facts["written"])


async def undo_limits(  # noqa: PLR0913 - the parts of one undo
    service: AgentService,
    machine: MachineComponent,
    agent_id: str,
    decided: Callable[[sqlite3.Connection], sqlite3.Row],
    *,
    person: Person | None,
    now: datetime,
) -> dict[str, Any]:
    """Give the machine its old limits back. The caller has ``limits_turn``. Raise
    ``RequestError``."""
    # The use directly before the limits go down.
    view = await machine.machine_view(agent_id, live=True)
    parts: dict[str, Any] = {}

    def change(conn: sqlite3.Connection, agent: Agent) -> Amendment:
        row = decided(conn)
        decision = json.loads(row["decision"])
        plan, writes = undo_plan(decision, agent.definition, view)
        parts.update(row=row, plan=plan, writes=writes, granted=decision["granted"])
        note = undo.version_note(request_id(row["id"]), plan)
        return Amendment(plan.definition, note)

    def done(conn: sqlite3.Connection, version: int | None) -> dict[str, Any]:
        plan: undo.Plan = parts["plan"]
        # The limits give no wake of a changed definition, and the agent must know
        # that it has less.
        event = {
            "event": "limits_changed",
            "text": "The operator took back an approved change of your limits",
            "data": {
                "request_id": request_id(parts["row"]["id"]),
                "changes": list(plan.taken),
            },
        }
        insert_item(
            conn,
            agent_id,
            "wake",
            "app",
            str(event["text"]),
            event,
            now=now,
            over_limit=True,
        )
        return undo_row(
            conn,
            parts["row"],
            by=OPERATOR,
            person=person,
            now=now,
            version=version,
            taken=plan.to_json(),
        )

    amend = partial(service.amend, agent_id, change, person=person)
    await _check(amend)
    # Also with no value to write: Incus must know the wanted limits after the save.
    writes = parts["writes"]
    expected = {name: parts["granted"][name] for name in writes}
    await machine.write_limits(agent_id, parts["plan"].definition, expected, writes)
    found: dict[str, Any] = await amend(done)
    await machine.limits_saved(agent_id)
    return found
