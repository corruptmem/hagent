"""The input, the result and the history records of an agent turn."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

# Reviews (task-59, ADR 2026-11-24 "Make reviews a convention"). The source
# ``review`` is a conversation delivery of a trigger (TASK-160; before it,
# the minimum wake-up); ``system`` is an invocation that the app makes, such
# as the review after a change of instructions.
WAKE_UP_SOURCE = "review"
# The review reason of a trigger with ``deliver = "conversation"``. The
# review block holds the trigger block under ``trigger`` (TASK-160).
TRIGGER_REVIEW = "trigger"
SYSTEM_SOURCE = "system"
# The key of the review block in the caller data (task-59). A review is a
# convention: an invocation whose data has ``review.reason``.
REVIEW_KEY = "review"
# The sources whose ``data.review`` only the app writes. The scheduler puts
# the schedule data of the agent under ``data.data``, so an agent cannot
# write ``data.review`` of a schedule invocation either.
REVIEW_SOURCES = frozenset({WAKE_UP_SOURCE, SYSTEM_SOURCE, "schedule"})


def review_reason(source: str, data: Mapping[str, Any]) -> str | None:
    """The reason of a review invocation, or ``None`` (task-59).

    A review is an invocation of a source of ``REVIEW_SOURCES`` whose data
    has ``review.reason``. The source ``review`` is always a review, also
    when an old queued row has no reason: it reads as the old minimum
    wake-up (``wake_up``).
    """
    if source not in REVIEW_SOURCES:
        return None
    review = data.get(REVIEW_KEY)
    if isinstance(review, Mapping) and isinstance(review.get("reason"), str):
        return str(review["reason"])
    return "wake_up" if source == WAKE_UP_SOURCE else None


type TurnStatus = Literal["running", "ok", "stopped", "failed", "cancelled"]
type StopReason = Literal[
    "tool_call_limit",
    "token_limit",
    "request_limit",
    "budget",
    "provider_error",
    "invalid_result",
    "error",
    "cancelled",
]
type CompactionKind = Literal[
    "tool_result_cut", "in_turn", "epoch", "main_file_request"
]
# Why an epoch started (design section 13.1). ``first``: the agent had no
# history. ``instructions``, ``definition`` (tool definitions or scopes) and
# ``stores`` (store settings): the base prompt changed. ``size``: the
# history reached its size limit. ``manual``: a request, for example from
# the chat screen.
type EpochReason = Literal[
    "first", "instructions", "definition", "stores", "size", "manual"
]
# The kinds of history entries. ``turn``: a finished turn. ``update``: a
# change of rules, schedules, subscriptions or store files. ``summary``: the
# summary of the previous epoch. ``message``: a conversation turn that a
# new epoch carries over in full.
type EntryKind = Literal["turn", "update", "summary", "message"]


# Attachments (design section 9.3, AI Task ``SUPPORT_ATTACHMENTS``). The
# model receives images and PDF files as binary parts, and text files as
# text. Other types are refused before the invocation starts.
ATTACHMENT_BINARY_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"}
)
ATTACHMENT_TEXT_TYPES = frozenset(
    {"text/plain", "text/markdown", "text/csv", "application/json"}
)
ATTACHMENT_TYPES = ATTACHMENT_BINARY_TYPES | ATTACHMENT_TEXT_TYPES
# The sum of the attachment sizes of one invocation.
ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Attachment:
    """One file that goes to the model with the invocation."""

    name: str
    mime_type: str
    data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if self.mime_type not in ATTACHMENT_TYPES:
            msg = f"attachment type {self.mime_type!r} is not supported"
            raise ValueError(msg)

    @property
    def summary(self) -> dict[str, Any]:
        """The name, type and size, for the caller data and history."""
        return {"name": self.name, "mime_type": self.mime_type, "size": len(self.data)}


def check_attachments(attachments: tuple[Attachment, ...]) -> None:
    """Raise ``ValueError`` if the attachments are larger than the limit."""
    total = sum(len(a.data) for a in attachments)
    if total > ATTACHMENT_MAX_BYTES:
        msg = (
            f"the attachments have {total} bytes; the limit is "
            f"{ATTACHMENT_MAX_BYTES} bytes"
        )
        raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class TurnInput:
    """One invocation that the router gives to an agent turn.

    - ``source``: where the invocation comes from, for example ``invoke``,
      ``ai_task``, ``schedule``, ``event``, ``review`` or ``assist``
      (design section 9.1).
    - ``inputs``: the current values of the input entities. The router
      collects them (design section 9.4).
    - ``input_times``: ``last_changed`` and ``last_reported`` of each input
      entity. Only the prompt shows them.
    - ``data``: the optional data from the caller.
    - ``conversation_id``: the Assist or chat conversation, if any. The
      history entry of the turn names it.
    - ``result_schema``: a JSON schema that replaces the result type of the
      definition for this invocation (an AI Task structure, section 9.3).
    - ``dry_run``: a test invocation. Tools check and record changes but do
      not make them. The turn does not go into the history.
    - ``attachments``: files for the model (AI Task attachments). The caller
      data holds their names; the model receives their content.
    - ``fork``: a forked turn (task-58). It reads the main history and
      writes nothing into it: no new epoch, no update entry, no turn entry.
      The search index still gets the turn.
    """

    source: str
    inputs: Mapping[str, Any] = field(default_factory=dict)
    data: Mapping[str, Any] = field(default_factory=dict)
    invocation_id: str | None = None
    conversation_id: str | None = None
    result_schema: Mapping[str, Any] | None = None
    dry_run: bool = False
    now: datetime | None = None
    attachments: tuple[Attachment, ...] = ()
    input_times: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    fork: bool = False


@dataclass(frozen=True, slots=True)
class TurnUsage:
    """The token counts of a turn. ``input_tokens`` includes cached tokens."""

    requests: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class FollowUp:
    """An invocation that the router submits after the turn's job ends.

    The router submits it when the lane has freed the job, so that it never
    cancels or waits for the turn that asked for it (design section 13.1).
    """

    source: str
    data: Mapping[str, Any] = field(default_factory=dict)
    caller: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TurnResult:
    """The outcome of an agent turn, for the router.

    ``status`` is ``ok`` when the model returned a valid result. For
    ``stopped`` (a per-turn limit) and ``failed``, ``stop_reason`` says why,
    and the router returns the fallback (design section 9.7). ``result`` is
    ``None`` for the result type ``none``.
    """

    turn_id: str
    status: TurnStatus
    result: Any = None
    stop_reason: StopReason | None = None
    error: str | None = None
    usage: TurnUsage = TurnUsage()
    follow_ups: tuple[FollowUp, ...] = ()

    @property
    def ok(self) -> bool:
        """True if the turn returned a result."""
        return self.status == "ok"


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One tool call of a turn, with its full result."""

    seq: int
    created_at: str
    tool_call_id: str | None
    tool: str
    arguments: Any
    ok: bool
    error_code: str | None
    result: Any
    result_chars: int
    cut: bool
    audit_id: int | None


@dataclass(frozen=True, slots=True)
class CompactionRecord:
    """One compaction (design section 13.1)."""

    id: int
    turn_id: str
    created_at: str
    kind: CompactionKind
    detail: Any
    summary: str | None


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """One agent turn, as history keeps it.

    ``tool_call_records`` and ``compactions`` are empty in lists, and filled
    by ``TurnHistory.get``. ``messages`` is the Pydantic AI message JSON.
    """

    id: str
    agent_id: str
    agent_version: int
    invocation_id: str | None
    source: str
    source_key: str
    conversation_id: str | None
    dry_run: bool
    started_at: str
    finished_at: str | None
    status: TurnStatus
    stop_reason: str | None
    error: str | None
    input: Any
    instructions_sha256: str
    prompt: str
    result: Any
    usage: TurnUsage
    epoch: int | None = None
    history_seq: int | None = None
    messages: Any = None
    tool_call_records: tuple[ToolCallRecord, ...] = ()
    compactions: tuple[CompactionRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One entry of the history of an agent (design section 13.1)."""

    seq: int
    epoch: int
    created_at: str
    kind: EntryKind
    turn_id: str | None
    source: str | None
    conversation_id: str | None
    text: str
    # The carried reasoning of a turn entry (``turns/reasoning.py``), as the
    # JSON text of the column, or None. Never part of an API response.
    reasoning: str | None = None


@dataclass(frozen=True, slots=True)
class EpochRecord:
    """One epoch: a base prompt plus the history that follows it.

    ``state`` holds the rules, schedules, subscriptions and store files that
    the base prompt and the update entries describe. ``parts`` holds the
    hash of each settings part of the base prompt.
    """

    agent_id: str
    epoch: int
    created_at: str
    reasons: tuple[EpochReason, ...]
    agent_version: int
    previous_version: int | None
    instructions_sha256: str
    fingerprint: str
    parts: Mapping[str, str]
    base: str
    state: Mapping[str, Any]
    summary: str | None
    summary_model: str | None
    summary_error: str | None
    # The caller data of the pending review, or ``None`` (migration 0402).
    review: Mapping[str, Any] | None = None
    # True when the epoch sends no carried reasoning (migration 1370): the
    # provider refused a request with replays in this epoch (task-60).
    replays_off: bool = False
