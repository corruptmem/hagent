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
- **Issues turn** (TASK-82.4): a turn that takes ``error``,
  ``invalid_result`` or ``attention`` reasons, or a turn of ``warning``
  reasons alone. Its wake text is one digest of all these items.
- **Warning**: a warning that the agent code logged during an invocation
  (the ``logging`` module at level WARNING or higher, or the ``warnings``
  module). The worker merges the warnings of one invocation by their
  fingerprint; the pending wake merges them again.
- **Delivery**: an issues turn took the entry of a fingerprint. ``Seen``
  holds the count of deliveries and the time of the last one.
- **Resume**: something outside the agent stopped a turn: an app stop or
  crash (``interrupted``) or the daily budget (``budget``) (TASK-80.4).
  The next turn continues the work of the stopped turn from its last safe
  step: the newest complete snapshot of the history.

The router coalescing of task-57 merges the HA state changes of queued
invocations. A wake is not an invocation, so this module merges with the
same rule (one pending item for each merge key) but its own data.

``admit`` is the pacing of section 12. It is a pure function of the
pending wake, the deliveries of its fingerprints, the recent turns and the
time. Its values are fixed (TASK-82.4), not settings:

- At most one issues turn starts in ``ISSUE_INTERVAL`` (10 minutes).
- A fingerprint with no delivery goes into the next issues turn.
- A fingerprint with ``n`` deliveries waits ``backoff(n)`` after its last
  delivery: 10 minutes times 1.5 to the power ``n - 1``, at most 2 hours.
  The attention requests of one text have the fingerprint
  ``attention_key(text)``.
- Warnings join any turn. A turn of warnings alone starts at most once in
  24 hours.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from hagent_app.code.contract import fingerprint_part

type ReasonKind = Literal[
    "trigger",
    "error",
    "invalid_result",
    "attention",
    "warning",
    "commit_reminder",
    "request_decision",
    "chat",
    "resume",
]
REASONS: tuple[ReasonKind, ...] = (
    "trigger",
    "error",
    "invalid_result",
    "attention",
    "warning",
    "commit_reminder",
    "request_decision",
    "chat",
    "resume",
)
ERROR_KINDS = frozenset({"error", "invalid_result"})
# The reasons of an issues turn that wait for their pacing. ``warning``
# joins any turn.
ISSUE_KINDS = frozenset({"error", "invalid_result", "attention"})
WARNING_ONLY = frozenset({"warning"})

# The invocation IDs that one entry keeps: the newest ones.
MAX_INVOCATION_IDS = 5
# The most characters of the latest case of a failure (traceback or error).
MAX_CASE_CHARS = 8000
# The most characters of the result of an invalid result, as JSON text.
MAX_RESULT_CHARS = 4000
# The most entries of each kind in one pending wake. More distinct
# fingerprints or texts merge into the counter ``dropped``.
MAX_ENTRIES = 50
# The most request decisions, chat messages and triggers in one pending
# wake.
MAX_ITEMS = 50
# The most changes or events that the entry of one event trigger keeps: the
# newest ones (TASK-160).
MAX_TRIGGER_CHANGES = 10
DAY = timedelta(hours=24)
# The fixed pacing of the issues turns (TASK-82.4).
ISSUE_INTERVAL = timedelta(minutes=10)
BACKOFF_START = timedelta(minutes=10)
BACKOFF_FACTOR = 1.5
BACKOFF_CAP = timedelta(hours=2)
# A turn of warnings alone starts at most once in this time.
WARNING_TURN_EVERY = DAY
# The most characters of the example text of a warning.
MAX_WARNING_CHARS = 2000


def backoff(deliveries: int) -> timedelta:
    """The wait after the last delivery of a fingerprint with
    ``deliveries`` deliveries: 10 min x 1.5^(deliveries - 1), at most 2 h."""
    if deliveries <= 0:
        return timedelta(0)
    # Above 12 deliveries the wait is at the cap; the power stays small.
    wait = BACKOFF_START * BACKOFF_FACTOR ** min(deliveries - 1, 12)
    return min(wait, BACKOFF_CAP)


def attention_key(text: str) -> str:
    """The fingerprint of the attention requests of one text."""
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    return f"attention:{digest[:16]}"


def warning_fingerprint(item: Mapping[str, Any]) -> str:
    """The fingerprint of one warning of the worker: the module (``log``
    or ``warning``), the logger name and level or the warning category, and
    the file and the function. The text is no part of it: the same warning
    with other values merges."""
    kind = str(item.get("kind", "log"))
    source = fingerprint_part(str(item.get("source", "")))
    where = fingerprint_part(str(item.get("file", "")))
    if kind == "warning":
        return f"warning:{source}:{where}"
    level = fingerprint_part(str(item.get("level", "")))
    function = fingerprint_part(str(item.get("function", "")))
    return f"log:{source}:{level}:{where}:{function}"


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
class WarningEntry:
    """The merged warnings of one fingerprint (TASK-82.4). ``text`` is the
    newest example."""

    fingerprint: str
    kind: str
    source: str
    level: str
    file: str
    function: str
    text: str
    count: int
    first_at: str
    last_at: str
    invocation_ids: list[str] = field(default_factory=list)

    def absorb(self, other: WarningEntry) -> None:
        """Merge the entry of the same fingerprint. The newer text wins."""
        self.count += other.count
        self.first_at = min(self.first_at, other.first_at)
        if other.last_at >= self.last_at:
            self.last_at = other.last_at
            self.text = other.text
        for ident in other.invocation_ids:
            self.invocation_ids = _keep_ids(self.invocation_ids, ident)

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "fingerprint": self.fingerprint,
            "kind": self.kind,
            "source": self.source,
            "level": self.level,
            "file": self.file,
            "function": self.function,
            "text": self.text,
            "count": self.count,
            "first_at": self.first_at,
            "last_at": self.last_at,
            "invocation_ids": list(self.invocation_ids),
        }

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> WarningEntry:
        """The entry of its JSON form."""
        return cls(
            fingerprint=str(data["fingerprint"]),
            kind=str(data.get("kind", "log")),
            source=str(data.get("source", "")),
            level=str(data.get("level", "")),
            file=str(data.get("file", "")),
            function=str(data.get("function", "")),
            text=str(data.get("text", "")),
            count=int(data["count"]),
            first_at=str(data["first_at"]),
            last_at=str(data["last_at"]),
            invocation_ids=list(data.get("invocation_ids", [])),
        )

    @classmethod
    def of_item(
        cls, item: Mapping[str, Any], at: str, invocation_id: str | None
    ) -> WarningEntry:
        """The entry of one warning item of an invocation record."""
        return cls(
            fingerprint=warning_fingerprint(item),
            kind=str(item.get("kind", "log")),
            source=str(item.get("source", ""))[:200],
            level=str(item.get("level", ""))[:20],
            file=str(item.get("file", ""))[-300:],
            function=str(item.get("function", ""))[:200],
            text=str(item.get("text", ""))[-MAX_WARNING_CHARS:],
            count=max(1, int(item.get("count", 1))),
            first_at=at,
            last_at=at,
            invocation_ids=[] if invocation_id is None else [invocation_id],
        )


@dataclass(slots=True)
class Wake:
    """The pending wake of one agent: the merged wake reasons.

    - ``triggers``: the trigger blocks of the triggers with ``deliver =
      "conversation"`` that fired (TASK-160), by trigger ID: the type, the
      instructions, the first due time and the count of fires, and for an
      event trigger the newest changes. A wake stored before TASK-160 can
      hold the old ``schedule`` reason: it reads as the trigger
      ``schedule``.
    - ``failures``: one entry for each fingerprint (``error`` and
      ``invalid_result``).
    - ``attention``: one entry for each text.
    - ``warnings``: one entry for each warning fingerprint (TASK-82.4).
    - ``commit_reminder``: the dirty state, or ``None``.
    - ``request_decisions``: the new decisions of change requests.
    - ``chat``: the chat messages that wait.
    - ``resume``: the stopped turn to continue (``turn_id``, ``cause``:
      ``interrupted`` or ``budget``, ``at``, ``attempt``), or ``None``.
    - ``dropped``: the count of failures and texts that did not fit
      (``MAX_ENTRIES``).
    """

    triggers: dict[str, dict[str, Any]] = field(default_factory=dict)
    failures: dict[str, FailureEntry] = field(default_factory=dict)
    attention: dict[str, AttentionEntry] = field(default_factory=dict)
    warnings: dict[str, WarningEntry] = field(default_factory=dict)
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

    def add_warning(self, entry: WarningEntry) -> None:
        """Merge the warnings of one fingerprint."""
        mine = self.warnings.get(entry.fingerprint)
        if mine is not None:
            mine.absorb(entry)
        elif len(self.warnings) >= MAX_ENTRIES:
            self.dropped += entry.count
        else:
            self.warnings[entry.fingerprint] = WarningEntry.from_data(entry.to_data())

    def add_trigger(self, data: Mapping[str, Any]) -> None:
        """Merge one fire of a conversation trigger by its ID. A second
        fire keeps the first due time, adds its count and keeps the newest
        changes."""
        key = str(data.get("id", "trigger"))
        mine = self.triggers.get(key)
        if mine is None:
            if len(self.triggers) >= MAX_ITEMS:
                self.dropped += 1
                return
            self.triggers[key] = _clip_changes(dict(data))
            return
        self.triggers[key] = merge_trigger(mine, data)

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
        for trigger in other.triggers.values():
            self.add_trigger(trigger)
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
        for warning in other.warnings.values():
            self.add_warning(warning)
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

    def operator_chat(self) -> list[dict[str, Any]]:
        """The chat messages that carry the typed operator flag: a person
        sent them from the chat route (TASK-142)."""
        return [m for m in self.chat if m.get("operator") is True]

    def take_chat(self) -> Wake:
        """Move the flagged chat messages (``operator_chat``) out of this
        wake into a new wake, for an operator turn (TASK-142). The other
        reasons stay here. An unflagged chat message stays too, for example
        one from before the upgrade: it waits for the budget."""
        taken = Wake(chat=self.operator_chat())
        self.chat = [m for m in self.chat if m.get("operator") is not True]
        return taken

    def drop_fingerprint(self, fingerprint: str) -> None:
        """Remove the entry of a blocked fingerprint."""
        self.failures.pop(fingerprint, None)

    # -------------------------------------------------------------- views

    def kinds(self) -> list[ReasonKind]:
        """The wake reason kinds of this wake, in the order of ``REASONS``."""
        found: set[str] = set()
        if self.triggers:
            found.add("trigger")
        found.update(e.kind for e in self.failures.values())
        if self.attention:
            found.add("attention")
        if self.warnings:
            found.add("warning")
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

    def split(
        self,
        *,
        failures: Collection[str] = (),
        attention: Collection[str] = (),
        warnings: bool = False,
    ) -> tuple[Wake, Wake]:
        """The wake of a turn and the rest that stays pending.

        The turn takes the failures whose fingerprints are in ``failures``,
        the attention requests whose texts are in ``attention``, and the
        warnings with ``warnings``. The rest stays pending. The turn always
        takes the other reasons: they merge into any turn. The count of
        dropped items goes with the turn when it takes a failure.
        """
        turn = Wake(
            triggers=self.triggers,
            commit_reminder=self.commit_reminder,
            request_decisions=self.request_decisions,
            chat=self.chat,
            resume=self.resume,
        )
        rest = Wake()
        for fingerprint, entry in self.failures.items():
            if fingerprint in failures:
                turn.failures[fingerprint] = entry
            else:
                rest.failures[fingerprint] = entry
        for text, item in self.attention.items():
            if text in attention:
                turn.attention[text] = item
            else:
                rest.attention[text] = item
        if warnings:
            turn.warnings = self.warnings
        else:
            rest.warnings = self.warnings
        if turn.failures or turn.attention:
            turn.dropped = self.dropped
        else:
            rest.dropped = self.dropped
        return turn, rest

    # --------------------------------------------------------------- JSON

    def to_data(self) -> dict[str, Any]:
        """The JSON form. An empty wake gives ``{}``."""
        data: dict[str, Any] = {}
        if self.triggers:
            data["triggers"] = list(self.triggers.values())
        if self.failures:
            data["failures"] = [e.to_data() for e in self.failures.values()]
        if self.attention:
            data["attention"] = [e.to_data() for e in self.attention.values()]
        if self.warnings:
            data["warnings"] = [e.to_data() for e in self.warnings.values()]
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
        warnings = [WarningEntry.from_data(e) for e in data.get("warnings", [])]
        triggers = {
            str(t.get("id", "trigger")): dict(t) for t in data.get("triggers", [])
        }
        old = data.get("schedule")
        if isinstance(old, Mapping):
            # The ``schedule`` reason of a wake stored before TASK-160.
            triggers.setdefault("schedule", {"id": "schedule", **old})
        return cls(
            triggers=triggers,
            failures={e.fingerprint: e for e in failures},
            attention={e.text: e for e in attention},
            warnings={e.fingerprint: e for e in warnings},
            commit_reminder=data.get("commit_reminder"),
            request_decisions=list(data.get("request_decisions", [])),
            chat=list(data.get("chat", [])),
            resume=data.get("resume"),
            dropped=int(data.get("dropped", 0)),
        )


def merge_trigger(mine: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a further fire ``data`` of one conversation trigger into the
    block ``mine``: the first due time stays, the counts add up, and the
    newest ``MAX_TRIGGER_CHANGES`` changes or events stay. The code wake
    and the router (a waiting review of a pipeline agent) use it."""
    merged = {**mine, **{k: v for k, v in data.items() if k != "due_at"}}
    merged["due_at"] = mine.get("due_at", data.get("due_at"))
    merged["missed_count"] = int(mine.get("missed_count", 1)) + int(
        data.get("missed_count", 1)
    )
    for name in ("changes", "events"):
        if name in mine or name in data:
            merged[name] = [*(mine.get(name) or ()), *(data.get(name) or ())]
    if "count" in mine or "count" in data:
        merged["count"] = int(mine.get("count", 0)) + int(data.get("count", 0))
    return _clip_changes(merged)


def _clip_changes(data: dict[str, Any]) -> dict[str, Any]:
    """Keep the newest ``MAX_TRIGGER_CHANGES`` changes or events."""
    for name in ("changes", "events"):
        items = data.get(name)
        if isinstance(items, list) and len(items) > MAX_TRIGGER_CHANGES:
            data[name] = items[-MAX_TRIGGER_CHANGES:]
    return data


# --------------------------------------------------------------- policy


@dataclass(frozen=True, slots=True)
class PastTurn:
    """One turn of the last 24 hours, for the pacing."""

    started_at: datetime
    reasons: frozenset[str]


@dataclass(frozen=True, slots=True)
class Seen:
    """The deliveries of one fingerprint: their count and the start time of
    the last issues turn that took it."""

    count: int
    at: datetime


@dataclass(frozen=True, slots=True)
class Admission:
    """The decision of ``admit``.

    ``start`` True: a turn starts now (or the reasons join the running
    turn). ``failures`` and ``attention`` are the fingerprints and the texts
    that it takes, and ``warnings`` says whether it takes the warnings.
    ``start`` False: ``retry_at`` is the earliest time when a pending
    reason can pass its pacing, or ``None`` when only a new reason can
    start a turn.
    """

    start: bool
    failures: frozenset[str] = frozenset()
    attention: frozenset[str] = frozenset()
    warnings: bool = False
    retry_at: datetime | None = None


def issues_turn(reasons: Collection[str]) -> bool:
    """True for the reasons of an issues turn: a failure or an attention
    request, or warnings alone."""
    kinds = frozenset(reasons)
    return bool(kinds & ISSUE_KINDS) or kinds == WARNING_ONLY


def _due(seen: Seen | None, now: datetime) -> datetime | None:
    """``None`` when a fingerprint is due now, else the time when it is."""
    if seen is None or seen.count <= 0:
        return None
    at = seen.at + backoff(seen.count)
    return None if at <= now else at


def admit(
    wake: Wake,
    seen: Mapping[str, Seen],
    turns: Sequence[PastTurn],
    now: datetime,
    *,
    joining: bool = False,
) -> Admission:
    """The pacing of the issues turns (design-code-first 12, TASK-82.4).

    - ``seen``: the deliveries of each fingerprint. The key of the
      attention requests of a text is ``attention_key(text)``.
    - ``turns``: the turns of the last 24 hours, the running one too.
    - ``joining``: a turn runs, and the reasons would join it (``deliver``).

    A failure or an attention request is due when its fingerprint has no
    delivery or its backoff is over. Due items go into a turn only when no
    issues turn started in ``ISSUE_INTERVAL``. The other reasons
    (trigger, commit reminder, request decision, chat, resume) start a turn
    alone, and the warnings join any turn. A turn of warnings alone starts
    at most once in ``WARNING_TURN_EVERY``.
    """
    kinds = set(wake.kinds())
    if not kinds:
        return Admission(start=False)
    day_ago = now - DAY
    recent = [t for t in turns if t.started_at > day_ago]
    issue_starts = [t.started_at for t in recent if issues_turn(t.reasons)]
    interval_at = max(issue_starts) + ISSUE_INTERVAL if issue_starts else None
    interval_ok = interval_at is None or interval_at <= now
    retry: list[datetime] = []
    failures: set[str] = set()
    for fingerprint in wake.failures:
        at = _due(seen.get(fingerprint), now)
        if at is None:
            failures.add(fingerprint)
        else:
            retry.append(at)
    attention: set[str] = set()
    for text in wake.attention:
        at = _due(seen.get(attention_key(text)), now)
        if at is None:
            attention.add(text)
        else:
            retry.append(at)
    due = bool(failures or attention)
    if due and not interval_ok and interval_at is not None:
        retry.append(interval_at)
    take = interval_ok and due
    others = kinds - ISSUE_KINDS - WARNING_ONLY
    if others or take or (joining and wake.warnings):
        return Admission(
            start=True,
            failures=frozenset(failures) if take else frozenset(),
            attention=frozenset(attention) if take else frozenset(),
            warnings=bool(wake.warnings),
        )
    if wake.warnings:
        alone = [t.started_at for t in recent if t.reasons == WARNING_ONLY]
        alone_at = max(alone) + WARNING_TURN_EVERY if alone else None
        if interval_ok and (alone_at is None or alone_at <= now):
            return Admission(start=True, warnings=True)
        retry.extend(
            at for at in (alone_at, interval_at) if at is not None and at > now
        )
    return Admission(start=False, retry_at=min(retry) if retry else None)
