"""The conversation of a code agent as a transcript (TASK-72).

The chat screen of a code agent shows the conversation turns only, like the
transcript of a coding agent. This module reads them. It writes nothing.

Sources, with no second copy:

- ``code_turns``: the turn rows (wake, status, error, times, reply).
- The step store of the agent in its tree (``.hagent/history/``,
  ``code/history.py``). The module opens its own ``FileStepStore`` on the
  same folder, with the same settings as the runner. It never prepares,
  migrates or commits. The store writes each file atomically, so a read
  needs no lock. A prune between two reads can remove a file: the read then
  tries once more, and else marks the history of the turn ``unreadable``.
- ``code_repo_events``: the agent.toml update entries of the prompt of a
  turn, between the event cursor of the run that the turn continued from
  and the cursor of its own run.
- The steps file of the run of a turn (``<run ID>/compacted-steps.jsonl``,
  TASK-116): the messages of the turn that each compaction removed from
  the history (``code/compaction_steps.py``). Their parts come before the
  parts of the snapshot, so a compaction marker can follow them. The
  ``start_lost`` of a turn is false when the steps hold its prompt.

Terms:

- **Model run ID**: the ``run_id`` that Pydantic AI writes on each message
  of one ``Agent.run``. It is not the run ID of the step store
  (``code-<agent ID>-<turn ID>``). The snapshot of a turn holds the whole
  history, so the module keeps only the messages of the model run of the
  turn. A compaction rebuilds older messages without a model run ID: the
  turn starts after the last message of another model run.
- **Part**: one item of a turn: the prompt, thinking, a text, a tool call
  with its result, a background result, a compaction marker, a note (a
  reminder of a capability) or another part. Each text in a list is cut at
  ``MAX_PART_CHARS`` (``MAX_REPLY_CHARS`` for the final text), with
  ``<field>_cut`` and ``<field>_size``. ``part`` gives one part with each
  text up to ``MAX_FULL_CHARS``.
- **Refusal note** (TASK-90): each ``refusal_recovery`` repository event
  of a turn is a part of the kind ``note`` with the name
  ``refusal_recovery``, after the parts of the history. It says what the
  automatic recovery did: the removed messages, a search with no single
  trigger, or a request that went to the refusal fallback model. The event
  holds no text of a removed message.
- **Cache expiry note** (TASK-99): each ``cache_compaction`` repository
  event is a note of the turn that it compacted, with the name
  ``cache_compaction``. It says that the app compacted the conversation
  before its prompt cache expired, with the tokens and the cost. The run of
  the compaction (``code-<agent ID>-<turn ID>-cache``) is not a turn: the
  module does not read the turn from it.
- **Model**: each part from a model response (a text, thinking, a tool
  call) has ``model``, the model name of that response. The model of a
  turn (``model``) is the model of most of its parts. ``models`` lists the
  provider calls of the turn and of its cache expiry compaction by purpose
  and model, so that the chat can show each call on another model (a
  sub-agent, the judge, a compaction).
- **Redaction**: the module replaces each secret value (an API key, the
  link secret) in each text before it cuts the text, so that a cut never
  keeps the start of a secret. The response then gets a second pass.

Cost: the snapshot of a turn holds the whole history since the last
compaction. The module parses a snapshot and builds the parts in a worker
thread, not on the event loop. It keeps the parts of an ended turn in a
cache, by the run of the turn and the mark (sequence, time, size) of its
newest snapshot file, so that a poll parses only the running turn.

The routes (``docs/api.md``, "Conversation of a code agent"):

- ``GET api/agents/{id}/conversation``: one page of turns, newest last.
- ``GET api/agents/{id}/conversation/turns/{turn_id}``: one turn.
- ``GET api/agents/{id}/conversation/turns/{turn_id}/parts/{index}``: one
  part in full.

With the setting ``code_agents`` off, each route gives 409
``code_agents_off``. A pipeline agent gives 409 ``not_code_agent``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import stat
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pydantic
from aiohttp import web
from pydantic_ai.messages import (
    BaseToolCallPart,
    BaseToolReturnPart,
    CapabilityPart,
    CompactionPart,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai_harness.compaction import ClearToolResults, PruneToolResults
from pydantic_ai_harness.step_persistence import RunRecord, StepEvent

# The capability parts register on import: a snapshot then parses also
# when no runner ran since the app start.
import hagent_app.code.capabilities  # noqa: F401
from hagent_app import json_text
from hagent_app.agents.store import find_agent
from hagent_app.code import goal as goal_file
from hagent_app.code.compaction_steps import STEPS_FILE
from hagent_app.code.context import gauge_json
from hagent_app.code.conversation import (
    COMMIT_REMINDER_TEXT,
    META_CURSOR,
    META_TURN,
    UPDATE_KINDS,
    run_id,
)
from hagent_app.code.declarations import APPLY_FAILED
from hagent_app.code.history import (
    SNAPSHOT_MISSING,
    conversation_id,
    conversation_start,
    history_store,
    refusal_hint,
)
from hagent_app.code.message_model import message_model
from hagent_app.code.plan_archive import StepKey, archived_entries, step_key
from hagent_app.code.precompaction import EVENT as CACHE_EVENT
from hagent_app.code.precompaction import META_CACHE, RUN_SUFFIX
from hagent_app.code.refusal import EVENT as REFUSAL_EVENT
from hagent_app.code.wake_store import load as load_wake
from hagent_app.code.work_log import OriginalKey, original_results
from hagent_app.harness.kinds import CODE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.pins import store as pin_store
from hagent_app.providers.meter import BudgetWait
from hagent_app.providers.prices import from_pusd
from hagent_app.repos import brain

if TYPE_CHECKING:
    from hagent_app.code.waker import Waker
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

_ID = "{agent_id:[a-f0-9]{32}}"
_TURN = "{turn_id:[0-9]{1,18}}"
CONVERSATION = f"/api/agents/{_ID}/conversation"
TURN = f"{CONVERSATION}/turns/{_TURN}"
PART = f"{TURN}/parts/{{index:[0-9]{{1,6}}}}"
GOAL = f"{CONVERSATION}/goal"
GOAL_RESUME = f"{GOAL}/resume"
PLAN = f"{CONVERSATION}/plan"

# The plan step statuses that end a step: such a step has no wait mark.
_CLOSED_STEPS = frozenset({"completed", "cancelled"})
# The most archived plan steps of one response of the plan route (TASK-170).
MAX_ARCHIVED_STEPS = 500
# The stall reason of a goal file from before TASK-166. The goal route shows
# it in the words of the UI.
_OLD_STALL = re.compile(r"^no milestone progress in (\d+) turns$")

# The turns of one page.
DEFAULT_TURNS = 10
MAX_TURNS = 30
# The most characters of one text in a list, of the final text, and of one
# text of ``part``.
MAX_PART_CHARS = 2000
MAX_REPLY_CHARS = 16_000
MAX_FULL_CHARS = 1_000_000
# The most characters of one step text in the brief form of a page
# (TASK-185): the chat loads the turn or the part on request.
MAX_BRIEF_CHARS = 200
# The characters of the end of a cut tool result (``result_end``): a shell
# command writes its exit code there.
RESULT_END_CHARS = 200
# The most characters of one wake text (a traceback, an attention text).
MAX_WAKE_CHARS = 4000
# The most agent.toml update events of one turn.
MAX_UPDATES = 50
# The text fields of a part that the list cuts.
TEXT_FIELDS = ("text", "arguments", "result")
# The tool names of the harness capabilities with their own category.
CATEGORIES = {
    "delegate_task": "sub_agent",
    "run_workflow": "workflow",
    "run_code": "code",
}
# The return text of a tool call that runs in the background (harness
# ``BackgroundTools``).
BACKGROUND_MARK = "is running in background (task "
# The metadata of a summary of ``SummarizingCompaction``.
SUMMARY_TIME = "pydantic-ai-harness.compaction.summary.created_at"
REDACTED = "[redacted]"
# The capability part kind of the notice of a reset (harness ResetNoticePart).
RESET_NOTICE_KIND = "reset_compaction.notice"
# The capability part kind of the focus of a reset (harness
# CurrentStatePart): the text of ``compact_context(focus)``.
RESET_STATE_KIND = "reset_compaction.state"
# The marks of a tool result in the history that a compaction cleared,
# that the model pruned, or that ``ToolOutputLimits`` or the clamp cut
# (harness texts). Only such a result shows the original of the work log.
_CUT_PREFIXES = (
    str(ClearToolResults.placeholder),
    str(PruneToolResults.placeholder),
)
_CUT_MARKS = ("[truncated: ", "\n[clamped: removed ")
# The shortest secret value that the redaction replaces (as the chat routes).
MIN_SECRET_CHARS = 8
# The cache of the parts of ended turns: the most turns and the most
# characters of text in all of them.
CACHE_TURNS = 64
CACHE_CHARS = 8_000_000
# A run ID of the step store (as the harness checks it).
_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}")
# The read errors of a snapshot or a run file.
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, pydantic.ValidationError)


# ------------------------------------------------------------ the redaction


def secret_forms(secrets: Iterable[str]) -> tuple[str, ...]:
    """The texts to replace for ``secrets``: each value of at least
    ``MIN_SECRET_CHARS`` characters as it is and as a JSON string escapes it
    (with and with no ASCII escapes), longest first."""
    forms: set[str] = set()
    for secret in secrets:
        if len(secret) < MIN_SECRET_CHARS:
            continue
        forms.add(secret)
        forms.add(json.dumps(secret)[1:-1])
        forms.add(json.dumps(secret, ensure_ascii=False)[1:-1])
    return tuple(sorted(forms, key=lambda f: (-len(f), f)))


def redact(value: Any, forms: Sequence[str]) -> Any:
    """A copy of ``value`` with each form of a secret replaced in each text,
    also in nested dicts and lists."""
    if not forms:
        return value
    if isinstance(value, str):
        for form in forms:
            if form in value:
                value = value.replace(form, REDACTED)
        return value
    if isinstance(value, Mapping):
        return {k: redact(v, forms) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v, forms) for v in value]
    return value


# ------------------------------------------------------------ the parts


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence):
        return "\n".join(_text_of(v) for v in value)
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError, ValueError:
        return str(value)


def _return_status(part: BaseToolReturnPart[Any, Any]) -> str:
    content = part.model_response_str(wrap_if_error=False)
    if part.outcome == "success" and BACKGROUND_MARK in content:
        return "background"
    return "ok" if part.outcome == "success" else part.outcome


def _stamp(value: datetime | None) -> str | None:
    """An ISO 8601 time of a message part, or ``None``."""
    return value.isoformat() if isinstance(value, datetime) else None


def _set_end(call: dict[str, Any], value: datetime | None) -> None:
    """The end of a tool call: the time of its result (TASK-161)."""
    end = _stamp(value)
    if end is not None:
        call["ended_at"] = end


@dataclass(slots=True)
class _Builder:
    """Turn the messages of one turn into parts, in order."""

    parts: list[dict[str, Any]] = field(default_factory=list)
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    prompt_seen: bool = False
    # The model name of the response that the builder reads now.
    model: str | None = None
    # The time of the response that the builder reads now (TASK-161).
    at: str | None = None

    def add(self, part: dict[str, Any]) -> dict[str, Any]:
        part["index"] = len(self.parts)
        self.parts.append(part)
        return part

    def request(self, message: ModelRequest) -> None:
        for part in message.parts:
            self._request_part(part)

    def _request_part(self, part: Any) -> None:
        if isinstance(part, UserPromptPart):
            kind = "note" if self.prompt_seen else "prompt"
            self.prompt_seen = True
            self.add({"kind": kind, "name": "user", "text": _text_of(part.content)})
            return
        if isinstance(part, BaseToolReturnPart):
            text = part.model_response_str(wrap_if_error=False)
            call = self.calls.get(part.tool_call_id)
            if call is None:
                call = self._call(part.tool_name, part.tool_call_id, "")
            call["status"] = _return_status(part)
            call["result"] = text
            _set_end(call, part.timestamp)
            return
        if isinstance(part, RetryPromptPart):
            call = self.calls.get(part.tool_call_id or "")
            text = _text_of(part.content)
            if call is not None:
                call["status"] = "retried"
                call["result"] = text
                _set_end(call, part.timestamp)
            else:
                self.add({"kind": "note", "name": "retry", "text": text})
            return
        if isinstance(part, RetryFeedbackPart):
            self.add({"kind": "note", "name": "retry", "text": _text_of(part.content)})
            return
        if isinstance(part, CompactionPart):
            self.add(
                {"kind": "compaction", "source": "summary", "text": part.content or ""}
            )
            return
        if isinstance(part, CapabilityPart):
            self._capability(part)
            return
        # Instruction plumbing (the baseline, deltas, the system prompt) is
        # not a step of the turn.

    def _capability(self, part: CapabilityPart) -> None:
        tool_call_id = getattr(part, "tool_call_id", None)
        tool_name = getattr(part, "tool_name", None)
        content = _text_of(getattr(part, "content", ""))
        if part.kind == "background_tools.tool_result" and isinstance(
            tool_call_id, str
        ):
            self.add(
                {
                    "kind": "background_result",
                    "tool_call_id": tool_call_id,
                    "tool": str(tool_name or ""),
                    "failed": getattr(part, "outcome", None) == "failed",
                    "text": content,
                }
            )
            return
        if part.kind == RESET_NOTICE_KIND:
            # The notice of ``ResetCompaction`` (TASK-167): the history before
            # it was cleared, and the earlier work is in the work log.
            self.add(
                {
                    "kind": "compaction",
                    "source": "reset",
                    "text": str(getattr(part, "content", "")),
                }
            )
            return
        name = part.kind or type(part).__name__
        if part.kind == RESET_STATE_KIND:
            # The focus that the model gave compact_context (TASK-167).
            name = "focus"
        self.add({"kind": "note", "name": name, "text": content})

    def response(self, message: ModelResponse) -> None:
        self.model = message.model_name or None
        self.at = _stamp(message.timestamp)
        first = len(self.parts)
        self._response_parts(message)
        # The time of the response is the start of each of its steps
        # (TASK-161): the chat shows the duration of a group of steps.
        for part in self.parts[first:]:
            if self.at is not None:
                part.setdefault("at", self.at)
        self.model = None
        self.at = None

    def _response_parts(self, message: ModelResponse) -> None:
        for part in message.parts:
            if isinstance(part, TextPart):
                self.add(
                    {
                        "kind": "text",
                        "final": False,
                        "text": part.content,
                        "model": self.model,
                    }
                )
            elif isinstance(part, ThinkingPart):
                self.add(
                    {
                        "kind": "thinking",
                        "hidden": not part.content,
                        "text": part.content,
                        "model": self.model,
                    }
                )
            elif isinstance(part, BaseToolCallPart):
                self._call(
                    part.tool_name,
                    part.tool_call_id,
                    part.args_as_json_str(),
                    self.model,
                )
            elif isinstance(part, BaseToolReturnPart):
                self._request_part(part)
            elif isinstance(part, CompactionPart):
                self.add(
                    {
                        "kind": "compaction",
                        "source": "provider",
                        "text": part.content or "",
                    }
                )
            else:
                self.add({"kind": "other", "name": type(part).__name__, "text": ""})

    def _call(
        self, tool: str, tool_call_id: str, arguments: str, model: str | None = None
    ) -> dict[str, Any]:
        call = self.add(
            {
                "kind": "tool_call",
                "tool_call_id": tool_call_id,
                "tool": tool,
                "category": CATEGORIES.get(tool, "tool"),
                "arguments": arguments,
                "status": "no_result",
                "result": None,
                "model": model,
            }
        )
        self.calls[tool_call_id] = call
        return call

    def finish(self) -> list[dict[str, Any]]:
        """Mark the final text: the texts after the last tool call."""
        for part in reversed(self.parts):
            if part["kind"] == "tool_call":
                break
            if part["kind"] == "text":
                part["final"] = True
        return self.parts


def turn_messages(
    messages: Sequence[ModelMessage], started_at: datetime | None = None
) -> tuple[list[ModelMessage], bool]:
    """The messages of the model run of a turn in the snapshot of the turn,
    and ``True`` when the start of the turn is not among them (a compaction
    replaced it).

    ``started_at`` is the start of the run of the turn in the step store.
    The model run of the turn is the model run ID of the newest message
    that has one and is not older than ``started_at``. A snapshot of a turn
    whose first request failed holds only older messages: the turn then has
    no message. The turn starts after the last message of another model
    run. Messages with no model run ID before the first message of the turn
    belong to older turns, except a summary that was written after
    ``started_at``: it shows as a compaction marker."""
    own = next(
        (
            m.run_id
            for m in reversed(messages)
            if m.run_id and _not_older(m.timestamp, started_at)
        ),
        None,
    )
    if own is None:
        return [], False
    start = 0
    for index, message in enumerate(messages):
        if message.run_id and message.run_id != own:
            start = index + 1
    kept: list[ModelMessage] = []
    seen_own = False
    for message in messages[start:]:
        if message.run_id == own:
            seen_own = True
        if seen_own or _new_summary(message, started_at):
            kept.append(message)
    lost = not any(
        isinstance(m, ModelRequest)
        and any(isinstance(p, UserPromptPart) for p in m.parts)
        for m in kept
        if m.run_id == own
    )
    return kept, lost


def _not_older(at: datetime | None, started_at: datetime | None) -> bool:
    if started_at is None:
        return True
    return at is not None and at >= started_at


def _new_summary(message: ModelMessage, started_at: datetime | None) -> bool:
    """True for a compaction message that was written during the turn: a
    summary of ``SummarizingCompaction`` (by its summary time) or of the
    provider (by the time of its message)."""
    if started_at is None:
        return False
    for part in message.parts:
        if not isinstance(part, CompactionPart):
            continue
        text = (part.metadata or {}).get(SUMMARY_TIME)
        at = message.timestamp
        if isinstance(text, str):
            try:
                at = datetime.fromisoformat(text)
            except ValueError:
                continue
        if _not_older(at, started_at):
            return True
    return False


def build_parts(messages: Iterable[ModelMessage]) -> list[dict[str, Any]]:
    """The parts of the messages of one turn, with full texts."""
    builder = _Builder()
    for message in messages:
        if isinstance(message, ModelRequest):
            builder.request(message)
        else:
            builder.response(message)
    return builder.finish()


def add_running(
    parts: list[dict[str, Any]], events: Sequence[StepEvent]
) -> list[dict[str, Any]]:
    """Mark the tool calls of a running turn that started and did not end
    yet (``tool_call_started`` with no end event). A call that no snapshot
    holds yet gets its own part."""
    ended = {
        e.tool_call_id
        for e in events
        if e.kind in {"tool_call_completed", "tool_call_failed"}
    }
    calls = {p["tool_call_id"]: p for p in parts if p["kind"] == "tool_call"}
    for event in events:
        if event.kind != "tool_call_started" or not event.tool_call_id:
            continue
        if event.tool_call_id in ended:
            continue
        call = calls.get(event.tool_call_id)
        if call is None:
            call = {
                "kind": "tool_call",
                "index": len(parts),
                "tool_call_id": event.tool_call_id,
                "tool": event.tool_name or "",
                "category": CATEGORIES.get(event.tool_name or "", "tool"),
                "arguments": "",
                "status": "running",
                "result": None,
                "model": None,
            }
            parts.append(call)
            calls[event.tool_call_id] = call
        elif call["status"] == "no_result":
            call["status"] = "running"
        # The start of a running call: the chat shows how long it runs.
        started = _stamp(event.timestamp)
        if started is not None:
            call["at"] = started
    return parts


def cut(part: Mapping[str, Any], limit: int) -> dict[str, Any]:
    """A copy of ``part`` with each text field cut at ``limit`` characters,
    and its ``<field>_cut`` and ``<field>_size``. A cut tool result also
    has ``result_end``: its last ``RESULT_END_CHARS`` characters."""
    out = dict(part)
    for name in TEXT_FIELDS:
        value = out.get(name)
        if not isinstance(value, str):
            continue
        out[f"{name}_size"] = len(value)
        out[f"{name}_cut"] = len(value) > limit
        out[name] = value[:limit]
        if name == "result" and len(value) > limit:
            out["result_end"] = value[-RESULT_END_CHARS:]
    return out


def _limit(part: Mapping[str, Any], *, brief: bool) -> int:
    """The most characters of each text of ``part`` in a list. The brief
    form keeps the final text, the notes and the progress texts as the
    full list does: the chat shows them in the steps bar."""
    if part.get("final"):
        return MAX_REPLY_CHARS
    if not brief or part.get("kind") in {"text", "note"}:
        return MAX_PART_CHARS
    return MAX_BRIEF_CHARS


def listed(
    parts: Iterable[Mapping[str, Any]], *, brief: bool = False
) -> list[dict[str, Any]]:
    """The parts as a list shows them: the final text up to
    ``MAX_REPLY_CHARS``, each other text up to ``MAX_PART_CHARS``. With
    ``brief`` (TASK-185), the prompt, thinking, tool and compaction texts
    only up to ``MAX_BRIEF_CHARS``."""
    return [cut(p, _limit(p, brief=brief)) for p in parts]


# ------------------------------------------------------------ the wake


def _cap(value: Any, limit: int = MAX_WAKE_CHARS) -> Any:
    return value[:limit] if isinstance(value, str) else value


def _chat_source(message: Mapping[str, Any]) -> dict[str, Any]:
    """One chat message of the operator as a source. A reply to a pin
    (TASK-158) also has ``reply_to``."""
    source = {
        "kind": "chat",
        "text": _cap(message.get("text"), MAX_REPLY_CHARS),
        "at": message.get("at"),
        "invocation_id": message.get("invocation_id"),
    }
    reply_to = _reply_ref(message.get("reply_to"))
    if reply_to is not None:
        source["reply_to"] = reply_to
    model = message_model(message)
    if model is not None:
        # The model choice of the operator for the message (TASK-161).
        source["model"] = model
    return source


def _reply_ref(value: object) -> dict[str, Any] | None:
    """The pin of a reply of the operator for the transcript (TASK-158)."""
    if not isinstance(value, Mapping):
        return None
    return {
        "pin_id": value.get("pin_id"),
        "message_id": value.get("message_id"),
        "title": value.get("title"),
        "quote": _cap(value.get("quote"), MAX_REPLY_CHARS),
        # The time of the pinned message, and true when the reply closed
        # the pin or the pin was closed already (TASK-161). A reply from
        # before has neither.
        "at": value.get("at"),
        "unpinned": bool(value.get("unpinned")),
    }


def wake_sources(wake: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The wake reasons of a turn as a list of sources, chat messages last.
    The caller redacts ``wake`` first: this function cuts texts."""
    sources: list[dict[str, Any]] = []
    if wake.get("schedule") is not None:
        # The ``schedule`` reason of a turn before TASK-160.
        sources.append({"kind": "schedule", "data": wake["schedule"]})
    sources.extend(
        {"kind": "trigger", "data": trigger} for trigger in wake.get("triggers") or ()
    )
    sources.extend(
        {
            "kind": str(entry.get("kind", "error")),
            "fingerprint": entry.get("fingerprint"),
            "count": entry.get("count"),
            "first_at": entry.get("first_at"),
            "last_at": entry.get("last_at"),
            "source": entry.get("source"),
            "case": _cap(entry.get("case")),
            "validation_errors": entry.get("validation_errors"),
            "invocation_ids": list(entry.get("invocation_ids") or []),
        }
        for entry in wake.get("failures") or []
    )
    sources.extend(
        {
            "kind": "attention",
            "text": _cap(entry.get("text")),
            "count": entry.get("count"),
            "last_at": entry.get("last_at"),
            "invocation_ids": list(entry.get("invocation_ids") or []),
        }
        for entry in wake.get("attention") or []
    )
    sources.extend(
        {
            "kind": "warning",
            "fingerprint": entry.get("fingerprint"),
            "text": _cap(entry.get("text")),
            "count": entry.get("count"),
            "first_at": entry.get("first_at"),
            "last_at": entry.get("last_at"),
            "invocation_ids": list(entry.get("invocation_ids") or []),
        }
        for entry in wake.get("warnings") or []
    )
    if wake.get("commit_reminder") is not None:
        sources.append(
            {
                "kind": "commit_reminder",
                "data": wake["commit_reminder"],
                "prompt": COMMIT_REMINDER_TEXT,
            }
        )
    sources.extend(_chat_source(message) for message in wake.get("chat") or [])
    if wake.get("resume") is not None:
        sources.append({"kind": "resume", "data": wake["resume"]})
    if wake.get("dropped"):
        sources.append({"kind": "dropped", "count": wake["dropped"]})
    return sources


def update_source(
    conn: sqlite3.Connection, agent_id: str, low: int, high: int
) -> dict[str, Any] | None:
    """The agent.toml update entries of a prompt: the shown events after
    ``low`` up to ``high``, or ``None``."""
    if high <= low:
        return None
    marks = ", ".join("?" for _ in UPDATE_KINDS)
    rows = conn.execute(
        "SELECT id, kind, detail, created_at FROM code_repo_events "  # noqa: S608 - fixed marks
        f"WHERE agent_id = ? AND id > ? AND id <= ? AND kind IN ({marks}) "
        "ORDER BY id DESC LIMIT ?",
        (agent_id, low, high, *UPDATE_KINDS, MAX_UPDATES),
    ).fetchall()
    events: list[dict[str, Any]] = []
    for row in reversed(rows):
        try:
            detail = json.loads(row[2])
        except TypeError, ValueError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        lines = detail.get("changes")
        lines = [str(x) for x in lines] if isinstance(lines, list) else []
        error = detail.get("error")
        if not lines and row[1] != APPLY_FAILED:
            continue
        event: dict[str, Any] = {
            "id": int(row[0]),
            "kind": str(row[1]),
            "at": str(row[3]),
            "lines": lines,
            "error": error if isinstance(error, str) else None,
        }
        # The changes as fields (TASK-162). An event from before has only
        # its lines.
        items = detail.get("items")
        if isinstance(items, list):
            event["items"] = [i for i in items if isinstance(i, dict)]
        notes = detail.get("notes")
        if isinstance(notes, list):
            event["notes"] = [str(n) for n in notes if isinstance(n, str)]
        commit = detail.get("commit")
        if isinstance(commit, str):
            event["commit"] = commit
        events.append(event)
    return {"kind": "agent_toml", "events": events} if events else None


_REFUSAL_TEXTS = {
    "removed": (
        "The provider refused a request. {probes} probe requests found the "
        "cause: {count} messages of the history. The app replaced their "
        "content with a note and sent the request again."
    ),
    "no_trigger": (
        "The provider refused a request. {probes} probe requests found no "
        "single message that causes it."
    ),
    "stopped": (
        "The provider refused a request. A probe request failed with a "
        "temporary error after {probes} probes, so the search stopped. The "
        "turn ended with the refusal. The next turn searches again."
    ),
    "fallback": (
        "The provider refused the request again. The request went to the "
        "refusal fallback model {model}."
    ),
    "sticky": (
        "This turn runs on the refusal fallback model {model}, because its "
        "prompt cache is still warm. The chat model gets the requests again "
        "when the cache window ends."
    ),
    "returned": (
        "The refusal fallback model failed ({reason}). The request went back "
        "to the chat model {model}."
    ),
}


def refusal_text(detail: Mapping[str, Any]) -> str:
    """The text of the note of one ``refusal_recovery`` event."""
    template = _REFUSAL_TEXTS.get(str(detail.get("action")))
    if template is None:
        return "The app recovered a request from a provider refusal."
    messages = detail.get("messages")
    return template.format(
        probes=detail.get("probes"),
        count=len(messages) if isinstance(messages, list) else 0,
        model=detail.get("model"),
        reason=detail.get("reason"),
    )


def cache_text(detail: Mapping[str, Any]) -> str:
    """The text of the note of one ``cache_compaction`` event."""
    action = detail.get("action")
    cost = detail.get("cost_usd") or 0
    nothing = detail.get("nothing_usd") or 0
    head = "After this turn, the app compacted the conversation before its prompt"
    if action == "compacted":
        return (
            f"{head} cache expired: {detail.get('context_tokens')} tokens to "
            f"{detail.get('compacted_tokens', 'fewer')} tokens. The compaction "
            f"cost {cost:.4f} USD. The cost model gave {nothing:.4f} USD for "
            "the first request of the next turn without it."
        )
    if action == "unchanged":
        return f"{head} cache expired, but the history did not change."
    return (
        "Before the prompt cache of the conversation expired, the app tried to "
        f"compact it. The compaction failed: {detail.get('error', 'unknown')}"
    )


def goal_write_text(detail: Mapping[str, Any]) -> str:
    """The text of the note of one ``goal_write_failed`` event (TASK-148)."""
    return (
        "The app could not write the goal file "
        f"({detail.get('error', 'unknown error')}). The goal change held in "
        "this turn. The file kept the older goal until a later write of the "
        "goal succeeded."
    )


def snapshot_missing_text(detail: Mapping[str, Any]) -> str:
    """The text of the note of one ``snapshot_missing`` event (TASK-207)."""
    return (
        "This turn saved no snapshot of the conversation. The next turn "
        "continues from an older turn and does not see the work of this "
        f"turn. Cause: {detail.get('reason', 'unknown')}."
    )


_NOTE_TEXTS: Mapping[str, Callable[[Mapping[str, Any]], str]] = {
    REFUSAL_EVENT: refusal_text,
    CACHE_EVENT: cache_text,
    goal_file.WRITE_FAILED_EVENT: goal_write_text,
    SNAPSHOT_MISSING: snapshot_missing_text,
}


def refusal_notes(
    conn: sqlite3.Connection, agent_id: str, turn_id: int
) -> list[dict[str, Any]]:
    """The note parts of the ``refusal_recovery``, ``cache_compaction``,
    ``goal_write_failed`` and ``snapshot_missing`` events of one turn, in
    their order."""
    marks = ", ".join("?" for _ in _NOTE_TEXTS)
    rows = conn.execute(
        "SELECT kind, detail FROM code_repo_events WHERE agent_id = ? "  # noqa: S608 - fixed marks
        f"AND kind IN ({marks}) AND json_valid(detail) "
        "AND json_extract(detail, '$.turn_id') = ? ORDER BY id",
        (agent_id, *_NOTE_TEXTS, turn_id),
    ).fetchall()
    notes: list[dict[str, Any]] = []
    for kind, raw in rows:
        detail = json.loads(raw)
        if isinstance(detail, dict):
            notes.append(
                {"kind": "note", "name": kind, "text": _NOTE_TEXTS[kind](detail)}
            )
    return notes


def compacted_steps(run_dir: Path) -> list[dict[str, Any]]:
    """The parts of the steps file of a run: the steps that a compaction of
    the turn removed from its history, oldest first. A marker of an earlier
    compaction is left out (the snapshot shows the newest one), and a text
    before a compaction is never final. A line that does not parse is left
    out. A symbolic link is never read. It runs in a worker thread."""
    path = run_dir / STEPS_FILE
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return []
        lines = path.read_bytes().splitlines()
    except OSError:
        return []
    steps: list[dict[str, Any]] = []
    for line in lines:
        try:
            messages = ModelMessagesTypeAdapter.validate_json(line)
        except _READ_ERRORS:
            _LOG.warning("a line of %s is unreadable", path)
            continue
        for part in build_parts(messages):
            if part["kind"] == "compaction":
                continue
            if part["kind"] == "text":
                part["final"] = False
            steps.append(part)
    return steps


def with_steps(
    steps: Sequence[Mapping[str, Any]], parts: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The compacted ``steps`` of a turn before the ``parts`` of its
    snapshot, with new indexes. A tool call that the snapshot (or an
    earlier step) holds shows once. The prompt shows once and first: a
    reset keeps the prompt after its notice (TASK-167), and a summary of
    ``SummarizingCompaction`` can keep it in the snapshot. So with steps,
    the prompt of the snapshot moves before them: prompt, steps, the
    compaction marker, the rest of the snapshot."""
    seen = {p["tool_call_id"] for p in parts if p["kind"] == "tool_call"}
    prompt = next((p for p in parts if p["kind"] == "prompt"), None)
    out: list[dict[str, Any]] = []
    if prompt is not None and steps:
        out.append(dict(prompt))
    for step in steps:
        if step["kind"] == "prompt" and prompt is not None:
            continue
        if step["kind"] == "tool_call":
            if step.get("tool_call_id") in seen:
                continue
            seen.add(step.get("tool_call_id"))
        out.append(dict(step))
    out.extend(dict(p) for p in parts if not (steps and p is prompt))
    for index, part in enumerate(out):
        part["index"] = index
    return out


def _cut_result(result: object) -> bool:
    """``True`` for a result that the history no longer holds in full: no
    result, or a result with a mark of a clear, a prune or a cut."""
    if result is None:
        return True
    if not isinstance(result, str):
        return False
    return result.startswith(_CUT_PREFIXES) or any(m in result for m in _CUT_MARKS)


def with_originals(
    parts: Sequence[dict[str, Any]], originals: Mapping[OriginalKey, str]
) -> list[dict[str, Any]]:
    """``parts`` with the full result of each tool call that the work log
    of the run recorded when the tool returned (TASK-167). A compaction
    can clear a result in the history (``[tool result cleared]``), and
    ``ToolOutputLimits``, the clamp or ``prune_tool_result`` can cut it;
    the chat then shows the original result.

    - Only a cleared, pruned or cut result changes. A full result keeps
      the form of the snapshot: the work log holds a placeholder for an
      image (``content not logged``) and another form of a structured
      result.
    - The key is the tool call ID and the tool name. Some models use one
      tool call ID again in a later step. When two calls of the parts
      share a key, or ``originals`` has no entry, the call keeps its
      result."""
    counts: dict[OriginalKey, int] = {}
    for part in parts:
        key = _call_key(part)
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    out: list[dict[str, Any]] = []
    for part in parts:
        key = _call_key(part)
        original = None if key is None else originals.get(key)
        if (
            key is not None
            and original is not None
            and part.get("status") == "ok"
            and counts[key] == 1
            and _cut_result(part.get("result"))
        ):
            out.append({**part, "result": original})
        else:
            out.append(part)
    return out


def _call_key(part: Mapping[str, Any]) -> OriginalKey | None:
    """The tool call ID and the tool name of a tool call part, else
    ``None``."""
    call, tool = part.get("tool_call_id"), part.get("tool")
    if part.get("kind") != "tool_call" or not isinstance(call, str):
        return None
    if not isinstance(tool, str):
        return None
    return call, tool


# ------------------------------------------------------------ the cost


def turn_cost(conn: sqlite3.Connection, invocation_id: str) -> dict[str, Any] | None:
    """The sum of the provider calls of one turn (TASK-71: the meter ID of
    a turn is its invocation ID, ``code-<agent ID>-<turn ID>``), or
    ``None`` when the turn made no provider call. A running turn shows the
    calls so far."""
    row = conn.execute(
        "SELECT COUNT(*), SUM(cost_pusd), SUM(input_tokens), SUM(output_tokens) "
        "FROM provider_calls WHERE invocation_id = ?",
        (invocation_id,),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return {
        "cost_usd": float(from_pusd(int(row[1] or 0))),
        "model_calls": int(row[0]),
        "input_tokens": int(row[2] or 0),
        "output_tokens": int(row[3] or 0),
    }


def turn_models(conn: sqlite3.Connection, invocation_id: str) -> list[dict[str, Any]]:
    """The provider calls of one turn and of its cache expiry compaction
    (the run ``<invocation ID>-cache``), by purpose and model, in the order
    of their first call."""
    rows = conn.execute(
        "SELECT purpose, model, COUNT(*), SUM(cost_pusd), MIN(id) "
        "FROM provider_calls WHERE invocation_id IN (?, ?) "
        "GROUP BY purpose, model ORDER BY MIN(id)",
        (invocation_id, invocation_id + RUN_SUFFIX),
    ).fetchall()
    return [
        {
            "purpose": r[0],
            "model": r[1],
            "calls": int(r[2]),
            "cost_usd": float(from_pusd(int(r[3] or 0))),
        }
        for r in rows
    ]


def main_model(parts: Iterable[Mapping[str, Any]]) -> str | None:
    """The model of most parts with a model; on a tie, the first one."""
    counts: dict[str, int] = {}
    for part in parts:
        model = part.get("model")
        if isinstance(model, str) and model:
            counts[model] = counts.get(model, 0) + 1
    if not counts:
        return None
    # A dict keeps the order of the first part, and max keeps the first of
    # equal counts.
    return max(counts, key=lambda m: counts[m])


# ------------------------------------------------------------ the rows


_COLUMNS = (
    "id, started_at, ended_at, reasons, status, reloaded, error, reply, wake,"
    " request_id, context_tokens, context_limit, context_resolved, number"
)


def _row_data(r: Any) -> dict[str, Any]:
    return {
        "id": int(r[0]),
        "started_at": r[1],
        "ended_at": r[2],
        "reasons": json.loads(r[3]),
        "status": r[4],
        "reloaded": bool(r[5]),
        "error": r[6],
        "reply": r[7],
        "wake": json.loads(r[8]),
        "request_id": r[9],
        "context": gauge_json(r[10], r[11], r[12]),
        "number": r[13],
    }


def turn_rows(
    conn: sqlite3.Connection, agent_id: str, before: int | None, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """The newest ``limit`` turns before the turn ``before``, oldest first,
    and ``True`` when older turns exist."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM code_turns WHERE agent_id = ? AND id < ? "  # noqa: S608 - fixed columns
        "ORDER BY id DESC LIMIT ?",
        (agent_id, 2**63 - 1 if before is None else before, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    return [_row_data(r) for r in reversed(rows[:limit])], more


def turn_row(
    conn: sqlite3.Connection, agent_id: str, turn_id: int
) -> dict[str, Any] | None:
    """One turn of an agent, or ``None``."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM code_turns WHERE agent_id = ? AND id = ?",  # noqa: S608 - fixed columns
        (agent_id, turn_id),
    ).fetchone()
    return None if row is None else _row_data(row)


def goal_turns(goal: Mapping[str, Any]) -> list[int]:
    """The turn IDs that a goal body names: in ``claim``, ``rejected``,
    ``waits``, ``blocked``, ``verdicts`` and ``history`` (TASK-119)."""
    found: set[int] = set()

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            turn = value.get("turn")
            if isinstance(turn, int) and not isinstance(turn, bool):
                found.add(turn)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(goal)
    return sorted(found)


def turn_numbers(
    conn: sqlite3.Connection, agent_id: str, ids: Sequence[int]
) -> dict[str, int]:
    """The per-agent number of each turn of ``ids`` (TASK-119), by the turn
    ID as a text. A turn with no number or of another agent is left out."""
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id, number FROM code_turns WHERE agent_id = ? "
        "AND number IS NOT NULL AND id IN (SELECT value FROM json_each(?))",
        (agent_id, json.dumps(list(ids))),
    ).fetchall()
    return {str(int(r[0])): int(r[1]) for r in rows}


def ok_turns(conn: sqlite3.Connection, agent_id: str, ids: Sequence[int]) -> set[int]:
    """The turns of ``ids`` that ended ok."""
    if not ids:
        return set()
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT id FROM code_turns WHERE agent_id = ? "  # noqa: S608 - fixed marks
        f"AND status = 'ok' AND id IN ({marks})",
        (agent_id, *ids),
    ).fetchall()
    return {int(r[0]) for r in rows}


# ------------------------------------------------------------ the reader


def _turn_of(record: RunRecord) -> int | None:
    for text in (record.metadata.get(META_TURN, ""), record.run_id.rsplit("-", 1)[-1]):
        try:
            return int(text)
        except ValueError:
            continue
    return None


def _cursor(record: RunRecord | None) -> int:
    if record is None:
        return 0
    try:
        return int(record.metadata.get(META_CURSOR, "0"))
    except ValueError:
        return 0


@dataclass(slots=True)
class _Read:
    """The history of one turn: ``state`` is ``ok``, ``empty`` (a run with
    no snapshot yet), ``missing`` (no run in the tree) or ``unreadable``.
    The parts have full, redacted texts."""

    state: str
    parts: list[dict[str, Any]] = field(default_factory=list)
    start_lost: bool = False

    def chars(self) -> int:
        """The characters of text in the parts."""
        return sum(
            len(p[name])
            for p in self.parts
            for name in TEXT_FIELDS
            if isinstance(p.get(name), str)
        )


# The key of an ended turn in the cache: the agent, the run, the mark of
# the newest snapshot file, and the secret forms of the redaction.
_Key = tuple[str, str, tuple[int, int, int], tuple[str, ...]]


class PartCache:
    """The parts of ended turns, newest use last, at most ``turns`` turns
    and ``chars`` characters of text. Only the event loop uses it."""

    def __init__(self, turns: int = CACHE_TURNS, chars: int = CACHE_CHARS) -> None:
        self._turns = turns
        self._chars = chars
        self._items: OrderedDict[_Key, tuple[_Read, int]] = OrderedDict()
        self._total = 0

    def __len__(self) -> int:
        return len(self._items)

    def get(self, key: _Key) -> _Read | None:
        """The parts of ``key``, or ``None``."""
        item = self._items.get(key)
        if item is None:
            return None
        self._items.move_to_end(key)
        return item[0]

    def put(self, key: _Key, read: _Read) -> None:
        """Keep ``read``. A turn with more text than the cache holds stays
        out of it."""
        size = read.chars()
        if size > self._chars:
            return
        old = self._items.pop(key, None)
        if old is not None:
            self._total -= old[1]
        self._items[key] = (read, size)
        self._total += size
        while len(self._items) > self._turns or self._total > self._chars:
            _, (_, dropped) = self._items.popitem(last=False)
            self._total -= dropped


def snapshot_mark(root: Path, run: str) -> tuple[int, int, int] | None:
    """The sequence, the change time (ns) and the size of the newest
    snapshot file of the run ``run``, or ``None``. ``latest_snapshot``
    reads the same file, so an equal mark means equal parts."""
    if not _RUN_ID.fullmatch(run) or ".." in run:
        return None
    folder = root / run / "snapshots"
    newest: tuple[int, str] | None = None
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                stem, dot, ext = entry.name.rpartition(".")
                if not dot or ext != "json":
                    continue
                try:
                    seq = int(stem)
                except ValueError:
                    continue
                if newest is None or seq > newest[0]:
                    newest = (seq, entry.path)
        if newest is None:
            return None
        info = os.lstat(newest[1])
    except OSError:
        return None
    return newest[0], info.st_mtime_ns, info.st_size


class TranscriptReader:
    """Read the turns of the conversation of one code agent.

    ``root`` is the history folder of the tree (``None`` when it is not
    there). ``secrets`` are the values that a text must never show.
    ``cache`` keeps the parts of ended turns between requests."""

    def __init__(
        self,
        db: Database,
        root: Path | None,
        agent_id: str,
        *,
        secrets: Iterable[str] = (),
        cache: PartCache | None = None,
    ) -> None:
        self._db = db
        self._root = root
        self._store = None if root is None else history_store(root)
        self._agent_id = agent_id
        self._forms = secret_forms(secrets)
        self._cache = cache
        self._runs: dict[int, RunRecord] | None = None

    async def runs(self) -> dict[int, RunRecord]:
        """The runs of the conversation in the tree, by turn ID."""
        if self._runs is not None:
            return self._runs
        found: dict[int, RunRecord] = {}
        if self._store is not None:
            for attempt in range(2):
                try:
                    records = await self._store.list_runs(
                        conversation_id=conversation_id(self._agent_id)
                    )
                    break
                except _READ_ERRORS:
                    if attempt:
                        _LOG.warning(
                            "code agent %s: the history runs are unreadable",
                            self._agent_id,
                            exc_info=True,
                        )
                        records = []
            for record in records:
                turn = _turn_of(record)
                if turn is not None and META_CACHE not in record.metadata:
                    found[turn] = record
        self._runs = found
        return found

    async def history(self, turn: Mapping[str, Any]) -> _Read:
        """The parts of one turn from its snapshot. The parse runs in a
        worker thread. An ended turn comes from the cache when its newest
        snapshot file did not change."""
        record = (await self.runs()).get(int(turn["id"]))
        if record is None or self._store is None or self._root is None:
            return _Read("missing")
        running = turn.get("status") == "running"
        key: _Key | None = None
        if self._cache is not None and not running:
            mark = await asyncio.to_thread(snapshot_mark, self._root, record.run_id)
            if mark is not None:
                key = (self._agent_id, record.run_id, mark, self._forms)
                cached = self._cache.get(key)
                if cached is not None:
                    return cached
        read = await asyncio.to_thread(self._read_sync, record, turn["id"], running)
        # An ended turn with a mark reads the same each time, also when it
        # has no step (a failed turn): only an unreadable read stays out.
        if key is not None and read.state != "unreadable":
            self._cache.put(key, read)  # type: ignore[union-attr]
        return read

    def _read_sync(self, record: RunRecord, turn_id: Any, running: bool) -> _Read:
        """Read, parse and redact the history of one turn, in a worker
        thread. The store methods are async, so the thread runs them on
        its own event loop."""
        return asyncio.run(self._read(record, turn_id, running))

    async def _read(self, record: RunRecord, turn_id: Any, running: bool) -> _Read:
        assert self._store is not None  # noqa: S101 - checked in history
        assert self._root is not None  # noqa: S101 - checked in history
        for attempt in range(2):
            try:
                snapshot = await self._store.latest_snapshot(
                    run_id=record.run_id, include_interrupted=True
                )
                if snapshot is None:
                    return _Read("empty")
                messages, lost = turn_messages(snapshot.messages, record.started_at)
                steps = compacted_steps(self._root / record.run_id)
                parts = with_steps(steps, build_parts(messages))
                lost = lost and not any(p["kind"] == "prompt" for p in steps)
                if running:
                    events = await self._store.list_events(run_id=record.run_id)
                    parts = add_running(parts, events)
                parts = with_originals(
                    parts, original_results(self._root / record.run_id)
                )
                parts = redact(parts, self._forms)
                return _Read("ok" if parts else "empty", parts, lost)
            except _READ_ERRORS:
                if attempt:
                    _LOG.warning(
                        "code agent %s: the history of turn %s is unreadable",
                        self._agent_id,
                        turn_id,
                        exc_info=True,
                    )
        return _Read("unreadable")

    async def updates(self, turn: Mapping[str, Any]) -> dict[str, Any] | None:
        """The agent.toml update entries of the prompt of one turn."""
        runs = await self.runs()
        turn_id = int(turn["id"])
        record = runs.get(turn_id)
        if record is None:
            return None
        earlier = sorted((t for t in runs if t < turn_id), reverse=True)
        agent_id = self._agent_id

        def read(conn: sqlite3.Connection) -> dict[str, Any] | None:
            good = ok_turns(conn, agent_id, earlier)
            previous = next((runs[t] for t in earlier if t in good), None)
            return update_source(conn, agent_id, _cursor(previous), _cursor(record))

        return await self._db.run(read)

    def redacted(self, value: Any) -> Any:
        """``value`` with each secret replaced."""
        return redact(value, self._forms)

    async def turn(
        self, row: dict[str, Any], *, full: bool = False, brief: bool = False
    ) -> dict[str, Any]:
        """The API form of one turn. With ``full``, the parts keep their
        full texts (for ``part``). With ``brief``, the step texts are short
        (see ``listed``). Each text is redacted before a cut."""
        read = await self.history(row)
        row = redact(row, self._forms)
        sources = wake_sources(row.pop("wake"))
        update = await self.updates(row)
        if update is not None:
            sources.insert(0, redact(update, self._forms))
        ident = run_id(self._agent_id, int(row["id"]))
        turn_id = int(row["id"])
        agent_id = self._agent_id

        def rows_of(
            conn: sqlite3.Connection,
        ) -> tuple[
            dict[str, Any] | None,
            list[dict[str, Any]],
            list[dict[str, Any]],
            dict[int, list[dict[str, Any]]],
        ]:
            # One database call for the rows of the turn (TASK-185). The
            # chat messages that the agent posted in the turn (TASK-158).
            return (
                turn_cost(conn, ident),
                turn_models(conn, ident),
                refusal_notes(conn, agent_id, turn_id),
                pin_store.posts_of_turns(conn, agent_id, [turn_id]),
            )

        cost, models, notes, posts = await self._db.run(rows_of)
        parts = list(read.parts)
        for note in notes:
            parts.append({**note, "index": len(parts)})
        reply = row.pop("reply")
        size = len(reply) if isinstance(reply, str) else None
        if isinstance(reply, str):
            reply = reply[:MAX_REPLY_CHARS]
        return row | {
            "run_id": ident,
            "cost": cost,
            "model": main_model(parts),
            "models": models,
            "sources": sources,
            "history": read.state,
            "start_lost": read.start_lost,
            "parts": parts if full else listed(parts, brief=brief),
            # True when the step texts are short (TASK-185).
            "parts_brief": brief and not full,
            "reply": reply,
            "reply_size": size,
            "reply_cut": size is not None and size > MAX_REPLY_CHARS,
            # The message ID of the reply, for a pin (TASK-158).
            "reply_message_id": f"{pin_store.TURN_PREFIX}{turn_id}",
            "posts": redact(posts.get(turn_id, []), self._forms),
        }


# ------------------------------------------------------------ the routes

_Page = tuple[
    list[dict[str, Any]],
    bool,
    list[dict[str, Any]],
    int | None,
    bool,
    list[dict[str, Any]],
]


def _posts_of_page(
    conn: sqlite3.Connection,
    agent_id: str,
    rows: list[dict[str, Any]],
    *,
    more: bool,
    before: int | None,
) -> list[dict[str, Any]]:
    """The posts with no turn in the time span of one page of turns. The
    span starts at the start of the oldest turn of the page (no start when
    the page holds the oldest turn), and it ends at the start of the turn
    ``before`` (no end for the newest page). So each post is on one page."""
    after = str(rows[0]["started_at"]) if more and rows else None
    until = None
    if before is not None:
        newer = turn_row(conn, agent_id, before)
        until = str(newer["started_at"]) if newer is not None else None
    return pin_store.posts_without_turn(conn, agent_id, after, until)


def _real_folders(root: Path) -> bool:
    """True when the history folder ``root`` and its parent (the brain
    folder) are real folders, not symlinks. The reader never reads through
    a symlink in the tree of an agent."""
    try:
        return all(
            stat.S_ISDIR(os.lstat(folder).st_mode) for folder in (root.parent, root)
        )
    except OSError:
        return False


def _archived_steps(
    entries: Sequence[Mapping[str, Any]], live: set[StepKey]
) -> list[dict[str, Any]]:
    """The steps of the plan archive that are not in the plan (``live``, the
    step keys of the plan), newest first. The step key (ID and content)
    identifies a step: for a step with more than one entry, the newest entry
    counts, and a restore entry means that the step is not archived."""
    steps: list[dict[str, Any]] = []
    for key, entry in reversed(archived_entries(entries).items()):
        if key in live:
            continue
        turn = entry.get("turn")
        steps.append(
            {
                "id": key[0],
                "content": key[1],
                "status": str(entry.get("status", "")),
                "archived_at": str(entry.get("archived_at", "")),
                "turn": turn if isinstance(turn, int) else None,
            }
        )
    return steps


def _int(request: web.Request, name: str, low: int, high: int) -> int | None:
    text = request.query.get(name)
    if text is None or text == "":
        return None
    try:
        value = int(text)
    except ValueError:
        value = low - 1
    if not low <= value <= high:
        raise ApiError(400, "invalid_query", f"{name} must be {low} to {high}")
    return value


class TranscriptApi:
    """The routes. Each callable gives its part after the app start:
    ``db`` the database, ``repos`` the repository service, ``waker`` the
    wake service, ``code_agents`` the installation setting,
    ``secrets`` the values that a response must never show, and
    ``budget_wait`` the spent budget that blocks a waiting chat message
    (TASK-199)."""

    def __init__(
        self,
        db: Callable[[], Database | None],
        repos: Callable[[], RepoService | None],
        waker: Callable[[], Waker | None],
        code_agents: Callable[[], bool],
        secrets: Callable[[], Iterable[str]] = list,
    ) -> None:
        self._db = db
        self._repos = repos
        self._waker = waker
        self._code_agents = code_agents
        self._secrets = secrets
        # The owner binds it after the construction.
        self.budget_wait: Callable[[], BudgetWait | None] = lambda: None
        self._cache = PartCache()

    def routes(self) -> list[web.RouteDef]:
        """The read-only routes."""
        return [
            web.get(CONVERSATION, self.conversation),
            web.get(TURN, self.turn),
            web.get(PART, self.part),
            web.get(GOAL, self.goal),
            web.post(GOAL_RESUME, self.resume_goal),
            web.get(PLAN, self.plan),
        ]

    async def _reader(self, request: web.Request) -> tuple[TranscriptReader, str]:
        if not self._code_agents():
            raise ApiError(
                409,
                "code_agents_off",
                "the setting code_agents is off, so the app shows no conversation",
            )
        db = self._db()
        repos = self._repos()
        if db is None or repos is None:
            raise ApiError(503, "not_ready", "the app is starting")
        agent_id = request.match_info["agent_id"]
        found = await db.run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        if not CODE.owns(found.definition):
            raise ApiError(409, "not_code_agent", "the agent is not a code agent")
        root = brain.history_root(repos.paths(agent_id).tree)
        real = await asyncio.to_thread(_real_folders, root)
        reader = TranscriptReader(
            db,
            root if real else None,
            agent_id,
            secrets=list(self._secrets()),
            cache=self._cache,
        )
        return reader, agent_id

    async def resume_goal(self, request: web.Request) -> web.Response:
        """End the escalation of the goal (TASK-109): the operator answered
        "needs operator". The app records the repository event
        ``goal_resumed`` and wakes the agent. The next turn reads the event
        and makes the goal active again. A goal that is not escalated gets
        409."""
        _reader, agent_id = await self._reader(request)
        db = self._db()
        repos = self._repos()
        assert db is not None  # noqa: S101 - checked in _reader
        assert repos is not None  # noqa: S101 - checked in _reader
        tree = repos.paths(agent_id).tree
        goal = goal_file.load(await asyncio.to_thread(brain.read_goal, tree))
        if goal is None or goal.status != "escalated":
            raise ApiError(409, "goal_not_escalated", "the goal is not escalated")
        at = datetime.now(UTC).isoformat()

        def insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    agent_id,
                    goal_file.RESUMED_EVENT,
                    brain.GOAL_FILE,
                    json.dumps({"reason": goal.escalation_reason}),
                    at,
                ),
            )

        await db.run(insert)
        waker = self._waker()
        if waker is not None:
            await waker.attention(
                agent_id, "The operator resumed the escalated goal.", at, None
            )
        return await self._json({"agent_id": agent_id, "resumed_at": at})

    async def goal(self, request: web.Request) -> web.Response:
        """The goal of a code agent (TASK-100): the goal file, its done
        criteria, the verdicts of the verifier and the milestones of the
        plan. A goal of older operator instructions shows as ``stale``
        before the next turn marks it."""
        reader, agent_id = await self._reader(request)
        del reader
        db = self._db()
        repos = self._repos()
        assert db is not None  # noqa: S101 - checked in _reader
        assert repos is not None  # noqa: S101 - checked in _reader
        found = await db.run(lambda c: find_agent(c, agent_id))
        assert found is not None  # noqa: S101 - checked in _reader
        tree = repos.paths(agent_id).tree
        data, steps = await asyncio.to_thread(
            lambda: (brain.read_goal(tree), brain.read_plan(tree))
        )
        definition = found.definition
        goal = goal_file.load(data)
        body: dict[str, Any] | None = None
        if goal is not None:
            body = goal.model_dump(mode="json")
            current = goal_file.operator_sha(await repos.operator_instructions(found))
            if goal.operator_sha != current:
                body["status"] = "stale"
            body["needs_operator"] = goal.status == "escalated"
            body["escalation_reason"] = _OLD_STALL.sub(
                r"no plan step completed in \1 turns", goal.escalation_reason
            )
        ids = goal_turns(body) if body is not None else []
        numbers = await db.run(lambda c: turn_numbers(c, agent_id, ids))
        milestones = [
            {"content": str(s.get("content", "")), "status": str(s.get("status", ""))}
            for s in steps
        ]
        counts = {"total": len(milestones)}
        for step in milestones:
            counts[step["status"]] = counts.get(step["status"], 0) + 1
        return await self._json(
            {
                "agent_id": agent_id,
                "enabled": definition.capabilities.goal,
                "stall_turns": definition.turns.goal_stall_turns,
                "goal": body,
                "milestones": milestones,
                "progress": counts,
                "turn_numbers": numbers,
            }
        )

    async def plan(self, request: web.Request) -> web.Response:
        """The plan of a code agent (TASK-166): the steps of
        ``.hagent/plan.json`` with their status, the count of each status,
        and the wait mark of each open step. The wait marks are in the goal
        file (``waits``), so a step has a wait only when a goal file holds
        one for its content. The route works with the goal capability off.

        ``progress.archived`` counts the steps of the plan archive
        (TASK-170) that are not in the plan. With ``archived=1``, the
        response also holds them (``archived``), newest first, at most
        ``MAX_ARCHIVED_STEPS``."""
        reader, agent_id = await self._reader(request)
        del reader
        show_archived = _int(request, "archived", 0, 1) == 1
        db = self._db()
        repos = self._repos()
        assert db is not None  # noqa: S101 - checked in _reader
        assert repos is not None  # noqa: S101 - checked in _reader
        found = await db.run(lambda c: find_agent(c, agent_id))
        assert found is not None  # noqa: S101 - checked in _reader
        tree = repos.paths(agent_id).tree
        data, items, archive = await asyncio.to_thread(
            lambda: (
                brain.read_goal(tree),
                brain.read_plan(tree),
                brain.read_plan_archive(tree, agent_id),
            )
        )
        goal = goal_file.load(data)
        # Only the goal prunes the wait marks, so the marks of a goal that
        # is now off can be stale: show them only with the goal on.
        goal_on = found.definition.capabilities.goal
        waits = {w.milestone: w for w in goal.waits} if goal and goal_on else {}
        steps: list[dict[str, Any]] = []
        counts: dict[str, int] = {"total": 0}
        for item in items:
            content = str(item.get("content", ""))
            status = str(item.get("status", ""))
            wait = waits.get(content) if status not in _CLOSED_STEPS else None
            steps.append(
                {
                    "id": str(item.get("id", "")),
                    "content": content,
                    "status": status,
                    "wait": None
                    if wait is None
                    else {"reason": wait.reason, "at": wait.at, "turn": wait.turn},
                }
            )
            counts["total"] += 1
            counts[status] = counts.get(status, 0) + 1
        archived = _archived_steps(archive, {step_key(s) for s in steps})
        counts["archived"] = len(archived)
        turns = {s["wait"]["turn"] for s in steps if s["wait"] is not None}
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "enabled": found.definition.capabilities.planning,
            "steps": steps,
            "progress": counts,
        }
        if show_archived:
            body["archived"] = archived[:MAX_ARCHIVED_STEPS]
            turns |= {s["turn"] for s in body["archived"] if isinstance(s["turn"], int)}
        ids = sorted(turns)
        body["turn_numbers"] = await db.run(lambda c: turn_numbers(c, agent_id, ids))
        return await self._json(body)

    async def _json(self, data: Any) -> web.Response:
        """A JSON response with each secret value replaced: a second pass
        after the redaction of each text. It encodes in a worker thread."""
        forms = secret_forms(self._secrets())

        def encode() -> str:
            text = json_text.dumps(data, ensure_ascii=False, default=str)
            for form in forms:
                text = text.replace(form, REDACTED)
            return text

        text = await asyncio.to_thread(encode)
        return json_response(text=text)

    async def conversation(self, request: web.Request) -> web.Response:
        """One page of turns, newest last, and the chat messages that wait."""
        reader, agent_id = await self._reader(request)
        before = _int(request, "before", 1, 2**63 - 1)
        limit = _int(request, "limit", 1, MAX_TURNS) or DEFAULT_TURNS
        form = request.query.get("parts", "")
        if form not in {"", "brief"}:
            raise ApiError(400, "invalid_query", "parts must be brief")
        db = self._db()
        assert db is not None  # noqa: S101 - checked in _reader

        def read(conn: sqlite3.Connection) -> _Page:
            rows, more = turn_rows(conn, agent_id, before, limit)
            pending = load_wake(conn, agent_id).wake.chat
            start = conversation_start(conn, agent_id)
            posts = _posts_of_page(conn, agent_id, rows, more=more, before=before)
            return rows, more, pending, start, refusal_hint(conn, agent_id), posts

        rows, more, pending, start, hint, posts = await db.run(read)
        turns = [await reader.turn(row, brief=form == "brief") for row in rows]
        waker = self._waker()
        return await self._json(
            {
                "agent_id": agent_id,
                "running": waker is not None and waker.running(agent_id),
                "pending_chat": await self._pending_chat(agent_id, pending),
                "turns": turns,
                # The chat messages of the agent with no turn (TASK-158),
                # in the time span of the page.
                "posts": reader.redacted(posts),
                "next_before": turns[0]["id"] if more and turns else None,
                "conversation_start": start,
                "new_conversation_hint": hint,
            }
        )

    async def _pending_chat(
        self, agent_id: str, pending: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """The chat messages of the pending wake. A message that a spent
        daily budget blocks names that budget (``budget``, TASK-199)."""
        wait = self.budget_wait()
        found: dict[bool, dict[str, Any] | None] = {}
        messages: list[dict[str, Any]] = []
        for m in pending:
            entry: dict[str, Any] = {
                "invocation_id": m.get("invocation_id"),
                "text": m.get("text"),
                "at": m.get("at"),
            }
            if wait is not None:
                operator = m.get("operator") is True
                if operator not in found:
                    found[operator] = await wait(agent_id, operator)
                if found[operator] is not None:
                    entry["budget"] = found[operator]
            messages.append(entry)
        return messages

    async def _row(
        self, request: web.Request
    ) -> tuple[TranscriptReader, dict[str, Any]]:
        reader, agent_id = await self._reader(request)
        turn_id = int(request.match_info["turn_id"])
        db = self._db()
        assert db is not None  # noqa: S101 - checked in _reader
        row = await db.run(lambda c: turn_row(c, agent_id, turn_id))
        if row is None:
            raise ApiError(404, "turn_not_found", f"no turn with ID {turn_id}")
        return reader, row

    async def turn(self, request: web.Request) -> web.Response:
        """One turn."""
        reader, row = await self._row(request)
        return await self._json(await reader.turn(row))

    async def part(self, request: web.Request) -> web.Response:
        """One part of one turn, each text up to ``MAX_FULL_CHARS``."""
        reader, row = await self._row(request)
        index = int(request.match_info["index"])
        data = await reader.turn(row, full=True)
        parts = data["parts"]
        if index >= len(parts):
            raise ApiError(404, "part_not_found", f"no part with index {index}")
        return await self._json(
            {"turn_id": data["id"], "part": cut(parts[index], MAX_FULL_CHARS)}
        )


__all__ = [
    "CONVERSATION",
    "PART",
    "TURN",
    "PartCache",
    "TranscriptApi",
    "TranscriptReader",
    "add_running",
    "build_parts",
    "compacted_steps",
    "cut",
    "listed",
    "main_model",
    "redact",
    "secret_forms",
    "snapshot_mark",
    "turn_cost",
    "turn_messages",
    "turn_models",
    "wake_sources",
    "with_steps",
]
