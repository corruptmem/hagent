"""The undo of an approved request for limits (TASK-301, design-machine section
5.10). Only ``decisions.py`` uses it: an agent has no path to a decision.

An approval can change only Incus and not the definition, for example when a person
set another limit there before. So the undo reads the old values from the decision
and not from the versions of the definition."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from hagent_app.agents.models import Agent, Amendment
from hagent_app.machine import undo
from hagent_app.machine.grants import HAView
from hagent_app.machine.inbox import insert_item, iso
from hagent_app.machine.limit_grants import keep_writes, undo_plan
from hagent_app.machine.request_kinds import LimitsRequest
from hagent_app.machine.requests import OPERATOR, request_id, undo_row

if TYPE_CHECKING:
    from hagent_app.agents import AgentService
    from hagent_app.common.people import Person

LIMITS = LimitsRequest.name


async def undo_limits(  # noqa: PLR0913 - the parts of one undo
    service: AgentService,
    agent_id: str,
    decided: Callable[[sqlite3.Connection], sqlite3.Row],
    *,
    person: Person | None,
    view: HAView,
    now: datetime,
) -> dict[str, Any]:
    """Give the machine its old limits back. One transaction holds the definition,
    the pending writes for Incus, the state of the request and the message to the
    agent. Raise ``RequestError``."""
    parts: dict[str, Any] = {}

    def change(conn: sqlite3.Connection, agent: Agent) -> Amendment:
        row = decided(conn)
        plan, writes = undo_plan(
            json.loads(row["decision"]), agent.definition, view.machine
        )
        parts.update(row=row, plan=plan, writes=writes)
        note = undo.version_note(request_id(row["id"]), plan)
        return Amendment(plan.definition, note)

    def done(conn: sqlite3.Connection, version: int | None) -> dict[str, Any]:
        plan: undo.Plan = parts["plan"]
        keep_writes(conn, agent_id, parts["writes"], plan.definition, iso(now))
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

    return await service.amend(agent_id, change, done, person=person)
