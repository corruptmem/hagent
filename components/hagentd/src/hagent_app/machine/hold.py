"""What the agent does with the items that it holds (TASK-307).

An item of the inbox stays ``leased`` after a crash of the agent, and while the
agent waits for its budget or for a model. So the state of the item does not tell
the chat if the agent works. The app knows more: the end of the lease, its own
budgets and the model calls of the meter. No value comes from a new field of the
channel, so this also works for an older agent and for a program of the operator.

The state is one of these:

- ``working``: a lease runs, and nothing below is true.
- ``budget``: a lease runs, and a budget of the agent is spent.
- ``model``: a lease runs, no model call is open, and the last one failed or the
  model is blocked.
- ``lost``: each lease ended. The agent crashed, hangs or is off.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.machine.problems import Problem
from hagent_app.providers.meter import NO_USAGE

# A wait shows after this time. A program tries again after a short wait, a new item
# needs some seconds until its first call, and the default agent answers a person at
# once when the budget is spent.
SHOWN_AFTER = timedelta(seconds=15)
# After a start of the app, the agent needs this time to renew its leases.
START_GRACE = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class Hold:
    """The leased items of the inbox ``default``. ``until`` is the end of the last
    lease, ``newest`` the time at which the newest item came. ``calling``: a model
    call is open. ``called`` is the end of the last one, and ``failed`` its result."""

    until: datetime
    newest: datetime
    calling: bool
    called: datetime | None
    failed: bool


def read_hold(conn: sqlite3.Connection, agent_id: str, today: str) -> Hold | None:
    """The hold of the agent, or ``None`` when it holds no item."""
    row = conn.execute(
        "SELECT MAX(lease_until) AS until, MAX(created_at) AS newest"
        " FROM machine_inbox WHERE agent_id = ? AND inbox = ? AND state = 'leased'",
        (agent_id, DEFAULT_INBOX),
    ).fetchone()
    if row["until"] is None:
        return None
    calling = conn.execute(
        "SELECT 1 FROM budget_reservations WHERE agent_id = ? LIMIT 1", (agent_id,)
    ).fetchone()
    days = (today, (date.fromisoformat(today) - timedelta(days=1)).isoformat())
    last = None
    for day in days:
        last = last or (
            conn.execute(
                "SELECT finished_at, status, error FROM provider_calls"
                " WHERE budget_day = ? AND agent_id = ? AND purpose = 'machine'"
                " ORDER BY id DESC LIMIT 1",
                (day, agent_id),
            ).fetchone()
        )
    return Hold(
        until=datetime.fromisoformat(row["until"]),
        newest=datetime.fromisoformat(row["newest"]),
        calling=calling is not None,
        called=None if last is None else datetime.fromisoformat(last["finished_at"]),
        # A call with no usage report worked.
        failed=last is not None
        and last["status"] == "error"
        and last["error"] != NO_USAGE,
    )


def hold_state(
    hold: Hold, problems: Sequence[Problem], opened: datetime | None, now: datetime
) -> str:
    """The state of ``hold``. ``problems`` are the problems of the agent now, and
    ``opened`` is the time at which its channel opened."""
    if hold.until <= now and (opened is None or opened + START_GRACE <= now):
        return "lost"
    if hold.calling:
        return "working"
    if any(p.code == "budget_spent" for p in problems):
        return "budget" if hold.newest + SHOWN_AFTER <= now else "working"
    # The app refuses a call for a blocked model or an effort cap with no record.
    faults = [hold.newest for p in problems if p.code == "model_not_callable"]
    faults += [
        datetime.fromisoformat(p.since)
        for p in problems
        if p.code == "model_call_refused" and p.since is not None
    ]
    if hold.called is not None and hold.failed:
        faults.append(hold.called)
    elif hold.called is not None:
        # A call that worked ends each older fault.
        faults = [at for at in faults if at > hold.called]
    if faults and max(*faults, hold.newest) + SHOWN_AFTER <= now:
        return "model"
    return "working"
