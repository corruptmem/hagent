"""The problems that stop the work of a machine agent (TASK-210.33,
TASK-210.36, TASK-210.38, design-machine section 18.8).

A **problem** is a cause that stays until the operator or a new budget day
ends it. The items of the inbox then wait, and the agent posts nothing about
it. The operator sees the problem in the UI. One warning stops no work: a
repository of the agent has a public remote (TASK-66.11).

Each problem comes from the records of the app: the checks of the relay, the
budgets, the model calls of the meter and the reads of the inbox. No value comes
from the agent, so the problem also shows for an agent of its own and for an
agent that stopped. One problem is different: the app finds an agent that does not
start in the journal of its machine, and the operator reads the last lines of it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.pool import SERVICE
from hagent_app.providers.errors import IN_FLIGHT_REASON, QUOTA_CODES
from hagent_app.providers.meter import SpentBudget
from hagent_app.repos.remote import PublicRemote

# The statuses of a call that fails again in the same way. 408 and 429 pass,
# and so does a 5xx. The default agent has the same list. An account with no
# credit gives 402, or 429 with one of ``QUOTA_CODES``.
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
# A name costs nothing, so a loop can fill many inboxes, and more problems hide the
# chat on a phone. The last problem in the list says how many more there are.
MAX_INBOX_PROBLEMS = 3
# This many ends of the agent program with no read of its inbox are a problem.
FAILED_STARTS = 3
# An agent that works has a read open. So the app looks at the journal only after this
# time with no read, and it keeps the answer for some seconds.
START_LOOK_AGE = timedelta(seconds=10)
START_LOOK_KEEP = timedelta(seconds=15)
MAX_LOG_LINES = 8
MAX_LOG_CHARS = 300
# The line of ``agentd`` after each end of the agent (its README.md, "The contract with
# hagent"), and the line of systemd after each end of the service.
_AGENT_ENDED = re.compile(r"agentd: the agent program ended\b")
_SERVICE_ENDED = re.compile(r"\S+: Scheduled restart job, restart counter is at ")
# The other lines of systemd about the service that give a cause. They have paths of the
# service and codes, and no text of a program.
_SERVICE_FAILED = re.compile(
    r"\S+\.service: (?!Consumed |Scheduled restart job)", re.ASCII
)
MAX_CAUSES = 4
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
    of the inbox that has the problem, for the two checks of a reader. ``log`` has
    lines of the journal of the machine."""

    code: str
    message: str
    since: str | None = None
    until: str | None = None
    inbox: str | None = None
    log: tuple[str, ...] = ()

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


def restart_problem(*, needed: bool) -> Problem | None:
    """The problem of a machine that runs since before an update that changed its
    folders (TASK-259). The app never stops such a machine itself: its programs
    can control a device at that moment."""
    if not needed:
        return None
    return Problem(
        "restart_needed",
        "hagent has a security update that needs a restart of this machine. The"
        " agent works until then, without this update. Restart the machine as soon"
        " as its programs can stop for a moment",
    )


def kill_problem(
    *, count: int, last_at: str | None, limit_mib: float | None
) -> Problem:
    """The memory kills of the last 24 hours (TASK-301). The numbers come from the
    host. The names of the services come from the machine, so they stay out."""
    limit = "" if limit_mib is None else f" of {limit_mib:g} MiB"
    return Problem(
        "memory_kills",
        f"The kernel stopped {count} process{'' if count == 1 else 'es'} of this"
        f" machine in the last 24 hours, because the machine used all of its memory"
        f"{limit}. The agent got a message about it. When it goes on, give the"
        " machine more memory",
        since=last_at,
    )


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
        else f"No program in the machine read the inbox {inbox} for {time}, and items"
        " wait there. The name can be wrong, or its program is busy, hangs or"
        " stopped."
    )
    return Problem(
        "inbox_not_read",
        text,
        since=None if last_read is None else last_read.isoformat(),
        inbox=inbox,
    )


def start_problem(
    lines: Sequence[Mapping[str, Any]], since: datetime, last_read: datetime | None
) -> Problem | None:
    """The problem of an agent program that ends again and again (TASK-293.19).
    ``lines`` are the journal lines of its service and of systemd about it, the oldest
    first (``journal.MachineLogs.of_agent``). Only a line after ``since`` counts: the
    last read of the inbox, or the start of the machine.

    The machine writes these lines. A wrong one can only show a notice in the chat of
    its own agent."""
    new = [e for e in lines if datetime.fromisoformat(e["time"]) > since]
    ends = [
        e
        for e in new
        if (_AGENT_ENDED if e["source"] == "agent" else _SERVICE_ENDED).match(e["text"])
    ]
    if len(ends) < FAILED_STARTS:
        return None
    own = [
        e
        for e in new
        if e["source"] == "agent"
        and e["text"].strip()
        and not e["text"].startswith("agentd: ")
    ]
    # When the service itself ends, only systemd knows the cause. Each end repeats the
    # same lines, so take the newest one of each.
    causes = dict.fromkeys(
        e["text"]
        for e in reversed(new)
        if e["source"] == "system" and _SERVICE_FAILED.match(e["text"])
    )
    last = [e["text"] for e in ends if e["source"] == "agent"][-1:]
    log = [
        *(e["text"] for e in own[-MAX_LOG_LINES:]),
        *reversed([*causes][:MAX_CAUSES]),
        *last,
    ]
    return Problem(
        "agent_not_started",
        f"The agent program ended {len(ends)} times and did not read its messages."
        " It starts again and again, with a longer wait each time.",
        since=None if last_read is None else last_read.isoformat(),
        inbox=DEFAULT_INBOX,
        log=tuple(text[:MAX_LOG_CHARS] for text in log),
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
        f"{reader} reads the inbox {load.inbox}, but it is behind: {load.queued} items"
        f" wait, {BEHIND_ITEMS} of them for {_time(now - load.behind)} or longer.",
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


def public_remote_problems(
    found: Sequence[PublicRemote], now: datetime
) -> list[Problem]:
    """One warning for each public remote (TASK-66.11). A remote with no second
    confirmation (``allow_public``) shows while it is public: the app does not
    push to it. A remote with it shows for ``DAYS`` days after it became public
    on GitHub. A remote that the operator knew as public shows nothing."""
    out = []
    for r in found:
        if not r.allow_public:
            since = _stored_time(r.changed_at)
            text = (
                f"The GitHub repository of {r.name} is public: {r.url}. hagent does"
                " not push to it. Next step: make it private on GitHub and select"
                " Copy now in /repos, or allow a public repository in /repos."
            )
        elif (since := _stored_time(r.warn_at)) and now - since < timedelta(days=DAYS):
            text = (
                f"The GitHub repository of {r.name} became public: {r.url}. hagent"
                " still pushes to it, because its remote allows a public repository."
                " Anyone can read it. Next step: make it private on GitHub, or"
                " remove the remote in /repos."
            )
        else:
            continue
        stamp = None if since is None else since.isoformat()
        out.append(Problem("remote_public", text, since=stamp))
    return out


def _stored_time(value: str | None) -> datetime | None:
    """A stored time with a time zone, else ``None``: the file of the push state
    can hold any text."""
    try:
        found = datetime.fromisoformat(value or "")
    except TypeError, ValueError:
        return None
    return None if found.tzinfo is None else found


def choice_problem(cause: str) -> Problem:
    """The model is blocked that a program with no setting of its own must use. The
    app cannot know the setting of a program, so the text names both cases."""
    return Problem(
        "model_not_callable",
        f"{cause}. A program in the machine with no model setting of its own uses"
        " this model and stops. A program with its own setting can still work.",
    )


class EffortChecks:
    """The last answer of the effort cap of each capped model. The app refuses such
    a call before the meter, so no record of a call exists. The answers are in
    memory: after a restart of the app, the next try of the agent gives them again.
    """

    def __init__(self) -> None:
        # The agent, then the model key: the time, and the cause of a refusal.
        # Only a key with a cap comes here, so the size has a limit.
        self._last: dict[str, dict[str, tuple[datetime, str | None]]] = {}

    def add(self, agent_id: str, key: str, cause: str | None, at: datetime) -> None:
        self._last.setdefault(agent_id, {})[key] = (at, cause)

    def problem(  # noqa: PLR0913 - the agent and the time window
        self,
        agent_id: str,
        caps: Mapping[str, str],
        changed_at: str,
        last_call: datetime | None,
        now: datetime,
        *,
        waiting: bool,
    ) -> Problem | None:
        """The newest refusal that still counts. The rules are those of
        ``refused_call``: with waiting items, each model of the retry window counts.
        Else only the last call of the agent counts (``last_call``)."""
        checks = self._last.get(agent_id, {})
        for key in checks.keys() - caps.keys():
            del checks[key]
        oldest = max(
            datetime.fromisoformat(changed_at),
            now - (WAITING_AGE if waiting else timedelta(days=DAYS)),
        )
        if not waiting and last_call is not None:
            oldest = max(oldest, last_call)
        found = [(at, c) for at, c in checks.values() if c is not None and at >= oldest]
        if not found:
            return None
        at, cause = max(found)
        text = (
            f"hagent refused a model call: {cause}. Next step: set a permitted effort"
            " in the program, or change the cap"
        )
        return Problem("model_call_refused", text[:MAX_MESSAGE], since=at.isoformat())


def last_call(conn: sqlite3.Connection, agent_id: str, today: str) -> datetime | None:
    """The end of the last recorded model call of the agent in ``DAYS`` days."""
    first = date.fromisoformat(today)
    for n in range(DAYS):
        row = conn.execute(
            "SELECT finished_at FROM provider_calls WHERE budget_day = ?"
            " AND agent_id = ? AND purpose = 'machine' ORDER BY id DESC LIMIT 1",
            ((first - timedelta(days=n)).isoformat(), agent_id),
        ).fetchone()
        if row is not None:
            return datetime.fromisoformat(row["finished_at"])
    return None


def refused_call(  # noqa: PLR0913 - the agent and the time window
    conn: sqlite3.Connection,
    agent_id: str,
    changed_at: str,
    now: datetime,
    today: str,
    *,
    waiting: bool,
) -> Problem | None:
    """Show the last refusal. While work waits, check each model's latest
    call in the retry window. A helper model can work while another fails."""
    first = date.fromisoformat(today)
    changed = datetime.fromisoformat(changed_at).timestamp()
    seen: set[tuple[str, str]] = set()
    for n in range(2 if waiting else DAYS):
        day = (first - timedelta(days=n)).isoformat()
        rows = conn.execute(
            "SELECT provider, model, error, started_at, finished_at FROM provider_calls"
            " WHERE budget_day = ? AND agent_id = ? AND purpose = 'machine'"
            " ORDER BY id DESC",
            (day, agent_id),
        )
        for row in rows:
            at = datetime.fromisoformat(row["finished_at"])
            if datetime.fromisoformat(row["started_at"]).timestamp() < changed:
                return None
            if not waiting:
                return _refusal(row)
            if at < now - WAITING_AGE:
                return None
            key = (row["provider"], row["model"])
            if key not in seen:
                seen.add(key)
                if found := _refusal(row):
                    return found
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
