"""The wake reasons of a code agent and their merge (design-code-first 11.1
and 12).

Terms:

- **Wake reason**: a cause for a conversation turn. The kinds are in
  ``REASONS``. No other cause starts a turn: an invocation never starts a
  turn directly.
- **Pending wake**: the merged wake reasons of one agent that wait for the
  next turn. ``Wake`` holds it. The merge key is the agent.
- **Fingerprint**: the failure class of an invocation (``contract.py``).
  Each failure adds to the count of its fingerprint in the pending wake,
  and keeps the first time, the last time and the latest case.
- **Error turn**: a turn that handles ``error`` or ``invalid_result``
  reasons. **Attention turn**: a turn that handles ``attention`` reasons.
- **Resume**: something outside the agent stopped a turn: an app stop or
  crash (``interrupted``) or the daily budget (``budget``) (TASK-80.4).
  The next turn continues the work of the stopped turn from its last safe
  step: the newest complete snapshot of the history.

The router coalescing of task-57 merges the HA state changes of queued
invocations. A wake is not an invocation, so this module merges with the
same rule (one pending item for each merge key) but its own data.

``admit`` is the rate policy of section 12. It is a pure function of the
pending wake, the limits of the core and the recent turns.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from hagent_app.agents.definition import TurnLimits

type ReasonKind = Literal[
    "schedule",
    "error",
    "invalid_result",
    "attention",
    "commit_reminder",
    "request_decision",
    "chat",
    "resume",
]
REASONS: tuple[ReasonKind, ...] = (
    "schedule",
    "error",
    "invalid_result",
    "attention",
    "commit_reminder",
    "request_decision",
    "chat",
    "resume",
)
ERROR_KINDS = frozenset({"error", "invalid_result"})

# The invocation IDs that one entry keeps: the newest ones.
MAX_INVOCATION_IDS = 5
# The most characters of the latest case of a failure (traceback or error).
MAX_CASE_CHARS = 8000
# The most characters of the result of an invalid result, as JSON text.
MAX_RESULT_CHARS = 4000
# The most entries of each kind in one pending wake. More distinct
# fingerprints or texts merge into the counter ``dropped``.
MAX_ENTRIES = 50
# The most request decisions and chat messages in one pending wake.
MAX_ITEMS = 50
DAY = timedelta(hours=24)


def _keep_ids(ids: list[str], new: str | None) -> list[str]:
    if new is None or new in ids:
        return ids
    return [*ids, new][-MAX_INVOCATION_IDS:]


@dataclass(slots=True)
class Failure:
    """One failure that enters a pending wake.

    ``kind`` is ``error`` or ``invalid_result``. ``source`` says where the
    failure comes from: an invocation (``invocation``), a reload point that
    did not start (``reload``), an invalid ``agent.toml`` (``agent_toml``) or
    a restored protected file (``protected_file``). ``at`` is the time of
    the failure: the start time for an invocation.
    """

    fingerprint: str
    kind: Literal["error", "invalid_result"]
    at: str
    source: str = "invocation"
    invocation_id: str | None = None
    commit: str | None = None
    dirty: bool | None = None
    case: str | None = None
    validation_errors: list[dict[str, Any]] | None = None
    result: str | None = None


@dataclass(slots=True)
class FailureEntry:
    """The merged failures of one fingerprint in a pending wake."""

    fingerprint: str
    kind: str
    count: int
    first_at: str
    last_at: str
    source: str
    commit: str | None
    dirty: bool | None
    case: str | None
    validation_errors: list[dict[str, Any]] | None
    result: str | None
    invocation_ids: list[str] = field(default_factory=list)

    @classmethod
    def first(cls, failure: Failure) -> FailureEntry:
        """The entry of the first failure of a fingerprint."""
        entry = cls(
            fingerprint=failure.fingerprint,
            kind=failure.kind,
            count=0,
            first_at=failure.at,
            last_at=failure.at,
            source=failure.source,
            commit=None,
            dirty=None,
            case=None,
            validation_errors=None,
            result=None,
        )
        entry.add(failure)
        return entry

    def add(self, failure: Failure) -> None:
        """Count one more failure. The latest case replaces the old one."""
        self.count += 1
        self.first_at = min(self.first_at, failure.at)
        if failure.at >= self.last_at or self.count == 1:
            self.last_at = failure.at
            self.kind = failure.kind
            self.source = failure.source
            self.commit = failure.commit
            self.dirty = failure.dirty
            self.case = None if failure.case is None else failure.case[-MAX_CASE_CHARS:]
            self.validation_errors = failure.validation_errors
            self.result = (
                None if failure.result is None else failure.result[:MAX_RESULT_CHARS]
            )
        self.invocation_ids = _keep_ids(self.invocation_ids, failure.invocation_id)

    def absorb(self, other: FailureEntry) -> None:
        """Merge the entry of the same fingerprint from another wake. The
        newer case wins."""
        newer = other.last_at >= self.last_at
        self.count += other.count
        self.first_at = min(self.first_at, other.first_at)
        if newer:
            self.last_at = other.last_at
            self.kind = other.kind
            self.source = other.source
            self.commit = other.commit
            self.dirty = other.dirty
            self.case = other.case
            self.validation_errors = other.validation_errors
            self.result = other.result
        for ident in other.invocation_ids:
            self.invocation_ids = _keep_ids(self.invocation_ids, ident)

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "fingerprint": self.fingerprint,
            "kind": self.kind,
            "count": self.count,
            "first_at": self.first_at,
            "last_at": self.last_at,
            "source": self.source,
            "commit": self.commit,
            "dirty": self.dirty,
            "case": self.case,
            "validation_errors": self.validation_errors,
            "result": self.result,
            "invocation_ids": list(self.invocation_ids),
        }

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> FailureEntry:
        """The entry of its JSON form."""
        return cls(
            fingerprint=str(data["fingerprint"]),
            kind=str(data["kind"]),
            count=int(data["count"]),
            first_at=str(data["first_at"]),
            last_at=str(data["last_at"]),
            source=str(data.get("source", "invocation")),
            commit=data.get("commit"),
            dirty=data.get("dirty"),
            case=data.get("case"),
            validation_errors=data.get("validation_errors"),
            result=data.get("result"),
            invocation_ids=list(data.get("invocation_ids", [])),
        )


@dataclass(slots=True)
class AttentionEntry:
    """The merged attention requests of one text. The text is the
    fingerprint (design-code-first 12)."""

    text: str
    count: int
    first_at: str
    last_at: str
    invocation_ids: list[str] = field(default_factory=list)

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "text": self.text,
            "count": self.count,
            "first_at": self.first_at,
            "last_at": self.last_at,
            "invocation_ids": list(self.invocation_ids),
        }

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> AttentionEntry:
        """The entry of its JSON form."""
        return cls(
            text=str(data["text"]),
            count=int(data["count"]),
            first_at=str(data["first_at"]),
            last_at=str(data["last_at"]),
            invocation_ids=list(data.get("invocation_ids", [])),
        )


@dataclass(slots=True)
class Wake:
    """The pending wake of one agent: the merged wake reasons.

    - ``schedule``: the time and the cause of the due schedule, or ``None``.
    - ``failures``: one entry for each fingerprint (``error`` and
      ``invalid_result``).
    - ``attention``: one entry for each text.
    - ``commit_reminder``: the dirty state, or ``None``.
    - ``request_decisions``: the new decisions of change requests.
    - ``chat``: the chat messages that wait.
    - ``resume``: the stopped turn to continue (``turn_id``, ``cause``:
      ``interrupted`` or ``budget``, ``at``, ``attempt``), or ``None``.
    - ``dropped``: the count of failures and texts that did not fit
      (``MAX_ENTRIES``).
    """

    schedule: dict[str, Any] | None = None
    failures: dict[str, FailureEntry] = field(default_factory=dict)
    attention: dict[str, AttentionEntry] = field(default_factory=dict)
    commit_reminder: dict[str, Any] | None = None
    request_decisions: list[dict[str, Any]] = field(default_factory=list)
    chat: list[dict[str, Any]] = field(default_factory=list)
    resume: dict[str, Any] | None = None
    dropped: int = 0

    # -------------------------------------------------------------- merge

    def add_failure(self, failure: Failure) -> None:
        """Merge one failure by its fingerprint."""
        entry = self.failures.get(failure.fingerprint)
        if entry is not None:
            entry.add(failure)
        elif len(self.failures) >= MAX_ENTRIES:
            self.dropped += 1
        else:
            self.failures[failure.fingerprint] = FailureEntry.first(failure)

    def add_attention(self, text: str, at: str, invocation_id: str | None) -> None:
        """Merge one attention request by its text."""
        entry = self.attention.get(text)
        if entry is None:
            if len(self.attention) >= MAX_ENTRIES:
                self.dropped += 1
                return
            entry = self.attention[text] = AttentionEntry(text, 0, at, at)
        entry.count += 1
        entry.first_at = min(entry.first_at, at)
        entry.last_at = max(entry.last_at, at)
        entry.invocation_ids = _keep_ids(entry.invocation_ids, invocation_id)

    def add_schedule(self, data: dict[str, Any]) -> None:
        """Set the due schedule. A second one keeps the first time."""
        if self.schedule is None:
            self.schedule = dict(data)

    def add_commit_reminder(self, data: dict[str, Any]) -> None:
        """Set the dirty state. A newer state replaces the old one."""
        self.commit_reminder = dict(data)

    def add_request_decision(self, data: dict[str, Any]) -> None:
        """Add one decision of a change request."""
        self.request_decisions = [*self.request_decisions, dict(data)][-MAX_ITEMS:]

    def add_chat(self, data: dict[str, Any]) -> None:
        """Add one chat message."""
        self.chat = [*self.chat, dict(data)][-MAX_ITEMS:]

    def add_resume(self, data: dict[str, Any]) -> None:
        """Set the ``resume`` reason. A newer stop replaces the old one."""
        self.resume = dict(data)

    def merge(self, other: Wake) -> None:
        """Merge the reasons of ``other`` into this wake (TASK-80.3: the
        reasons that reach a running turn join the wake of the turn)."""
        if self.schedule is None and other.schedule is not None:
            self.schedule = dict(other.schedule)
        for fingerprint, entry in other.failures.items():
            mine = self.failures.get(fingerprint)
            if mine is not None:
                mine.absorb(entry)
            elif len(self.failures) >= MAX_ENTRIES:
                self.dropped += entry.count
            else:
                self.failures[fingerprint] = FailureEntry.from_data(entry.to_data())
        for text, item in other.attention.items():
            current = self.attention.get(text)
            if current is None:
                if len(self.attention) >= MAX_ENTRIES:
                    self.dropped += item.count
                    continue
                self.attention[text] = AttentionEntry.from_data(item.to_data())
                continue
            current.count += item.count
            current.first_at = min(current.first_at, item.first_at)
            current.last_at = max(current.last_at, item.last_at)
            for ident in item.invocation_ids:
                current.invocation_ids = _keep_ids(current.invocation_ids, ident)
        if other.commit_reminder is not None:
            self.commit_reminder = dict(other.commit_reminder)
        self.request_decisions = [
            *self.request_decisions,
            *other.request_decisions,
        ][-MAX_ITEMS:]
        self.chat = [*self.chat, *other.chat][-MAX_ITEMS:]
        if other.resume is not None:
            self.resume = dict(other.resume)
        self.dropped += other.dropped

    def requeue(self, turn: Wake) -> int:
        """Put the request decisions and the chat messages of a turn that
        did not end back in front of the ones that wait. Return the count of
        items put back."""
        self.request_decisions = [*turn.request_decisions, *self.request_decisions][
            -MAX_ITEMS:
        ]
        self.chat = [*turn.chat, *self.chat][-MAX_ITEMS:]
        return len(turn.request_decisions) + len(turn.chat)

    def drop_chat(self, invocation_id: str) -> bool:
        """Remove the chat message ``invocation_id``. Return True if the
        wake held it."""
        kept = [m for m in self.chat if m.get("invocation_id") != invocation_id]
        found = len(kept) != len(self.chat)
        self.chat = kept
        return found

    def drop_fingerprint(self, fingerprint: str) -> None:
        """Remove the entry of a blocked fingerprint."""
        self.failures.pop(fingerprint, None)

    # -------------------------------------------------------------- views

    def kinds(self) -> list[ReasonKind]:
        """The wake reason kinds of this wake, in the order of ``REASONS``."""
        found: set[str] = set()
        if self.schedule is not None:
            found.add("schedule")
        found.update(e.kind for e in self.failures.values())
        if self.attention:
            found.add("attention")
        if self.commit_reminder is not None:
            found.add("commit_reminder")
        if self.request_decisions:
            found.add("request_decision")
        if self.chat:
            found.add("chat")
        if self.resume is not None:
            found.add("resume")
        return [kind for kind in REASONS if kind in found]

    def empty(self) -> bool:
        """True when no reason waits."""
        return not self.kinds()

    def split(self, *, errors: bool, attention: bool) -> tuple[Wake, Wake]:
        """The wake of a turn and the rest that stays pending.

        The turn takes the failures only with ``errors`` and the attention
        requests only with ``attention``. It always takes the other reasons:
        they merge into any turn.
        """
        turn = Wake(
            schedule=self.schedule,
            commit_reminder=self.commit_reminder,
            request_decisions=self.request_decisions,
            chat=self.chat,
            resume=self.resume,
        )
        rest = Wake(dropped=self.dropped)
        if errors:
            turn.failures = self.failures
            turn.dropped = self.dropped
            rest.dropped = 0
        else:
            rest.failures = self.failures
        if attention:
            turn.attention = self.attention
        else:
            rest.attention = self.attention
        return turn, rest

    # --------------------------------------------------------------- JSON

    def to_data(self) -> dict[str, Any]:
        """The JSON form. An empty wake gives ``{}``."""
        data: dict[str, Any] = {}
        if self.schedule is not None:
            data["schedule"] = self.schedule
        if self.failures:
            data["failures"] = [e.to_data() for e in self.failures.values()]
        if self.attention:
            data["attention"] = [e.to_data() for e in self.attention.values()]
        if self.commit_reminder is not None:
            data["commit_reminder"] = self.commit_reminder
        if self.request_decisions:
            data["request_decisions"] = list(self.request_decisions)
        if self.chat:
            data["chat"] = list(self.chat)
        if self.resume is not None:
            data["resume"] = self.resume
        if self.dropped:
            data["dropped"] = self.dropped
        return data

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> Wake:
        """The wake of its JSON form."""
        failures = [FailureEntry.from_data(e) for e in data.get("failures", [])]
        attention = [AttentionEntry.from_data(e) for e in data.get("attention", [])]
        return cls(
            schedule=data.get("schedule"),
            failures={e.fingerprint: e for e in failures},
            attention={e.text: e for e in attention},
            commit_reminder=data.get("commit_reminder"),
            request_decisions=list(data.get("request_decisions", [])),
            chat=list(data.get("chat", [])),
            resume=data.get("resume"),
            dropped=int(data.get("dropped", 0)),
        )


# --------------------------------------------------------------- policy


@dataclass(frozen=True, slots=True)
class PastTurn:
    """One turn of the last 24 hours, for the rate limits."""

    started_at: datetime
    reasons: frozenset[str]


@dataclass(frozen=True, slots=True)
class Admission:
    """The decision of ``admit``.

    ``start`` True: a turn starts now. ``errors`` and ``attention`` say
    whether it takes those reasons. ``start`` False: ``retry_at`` is the
    earliest time when a pending reason can pass its limits, or ``None``
    when only a new reason can start a turn.
    """

    start: bool
    errors: bool = False
    attention: bool = False
    retry_at: datetime | None = None


def _window(
    turns: Sequence[PastTurn],
    kinds: frozenset[str] | None,
    now: datetime,
    interval: timedelta,
    per_day: int,
) -> tuple[bool, datetime | None]:
    """Whether a turn of ``kinds`` (``None``: of any kind) passes its limits
    now, and if not, when it can."""
    day_ago = now - DAY
    mine = sorted(
        t.started_at
        for t in turns
        if t.started_at > day_ago and (kinds is None or t.reasons & kinds)
    )
    retry: list[datetime] = []
    if len(mine) >= per_day:
        if per_day == 0:
            return False, None
        retry.append(mine[len(mine) - per_day] + DAY)
    if mine and now - mine[-1] < interval:
        retry.append(mine[-1] + interval)
    if retry:
        return False, max(retry)
    return True, None


def admit(
    wake: Wake,
    limits: TurnLimits,
    turns: Sequence[PastTurn],
    now: datetime,
) -> Admission:
    """The rate policy (design-code-first 12).

    - No limit counts the turns of all reasons (TASK-80.2): the budgets
      limit their cost.
    - A turn takes the failures only when the error limits pass, and the
      attention requests only when the attention limits pass.
    - The other reasons (schedule, commit reminder, request decision, chat,
      resume) start a turn alone, and merge into any turn.
    """
    kinds = set(wake.kinds())
    if not kinds:
        return Admission(start=False)
    errors_ok = attention_ok = False
    retry: list[datetime] = []
    if kinds & ERROR_KINDS:
        errors_ok, at = _window(
            turns,
            ERROR_KINDS,
            now,
            timedelta(minutes=limits.error_interval_minutes),
            limits.error_turns_per_day,
        )
        if at is not None:
            retry.append(at)
    if "attention" in kinds:
        attention_ok, at = _window(
            turns,
            frozenset({"attention"}),
            now,
            timedelta(minutes=limits.attention_interval_minutes),
            limits.attention_turns_per_day,
        )
        if at is not None:
            retry.append(at)
    others = kinds - ERROR_KINDS - {"attention"}
    if others or errors_ok or attention_ok:
        return Admission(start=True, errors=errors_ok, attention=attention_ok)
    return Admission(start=False, retry_at=min(retry) if retry else None)
