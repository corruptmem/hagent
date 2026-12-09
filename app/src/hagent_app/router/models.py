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
from hagent_app.common.reviews import (
    REVIEW_KEY,
    REVIEW_SOURCES,
    WAKE_UP_SOURCE,
    review_reason,
)

type InvocationStatus = Literal[
    "queued", "running", "ok", "fallback", "error", "cancelled", "coalesced"
]
type Path = Literal["rule", "agent_turn", "fallback", "code", "conversation", "machine"]

# Sources of design section 9.1. ``parent`` is a message of a parent agent
# to its sub-agent (task-51.5): a message tool or a sub-agent handler. Only
# the sub-agent service makes it; the link refuses it. ``test`` is a test
# invocation from the
# management UI. ``chat`` is a message from the chat screen of the
# management UI. Only the chat API makes it: the link refuses it.
# ``peer`` is a message of a peer agent (task-55): only the peer service
# makes it, and the link refuses it. ``fork`` is a forked turn of an agent
# (task-58, ADR 2026-11-24 forked turns): only the router makes it, for the
# ``self.fork`` tool and for a model-call handler with ``fork: true``.
# ``review`` is a conversation delivery of a trigger (TASK-160; before it,
# the minimum wake-up, task-59, ADR 2026-11-24 "Make reviews a convention"):
# it skips the handlers. Older versions also used it for the other reviews;
# their history rows and queued rows keep it. ``system`` is
# an invocation that the app makes on its own or for a request of the
# management UI: the review after a change of instructions and the manual
# review. Only the app makes it; the link refuses it.
# Rules do not answer wake-up, Assist, chat, test and fork invocations.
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
        "fork",
        "input",
        # A decision of the operator on a request of the handler code of a
        # code agent (TASK-86). TASK-159 removed the approvals: the app no
        # longer makes it. Old records keep it.
        "operator",
    }
)
# A change of a declared input of a code agent in HA (TASK-83). Only the
# link command ``input`` makes it.
INPUT_SOURCE = "input"
# The key of the input block in the caller data and the turn data of an
# input invocation: the input ID, the platform, the value, the user ID, the
# HA context ID and the time.
INPUT_KEY = "input"
PEER_SOURCE = "peer"
# The chat of the management UI (task-23).
CHAT_SOURCE = "chat"
# The key of the sender block in the caller data and the turn data of a
# peer message (task-55).
PEER_KEY = "peer"
FORK_SOURCE = "fork"
# The key of the fork block in the caller data and the turn data of a fork
# (task-58): the task, the origin and the invocation that started it.
FORK_KEY = "fork"
NO_RULE_SOURCES = frozenset({WAKE_UP_SOURCE, "assist", "chat", "test", FORK_SOURCE})
# Sources that run in a conversation: each one needs a conversation ID.
CONVERSATION_SOURCES = frozenset({"assist", "chat"})

# Stable error codes of a result with status ``error`` or ``cancelled``.
AGENT_NOT_FOUND = "agent_not_found"
# No harness runtime runs the kind of the agent on this install.
HARNESS_UNAVAILABLE = "harness_unavailable"
AGENT_OFF = "agent_off"
# The agent is a code agent, and the code runtime does not run: the
# setting code_agents is off.
CODE_RUNTIME_MISSING = "code_runtime_missing"
# The code runtime does not run invocations of this source yet: review,
# system, fork and parent invocations. Chat and test invocations run since
# TASK-68.
CODE_SOURCE_UNSUPPORTED = "code_source_unsupported"
# The source is ``assist`` and the agent definition does not allow Assist.
ASSIST_OFF = "assist_off"
BUSY = "busy"
QUEUE_FULL = "queue_full"
CANCELLED = "cancelled"
NO_LAST_RESULT = "no_last_result"
FALLBACK_ERROR = "fallback_error"
NOT_RUNNING = "not_running"
# A follow-up invocation of a turn (a review after a change of
# instructions) could not be submitted.
FOLLOW_UP_FAILED = "follow_up_failed"
# A sub-agent cannot run (task-51.5): an ancestor is deleted, an ancestor
# is turned off, or its core passes the current core of an ancestor.
PARENT_NOT_FOUND = "parent_not_found"
PARENT_OFF = "parent_off"
EXCEEDS_PARENT = "exceeds_parent"
# A fork cannot start (task-58): the agent runs the most forks that the
# router allows, or a fork tried to start a fork.
FORK_LIMIT = "fork_limit"
FORK_NESTED = "fork_nested"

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
    # The entry function of a code agent failed: an exception, a limit, or
    # a worker that did not start (task-66.4).
    "code_failed",
    # The handlers failed or did not run during an HA outage: the HA state
    # data was not current (TASK-136).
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

    def __post_init__(self) -> None:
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
        """The queue of the invocation: the agent, or the conversation."""
        if self.conversation_id:
            key = conversation_key(self.source, self.conversation_id)
            return f"{self.agent_id}/{key}"
        return self.agent_id

    @property
    def turn_data(self) -> dict[str, Any]:
        """The caller data for the agent turn, with ``text``.

        A peer message also gets ``peer``: the sender block of the caller
        data (``agent_id``, ``agent_name``, ``depth``, ``invocation_id``).
        Every other source drops a ``peer`` key of ``data``. ``fork``,
        ``input`` and ``review`` work the same way (``app_review``).
        """
        data = dict(self.data)
        if self.text is not None:
            data["text"] = self.text
        # The app owns ``data.peer`` on every source (task-55): the sender
        # comes from the caller data that the peer service wrote, never
        # from ``data``. Other sources lose a caller-supplied ``peer`` key.
        data.pop(PEER_KEY, None)
        if self.source == PEER_SOURCE:
            data[PEER_KEY] = dict(self.caller.get(PEER_KEY) or {})
        # The same holds for ``data.fork`` (task-58).
        data.pop(FORK_KEY, None)
        if self.source == FORK_SOURCE:
            data[FORK_KEY] = dict(self.caller.get(FORK_KEY) or {})
        # The app owns ``data.review`` too (task-59): a caller of another
        # source cannot make a review, so a handler guard such as
        # ``data.review is not defined`` holds.
        if not self.app_review:
            data.pop(REVIEW_KEY, None)
        # The app owns ``data.input`` too (TASK-83): only the link command
        # ``input`` sets it, from the change that the app checked.
        data.pop(INPUT_KEY, None)
        if self.source == INPUT_SOURCE:
            data[INPUT_KEY] = dict(self.caller.get(INPUT_KEY) or {})
        if self.attachments:
            data["attachments"] = [a.summary for a in self.attachments]
        return data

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
        )


@dataclass(frozen=True, slots=True)
class InvocationResult:
    """The outcome of one invocation.

    - ``status``: ``ok`` (a rule or an agent turn answered), ``fallback``
      (the fallback answered), ``error``, ``cancelled`` or ``coalesced``
      (another invocation answered it, task-57).
    - ``path``: ``rule``, ``agent_turn``, ``fallback``, ``code`` (the entry
      function of a code agent) or ``conversation`` (a conversation turn of
      a code agent answered a chat message, TASK-71). ``None`` if the
      invocation did not run.
    - ``fallback_reason``: why the router used the fallback.
    - ``error_code``: a stable code for ``error`` and ``cancelled``.
    - ``rule_detail``: why the rule of ``rule_id`` declined or failed.
    - ``pipeline_version``: the pipeline version that the invocation used.
    - ``handler_chain``: each handler that the invocation passed, in order,
      with its outcome and reason (``HandlerStep.to_data``).
    - ``cost_usd``: the cost of the provider calls of the invocation, when
      it ended. Background work after the turn (the running summary) can
      add cost later.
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
    rule_id: str | None = None
    rule_version: int | None = None
    rule_detail: str | None = None
    turn_id: str | None = None
    cost_usd: Decimal = Decimal(0)
    dry_run: bool = False
    pipeline_version: int | None = None
    handler_chain: tuple[Mapping[str, Any], ...] = ()
    # The parent of a sub-agent (task-51.5). The link sends no result event
    # for a sub-agent.
    parent_agent_id: str | None = None
    # Status ``coalesced`` (task-57): the invocation that answered this one.
    coalesced_into: str | None = None
    # The source of the invocation. Listeners use it to tell a fork
    # (task-58) from a main invocation.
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
        if self.rule_id is not None:
            data["rule_id"] = self.rule_id
            data["rule_version"] = self.rule_version
        if self.fallback_reason is not None:
            data["fallback_reason"] = self.fallback_reason
        if self.error_code is not None:
            data["error"] = {"code": self.error_code, "message": self.error}
        if self.coalesced_into is not None:
            data["coalesced_into"] = self.coalesced_into
        return data
