"""The problems that stop the work of a machine agent (TASK-210.33,
TASK-210.36, TASK-210.38, design-machine section 18.8).

A **problem** is a cause that stays until the operator or a new budget day
ends it. The items of the inbox then wait, and the agent posts nothing about
it. The operator sees the problem in the UI.

Each problem comes from the records of the app: the checks of the relay, the
budgets, the model calls of the meter and the reads of the inbox. No value comes
from the agent, so the problem also shows for an agent of its own and for an
agent that stopped. The one exception is the setup of a template
(``setup_status.py``): its error is a text of the machine.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.pool import SERVICE
from hagent_app.providers.errors import IN_FLIGHT_REASON, QUOTA_CODES
from hagent_app.providers.meter import SpentBudget

# The statuses of a call that fails again in the same way. 408 and 429 pass,
# and so does a 5xx. The default agent has the same list
# (``machine-agent/src/hagent_agent/models.py``). An account with no credit
# gives 402, or 429 with one of ``QUOTA_CODES``.
REFUSED = frozenset({400, 401, 403, 404, 413, 422})
PAYMENT_REQUIRED = 402
TOO_MANY = 429
# These replies can hold a part of the key, so their text stays out.
KEY_REFUSED = frozenset({401, 403})
# The age of the last call that the app still shows.
DAYS = 7
# A waiting item makes the default agent try again every 10 minutes, so a
# refusal that still stops it is not older than this.
WAITING_AGE = timedelta(minutes=30)
MAX_MESSAGE = 500
# The default agent always has a long poll open, and it waits at most 30 s
# after an error. The start of a machine and of its agent takes less than this.
UNREAD_AGE = timedelta(minutes=5)
# Items build up when ``BEHIND_ITEMS`` of them each wait for ``BEHIND_AGE`` and no
# read took them. One default read takes 20 items, so more than one read is behind.
# In 30 minutes, a program that needs 1 s for an item clears a full inbox (1000).
# So a short burst does not come here, and one old item with a new burst neither.
BEHIND_ITEMS = inbox_rows.DEFAULT_READ_LIMIT
BEHIND_AGE = timedelta(minutes=30)
# A name costs nothing, so a loop can fill many inboxes. The last problem in the
# list says how many more there are.
MAX_INBOX_PROBLEMS = 5
# A longer time shows in hours.
MAX_MINUTES = 120
# The error of a refused call in ``provider_calls`` (``relay.UpstreamError``).
_ERROR = re.compile(
    r"UpstreamError: the provider returned HTTP (\d{3})(?: in the stream)?: (.*)", re.S
)
# Two texts of a JSON error body that the meter cut.
_TEXT = r'\s*:\s*"((?:[^"\\]|\\u[0-9a-fA-F]{4}|\\[^u])*)'
_MESSAGE = re.compile(r'"message"' + _TEXT)
_RAW = re.compile(r'"raw"' + _TEXT)


@dataclass(frozen=True, slots=True)
class Problem:
    """``since`` is the time of the last refused call or inbox item, or of the
    last read of the inbox (``None``: no read since the start of the app).
    For ``inbox_behind``, it is the time since which the items wait. ``until``
    is the time at which the problem ends with no action. ``inbox`` is the name
    of the inbox that has the problem, for the two checks of a reader."""

    code: str
    message: str
    since: str | None = None
    until: str | None = None
    inbox: str | None = None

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


def disk_problem(*, start_failed: bool, full: bool, disk_gib: int) -> Problem | None:
    """The problem of a machine with a full disk. ``start_failed``: the last
    start failed for it. The app could not repair the machine then. ``full``:
    the machine has no free space now."""
    if start_failed:
        return Problem(
            "disk_start_failed",
            f"The machine does not start: its disk of {disk_gib} GiB is full, and"
            " Incus cannot write its own files there. Next step: start"
            f" {SERVICE} on the host, then send a message to the agent",
        )
    if full:
        return Problem(
            "disk_full",
            f"The disk of the machine is full (limit {disk_gib} GiB), so the agent"
            " cannot save files. Next step: tell the agent to remove files that it"
            " does not need, or revert the machine to an older version",
        )
    return None


def image_problem(version: int | None, needed: int) -> Problem:
    """The problem of a machine that keeps the layout before TASK-256,
    because its image is older than ``needed`` (``version``; ``None``: the
    machine shows no version). The machine still works with that layout."""
    shown = "an unknown version" if version is None else f"version {version}"
    return Problem(
        "image_outdated",
        f"The machine has image {shown}. The /hagent layout needs version"
        f" {needed}, so the machine keeps the old layout with /opt/hagent. Next"
        " step: run deploy/machine/update-agent.sh on the host for this machine,"
        " then restart the machine",
    )


def _time(age: timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    return f"{minutes} minutes" if minutes < MAX_MINUTES else f"{minutes // 60} hours"


def inbox_problem(
    waits: datetime | None,
    ready: Sequence[datetime],
    last_read: datetime | None,
    now: datetime,
    inbox: str = DEFAULT_INBOX,
) -> Problem | None:
    """The problem of an agent that runs and does not read an inbox
    (TASK-210.33, TASK-266.3). ``waits`` is the time since which an item waits
    for a read (``inbox.Load``). ``ready`` holds the times from which the agent can
    read: the app gives it ``UNREAD_AGE`` after each one.

    The agent can be a program of the operator, so the text names no part of
    the default agent. A healthy program can work for a long time before its next
    read, so the text gives no cause as a fact. The UI adds the next step: it
    depends on the place of the box."""
    if waits is None or now - (start := max(waits, *ready)) < UNREAD_AGE:
        return None
    # With no read since the start of the app, only this time is sure.
    time = _time(now - (last_read or start))
    text = (
        "The machine runs, but the agent program in it did not read its inbox for"
        f" {time}. The program can be busy with long work, can hang, can have"
        " stopped, or can be too old for this app."
        if inbox == DEFAULT_INBOX
        else f"Items wait in the inbox {inbox}, but no program in the machine read it"
        f" for {time}. The name can be wrong. The program that reads it can also be"
        " busy with long work, can hang or can have stopped."
    )
    return Problem(
        "inbox_not_read",
        text,
        since=None if last_read is None else last_read.isoformat(),
        inbox=inbox,
    )


def behind_problem(
    load: inbox_rows.Load, ready: Sequence[datetime], now: datetime
) -> Problem | None:
    """The problem of an inbox where items build up although a program reads it
    (TASK-266.3). Only items that no read took count: a program can hold an item
    in a lease for a reason, for example until its budget is free. ``ready`` holds
    the times from which a program can take items. The last read is not one of
    them: a program that reads all the time can still be too slow."""
    if load.behind is None or now - max(load.behind, *ready) < BEHIND_AGE:
        return None
    reader = "The agent" if load.inbox == DEFAULT_INBOX else "A program in the machine"
    return Problem(
        "inbox_behind",
        f"{reader} reads the inbox {load.inbox}, but items build up:"
        f" {load.queued} items wait for a read, and {BEHIND_ITEMS} of them wait for"
        f" {_time(now - load.behind)} or longer. The items can come faster than the"
        " program ends them, or it can be busy with long work.",
        since=load.behind.isoformat(),
        inbox=load.inbox,
    )


def first_problems(found: Sequence[Problem]) -> list[Problem]:
    """The first ``MAX_INBOX_PROBLEMS`` problems. The last one says how many
    more inboxes have a problem."""
    shown = list(found[:MAX_INBOX_PROBLEMS])
    if more := len(found) - len(shown):
        text = f"{more} more {'inbox has' if more == 1 else 'inboxes have'} a problem."
        shown[-1] = replace(shown[-1], message=f"{shown[-1].message} {text}")
    return shown


_LIMITS = {
    "inbox_full": "the inbox {inbox} is full ({items} waiting items)",
    "events_full": "all its inboxes together are full ({events} waiting events)",
    "rate_limited": "more than {adds} new items in one minute",
}


def limit_problems(hits: Sequence[inbox_rows.LimitHit]) -> list[Problem]:
    """One problem for each limit that refused an item of a program in the
    machine (TASK-266.1). The program got an error, and the chat still works.
    The name of an inbox comes from the agent, but its form is fixed
    (``inbox.inbox_name``)."""
    return [
        Problem(
            "inbox_limit",
            "hagent refused new inbox items of a program in the machine: "
            + _LIMITS[hit.reason].format(
                inbox=hit.inbox,
                items=inbox_rows.MAX_WAITING_ITEMS,
                events=inbox_rows.MAX_WAITING_EVENTS,
                adds=inbox_rows.MAX_ADDS,
            )
            + ". A loop in the code of the agent can be the cause, or a program"
            " that stopped its reads.",
            since=hit.at,
        )
        for hit in hits
    ]


def refused_call(  # noqa: PLR0913, PLR0917 - what decides if a call counts
    conn: sqlite3.Connection,
    agent_id: str,
    chat: tuple[str, str],
    changed_at: str,
    now: datetime,
    today: str,
    *,
    waiting: bool,
) -> Problem | None:
    """The refused call that stops the agent, or ``None``. ``chat`` is its chat
    model (provider, model).

    With waiting items, the agent tries again every 10 minutes. So only a new
    refusal counts: the one of the last call, or of the last call of the chat
    model. A program in the machine can use another model that works.

    With no waiting item, no new call comes. Then only the last call counts,
    and only when it called the chat model.

    A call of another model from before the last change of the definition
    (``changed_at``) does not count: the operator can have replaced it."""
    first = date.fromisoformat(today)
    days = [(first - timedelta(days=n)).isoformat() for n in range(DAYS)]
    last = _last_call(conn, agent_id, days)
    if last is None:
        return None
    at = datetime.fromisoformat(last["finished_at"])
    own = (last["provider"], last["model"]) == chat
    if not waiting:
        return _refusal(last) if own else None
    oldest = now - WAITING_AGE
    if at < oldest:
        return None
    changed = datetime.fromisoformat(changed_at).timestamp()
    if own or at.timestamp() >= changed:
        found = _refusal(last)
        if found is not None or own:
            return found
    # The calls of the last ``WAITING_AGE`` are from two days at most.
    row = _last_call(conn, agent_id, days[:2], chat)
    if row is None or datetime.fromisoformat(row["finished_at"]) < oldest:
        return None
    return _refusal(row)


def _last_call(
    conn: sqlite3.Connection,
    agent_id: str,
    days: Sequence[str],
    chat: tuple[str, str] | None = None,
) -> sqlite3.Row | None:
    """The last model call of the agent in ``days`` (the newest day first). One
    query for each day reads the index ``provider_calls_day`` from its end,
    with no sort."""
    sql = (
        "SELECT provider, model, error, finished_at FROM provider_calls"
        " WHERE budget_day = ? AND agent_id = ? AND purpose = 'machine'"
    )
    if chat is not None:
        sql += " AND provider = ? AND model = ?"
    for day in days:
        row: sqlite3.Row | None = conn.execute(
            sql + " ORDER BY id DESC LIMIT 1", (day, agent_id, *(chat or ()))
        ).fetchone()
        if row is not None:
            return row
    return None


def _refusal(row: sqlite3.Row) -> Problem | None:
    found = _ERROR.match(row["error"] or "")
    if found is None:
        return None
    status, body = int(found[1]), found[2]
    model = f"{row['provider']}/{row['model']}"
    if status in KEY_REFUSED:
        text = f"The provider refused the key or the access for {model} (HTTP {status})"
        return Problem("model_call_refused", text, since=row["finished_at"])
    if _no_credit(status, body):
        text = (
            f"The account of the app at {row['provider']} has no credit or no quota"
            f" for {model} (HTTP {status}). This is not a budget of hagent"
        )
    elif status in REFUSED:
        text = f"The provider refused the call of {model} (HTTP {status})"
    else:
        return None
    if cause := _cause(body):
        text += f": {cause}"
    return Problem("model_call_refused", text[:MAX_MESSAGE], since=row["finished_at"])


def _no_credit(status: int, body: str) -> bool:
    """True when the account of the app at the provider has no credit. A 402
    in the records always comes from the provider: the app refuses a call for
    a budget of hagent with no record. A 402 for the cost of the other open
    calls passes."""
    if status == PAYMENT_REQUIRED:
        return IN_FLIGHT_REASON not in body
    return status == TOO_MANY and any(f'"{code}"' in body for code in QUOTA_CODES)


def _cause(body: str) -> str:
    """The message in an error body of the provider, else its start. OpenRouter
    puts the body of the real provider as a text into ``raw``."""
    if (raw := _field(_RAW, body)) and raw.strip():
        return _cause(raw)
    text = _field(_MESSAGE, body)
    text = " ".join((body if text is None else text).split())
    # A control or format character can change how the text looks.
    text = "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cf"})
    # The meter can cut the text between the two halves of a character.
    return text.encode("utf-8", "replace").decode()


def _field(pattern: re.Pattern[str], body: str) -> str | None:
    match = pattern.search(body)
    if match is None:
        return None
    try:
        return str(json.loads(f'"{match[1]}"', strict=False))
    except ValueError:
        return match[1]
