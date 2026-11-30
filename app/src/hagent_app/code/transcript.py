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
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pydantic
from aiohttp import web
from pydantic_ai.messages import (
    BaseToolCallPart,
    BaseToolReturnPart,
    CapabilityPart,
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai_harness.step_persistence import RunRecord, StepEvent

# The capability parts register on import: a snapshot then parses also
# when no runner ran since the app start.
import hagent_app.code.capabilities  # noqa: F401
from hagent_app.agents.store import find_agent
from hagent_app.code.conversation import META_CURSOR, META_TURN, UPDATE_KINDS, run_id
from hagent_app.code.declarations import APPLY_FAILED
from hagent_app.code.history import conversation_id, history_store
from hagent_app.code.wake_store import load as load_wake
from hagent_app.http.errors import ApiError
from hagent_app.repos import brain

if TYPE_CHECKING:
    from pydantic_ai_harness.step_persistence import FileStepStore

    from hagent_app.code.waker import Waker
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

_ID = "{agent_id:[a-f0-9]{32}}"
_TURN = "{turn_id:[0-9]{1,18}}"
CONVERSATION = f"/api/agents/{_ID}/conversation"
TURN = f"{CONVERSATION}/turns/{_TURN}"
PART = f"{TURN}/parts/{{index:[0-9]{{1,6}}}}"

# The turns of one page.
DEFAULT_TURNS = 10
MAX_TURNS = 30
# The most characters of one text in a list, of the final text, and of one
# text of ``part``.
MAX_PART_CHARS = 2000
MAX_REPLY_CHARS = 16_000
MAX_FULL_CHARS = 1_000_000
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
# The read errors of a snapshot or a run file.
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, pydantic.ValidationError)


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


@dataclass(slots=True)
class _Builder:
    """Turn the messages of one turn into parts, in order."""

    parts: list[dict[str, Any]] = field(default_factory=list)
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    prompt_seen: bool = False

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
            return
        if isinstance(part, RetryPromptPart):
            call = self.calls.get(part.tool_call_id or "")
            text = _text_of(part.content)
            if call is not None:
                call["status"] = "retried"
                call["result"] = text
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
        self.add(
            {"kind": "note", "name": part.kind or type(part).__name__, "text": content}
        )

    def response(self, message: ModelResponse) -> None:
        for part in message.parts:
            if isinstance(part, TextPart):
                self.add({"kind": "text", "final": False, "text": part.content})
            elif isinstance(part, ThinkingPart):
                self.add(
                    {
                        "kind": "thinking",
                        "hidden": not part.content,
                        "text": part.content,
                    }
                )
            elif isinstance(part, BaseToolCallPart):
                self._call(part.tool_name, part.tool_call_id, part.args_as_json_str())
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

    def _call(self, tool: str, tool_call_id: str, arguments: str) -> dict[str, Any]:
        call = self.add(
            {
                "kind": "tool_call",
                "tool_call_id": tool_call_id,
                "tool": tool,
                "category": CATEGORIES.get(tool, "tool"),
                "arguments": arguments,
                "status": "no_result",
                "result": None,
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
            }
            parts.append(call)
            calls[event.tool_call_id] = call
        elif call["status"] == "no_result":
            call["status"] = "running"
    return parts


def cut(part: Mapping[str, Any], limit: int) -> dict[str, Any]:
    """A copy of ``part`` with each text field cut at ``limit`` characters,
    and its ``<field>_cut`` and ``<field>_size``."""
    out = dict(part)
    for name in TEXT_FIELDS:
        value = out.get(name)
        if not isinstance(value, str):
            continue
        out[f"{name}_size"] = len(value)
        out[f"{name}_cut"] = len(value) > limit
        out[name] = value[:limit]
    return out


def listed(parts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The parts as a list shows them: the final text up to
    ``MAX_REPLY_CHARS``, each other text up to ``MAX_PART_CHARS``."""
    return [
        cut(p, MAX_REPLY_CHARS if p.get("final") else MAX_PART_CHARS) for p in parts
    ]


# ------------------------------------------------------------ the wake


def _cap(value: Any) -> Any:
    return value[:MAX_WAKE_CHARS] if isinstance(value, str) else value


def wake_sources(wake: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The wake reasons of a turn as a list of sources, chat messages last."""
    sources: list[dict[str, Any]] = []
    if wake.get("schedule") is not None:
        sources.append({"kind": "schedule", "data": wake["schedule"]})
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
    if wake.get("commit_reminder") is not None:
        sources.append({"kind": "commit_reminder", "data": wake["commit_reminder"]})
    sources.extend(
        {"kind": "request_decision", "data": decision}
        for decision in wake.get("request_decisions") or []
    )
    sources.extend(
        {
            "kind": "chat",
            "text": message.get("text"),
            "at": message.get("at"),
            "invocation_id": message.get("invocation_id"),
        }
        for message in wake.get("chat") or []
    )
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
        events.append(
            {
                "id": int(row[0]),
                "kind": str(row[1]),
                "at": str(row[3]),
                "lines": lines,
                "error": error if isinstance(error, str) else None,
            }
        )
    return {"kind": "agent_toml", "events": events} if events else None


# ------------------------------------------------------------ the rows


_COLUMNS = "id, started_at, ended_at, reasons, status, reloaded, error, reply, wake"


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
    no snapshot yet), ``missing`` (no run in the tree) or ``unreadable``."""

    state: str
    parts: list[dict[str, Any]] = field(default_factory=list)
    start_lost: bool = False


class TranscriptReader:
    """Read the turns of the conversation of one code agent."""

    def __init__(
        self, db: Database, store: FileStepStore | None, agent_id: str
    ) -> None:
        self._db = db
        self._store = store
        self._agent_id = agent_id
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
                if turn is not None:
                    found[turn] = record
        self._runs = found
        return found

    async def history(self, turn: Mapping[str, Any]) -> _Read:
        """The parts of one turn from its snapshot."""
        record = (await self.runs()).get(int(turn["id"]))
        if record is None or self._store is None:
            return _Read("missing")
        started = record.started_at
        for attempt in range(2):
            try:
                snapshot = await self._store.latest_snapshot(
                    run_id=record.run_id, include_interrupted=True
                )
                if snapshot is None:
                    return _Read("empty")
                messages, lost = turn_messages(snapshot.messages, started)
                parts = build_parts(messages)
                if turn.get("status") == "running":
                    events = await self._store.list_events(run_id=record.run_id)
                    parts = add_running(parts, events)
                return _Read("ok" if parts else "empty", parts, lost)
            except _READ_ERRORS:
                if attempt:
                    _LOG.warning(
                        "code agent %s: the history of turn %s is unreadable",
                        self._agent_id,
                        turn["id"],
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

    async def turn(self, row: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
        """The API form of one turn. With ``full``, the parts keep their
        full texts (for ``part``)."""
        read = await self.history(row)
        sources = wake_sources(row.pop("wake"))
        update = await self.updates(row)
        if update is not None:
            sources.insert(0, update)
        reply = row.pop("reply")
        if isinstance(reply, str):
            reply = reply[:MAX_REPLY_CHARS]
        return row | {
            "run_id": run_id(self._agent_id, int(row["id"])),
            "sources": sources,
            "history": read.state,
            "start_lost": read.start_lost,
            "parts": read.parts if full else listed(read.parts),
            "reply": reply,
        }


# ------------------------------------------------------------ the routes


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
    wake service, ``code_agents`` the installation setting, and
    ``secrets`` the values that a response must never show."""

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

    def routes(self) -> list[web.RouteDef]:
        """The read-only routes."""
        return [
            web.get(CONVERSATION, self.conversation),
            web.get(TURN, self.turn),
            web.get(PART, self.part),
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
        if found.definition.kind != "code":
            raise ApiError(409, "not_code_agent", "the agent is not a code agent")
        root = brain.history_root(repos.paths(agent_id).tree)
        exists = await asyncio.to_thread(root.is_dir)
        store = history_store(root) if exists else None
        return TranscriptReader(db, store, agent_id), agent_id

    def _json(self, data: Any) -> web.Response:
        """A JSON response with each secret value replaced."""
        text = json.dumps(data, ensure_ascii=False, default=str)
        for secret in self._secrets():
            if len(secret) >= 8:  # noqa: PLR2004 - as in the chat routes
                text = text.replace(json.dumps(secret)[1:-1], REDACTED)
        return web.Response(text=text, content_type="application/json")

    async def conversation(self, request: web.Request) -> web.Response:
        """One page of turns, newest last, and the chat messages that wait."""
        reader, agent_id = await self._reader(request)
        before = _int(request, "before", 1, 2**63 - 1)
        limit = _int(request, "limit", 1, MAX_TURNS) or DEFAULT_TURNS
        db = self._db()
        assert db is not None  # noqa: S101 - checked in _reader

        def read(
            conn: sqlite3.Connection,
        ) -> tuple[list[dict[str, Any]], bool, list[dict[str, Any]]]:
            rows, more = turn_rows(conn, agent_id, before, limit)
            pending = load_wake(conn, agent_id).wake.chat
            return rows, more, pending

        rows, more, pending = await db.run(read)
        turns = [await reader.turn(row) for row in rows]
        waker = self._waker()
        return self._json(
            {
                "agent_id": agent_id,
                "running": waker is not None and waker.running(agent_id),
                "pending_chat": [
                    {
                        "invocation_id": m.get("invocation_id"),
                        "text": m.get("text"),
                        "at": m.get("at"),
                    }
                    for m in pending
                ],
                "turns": turns,
                "next_before": turns[0]["id"] if more and turns else None,
            }
        )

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
        return self._json(await reader.turn(row))

    async def part(self, request: web.Request) -> web.Response:
        """One part of one turn, each text up to ``MAX_FULL_CHARS``."""
        reader, row = await self._row(request)
        index = int(request.match_info["index"])
        data = await reader.turn(row, full=True)
        parts = data["parts"]
        if index >= len(parts):
            raise ApiError(404, "part_not_found", f"no part with index {index}")
        return self._json(
            {"turn_id": data["id"], "part": cut(parts[index], MAX_FULL_CHARS)}
        )


__all__ = [
    "CONVERSATION",
    "PART",
    "TURN",
    "TranscriptApi",
    "TranscriptReader",
    "add_running",
    "build_parts",
    "cut",
    "listed",
    "turn_messages",
    "wake_sources",
]
