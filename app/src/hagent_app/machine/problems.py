"""The problems that stop the model calls of a machine agent (TASK-210.36,
design-machine section 18.8).

A **problem** is a cause that stays until the operator or a new budget day
ends it. The items of the inbox then wait, and the agent posts nothing about
it. The operator sees the problem in the UI.

Each problem comes from the records of the app: the checks of the relay, the
budgets and the model calls of the meter. No value comes from the agent, so the
problem also shows for an agent of its own and for an agent that stopped.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any

from hagent_app.providers.meter import SpentBudget

# The statuses of a call that fails again in the same way. HTTP 402 is a
# budget, 408 and 429 pass, and so does a 5xx. The default agent has the same
# list (``machine-agent/src/hagent_agent/models.py``).
REFUSED = frozenset({400, 401, 403, 404, 413, 422})
# These replies can hold a part of the key, so their text stays out.
KEY_REFUSED = frozenset({401, 403})
# The age of the last call that can still be a problem. A waiting item makes
# the default agent try again every 10 minutes, so a real problem is new.
DAYS = 7
MAX_MESSAGE = 500
# The error of a refused call in ``provider_calls`` (``relay.UpstreamError``).
_ERROR = re.compile(r"UpstreamError: the provider returned HTTP (\d{3}): (.*)", re.S)
# The message of a JSON error body that the meter cut.
_MESSAGE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)')


@dataclass(frozen=True, slots=True)
class Problem:
    """``since`` is the time of the last refused call. ``until`` is the time
    at which the problem ends with no action."""

    code: str
    message: str
    since: str | None = None
    until: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def budget_problems(spent: Sequence[SpentBudget]) -> list[Problem]:
    """One problem for each spent budget that the agent pays from."""
    return [
        Problem(
            "budget_spent",
            f"The daily budget of {_OWNER.get(b.scope, 'this agent')} is spent:"
            f" {b.spent_usd:.2f} of {b.budget_usd:.2f} USD",
            until=b.resets_at.isoformat(),
        )
        for b in spent
    ]


_OWNER = {"installation": "all machine agents"}


def refused_call(
    conn: sqlite3.Connection,
    agent_id: str,
    chat: tuple[str, str],
    changed_at: str,
    today: str,
) -> Problem | None:
    """The refused call that stops the agent, or ``None``.

    It is the last model call of the agent, or the last one of its chat model
    ``chat`` (provider, model): a program in the machine can use another model
    that works. A call of another model from before the last change of the
    definition (``changed_at``) does not count: the operator can have replaced
    this model."""
    first = date.fromisoformat(today)
    days = [(first - timedelta(days=n)).isoformat() for n in range(DAYS)]
    sql = (
        "SELECT provider, model, error, finished_at FROM provider_calls"  # noqa: S608 - only marks
        f" WHERE budget_day IN ({','.join('?' * DAYS)}) AND agent_id = ?"
        " AND purpose = 'machine'"
    )
    newest = " ORDER BY id DESC LIMIT 1"
    last = conn.execute(sql + newest, (*days, agent_id)).fetchone()
    if last is None:
        return None
    changed = datetime.fromisoformat(changed_at).timestamp()
    old = datetime.fromisoformat(last["finished_at"]).timestamp() < changed
    if (last["provider"], last["model"]) == chat or not old:
        found = _refusal(last)
        if found is not None:
            return found
    row = conn.execute(
        sql + " AND provider = ? AND model = ?" + newest, (*days, agent_id, *chat)
    ).fetchone()
    return None if row is None else _refusal(row)


def _refusal(row: sqlite3.Row) -> Problem | None:
    found = _ERROR.match(row["error"] or "")
    if found is None or int(found[1]) not in REFUSED:
        return None
    status = int(found[1])
    model = f"{row['provider']}/{row['model']}"
    if status in KEY_REFUSED:
        text = f"The provider refused the key of the app for {model} (HTTP {status})"
    else:
        text = f"The provider refused the call of {model} (HTTP {status})"
        if cause := _cause(found[2]):
            text += f": {cause}"
    return Problem("model_call_refused", text[:MAX_MESSAGE], since=row["finished_at"])


def _cause(body: str) -> str:
    """The message in an error body of the provider, else its start."""
    match = _MESSAGE.search(body)
    if match is None:
        return " ".join(body.split())
    try:
        text = json.loads(f'"{match[1]}"')
    except ValueError:
        text = match[1]
    return " ".join(str(text).split())
