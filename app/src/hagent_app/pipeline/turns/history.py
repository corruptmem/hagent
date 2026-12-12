"""The turn history: turns, tool calls, compactions, epochs and entries.

``TurnHistory`` has two roles:

- It is the write and read interface of the turn history (design section
  13). The turn runner writes. The Inspect screens (task-19) read with
  ``list_turns`` and ``get``.
- It implements the ``HistoryStore`` protocol of the tool executor, so that
  ``memory.search`` and ``memory.read_turn`` read the history of the
  invoking agent.

Each agent has one append-only history (design section 13.1). The history
is a list of entries: turn entries, update entries, epoch summaries and
carried conversation messages. Each entry holds its rendered text, which
never changes. An **epoch** is one base prompt plus the entries that follow
it. ``history_epochs`` holds the epochs, ``history_entries`` the entries.

Each read filters by agent ID in SQL. An agent therefore never sees the
history of another agent.

Search: a ``HistoryIndex`` (task-11) can index the turns and serve
``search``. Without an index, ``search`` uses a plain text match.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol

from hagent_app import json_text
from hagent_app.common.history import conversation_key
from hagent_app.harness.turns import TURN_SOURCE_LIKE
from hagent_app.pipeline.turns.models import (
    CompactionKind,
    CompactionRecord,
    EntryKind,
    EpochReason,
    EpochRecord,
    HistoryEntry,
    ToolCallRecord,
    TurnRecord,
    TurnStatus,
    TurnUsage,
)
from hagent_app.storage import Database, transaction
from hagent_app.tools.base import ToolUnavailableError

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NewEntry:
    """An entry to write: its kind, text and origin."""

    kind: EntryKind
    text: str
    turn_id: str | None = None
    source: str | None = None
    conversation_id: str | None = None
    # The carried reasoning of a turn entry (``pipeline/turns/reasoning.py``).
    reasoning: str | None = None


def now_iso() -> str:
    """The current UTC time in ISO 8601 form."""
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json_text.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


class RuleStats(Protocol):
    """The rule store (task-13), as ``memory.rule_stats`` reads it."""

    async def rule_owner(self, rule_id: str) -> str | None:
        """The agent that owns the rule, or ``None``."""
        ...

    async def rule_stats(self, agent_id: str, rule_id: str) -> dict[str, Any]:
        """The rule and the statistics of each version."""
        ...

    async def coverage(self, agent_id: str, days: int) -> dict[str, Any]:
        """The share of the agent's invocations that rules answered."""
        ...


class HistoryIndex(Protocol):
    """The search index of the knowledge area (task-11), as task-10 uses it.

    The turn history calls ``index_history`` (or ``index_conversation`` for
    an Assist conversation) after each finished turn, and passes
    ``memory.search`` to ``search_history``.
    """

    async def index_history(self, agent_id: str, record: Mapping[str, Any]) -> None:
        """Index one turn record of the agent."""
        ...

    async def index_conversation(
        self, agent_id: str, conversation_id: str, record: Mapping[str, Any]
    ) -> None:
        """Index one turn record of an Assist conversation."""
        ...

    async def index_record(  # noqa: PLR0913
        self,
        agent_id: str,
        record_id: str,
        text: str,
        *,
        kind: str,
        source: str | None = None,
        conversation_id: str | None = None,
        at: str | None = None,
    ) -> None:
        """Index one tool call, epoch summary or update entry.

        ``kind`` is ``tool_call``, ``summary`` or ``update``. ``record_id``
        is ``<turn ID>#<seq>`` for a tool call and ``<kind>:<epoch>:<seq>``
        for an entry.
        """
        ...

    async def search_history(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the history of one agent.

        The query embedding counts towards ``charge_agent_id``, or towards
        ``agent_id`` if it is ``None``.
        """
        ...


class TurnHistory:
    """Write and read the turn history. Bind it to the database on start."""

    def __init__(self, db: Database | None = None) -> None:
        self._db = db
        self.index: HistoryIndex | None = None
        # ``memory.read_turn`` clips each tool result to this length, as the
        # turn prompt does. The turns component sets it from the config.
        self.tool_result_max_chars = 8_000
        # The rule store (task-13). ``default_components`` sets it.
        self.rules: RuleStats | None = None

    def bind(self, db: Database | None) -> None:
        """Set the database, or ``None`` on stop."""
        self._db = db

    @property
    def db(self) -> Database:
        """The database. Raise ``ToolUnavailableError`` before start."""
        if self._db is None:
            msg = "the turn history is not running"
            raise ToolUnavailableError(msg)
        return self._db

    # ------------------------------------------------------------ writes

    async def begin(  # noqa: PLR0913
        self,
        *,
        turn_id: str,
        agent_id: str,
        agent_version: int,
        invocation_id: str | None,
        source: str,
        conversation_id: str | None,
        dry_run: bool,
        input_data: Any,
        instructions_sha256: str,
        prompt: str,
        epoch: int | None = None,
        history_seq: int | None = None,
    ) -> str:
        """Record a turn that starts. Return its start time.

        ``prompt`` is the part of the user prompt after the history (recall
        and invocation). ``epoch`` and ``history_seq`` name the history
        entries before it, so that the turn row does not copy them.
        """
        started_at = now_iso()
        await self.db.run(
            lambda c: c.execute(
                "INSERT INTO turns (id, agent_id, agent_version, invocation_id,"
                " source, source_key, conversation_id, dry_run, started_at,"
                " status, input, instructions_sha256, prompt, epoch, history_seq)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?)",
                (
                    turn_id,
                    agent_id,
                    agent_version,
                    invocation_id,
                    source,
                    conversation_key(source, conversation_id),
                    conversation_id,
                    int(dry_run),
                    started_at,
                    _json(input_data),
                    instructions_sha256,
                    prompt,
                    epoch,
                    history_seq,
                ),
            )
        )
        return started_at

    async def finish(  # noqa: PLR0913
        self,
        turn_id: str,
        *,
        status: TurnStatus,
        stop_reason: str | None,
        error: str | None,
        result: Any,
        messages_json: str | None,
        usage: TurnUsage,
    ) -> None:
        """Set the final status, result, messages and usage of a turn."""
        await self.db.run(
            lambda c: c.execute(
                "UPDATE turns SET finished_at = ?, status = ?, stop_reason = ?,"
                " error = ?, result = ?, messages = ?, requests = ?,"
                " tool_calls = ?, input_tokens = ?, cache_read_tokens = ?,"
                " cache_write_tokens = ?, output_tokens = ? WHERE id = ?",
                (
                    now_iso(),
                    status,
                    stop_reason,
                    error,
                    None if result is None else _json(result),
                    messages_json,
                    usage.requests,
                    usage.tool_calls,
                    usage.input_tokens,
                    usage.cache_read_tokens,
                    usage.cache_write_tokens,
                    usage.output_tokens,
                    turn_id,
                ),
            )
        )

    async def add_tool_call(  # noqa: PLR0913
        self,
        turn_id: str,
        *,
        tool_call_id: str | None,
        tool: str,
        arguments: Any,
        ok: bool,
        error_code: str | None,
        result_text: str,
        cut: bool,
        audit_id: int | None,
    ) -> int:
        """Record one tool call with its full result. Return its number."""

        def run(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM turn_tool_calls"
                    " WHERE turn_id = ?",
                    (turn_id,),
                ).fetchone()
                seq = int(row[0])
                conn.execute(
                    "INSERT INTO turn_tool_calls (turn_id, seq, created_at,"
                    " tool_call_id, tool, arguments, ok, error_code, result,"
                    " result_chars, cut, audit_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        turn_id,
                        seq,
                        now_iso(),
                        tool_call_id,
                        tool,
                        _json(arguments),
                        int(ok),
                        error_code,
                        result_text,
                        len(result_text),
                        int(cut),
                        audit_id,
                    ),
                )
                return seq

        return await self.db.run(run)

    async def add_compaction(
        self,
        turn_id: str,
        kind: CompactionKind,
        detail: Any,
        summary: str | None = None,
    ) -> None:
        """Record one compaction of a turn."""
        await self.db.run(
            lambda c: c.execute(
                "INSERT INTO turn_compactions (turn_id, created_at, kind, detail,"
                " summary) VALUES (?, ?, ?, ?, ?)",
                (turn_id, now_iso(), kind, _json(detail), summary),
            )
        )

    async def fail_running(self) -> int:
        """Mark the turns that were running when the app stopped as failed.

        A running invocation does not resume after a stop (design section
        9.6). Return the number of turns.
        """

        def run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE turns SET status = 'failed', stop_reason = 'error',"
                " error = 'the app stopped during the turn', finished_at = ?"
                " WHERE status = 'running'",
                (now_iso(),),
            )
            return cur.rowcount

        return await self.db.run(run)

    async def index_turn(self, record: TurnRecord) -> None:
        """Give a finished turn and its tool calls to the search index."""
        if self.index is None or record.dry_run:
            return
        data = brief(record)
        try:
            if record.conversation_id:
                await self.index.index_conversation(
                    record.agent_id, record.conversation_id, data
                )
            else:
                await self.index.index_history(record.agent_id, data)
            for call in record.tool_call_records:
                await self.index.index_record(
                    record.agent_id,
                    f"{record.id}#{call.seq}",
                    tool_call_text(call),
                    kind="tool_call",
                    source=record.source,
                    conversation_id=record.conversation_id,
                    at=call.created_at,
                )
        except Exception:
            _LOG.exception("cannot index turn %s", record.id)

    async def index_entries(
        self, agent_id: str, entries: Sequence[HistoryEntry]
    ) -> None:
        """Give epoch summaries and update entries to the search index.

        Turn entries and carried messages are not indexed here: the index
        holds their turns already (``index_turn``).
        """
        if self.index is None:
            return
        for entry in entries:
            if entry.kind not in {"summary", "update"}:
                continue
            try:
                await self.index.index_record(
                    agent_id,
                    f"{entry.kind}:{entry.epoch}:{entry.seq}",
                    entry.text,
                    kind=entry.kind,
                    source=entry.source,
                    at=entry.created_at,
                )
            except Exception:
                _LOG.exception("cannot index history entry %d", entry.seq)

    # ------------------------------------------------------------ epochs

    async def current_epoch(self, agent_id: str) -> EpochRecord | None:
        """The latest epoch of the agent, or ``None``."""

        def run(conn: sqlite3.Connection) -> EpochRecord | None:
            row = conn.execute(
                "SELECT * FROM history_epochs WHERE agent_id = ?"
                " ORDER BY epoch DESC LIMIT 1",
                (agent_id,),
            ).fetchone()
            return None if row is None else _epoch(row)

        return await self.db.run(run)

    async def epochs(self, agent_id: str, limit: int = 50) -> list[EpochRecord]:
        """The epochs of the agent, newest first."""

        def run(conn: sqlite3.Connection) -> list[EpochRecord]:
            return [
                _epoch(r)
                for r in conn.execute(
                    "SELECT * FROM history_epochs WHERE agent_id = ?"
                    " ORDER BY epoch DESC LIMIT ?",
                    (agent_id, limit),
                )
            ]

        return await self.db.run(run)

    async def entries(self, agent_id: str, epoch: int) -> list[HistoryEntry]:
        """The entries of one epoch, in order."""

        def run(conn: sqlite3.Connection) -> list[HistoryEntry]:
            return [
                _entry(r)
                for r in conn.execute(
                    "SELECT * FROM history_entries WHERE agent_id = ? AND epoch = ?"
                    " ORDER BY seq",
                    (agent_id, epoch),
                )
            ]

        return await self.db.run(run)

    async def entries_size(self, agent_id: str, epoch: int) -> tuple[int, int]:
        """The text length of the entries of one epoch: all, and the part
        that turns and updates added after the start of the epoch."""
        row = await self.db.run(
            lambda c: c.execute(
                "SELECT COALESCE(SUM(LENGTH(text)), 0), COALESCE(SUM(CASE WHEN"
                " kind IN ('turn', 'update') THEN LENGTH(text) END), 0)"
                " FROM history_entries WHERE agent_id = ? AND epoch = ?",
                (agent_id, epoch),
            ).fetchone()
        )
        return int(row[0]), int(row[1])

    async def claim_epoch_trace(
        self, agent_id: str, epoch: int, turn_id: str
    ) -> EpochRecord | None:
        """Make ``turn_id`` the trace turn of a manual epoch, once.

        A manual epoch (design section 13.1) starts outside a turn. The
        first turn of the epoch records the epoch change in its trace. One
        conditional UPDATE picks that turn. Return the epoch if this turn
        won, else ``None`` (not manual, or another turn recorded it).
        """

        def run(conn: sqlite3.Connection) -> EpochRecord | None:
            cur = conn.execute(
                "UPDATE history_epochs SET trace_turn_id = ? WHERE agent_id = ?"
                " AND epoch = ? AND trace_turn_id IS NULL AND EXISTS ("
                " SELECT 1 FROM json_each(reasons) WHERE value = 'manual')",
                (turn_id, agent_id, epoch),
            )
            if cur.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM history_epochs WHERE agent_id = ? AND epoch = ?",
                (agent_id, epoch),
            ).fetchone()
            return None if row is None else _epoch(row)

        return await self.db.run(run)

    async def epoch_trace(self, agent_id: str, epoch: int) -> dict[str, Any] | None:
        """One epoch, with the turn and invocation of its trace, or ``None``."""

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(
                "SELECT e.epoch, e.created_at, e.reasons, e.summary,"
                " e.summary_model, e.summary_error, e.trace_turn_id,"
                " t.invocation_id FROM history_epochs e"
                " LEFT JOIN turns t ON t.id = e.trace_turn_id"
                " WHERE e.agent_id = ? AND e.epoch = ?",
                (agent_id, epoch),
            ).fetchone()
            if row is None:
                return None
            return {
                "epoch": row["epoch"],
                "created_at": row["created_at"],
                "reasons": _load(row["reasons"]),
                "summary": row["summary"],
                "model": row["summary_model"],
                "summary_error": row["summary_error"],
                "trace_turn_id": row["trace_turn_id"],
                "trace_invocation_id": row["invocation_id"],
            }

        return await self.db.run(run)

    async def clear_review(self, agent_id: str, review_epoch: int) -> None:
        """Mark the review that epoch ``review_epoch`` asked for as done.

        A later epoch can carry the same pending review, so the update
        matches the epoch in the review data, not the epoch row.
        """
        await self.db.run(
            lambda c: c.execute(
                "UPDATE history_epochs SET review = NULL WHERE agent_id = ?"
                " AND json_extract(review, '$.review.epoch') = ?",
                (agent_id, review_epoch),
            )
        )

    async def append_entry(
        self,
        agent_id: str,
        entry: NewEntry,
        *,
        reasoning_epoch_max_chars: int = 0,
        turn_epoch: int | None = None,
    ) -> HistoryEntry | None:
        """Add one entry to the end of the current epoch of the agent.

        The entry goes into the epoch that is current when it is written,
        so concurrent turns get into the history in finish order. Return
        ``None`` if the agent has no epoch yet.

        The entry keeps its reasoning (task-60) only when all of these are
        true. The checks run in the same transaction as the write.

        - The stored reasoning of the epoch stays at or below
          ``reasoning_epoch_max_chars``.
        - The epoch is ``turn_epoch``, the epoch that the turn started in.
          A new epoch drops the reasoning of the turns that ran before it.
        - The epoch does not have ``replays_off``.
        """

        def run(conn: sqlite3.Connection) -> HistoryEntry | None:
            with transaction(conn):
                row = conn.execute(
                    "SELECT MAX(epoch) FROM history_epochs WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
                if row is None or row[0] is None:
                    return None
                epoch = int(row[0])
                written = entry
                if entry.reasoning is not None and not _keeps_reasoning(
                    conn,
                    agent_id,
                    epoch,
                    chars=len(entry.reasoning),
                    epoch_max_chars=reasoning_epoch_max_chars,
                    turn_epoch=turn_epoch,
                ):
                    written = replace(entry, reasoning=None)
                return _insert_entry(conn, agent_id, epoch, written)

        return await self.db.run(run)

    async def add_update(
        self,
        agent_id: str,
        epoch: int,
        entry: NewEntry,
        state: Mapping[str, Any],
    ) -> HistoryEntry | None:
        """Add an update entry and save the new state of the epoch.

        Both writes are one transaction. Return ``None``, and write
        nothing, if ``epoch`` is no longer the current epoch.
        """

        def run(conn: sqlite3.Connection) -> HistoryEntry | None:
            with transaction(conn):
                row = conn.execute(
                    "SELECT MAX(epoch) FROM history_epochs WHERE agent_id = ?",
                    (agent_id,),
                ).fetchone()
                if row is None or row[0] != epoch:
                    return None
                conn.execute(
                    "UPDATE history_epochs SET state = ? WHERE agent_id = ?"
                    " AND epoch = ?",
                    (_json(state), agent_id, epoch),
                )
                return _insert_entry(conn, agent_id, epoch, entry)

        return await self.db.run(run)

    async def turn_replays_off(self, agent_id: str, epoch: int) -> bool:
        """Stop the carried reasoning for the rest of one epoch (task-60).

        Return True if this call changed the epoch.
        """
        changed = await self.db.run(
            lambda c: (
                c.execute(
                    "UPDATE history_epochs SET replays_off = 1 WHERE agent_id = ?"
                    " AND epoch = ? AND replays_off = 0",
                    (agent_id, epoch),
                ).rowcount
            )
        )
        return bool(changed)

    async def create_epoch(
        self,
        epoch: EpochRecord,
        entries: Sequence[NewEntry],
        *,
        after_seq: int | None = None,
    ) -> list[HistoryEntry]:
        """Start a new epoch with its first entries, in one transaction.

        ``after_seq`` is the last entry of the previous epoch that the
        summary covers. Entries that turns added to the previous epoch
        after it (during the summary request) move to the end of the new
        epoch, so that no entry is lost. Return the written entries.
        """

        def run(conn: sqlite3.Connection) -> list[HistoryEntry]:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO history_epochs (agent_id, epoch, created_at,"
                    " reasons, agent_version, previous_version,"
                    " instructions_sha256, fingerprint, parts, base, state,"
                    " summary, summary_model, summary_error, review)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        epoch.agent_id,
                        epoch.epoch,
                        epoch.created_at,
                        _json(list(epoch.reasons)),
                        epoch.agent_version,
                        epoch.previous_version,
                        epoch.instructions_sha256,
                        epoch.fingerprint,
                        _json(dict(epoch.parts)),
                        epoch.base,
                        _json(dict(epoch.state)),
                        epoch.summary,
                        epoch.summary_model,
                        epoch.summary_error,
                        None if epoch.review is None else _json(dict(epoch.review)),
                    ),
                )
                late: list[sqlite3.Row] = []
                if after_seq is not None:
                    late = conn.execute(
                        "SELECT * FROM history_entries WHERE agent_id = ?"
                        " AND epoch = ? AND seq > ? ORDER BY seq",
                        (epoch.agent_id, epoch.epoch - 1, after_seq),
                    ).fetchall()
                    conn.execute(
                        "DELETE FROM history_entries WHERE agent_id = ?"
                        " AND epoch = ? AND seq > ?",
                        (epoch.agent_id, epoch.epoch - 1, after_seq),
                    )
                # A moved entry keeps no reasoning: a new epoch drops it.
                moved = [
                    NewEntry(
                        r["kind"],
                        r["text"],
                        r["turn_id"],
                        r["source"],
                        r["conversation_id"],
                    )
                    for r in late
                ]
                return [
                    _insert_entry(conn, epoch.agent_id, epoch.epoch, e)
                    for e in [*entries, *moved]
                ]

        return await self.db.run(run)

    # ------------------------------------------------------------- reads

    async def get(
        self, turn_id: str, *, agent_id: str | None = None
    ) -> TurnRecord | None:
        """One turn with its messages, tool calls and compactions.

        With ``agent_id``, return ``None`` for a turn of another agent.
        """

        def run(conn: sqlite3.Connection) -> TurnRecord | None:
            sql = "SELECT * FROM turns WHERE id = ?"
            args: list[Any] = [turn_id]
            if agent_id is not None:
                sql += " AND agent_id = ?"
                args.append(agent_id)
            row = conn.execute(sql, args).fetchone()
            if row is None:
                return None
            calls = tuple(
                _tool_call(r)
                for r in conn.execute(
                    "SELECT * FROM turn_tool_calls WHERE turn_id = ? ORDER BY seq",
                    (turn_id,),
                )
            )
            compactions = tuple(
                _compaction(r)
                for r in conn.execute(
                    "SELECT * FROM turn_compactions WHERE turn_id = ? ORDER BY id",
                    (turn_id,),
                )
            )
            return _turn(row, with_messages=True, calls=calls, compactions=compactions)

        return await self.db.run(run)

    async def list_turns(  # noqa: PLR0913
        self,
        agent_id: str | None = None,
        *,
        source: str | None = None,
        status: str | None = None,
        invocation_id: str | None = None,
        before: str | None = None,
        limit: int = 50,
    ) -> list[TurnRecord]:
        """Turns, newest first, without messages, tool calls or compactions."""

        def run(conn: sqlite3.Connection) -> list[TurnRecord]:
            where: list[str] = []
            args: list[Any] = []
            for column, value in (
                ("agent_id", agent_id),
                ("source", source),
                ("status", status),
                ("invocation_id", invocation_id),
            ):
                if value is not None:
                    where.append(f"{column} = ?")
                    args.append(value)
            if before is not None:
                where.append("started_at < ?")
                args.append(before)
            sql = "SELECT * FROM turns"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
            args.append(limit)
            return [_turn(r) for r in conn.execute(sql, args)]

        return await self.db.run(run)

    # ------------------------------------------------ HistoryStore protocol

    async def search(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the history of one agent (the ``memory.search`` tool).

        The query embedding counts towards ``charge_agent_id``, or towards
        ``agent_id`` if it is ``None``. ``manage.search_history`` charges
        the agent that searches, not the agent whose history it reads.
        """
        if self.index is not None:
            return await self.index.search_history(
                agent_id, query, filters, limit, charge_agent_id=charge_agent_id
            )

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            pattern = "%" + _escape_like(query) + "%"
            # Turn entries, updates and summaries from the entry text, and
            # tool calls from their tool name and arguments.
            sql = (
                "SELECT kind, turn_id, epoch, seq, source, created_at AS at,"
                " text FROM history_entries WHERE agent_id = ?"
                " AND kind != 'message' AND text LIKE ? ESCAPE '\\'"
            )
            args: list[Any] = [agent_id, pattern]
            sql, args = _filtered(sql, args, filters, "created_at")
            kind = filters.get("kind")
            if kind is not None:
                sql += " AND kind = ?"
                args.append(kind)
            if kind not in {None, "tool_call"}:
                # Entries only: the tool calls come from turn_tool_calls.
                sql += " ORDER BY at DESC LIMIT ?"
                args.append(limit)
                return [_fallback_hit(r) for r in conn.execute(sql, args)]
            sql += (
                " UNION ALL SELECT 'tool_call', c.turn_id, t.epoch, c.seq,"
                " t.source, c.created_at, c.tool || ' ' || c.arguments"
                " FROM turn_tool_calls c JOIN turns t ON t.id = c.turn_id"
                " WHERE t.agent_id = ? AND t.dry_run = 0"
                " AND (c.tool LIKE ? ESCAPE '\\' OR c.arguments LIKE ? ESCAPE '\\')"
            )
            args += [agent_id, pattern, pattern]
            sql, args = _filtered(sql, args, filters, "c.created_at", "t.source")
            sql += " ORDER BY at DESC LIMIT ?"
            args.append(limit)
            return [_fallback_hit(r) for r in conn.execute(sql, args)]

        return await self.db.run(run)

    async def turn_owner(self, turn_id: str) -> str | None:
        """The agent that owns the turn, or ``None``. Reads no other field.

        A test invocation (dry run) is not part of the history, so it has no
        owner here, and ``memory.read_turn`` refuses it. A turn that the
        retention deleted (TASK-219) has the owner of the history entry that
        names it: ``read_turn`` then returns ``None``.
        """

        def run(conn: sqlite3.Connection) -> Any:
            row = conn.execute(
                "SELECT agent_id FROM turns WHERE id = ? AND dry_run = 0", (turn_id,)
            ).fetchone()
            if row is not None:
                return row
            if conn.execute("SELECT 1 FROM turns WHERE id = ?", (turn_id,)).fetchone():
                return None
            return conn.execute(
                "SELECT agent_id FROM history_entries WHERE turn_id = ? LIMIT 1",
                (turn_id,),
            ).fetchone()

        row = await self.db.run(run)
        return None if row is None else str(row[0])

    async def read_turn(
        self, agent_id: str, turn_id: str, *, full: bool = False
    ) -> dict[str, Any] | None:
        """One turn of the agent in full, for ``memory.read_turn``.

        The query filters by agent ID, so a turn of another agent is never
        read. Each tool result is clipped to ``tool_result_max_chars``,
        unless ``full`` is true (the output file, design section 13.5).
        """
        record = await self.get(turn_id, agent_id=agent_id)
        if record is None or record.dry_run:
            return None
        limit = sys.maxsize if full else self.tool_result_max_chars
        return turn_detail(record, limit)

    async def invocations(
        self, agent_id: str, since: str, until: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """The agent's own invocations in a time range, oldest first.

        For ``memory.export_invocations``. The query filters by agent ID
        and leaves out test invocations. Each record holds the tool calls
        of the agent turns of the invocation.
        """

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            sql = (
                "SELECT * FROM invocations WHERE agent_id = ? AND dry_run = 0"
                " AND created_at >= ?"
                # A coalesced invocation is a part of the invocation that
                # answered it (task-57): it would only fill the limit.
                " AND status != 'coalesced'"
                # Not the rows of the conversation turns of code agents
                # (TASK-71).
                " AND source NOT LIKE ?"
            )
            args: list[Any] = [agent_id, since, TURN_SOURCE_LIKE]
            if until is not None:
                sql += " AND created_at < ?"
                args.append(until)
            sql += " ORDER BY created_at, rowid LIMIT ?"
            args.append(limit)
            rows = conn.execute(sql, args).fetchall()
            calls: dict[str, list[dict[str, Any]]] = {}
            ids = [str(r["id"]) for r in rows]
            # Only the tool calls of the selected invocations, in batches,
            # so that the query never loads the whole time range.
            for start in range(0, len(ids), _ID_BATCH):
                batch = ids[start : start + _ID_BATCH]
                marks = ",".join("?" * len(batch))
                call_sql = (
                    # Only "?" marks go into the text.
                    "SELECT t.invocation_id, c.tool, c.ok, c.error_code,"  # noqa: S608
                    " c.arguments, c.created_at, c.seq FROM turn_tool_calls c"
                    " JOIN turns t ON t.id = c.turn_id"
                    f" WHERE t.agent_id = ? AND t.invocation_id IN ({marks})"
                )
                for c in conn.execute(call_sql, [agent_id, *batch]):
                    calls.setdefault(c["invocation_id"], []).append(
                        {
                            "tool": c["tool"],
                            "ok": bool(c["ok"]),
                            "error_code": c["error_code"],
                            "arguments": _load(c["arguments"]),
                            "at": c["created_at"],
                            "seq": c["seq"],
                        }
                    )
            for items in calls.values():
                items.sort(key=lambda call: (call["at"], call.pop("seq")))
            return [_invocation_record(r, calls.get(r["id"], [])) for r in rows]

        return await self.db.run(run)

    async def rule_owner(self, rule_id: str) -> str | None:
        """The agent that owns the rule, from the rule store (task-13)."""
        if self.rules is None:
            return None
        return await self.rules.rule_owner(rule_id)

    async def rule_stats(self, agent_id: str, rule_id: str) -> dict[str, Any]:
        """The statistics of each version of the rule (design section 10.4)."""
        if self.rules is None:
            return {}
        return await self.rules.rule_stats(agent_id, rule_id)

    async def rule_coverage(self, agent_id: str, days: int) -> dict[str, Any]:
        """The rule coverage of the agent over ``days`` days (design 10.9)."""
        if self.rules is None:
            return {}
        return await self.rules.coverage(agent_id, days)


# The most invocation IDs in one ``IN`` list of the tool-call query.
_ID_BATCH = 500


def _invocation_record(row: sqlite3.Row, calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "invocation_id": row["id"],
        "source": row["source"],
        "conversation_id": row["conversation_id"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "status": row["status"],
        "path": row["path"],
        "fallback_reason": row["fallback_reason"],
        "error_code": row["error_code"],
        "error": row["error"],
        "agent_version": row["agent_version"],
        "rule_id": row["rule_id"],
        "rule_version": row["rule_version"],
        "turn_id": row["turn_id"],
        # The head of a part that a cancel ended (task-57), else null.
        "coalesced_into": row["coalesced_into"],
        "cost_usd": int(row["cost_pusd"] or 0) / 1e12,
        "input": _load(row["request"]),
        "result": _load(row["result"]),
        "tool_call_count": len(calls),
        "tool_calls": calls,
    }


def brief(record: TurnRecord) -> dict[str, Any]:
    """A short JSON form of a turn, for search results and the index."""
    return {
        "turn_id": record.id,
        "invocation_id": record.invocation_id,
        "source": record.source,
        "source_key": record.source_key,
        "conversation_id": record.conversation_id,
        "started_at": record.started_at,
        "status": record.status,
        "stop_reason": record.stop_reason,
        "input": record.input,
        "result": record.result,
    }


# The search text of a tool call holds at most this much of its result.
_TOOL_CALL_RESULT_CHARS = 300
_SERVICE_TOOL = "ha.call_service"


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f" [cut: {len(text) - limit} more characters]"


def tool_call_text(call: ToolCallRecord) -> str:
    """The search text of one tool call: tool, arguments and a short result."""
    status = "ok" if call.ok else f"error {call.error_code or ''}".strip()
    return "\n".join(
        [
            f"tool: {call.tool}",
            "arguments: " + _json(call.arguments),
            f"status: {status}",
            "result: " + _clip(_json(call.result), _TOOL_CALL_RESULT_CHARS),
        ]
    )


def turn_detail(record: TurnRecord, result_max_chars: int) -> dict[str, Any]:
    """The full JSON form of a turn, with clipped tool results."""
    calls = []
    services = []
    for call in record.tool_call_records:
        text = _json(call.result)
        result: Any = call.result
        if len(text) > result_max_chars:
            result = _clip(text, result_max_chars)
        calls.append(
            {
                "seq": call.seq,
                "tool": call.tool,
                "arguments": call.arguments,
                "ok": call.ok,
                "error_code": call.error_code,
                "result": result,
            }
        )
        args = call.arguments if isinstance(call.arguments, Mapping) else {}
        if call.tool == _SERVICE_TOOL:
            service: dict[str, Any] = {
                "service": f"{args.get('domain')}.{args.get('service')}",
                "ok": call.ok,
            }
            if args.get("target") is not None:
                service["target"] = args["target"]
            services.append(service)
    return {
        "turn_id": record.id,
        "source": record.source,
        "conversation_id": record.conversation_id,
        "dry_run": record.dry_run,
        "agent_version": record.agent_version,
        "epoch": record.epoch,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "status": record.status,
        "stop_reason": record.stop_reason,
        "error": record.error,
        "input": record.input,
        "result": record.result,
        "tool_calls": calls,
        "services": services,
    }


def _filtered(
    sql: str,
    args: list[Any],
    filters: Mapping[str, Any],
    at: str,
    source: str = "source",
) -> tuple[str, list[Any]]:
    if value := filters.get("source"):
        sql += f" AND {source} = ?"
        args = [*args, value]
    if since := filters.get("since"):
        sql += f" AND {at} >= ?"
        args = [*args, since]
    if until := filters.get("until"):
        sql += f" AND {at} <= ?"
        args = [*args, until]
    return sql, args


def _fallback_hit(row: sqlite3.Row) -> dict[str, Any]:
    kind = str(row["kind"])
    hit: dict[str, Any] = {
        "kind": kind,
        "source": row["source"],
        "at": row["at"],
        "text": _clip(str(row["text"]), 500),
        "search_mode": "text",
    }
    if kind in {"turn", "tool_call"}:
        hit["turn_id"] = row["turn_id"]
    if kind == "tool_call":
        hit["seq"] = row["seq"]
    if row["epoch"] is not None:
        hit["epoch"] = row["epoch"]
    return hit


def _keeps_reasoning(  # noqa: PLR0913
    conn: sqlite3.Connection,
    agent_id: str,
    epoch: int,
    *,
    chars: int,
    epoch_max_chars: int,
    turn_epoch: int | None,
) -> bool:
    """True when a new entry of ``epoch`` can keep its reasoning."""
    if turn_epoch is not None and turn_epoch != epoch:
        return False
    row = conn.execute(
        "SELECT replays_off, (SELECT COALESCE(SUM(LENGTH(reasoning)), 0)"
        " FROM history_entries WHERE agent_id = ? AND epoch = ?)"
        " FROM history_epochs WHERE agent_id = ? AND epoch = ?",
        (agent_id, epoch, agent_id, epoch),
    ).fetchone()
    if row is None or row[0]:
        return False
    return int(row[1]) + chars <= epoch_max_chars


def _insert_entry(
    conn: sqlite3.Connection, agent_id: str, epoch: int, entry: NewEntry
) -> HistoryEntry:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM history_entries WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    seq = int(row[0])
    created_at = now_iso()
    conn.execute(
        "INSERT INTO history_entries (agent_id, seq, epoch, created_at, kind,"
        " turn_id, source, conversation_id, text, reasoning)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            seq,
            epoch,
            created_at,
            entry.kind,
            entry.turn_id,
            entry.source,
            entry.conversation_id,
            entry.text,
            entry.reasoning,
        ),
    )
    return HistoryEntry(
        seq=seq,
        epoch=epoch,
        created_at=created_at,
        kind=entry.kind,
        turn_id=entry.turn_id,
        source=entry.source,
        conversation_id=entry.conversation_id,
        text=entry.text,
        reasoning=entry.reasoning,
    )


def _entry(row: sqlite3.Row) -> HistoryEntry:
    return HistoryEntry(
        seq=row["seq"],
        epoch=row["epoch"],
        created_at=row["created_at"],
        kind=row["kind"],
        turn_id=row["turn_id"],
        source=row["source"],
        conversation_id=row["conversation_id"],
        text=row["text"],
        reasoning=row["reasoning"],
    )


def _epoch(row: sqlite3.Row) -> EpochRecord:
    reasons: list[EpochReason] = _load(row["reasons"])
    return EpochRecord(
        agent_id=row["agent_id"],
        epoch=row["epoch"],
        created_at=row["created_at"],
        reasons=tuple(reasons),
        agent_version=row["agent_version"],
        previous_version=row["previous_version"],
        instructions_sha256=row["instructions_sha256"],
        fingerprint=row["fingerprint"],
        parts=_load(row["parts"]),
        base=row["base"],
        state=_load(row["state"]),
        summary=row["summary"],
        summary_model=row["summary_model"],
        summary_error=row["summary_error"],
        review=_load(row["review"]),
        replays_off=bool(row["replays_off"]),
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _turn(
    row: sqlite3.Row,
    *,
    with_messages: bool = False,
    calls: Sequence[ToolCallRecord] = (),
    compactions: Sequence[CompactionRecord] = (),
) -> TurnRecord:
    return TurnRecord(
        id=row["id"],
        agent_id=row["agent_id"],
        agent_version=row["agent_version"],
        invocation_id=row["invocation_id"],
        source=row["source"],
        source_key=row["source_key"],
        conversation_id=row["conversation_id"],
        dry_run=bool(row["dry_run"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        stop_reason=row["stop_reason"],
        error=row["error"],
        input=_load(row["input"]),
        instructions_sha256=row["instructions_sha256"],
        prompt=row["prompt"],
        result=_load(row["result"]),
        usage=TurnUsage(
            requests=row["requests"],
            tool_calls=row["tool_calls"],
            input_tokens=row["input_tokens"],
            cache_read_tokens=row["cache_read_tokens"],
            cache_write_tokens=row["cache_write_tokens"],
            output_tokens=row["output_tokens"],
        ),
        epoch=row["epoch"],
        history_seq=row["history_seq"],
        messages=_load(row["messages"]) if with_messages else None,
        tool_call_records=tuple(calls),
        compactions=tuple(compactions),
    )


def _tool_call(row: sqlite3.Row) -> ToolCallRecord:
    return ToolCallRecord(
        seq=row["seq"],
        created_at=row["created_at"],
        tool_call_id=row["tool_call_id"],
        tool=row["tool"],
        arguments=_load(row["arguments"]),
        ok=bool(row["ok"]),
        error_code=row["error_code"],
        result=_load(row["result"]),
        result_chars=row["result_chars"],
        cut=bool(row["cut"]),
        audit_id=row["audit_id"],
    )


def _compaction(row: sqlite3.Row) -> CompactionRecord:
    return CompactionRecord(
        id=row["id"],
        turn_id=row["turn_id"],
        created_at=row["created_at"],
        kind=row["kind"],
        detail=_load(row["detail"]),
        summary=row["summary"],
    )
