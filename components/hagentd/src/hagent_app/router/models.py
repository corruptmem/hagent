"""The request, the result and the error codes of an invocation."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from hagent_app import json_text
from hagent_app.common.attachments import Attachment, check_attachments
from hagent_app.common.history import conversation_key
from hagent_app.common.inboxes import DEFAULT_INBOX, checked_inbox
from hagent_app.common.reviews import (
    REVIEW_KEY,
    REVIEW_SOURCES,
    review_reason,
)

type InvocationStatus = Literal[
    "queued", "running", "ok", "fallback", "error", "cancelled", "coalesced"
]
type Path = Literal["rule", "agent_turn", "fallback", "code", "conversation", "machine"]

# Sources of design section 9.1. ``parent`` is a message of a parent agent
# to its sub-agent (task-51.5): the link refuses it. ``chat`` is a message
# from the chat screen of the management UI. Only the chat API makes it: the
# link refuses it. ``peer`` is a message of a peer agent (task-55): only the
# peer service makes it, and the link refuses it. ``review`` is a
# conversation delivery of a trigger (TASK-160). ``system`` is an invocation
# that the app makes on its own. Only the app makes it; the link refuses it.
# ``room`` is the mention of an agent in a room (TASK-268.2): only the room
# service makes it, and the link refuses it.
# ``input`` is a change of a managed input in HA (TASK-271).
# ``outside`` is a message of a connected program (TASK-274).
# Old rows also hold ``test``, ``fork`` and ``operator``: the
# harnesses that made them are removed (TASK-255.3, TASK-255.4).
SOURCES = frozenset(
    {
        "invoke",
        "ai_task",
        "ai_task_evaluate",
        "schedule",
        "event",
        "review",
        "system",
        "assist",
        "chat",
        "test",
        "parent",
        "peer",
        "room",
        "fork",
        "input",
        "outside",
        "operator",
    }
)
PEER_SOURCE = "peer"
# The longest ``result_key`` of a request.
MAX_RESULT_KEY = 200
ROOM_SOURCE = "room"
# A message of a connected program outside hagent (TASK-274).
OUTSIDE_SOURCE = "outside"
# The sources of a message from another agent or from a connected program:
# a newer invocation never replaces them.
MESSAGE_SOURCES = frozenset({PEER_SOURCE, ROOM_SOURCE, OUTSIDE_SOURCE})
# A change of a managed input in HA (TASK-271).
INPUT_SOURCE = "input"
# The caller field with the time when the agent made the input. Only the app sees it.
INPUT_MADE_KEY = "input_created_at"
# The most changes of inputs that wait for one agent (TASK-272). They have a limit of
# their own, so a person who works on a to-do list and the other sources do not take
# the room of each other.
MAX_WAITING_INPUTS = 200
# The sources that the rule ``replace_oldest`` never cancels: their sender got "queued"
# and does not learn of a loss.
KEPT_SOURCES = MESSAGE_SOURCES | {INPUT_SOURCE}
# The most messages that wait for each inbox of an agent with the rule
# ``replace_oldest``. Nothing replaces a message, so the limit of the definition,
# which can be 1, does not count them.
MAX_KEPT_MESSAGES = 100
# The chat of the management UI (task-23).
CHAT_SOURCE = "chat"
# The key of the sender block in the caller data and the turn data of a
# peer message (task-55).
PEER_KEY = "peer"
# The key of the block of a mention in the caller data: the room, the message
# and the sender (TASK-268.2).
ROOM_KEY = "room"
# The key of the connected program in the caller data of its message: the ID of
# its access, its name, and the person who connected it (TASK-274).
OUTSIDE_KEY = "outside"
# The key of the person of the session in the caller data of a chat message
# (TASK-267.2). ``user_id`` in the caller data of the integration is another
# fact: HA gives that user. No code copies one to the other.
PERSON_KEY = "person"
# Sources that the app no longer makes: forks (task-58) and test invocations.
# Rows of an earlier version keep them.
REMOVED_SOURCES = frozenset({"fork", "test"})
# Sources that run in a conversation: each one needs a conversation ID.
CONVERSATION_SOURCES = frozenset({"assist", "chat"})

# Stable error codes of a result with status ``error`` or ``cancelled``.
AGENT_NOT_FOUND = "agent_not_found"
# No harness runtime runs the kind of the agent on this install.
HARNESS_UNAVAILABLE = "harness_unavailable"
AGENT_OFF = "agent_off"
# The source is ``assist`` and the agent definition does not allow Assist.
ASSIST_OFF = "assist_off"
QUEUE_FULL = "queue_full"
CANCELLED = "cancelled"
NO_LAST_RESULT = "no_last_result"
FALLBACK_ERROR = "fallback_error"
NOT_RUNNING = "not_running"
# A sub-agent cannot run (task-51.5): an ancestor is deleted, an ancestor
# is turned off, or its core passes the current core of an ancestor.
PARENT_NOT_FOUND = "parent_not_found"
PARENT_OFF = "parent_off"
EXCEEDS_PARENT = "exceeds_parent"
# Fallback reasons (design section 9.7).
type FallbackReason = Literal[
    "budget",
    "provider_unreachable",
    "tool_call_limit",
    "token_limit",
    "request_limit",
    "invalid_result",
    "turn_failed",
    "runtime_unavailable",
    # A failed run of the removed code harness. Old records keep it.
    "code_failed",
    # A run during an HA outage (TASK-136). Old records keep it.
    "ha_unavailable",
    "app_restart",
    "app_stopped",
]


@dataclass(frozen=True, slots=True)
class InvocationRequest:
    """One invocation of one agent.

    - ``source``: one of ``SOURCES`` (design section 9.1).
    - ``text``: optional text for the agent. The agent receives it as
      ``text`` in the caller data.
    - ``data``: the optional caller data.
    - ``conversation_id``: the Assist conversation. Each conversation has
      its own queue (design section 9.6).
    - ``result_schema``: a JSON schema that replaces the result type of the
      definition for this invocation (an AI Task structure).
    - ``caller``: metadata of the source, for history only. For example the
      automation, the schedule or the event that started the invocation.
    - ``attachments``: files for the model (AI Task attachments). The
      request refuses unsupported types and a total size above the limit
      (``ValueError``). The caller data gets their names, types and sizes.
    - ``operator``: a person started the invocation from the management UI
      or API (TASK-142). Only the chat route sets it. Its model calls then
      skip the daily budget of the agent; the installation budget applies.
    - ``inbox``: the inbox of the item that a machine agent gets
      (TASK-266.2). A trigger, an ``invoke`` and the answer of a question can
      name one. Each other source leaves ``default``.
    - ``result_key``: the name of the question (TASK-293.4). The on-failure result
      ``last_result`` answers only with a result of the same key.
    """

    agent_id: str
    source: str
    text: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)
    conversation_id: str | None = None
    result_schema: Mapping[str, Any] | None = None
    caller: Mapping[str, Any] = field(default_factory=dict)
    attachments: tuple[Attachment, ...] = ()
    operator: bool = False
    inbox: str = DEFAULT_INBOX
    result_key: str | None = None

    def __post_init__(self) -> None:
        checked_inbox(self.inbox)
        key = self.result_key
        if key is not None and not (key.strip() and len(key) <= MAX_RESULT_KEY):
            msg = f"'result_key' must be a text of 1 to {MAX_RESULT_KEY} characters"
            raise ValueError(msg)
        check_attachments(self.attachments)
        if self.source not in SOURCES:
            msg = f"unknown invocation source {self.source!r}"
            raise ValueError(msg)
        if self.source in CONVERSATION_SOURCES and not self.conversation_id:
            msg = f"a {self.source} invocation needs a conversation ID"
            raise ValueError(msg)
        # JSON has no NaN or Infinity (task-67). The caller data and the
        # result schema come from callers, so a request with such a number
        # fails. ``to_json`` writes any other one as null.
        if json_text.has_non_finite(self.data) or json_text.has_non_finite(
            self.result_schema
        ):
            msg = "the request holds a number that is not finite (NaN or Infinity)"
            raise ValueError(msg)

    @property
    def source_key(self) -> str:
        """The key of the running summary and of ``last_result``.

        It matches ``TurnInput.source_key``.
        """
        return conversation_key(self.source, self.conversation_id)

    @property
    def app_review(self) -> bool:
        """True if the app wrote ``data.review`` of this invocation (task-59).

        Only the sources of ``REVIEW_SOURCES`` carry a review. A schedule
        carries one only when the scheduler set it from ``review: true``:
        it then also marks the caller data (``caller.review``).
        """
        if self.source not in REVIEW_SOURCES:
            return False
        return self.source != "schedule" or self.caller.get(REVIEW_KEY) == "schedule"

    @property
    def review(self) -> str | None:
        """The review reason of the invocation, or ``None`` (task-59)."""
        if not self.app_review:
            return None
        return review_reason(self.source, self.data)

    @property
    def queue_key(self) -> str:
        """The queue of the invocation: the agent, or the conversation.

        Each inbox other than ``default`` has its own queue. An item that
        waits for the model in one inbox then never refuses, delays, merges
        or cancels an invocation of another inbox."""
        key = self.agent_id
        if self.conversation_id:
            key = f"{key}/{conversation_key(self.source, self.conversation_id)}"
        if self.inbox != DEFAULT_INBOX:
            key = f"{key}/inbox:{self.inbox}"
        return key

    def schema_text(self, *, sort_keys: bool = True) -> str | None:
        """The JSON text of the result schema, as SQLite writes it. The order of
        the keys of an object has no meaning, so they are in one order."""
        if self.result_schema is None:
            return None
        return json_text.dumps(
            dict(self.result_schema),
            ensure_ascii=False,
            default=str,
            separators=(",", ":"),
            sort_keys=sort_keys,
        )

    def to_json(self) -> str:
        """The JSON text that the queue row keeps."""
        return json_text.dumps(
            {
                "agent_id": self.agent_id,
                "source": self.source,
                "text": self.text,
                "data": dict(self.data),
                "conversation_id": self.conversation_id,
                "result_schema": (
                    None if self.result_schema is None else dict(self.result_schema)
                ),
                "caller": dict(self.caller),
                "attachments": [
                    {
                        "name": a.name,
                        "mime_type": a.mime_type,
                        "data": base64.b64encode(a.data).decode("ascii"),
                    }
                    for a in self.attachments
                ],
                "operator": self.operator,
                "inbox": self.inbox,
                "result_key": self.result_key,
            },
            ensure_ascii=False,
            default=str,
        )

    @classmethod
    def from_json(cls, text: str) -> InvocationRequest:
        """Read a request from its JSON text."""
        raw = json.loads(text)
        return cls(
            agent_id=raw["agent_id"],
            source=raw["source"],
            text=raw.get("text"),
            data=raw.get("data") or {},
            conversation_id=raw.get("conversation_id"),
            result_schema=raw.get("result_schema"),
            caller=raw.get("caller") or {},
            attachments=tuple(
                Attachment(a["name"], a["mime_type"], base64.b64decode(a["data"]))
                for a in raw.get("attachments") or ()
            ),
            operator=raw.get("operator") is True,
            inbox=raw.get("inbox") or DEFAULT_INBOX,
            result_key=raw.get("result_key"),
        )


@dataclass(frozen=True, slots=True)
class InvocationResult:
    """The outcome of one invocation.

    - ``status``: ``ok`` (the agent answered), ``fallback``
      (the fallback answered), ``error``, ``cancelled`` or ``coalesced``
      (another invocation answered it, task-57).
    - ``path``: ``machine`` or ``fallback``; a harness outside the app can
      use another value. Old rows also hold ``rule``, ``agent_turn``,
      ``code`` and ``conversation``. ``None`` if the invocation did not run.
    - ``fallback_reason``: why the router used the fallback.
    - ``error_code``: a stable code for ``error`` and ``cancelled``.
    - ``cost_usd``: the cost of the provider calls of the invocation, when
      it ended.
    """

    invocation_id: str
    agent_id: str
    status: InvocationStatus
    path: Path | None = None
    result: Any = None
    fallback_reason: str | None = None
    error_code: str | None = None
    error: str | None = None
    agent_version: int | None = None
    cost_usd: Decimal = Decimal(0)
    dry_run: bool = False
    # The parent of a sub-agent (task-51.5). The link sends no result event
    # for a sub-agent.
    parent_agent_id: str | None = None
    # Status ``coalesced`` (task-57): the invocation that answered this one.
    coalesced_into: str | None = None
    # The source of the invocation.
    source: str | None = None

    @property
    def ok(self) -> bool:
        """True if the caller receives a result (also from the fallback)."""
        return self.status in {"ok", "fallback"}

    def to_data(self) -> dict[str, Any]:
        """The response data of design section 9.2, with the extra fields."""
        data: dict[str, Any] = {
            "invocation_id": self.invocation_id,
            "status": self.status,
            "result": self.result,
            "writes": [],
            "path": self.path,
            "cost_usd": float(self.cost_usd),
        }
        if self.fallback_reason is not None:
            data["fallback_reason"] = self.fallback_reason
        if self.error_code is not None:
            data["error"] = {"code": self.error_code, "message": self.error}
        if self.coalesced_into is not None:
            data["coalesced_into"] = self.coalesced_into
        return data
