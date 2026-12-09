"""The conversation history of code agents in the tree (design-code-first
11.3, TASK-66.18).

The harness ``FileStepStore`` keeps the history of each code agent in the
brain folder of its tree, at ``.hagent/history/`` (``repos/brain.py``).
``ConversationSearch`` reads the same store through
``SnapshotHistorySource``. Each turn is one run:

- ``<run ID>/run.json``: the run record, with the turn ID and the event
  cursor in its metadata.
- ``<run ID>/events.jsonl``: the step events.
- ``<run ID>/tool_effects.jsonl``: the tool effect ledger.
- ``<run ID>/step-log.jsonl`` and ``<run ID>/step-log-index.jsonl``: the
  step log of the run (TASK-200, ``code/step_log.py``). Each save of a
  snapshot appends one record with only the messages that changed since
  the last save. A reset or a compaction writes a new base. The index
  holds the state of each record, so a check of a run reads no message.
  The compaction summaries are in the records.
- ``<run ID>/snapshots/<seq>.json`` and ``<run ID>/snapshot-keys.jsonl``:
  the snapshot files of a run of an older version. The store still reads
  them (``max_snapshots_per_run=1``) when the run has no step log record.

The store has no media store, so a large part stays in the log JSON.

**Redaction** (TASK-176): git keeps these files, and they hold tool results
and model messages. The store replaces each secret value
(``code/redaction.py``) before it writes: in the messages of a snapshot,
in the error and the metadata of an event, in the summary of a tool effect
and in the metadata of a run record. A turn then continues from the
redacted history. The step log replaces them in each message line; a
change of the secret values makes the next record a base.

A **log race** (TASK-207): the harness ``FileStepStore`` checks the key of
an event in ``events.jsonl`` under a lock, but it writes the line after it
releases the lock. A background tool (``BackgroundTools``) writes its
events from another thread while the turn writes its own. So a check can
read a line that another thread did not finish, and it fails with a JSON
error. The same race exists for ``tool_effects.jsonl``, which the store
reads back for each finished call. The harness has no option for it.
``LockedFileStepStore`` holds one lock of the run for each check, write
and read of these logs, and for each snapshot save.

**Loop time** (TASK-220): the harness store dumps the messages of a
snapshot on the event loop before each save, and validates them on the
loop after each read. With a history of some MB, each of these calls held
the loop for 100 ms or more. ``LockedFileStepStore`` does the dump and the
validation in a worker thread, one message at a time
(``code/message_pieces.py``), so that the loop gets the GIL between two
messages. The files and the messages stay the same.
``ConversationSearch`` ranks all kept runs with BM25 in one call of some
100 ms; ``ThreadedConversationSearch`` runs each search in a worker
thread on its own event loop, as the transcript reader does.
The tree keeps the newest ``MAX_TREE_RUNS`` runs, and fewer when the brain
folder is above ``TARGET_TOTAL_BYTES`` (``brain.prune_plan``). git keeps
the older ones.

Terms:

- **Legacy store**: the harness ``SqliteStepStore`` on the app database
  file. Earlier versions kept the history there. ``migrate`` copies the
  conversation of one agent from it into the tree once.
- **Conversation start** (TASK-88): the operator can start a new
  conversation. The app records the repository event ``conversation_new``
  with the newest turn ID at that time (``after_turn``). The next turn
  continues from no run at or before that turn. The runs stay in the
  store, in git and in ``ConversationSearch``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import shutil
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import durable_operation
from pydantic_ai.exceptions import ContentFilterError, ModelAPIError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,  # pyright: ignore[reportDeprecated] - in stored histories
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.tools import RunContext
from pydantic_ai_harness._history import STORED_HISTORY_CONTEXT
from pydantic_ai_harness.conversation_search import ConversationSearch
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    FileStepStore,
    RunRecord,
    SnapshotState,
    SqliteStepStore,
    StepEvent,
    StepStore,
    ToolEffectRecord,
)

from hagent_app.code import step_log
from hagent_app.code.message_pieces import (
    dump_message_bytes,
    load_messages,
    load_object,
)
from hagent_app.code.redaction import SecretRedactor
from hagent_app.common.threads import run_to_end
from hagent_app.providers.errors import ProviderError

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The most snapshot files that the store keeps for one run of an older
# version (one turn): the newest complete one, which the next turn
# continues from. A run with a step log keeps all its records in the log
# (TASK-200). git keeps the older states of the tree.
MAX_SNAPSHOTS_PER_RUN = 1
# The repository event of a migration (``code_repo_events``). It is the
# durable marker: an agent with this event never migrates again.
MIGRATED = "history_migrated"
# The tables of the legacy store. The migration reads only a database that
# has them, so it never makes them.
LEGACY_TABLES = ("runs", "events", "snapshots")
# The repository event of a new conversation (TASK-88).
NEW_CONVERSATION = "conversation_new"
# The start of the error of a turn that a provider content refusal failed.
REFUSAL_PREFIX = "refusal: "
# The texts of a provider refusal in an error that is not a
# ``ContentFilterError``, in lower case. OpenAI blocks a request with an
# HTTP 400 and the text "This request was blocked by our safety systems".
REFUSAL_TEXTS = ("safety system", "content_filter", "content management policy")
# The count of refusals in a row that shows the operator the hint.
REFUSAL_HINT_TURNS = 2


# The count of run locks of ``LockedFileStepStore``. A run maps to one lock
# by its folder, so the locks take a fixed amount of memory. Two runs on
# the same lock only wait for each other.
RUN_LOCKS = 64
_RUN_LOCKS = tuple(threading.Lock() for _ in range(RUN_LOCKS))
# The count of runs of which a store keeps the step log state in memory
# (``step_log.LogState``). A run that is not in memory writes a base at its
# next save. One store writes one run at a time; the transcript and the
# search stores only read.
LOG_STATE_RUNS = 8


def _run_lock(run_dir: Path) -> threading.Lock:
    """The lock of the run folder ``run_dir``. Each store instance on the
    same folder gets the same lock (the transcript opens its own store)."""
    return _RUN_LOCKS[hash(run_dir.absolute()) % RUN_LOCKS]


class LockedFileStepStore(FileStepStore):
    """The harness ``FileStepStore`` with one lock of the run for each
    check, write and read of its JSON Lines logs and for each snapshot save
    (module docstring, "log race"). A reader then never sees a line that
    another thread did not finish.

    The store replaces each secret value of ``secrets`` before it writes
    (module docstring, "redaction"): in the metadata of a run record, in
    the error and the metadata of an event, in the summary of a tool
    effect and in the messages of a snapshot."""

    def __init__(
        self,
        directory: str | Path,
        *,
        secrets: Callable[[], Iterable[str]] = tuple,
        **options: Any,
    ) -> None:
        super().__init__(directory, **options)
        self._redactor = SecretRedactor(secrets)
        self._log_states: OrderedDict[str, step_log.LogState] = OrderedDict()
        self._log_guard = threading.Lock()

    def _lock(self, run_id: str) -> threading.Lock:
        return _run_lock(self._run_dir(run_id))

    def _sync_register_run(self, record: RunRecord) -> None:
        record = replace(record, metadata=self._redactor.value(record.metadata))
        super()._sync_register_run(record)

    def _sync_append_event(self, event: StepEvent) -> None:
        redact = self._redactor.value
        event = replace(
            event, error=redact(event.error), metadata=redact(event.metadata)
        )
        with self._lock(event.run_id):
            super()._sync_append_event(event)

    def _sync_list_events(self, run_id: str) -> list[StepEvent]:
        with self._lock(run_id):
            return super()._sync_list_events(run_id)

    def _sync_save_snapshot(
        self, snapshot: ContinuableSnapshot, messages_json: object
    ) -> None:
        messages_json = self._redactor.value(messages_json)
        with self._lock(snapshot.run_id):
            super()._sync_save_snapshot(snapshot, messages_json)

    def _sync_record_tool_effect(self, record: ToolEffectRecord) -> None:
        summary = self._redactor.value(record.effect_summary)
        record = replace(record, effect_summary=summary)
        with self._lock(record.run_id):
            super()._sync_record_tool_effect(record)

    def _sync_get_tool_effect(
        self, run_id: str, tool_call_id: str
    ) -> ToolEffectRecord | None:
        with self._lock(run_id):
            return super()._sync_get_tool_effect(run_id, tool_call_id)

    def _sync_list_unresolved_tool_effects(self, run_id: str) -> list[ToolEffectRecord]:
        with self._lock(run_id):
            return super()._sync_list_unresolved_tool_effects(run_id)

    # The snapshot dump and validation in pieces (module docstring, "loop
    # time"). A store with a media store keeps the harness path: the media
    # functions of the harness are async. Each thread call is
    # ``run_to_end``: a cancel waits until the thread ends. So a cancelled
    # save has written its file before the caller sees the cancel, and the
    # saves keep their order.

    async def save_snapshot(self, snapshot: ContinuableSnapshot) -> None:
        """Save ``snapshot`` as one record of the step log of its run
        (``code/step_log.py``, TASK-200). The caller gives its own copy of
        the messages (the step persistence capability gives a deep copy),
        so the worker thread reads messages that nothing changes."""
        if self._media_store is not None:
            await super().save_snapshot(snapshot)
            return
        await run_to_end(self._dump_and_save, snapshot)

    def _dump_and_save(self, snapshot: ContinuableSnapshot) -> None:
        self._write_log(snapshot, dump_message_bytes(snapshot.messages))

    def _log_state(self, run_dir: Path) -> step_log.LogState:
        """The writer state of the run folder ``run_dir``: from memory when
        the files did not change since the last save, else from the index,
        with no message hashes (the next save writes a base). The caller
        holds the run lock."""
        key = str(run_dir)
        with self._log_guard:
            state = self._log_states.get(key)
        sizes = []
        for name in (step_log.LOG_FILE, step_log.INDEX_FILE):
            try:
                sizes.append((run_dir / name).stat().st_size)
            except FileNotFoundError:
                sizes.append(0)
        if state is not None and [state.log_end, state.index_end] == sizes:
            return state
        index = step_log.read_index(run_dir)
        return step_log.LogState(
            hashes=[],
            sizes=[],
            forms=(),
            seq=index.entries[-1].seq if index.entries else -1,
            log_end=index.log_end,
            index_end=index.index_end,
            keys={e.key for e in index.entries if e.key is not None},
        )

    def _keep_log_state(self, run_dir: Path, state: step_log.LogState) -> None:
        key = str(run_dir)
        with self._log_guard:
            self._log_states[key] = state
            self._log_states.move_to_end(key)
            while len(self._log_states) > LOG_STATE_RUNS:
                self._log_states.popitem(last=False)

    def _line(self, dump: bytes) -> str:
        """The log line of the message dump ``dump``: its JSON data with
        each secret value replaced, as the harness store writes a message
        of a snapshot."""
        return json.dumps(self._redactor.value(json.loads(dump)))

    def _write_log(self, snapshot: ContinuableSnapshot, dumps: Sequence[bytes]) -> None:
        """Append the record of ``snapshot`` to the step log of its run. The
        record keeps the messages of the last record that have the same
        dump, and holds the messages after them. A save with a key that
        the log already holds writes nothing."""
        run_dir = self._run_dir(snapshot.run_id)
        hashes = [step_log.message_hash(d) for d in dumps]
        forms = self._redactor.forms()
        with self._lock(snapshot.run_id):
            state = self._log_state(run_dir)
            key = snapshot.idempotency_key
            if key is not None and key in state.keys:
                return
            keep = (
                step_log.common_prefix(state.hashes, hashes)
                if state.forms == forms
                else 0
            )
            lines = [self._line(d) for d in dumps[keep:]]
            sizes = state.sizes[:keep] + [len(line.encode()) + 1 for line in lines]
            seq = state.seq + 1
            header = {
                "seq": seq,
                "keep": keep,
                "count": len(lines),
                "run_id": snapshot.run_id,
                "step_index": snapshot.step_index,
                "conversation_id": snapshot.conversation_id,
                "parent_run_id": snapshot.parent_run_id,
                "agent_name": snapshot.agent_name,
                "timestamp": snapshot.timestamp.isoformat(),
                "state": snapshot.state,
                "idempotency_key": key,
            }
            record = step_log.record_bytes(header, lines)
            grown = state.log_end + len(record)
            if (
                keep
                and grown > step_log.REWRITE_MIN_BYTES
                and grown > step_log.REWRITE_FACTOR * sum(sizes)
            ):
                keep = 0
                lines = [self._line(d) for d in dumps]
                header.update(keep=0, count=len(lines))
                record = step_log.record_bytes(header, lines)
                entry = self._entry(header, 0, len(record))
                step_log.rewrite(run_dir, record, entry)
                log_end, index_end = len(record), len(entry.line().encode())
            else:
                entry = self._entry(header, state.log_end, len(record))
                step_log.append(
                    run_dir, (state.log_end, state.index_end), record, entry
                )
                log_end = state.log_end + len(record)
                index_end = state.index_end + len(entry.line().encode())
            keys = state.keys | ({key} if key is not None else set())
            self._keep_log_state(
                run_dir,
                step_log.LogState(
                    hashes=hashes,
                    sizes=sizes,
                    forms=forms,
                    seq=seq,
                    log_end=log_end,
                    index_end=index_end,
                    keys=keys,
                ),
            )

    @staticmethod
    def _entry(header: dict[str, Any], offset: int, length: int) -> step_log.Entry:
        return step_log.Entry(
            seq=header["seq"],
            offset=offset,
            length=length,
            keep=header["keep"],
            count=header["count"],
            state=header["state"],
            step_index=header["step_index"],
            key=header["idempotency_key"],
        )

    def _read_log(
        self, run_id: str, *, include_interrupted: bool, kept: bool
    ) -> list[tuple[dict[str, Any], list[str]]] | None:
        """The header and the message lines of the newest record of the step
        log of ``run_id`` (with ``kept``: of each record that the harness
        store would keep, in write order). ``None`` when the run has no
        such record: the caller then reads the snapshot files of an older
        version. A record that the store cannot read is skipped and
        logged."""
        run_dir = self._run_dir(run_id)
        with self._lock(run_id):
            index = step_log.read_index(run_dir)
            if kept:
                entries = [
                    e
                    for e in index.kept()
                    if include_interrupted or e.state == "complete"
                ]
            else:
                newest = index.newest(include_interrupted=include_interrupted)
                entries = [] if newest is None else [newest]
            if not entries:
                return None
            found: list[tuple[dict[str, Any], list[str]]] = []
            for entry in entries:
                try:
                    found.append(step_log.read_record(run_dir, index, entry))
                except OSError, ValueError, UnicodeDecodeError:
                    _LOG.warning(
                        "Skipping unreadable step log record %d for run %s",
                        entry.seq,
                        run_id,
                        exc_info=True,
                    )
            return found

    async def latest_snapshot(
        self, *, run_id: str, include_interrupted: bool = False
    ) -> ContinuableSnapshot | None:
        """The newest snapshot of ``run_id``, as the harness reads it."""
        if self._media_store is not None:
            return await super().latest_snapshot(
                run_id=run_id, include_interrupted=include_interrupted
            )
        return await run_to_end(self._read_latest, run_id, include_interrupted)

    def _read_latest(
        self, run_id: str, include_interrupted: bool
    ) -> ContinuableSnapshot | None:
        logged = self._read_log(
            run_id, include_interrupted=include_interrupted, kept=False
        )
        if logged:
            [(header, lines)] = logged
            return _snapshot_of(run_id, header, [load_line(t) for t in lines])
        if logged is not None:
            # The newest record is unreadable: no older format to read.
            return None
        loaded = self._sync_load_latest_snapshot(run_id, include_interrupted)
        if loaded is None:
            return None
        data, messages = loaded
        return _snapshot_of(run_id, data, messages)

    async def list_snapshots(
        self, *, run_id: str, include_interrupted: bool = False
    ) -> list[ContinuableSnapshot]:
        """The kept snapshots of ``run_id`` in write order, as the harness
        reads them (``ConversationSearch``). A snapshot that the store
        cannot parse is skipped and logged."""
        if self._media_store is not None:
            return await super().list_snapshots(
                run_id=run_id, include_interrupted=include_interrupted
            )
        return await run_to_end(self._read_list, run_id, include_interrupted)

    def _read_list(
        self, run_id: str, include_interrupted: bool
    ) -> list[ContinuableSnapshot]:
        found: list[ContinuableSnapshot] = []
        logged = self._read_log(
            run_id, include_interrupted=include_interrupted, kept=True
        )
        if logged is not None:
            for header, lines in logged:
                try:
                    found.append(
                        _snapshot_of(run_id, header, [load_line(t) for t in lines])
                    )
                except Exception:
                    _LOG.warning(
                        "Skipping unparsable snapshot for run %s", run_id, exc_info=True
                    )
            return found
        for text in self._sync_read_snapshot_texts(run_id):
            try:
                data = load_object(text)
                if (
                    _state_of(data.get("state")) == "interrupted"
                    and not include_interrupted
                ):
                    continue
                found.append(_snapshot_of(run_id, data, data["messages"]))
            except Exception:
                _LOG.warning(
                    "Skipping unparsable snapshot for run %s", run_id, exc_info=True
                )
        return found

    async def complete_snapshot_saved(self, run_id: str) -> bool:
        """True when the run ``run_id`` holds a complete snapshot file
        (TASK-207). The check reads the file names and the ``state`` of
        each file, not the messages: ``latest_snapshot`` parses and
        validates each message of a file of some MB."""
        return await asyncio.to_thread(self._sync_complete_saved, run_id)

    def _sync_complete_saved(self, run_id: str) -> bool:
        run_dir = self._run_dir(run_id)
        with self._lock(run_id):
            index = step_log.read_index(run_dir)
        if index.newest(include_interrupted=False) is not None:
            return True
        folder = run_dir / "snapshots"
        if not folder.is_dir():
            return False
        for path in folder.glob("*.json"):
            if not path.stem.isdigit():
                continue
            try:
                if _snapshot_state(path) == "complete":
                    return True
            except OSError, ValueError:
                continue
        return False


class ThreadedConversationSearch(ConversationSearch[None]):
    """``ConversationSearch`` that runs each search in a worker thread on its
    own event loop (module docstring, "loop time"). The search reads the
    store and the run context only, so the answer stays the same. The
    override keeps the durable operation name of the harness."""

    @durable_operation("search")
    async def _search(
        self, ctx: RunContext[None], query: str, run_id: str | None
    ) -> str:
        # The undecorated method of the harness: the decorator above already
        # dispatched this call, so the worker thread must not dispatch again.
        search = inspect.unwrap(ConversationSearch._search)
        return await asyncio.to_thread(
            lambda: asyncio.run(search(self, ctx, query, run_id))
        )


def _state_of(value: object) -> SnapshotState:
    """The ``state`` of snapshot data, as the harness reads it: no value is
    ``complete``."""
    if value is None or value == "complete":
        return "complete"
    if value == "interrupted":
        return "interrupted"
    msg = f"unknown snapshot state: {value!r}"
    raise ValueError(msg)


def _optional_text(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    msg = f"expected str|None, got {type(value).__name__}"
    raise ValueError(msg)


def load_line(text: str) -> object:
    """The JSON data of one message line of the step log."""
    return json.loads(text)


def _snapshot_of(
    run_id: str, data: dict[str, Any], messages: object
) -> ContinuableSnapshot:
    """The snapshot of the file data ``data`` with the message data
    ``messages``, as the harness file store builds it."""
    validated = load_messages(messages, STORED_HISTORY_CONTEXT)
    timestamp = data["timestamp"]
    step = data["step_index"]
    if not (isinstance(timestamp, str) and isinstance(step, int)):
        msg = "snapshot has wrong types"
        raise ValueError(msg)  # noqa: TRY004 - the error of the harness
    return ContinuableSnapshot(
        run_id=run_id,
        step_index=step,
        messages=validated,
        conversation_id=_optional_text(data.get("conversation_id")),
        parent_run_id=_optional_text(data.get("parent_run_id")),
        agent_name=_optional_text(data.get("agent_name")),
        timestamp=datetime.fromisoformat(timestamp),
        state=_state_of(data.get("state")),
        idempotency_key=_optional_text(data.get("idempotency_key")),
    )


# The start of a snapshot file that holds its ``state``: the harness writes
# the state before the messages.
_STATE_HEAD_BYTES = 4096
_STATE = re.compile(rb'"state": "([a-z_]+)"')


def _snapshot_state(path: Path) -> str:
    """The ``state`` of the snapshot file ``path``. It reads only the start
    of the file. If the start does not hold the state before the messages,
    it parses the whole file. A file with no state is complete, as in the
    harness."""
    with path.open("rb") as file:
        head = file.read(_STATE_HEAD_BYTES)
    cut = head.find(b'"messages"')
    found = _STATE.search(head[:cut]) if cut >= 0 else None
    if found is not None:
        return found.group(1).decode()
    data = json.loads(path.read_bytes())
    state = data.get("state") if isinstance(data, dict) else None
    return "complete" if state is None else str(state)


def history_store(
    root: Path, secrets: Callable[[], Iterable[str]] = tuple
) -> LockedFileStepStore:
    """The step store of one agent: ``LockedFileStepStore`` on the history
    folder ``root`` of its tree. It replaces each value of ``secrets``
    before it writes. A store that only reads needs no ``secrets``."""
    return LockedFileStepStore(
        root,
        secrets=secrets,
        media_store=None,
        max_snapshots_per_run=MAX_SNAPSHOTS_PER_RUN,
    )


# The repository event of a turn that ended ok but saved no complete
# snapshot (TASK-207). The next turn then continues from an older run.
SNAPSHOT_MISSING = "snapshot_missing"


def _message_text(index: int, message: ModelMessage) -> str:
    parts = ", ".join(type(p).__name__ for p in message.parts)
    return (
        f"message {index} ({type(message).__name__}, run {message.run_id}, "
        f"parts: {parts})"
    )


def pairing_break(messages: Sequence[ModelMessage]) -> str | None:
    """The first point where ``messages`` breaks the tool pairing, as text,
    or ``None``. The rules are those of the harness ``is_provider_valid``:
    the harness saves a complete snapshot only of a history that keeps
    them. Each tool call needs a later return, each return answers an open
    call, and no response repeats an open call ID. Pydantic AI repairs a
    broken pairing before each request, so the model never sees it."""
    open_calls: dict[str, tuple[int, str]] = {}
    for index, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            ids = [p.tool_call_id for p in message.parts if isinstance(p, ToolCallPart)]
            for call_id in ids:
                if call_id in open_calls or ids.count(call_id) > 1:
                    return (
                        f"{_message_text(index, message)} repeats the open tool "
                        f"call ID {call_id}"
                    )
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    open_calls[part.tool_call_id] = (index, part.tool_name)
            continue
        for item in message.parts:
            if isinstance(item, ToolReturnPart) or (
                isinstance(item, RetryPromptPart) and item.tool_name is not None
            ):
                call_id, name = item.tool_call_id, item.tool_name
            else:
                continue
            if call_id not in open_calls:
                return (
                    f"{_message_text(index, message)} returns the tool call "
                    f"{call_id} ({name}) with no open call"
                )
            del open_calls[call_id]
    if open_calls:
        call_id, (index, name) = next(iter(open_calls.items()))
        return (
            f"{_message_text(index, messages[index])} has the tool call "
            f"{call_id} ({name}) with no return"
        )
    return None


def conversation_id(agent_id: str) -> str:
    """The conversation of one agent in the step store."""
    return f"code:{agent_id}"


def has_legacy_tables(conn: sqlite3.Connection) -> bool:
    """True if the app database holds the tables of the legacy store."""
    marks = ", ".join("?" for _ in LEGACY_TABLES)
    row = conn.execute(
        "SELECT count(*) FROM sqlite_master "  # noqa: S608 - fixed marks
        f"WHERE type = 'table' AND name IN ({marks})",
        LEGACY_TABLES,
    ).fetchone()
    return int(row[0]) == len(LEGACY_TABLES)


def migrated(conn: sqlite3.Connection, agent_id: str) -> bool:
    """True if the history of ``agent_id`` already migrated."""
    row = conn.execute(
        "SELECT 1 FROM code_repo_events WHERE agent_id = ? AND kind = ? LIMIT 1",
        (agent_id, MIGRATED),
    ).fetchone()
    return row is not None


def mark_migrated(conn: sqlite3.Connection, agent_id: str, runs: int) -> None:
    """Record the migration of ``agent_id`` with the count of copied runs."""
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            agent_id,
            MIGRATED,
            ".hagent/history",
            json.dumps({"runs": runs}),
            datetime.now(UTC).isoformat(),
        ),
    )


async def copy_runs(
    agent_id: str, legacy: StepStore, target: FileStepStore, root: Path
) -> int:
    """Copy each run of the conversation of ``agent_id`` from ``legacy``
    into ``target`` (the store on ``root``). Return the count of copied runs.

    For each run, it copies the step events and the newest complete
    snapshot, and then the run record. The store lists a run only with its
    record, so a run that a failure cut is not in the history. A run that
    ``target`` already lists stays. A run folder with no record is removed
    first, so a second try writes no event twice.

    It does not copy the tool effect ledger (``tool_effects``). A completed
    run does not need it. A legacy run that a crash stopped cannot replay
    its tool effects after the migration: its next turn continues from the
    newest complete snapshot instead.
    """
    count = 0
    runs = await legacy.list_runs(conversation_id=conversation_id(agent_id))
    for record in runs:
        if await target.get_run(run_id=record.run_id) is not None:
            continue
        folder = root / record.run_id
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)
        for event in await legacy.list_events(run_id=record.run_id):
            await target.append_event(event)
        snapshot = await legacy.latest_snapshot(run_id=record.run_id)
        if snapshot is not None:
            await target.save_snapshot(snapshot)
        await target.register_run(record)
        count += 1
    return count


async def migrate(
    db: Database,
    agent_id: str,
    *,
    legacy: StepStore | None,
    target: FileStepStore,
    root: Path,
) -> int | None:
    """Migrate the legacy conversation of ``agent_id`` into the tree once.

    Return the count of copied runs, or ``None`` when the agent already
    migrated. ``legacy`` is ``None`` when the app database has no legacy
    tables: the migration then only records the marker. A failure raises,
    and records no marker, so the next try runs again.
    """
    if await db.run(lambda c: migrated(c, agent_id)):
        return None
    count = 0 if legacy is None else await copy_runs(agent_id, legacy, target, root)
    await db.run(lambda c: mark_migrated(c, agent_id, count))
    if count:
        _LOG.info(
            "code agent %s: moved %d turns of the conversation history into the tree",
            agent_id,
            count,
        )
    return count


def conversation_start(conn: sqlite3.Connection, agent_id: str) -> int | None:
    """The ``after_turn`` of the newest ``conversation_new`` event of
    ``agent_id``, or ``None``. A turn with a higher ID belongs to the
    current conversation."""
    row = conn.execute(
        "SELECT detail FROM code_repo_events WHERE agent_id = ? AND kind = ? "
        "ORDER BY id DESC LIMIT 1",
        (agent_id, NEW_CONVERSATION),
    ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0]).get("after_turn")
    except ValueError, AttributeError:
        return None
    return value if isinstance(value, int) else None


def start_conversation(conn: sqlite3.Connection, agent_id: str, at: str) -> int:
    """Record a new conversation of ``agent_id`` after its newest turn.
    Return that turn ID (0 with no turn)."""
    row = conn.execute(
        "SELECT coalesce(max(id), 0) FROM code_turns WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    after = int(row[0])
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            agent_id,
            NEW_CONVERSATION,
            ".hagent/history",
            json.dumps({"after_turn": after}),
            at,
        ),
    )
    return after


def refusal_hint(conn: sqlite3.Connection, agent_id: str) -> bool:
    """True when the ``REFUSAL_HINT_TURNS`` newest ended turns of the current
    conversation of ``agent_id`` failed with a provider content refusal."""
    start = conversation_start(conn, agent_id) or 0
    rows = conn.execute(
        "SELECT status, error FROM code_turns WHERE agent_id = ? AND id > ? "
        "AND status != 'running' ORDER BY id DESC LIMIT ?",
        (agent_id, start, REFUSAL_HINT_TURNS),
    ).fetchall()
    return len(rows) == REFUSAL_HINT_TURNS and all(
        status == "failed" and (error or "").startswith(REFUSAL_PREFIX)
        for status, error in rows
    )


def is_refusal(err: BaseException) -> bool:
    """True if ``err`` is a content refusal of the provider: a
    ``ContentFilterError``, or a provider error with a refusal text. The
    same request then fails again."""
    if isinstance(err, ContentFilterError):
        return True
    if not isinstance(err, ModelAPIError | ProviderError):
        return False
    text = str(err).lower()
    return any(t in text for t in REFUSAL_TEXTS)


def legacy_store(path: Path | str) -> SqliteStepStore:
    """The legacy store on the app database file ``path``. Open it only when
    ``has_legacy_tables`` is true: the store makes its tables when it
    opens."""
    return SqliteStepStore(database=path)


__all__ = [
    "MAX_SNAPSHOTS_PER_RUN",
    "MIGRATED",
    "NEW_CONVERSATION",
    "REFUSAL_PREFIX",
    "conversation_id",
    "conversation_start",
    "copy_runs",
    "has_legacy_tables",
    "history_store",
    "is_refusal",
    "legacy_store",
    "mark_migrated",
    "migrate",
    "migrated",
    "refusal_hint",
    "start_conversation",
]
