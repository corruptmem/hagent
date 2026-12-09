"""The step log of a run (TASK-200, ``code/step_log.py``).

AC1: each step appends only its new messages, a reset or a compaction
writes a new base, and a read rebuilds the exact message list. AC2: a
crash during a save leaves the run readable from the log on disk. AC5: a
run of an older version (snapshot files) still loads.
"""

from __future__ import annotations

import itertools
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hagent_app.code import step_log
from hagent_app.code.history import LockedFileStepStore, history_store
from hagent_app.code.redaction import REDACTED
from hagent_app.code.transcript import snapshot_mark
from hagent_app.repos import brain
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai_harness.step_persistence import ContinuableSnapshot, FileStepStore

RUN = "run-1"
SECRET = "s3cr3t-value-0123456789"


def _step(step: int, text: str = "x") -> list[ModelMessage]:
    """One step: a response with thinking (with a signature), text and two
    tool calls, then the request with their returns."""
    calls = [
        ToolCallPart(
            tool_name="read_file",
            args={"path": f"f{step}_{k}.py", "limit": 20},
            tool_call_id=f"c{step}_{k}",
        )
        for k in range(2)
    ]
    return [
        ModelResponse(
            parts=[
                ThinkingPart(content=f"think {step}", signature=f"sig-{step}"),
                TextPart(content=f"text {step}"),
                *calls,
            ],
            model_name="model",
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="read_file",
                    content=f"{text} {step} {c.tool_call_id}",
                    tool_call_id=c.tool_call_id,
                )
                for c in calls
            ],
            instructions="rules",
        ),
    ]


def _start() -> list[ModelMessage]:
    return [ModelRequest(parts=[UserPromptPart(content="wake")], instructions="rules")]


def _snap(
    messages: list[ModelMessage],
    step: int,
    *,
    state: str = "complete",
    run: str = RUN,
    key: str | None = None,
) -> ContinuableSnapshot:
    return ContinuableSnapshot(
        run_id=run,
        step_index=step,
        messages=list(messages),
        conversation_id="code:a",
        parent_run_id=None,
        agent_name="agent",
        timestamp=datetime(2026, 12, 9, 10, 0, step % 60, tzinfo=UTC),
        state=state,  # type: ignore[arg-type]
        idempotency_key=key if key is not None else f"{step}:{step}:{state}",
    )


def _bytes(messages: list[ModelMessage]) -> bytes:
    return ModelMessagesTypeAdapter.dump_json(messages)


def _entries(root: Path, run: str = RUN) -> list[step_log.Entry]:
    return step_log.read_index(root / run).entries


async def _latest(store: LockedFileStepStore, **kwargs: bool) -> ContinuableSnapshot:
    found = await store.latest_snapshot(run_id=RUN, **kwargs)
    assert found is not None
    return found


async def test_each_step_appends_only_its_new_messages(tmp_path: Path) -> None:
    """AC1: the first save is a base; each later step keeps the messages
    before it and holds only its new ones. Each read gives the same bytes
    as the saved list, with thinking signatures and tool pairs."""
    store = history_store(tmp_path)
    messages = _start()
    sizes: list[int] = []
    for step in range(1, 6):
        messages += _step(step)
        await store.save_snapshot(_snap(messages, step))
        found = await _latest(store)
        assert _bytes(found.messages) == _bytes(messages)
        assert found.step_index == step
        sizes.append((tmp_path / RUN / step_log.LOG_FILE).stat().st_size)
    entries = _entries(tmp_path)
    assert [(e.keep, e.count) for e in entries] == [
        (0, 3),
        (3, 2),
        (5, 2),
        (7, 2),
        (9, 2),
    ]
    # Each step adds about one step of bytes, not the whole history.
    growth = [b - a for a, b in itertools.pairwise(sizes)]
    assert max(growth) < sizes[0]
    assert not (tmp_path / RUN / "snapshots").exists()


async def test_a_reset_and_an_edit_write_the_right_records(tmp_path: Path) -> None:
    """AC1: a change of an older message (``prune_tool_result``, a refusal
    removal) keeps only the messages before it. A reset or a compaction
    changes the first message: the record is a new base. Each read gives
    the exact list."""
    store = history_store(tmp_path)
    messages = _start() + _step(1) + _step(2) + _step(3)
    await store.save_snapshot(_snap(messages, 1))
    edited = list(messages)
    edited[2] = _step(1, "pruned")[1]
    await store.save_snapshot(_snap(edited, 2))
    assert _bytes((await _latest(store)).messages) == _bytes(edited)
    reset = [
        ModelRequest(parts=[SystemPromptPart(content="The history was cleared.")]),
        *edited[-2:],
    ]
    await store.save_snapshot(_snap(reset, 3))
    assert _bytes((await _latest(store)).messages) == _bytes(reset)
    reset += _step(4)
    await store.save_snapshot(_snap(reset, 4))
    assert _bytes((await _latest(store)).messages) == _bytes(reset)
    entries = _entries(tmp_path)
    assert [(e.keep, e.count) for e in entries] == [(0, 7), (2, 5), (0, 3), (3, 2)]


async def test_the_newest_complete_record_is_the_default_read(
    tmp_path: Path,
) -> None:
    """An interrupted record after a complete one: the default read gives
    the complete one, the read with interrupted records gives the newest,
    and the list gives both (as the harness store keeps them)."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    open_call = ModelResponse(
        parts=[ToolCallPart(tool_name="t", args={}, tool_call_id="open")]
    )
    await store.save_snapshot(_snap([*messages, open_call], 2, state="interrupted"))
    assert _bytes((await _latest(store)).messages) == _bytes(messages)
    newest = await _latest(store, include_interrupted=True)
    assert newest.state == "interrupted"
    assert len(newest.messages) == len(messages) + 1
    assert [s.step_index for s in await store.list_snapshots(run_id=RUN)] == [1]
    both = await store.list_snapshots(run_id=RUN, include_interrupted=True)
    assert [s.step_index for s in both] == [1, 2]
    assert await store.complete_snapshot_saved(RUN)
    assert not await store.complete_snapshot_saved("run-none")


async def test_a_second_save_with_the_same_key_writes_nothing(tmp_path: Path) -> None:
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1, key="0:1:complete"))
    size = (tmp_path / RUN / step_log.LOG_FILE).stat().st_size
    await store.save_snapshot(_snap([*messages, *_step(2)], 2, key="0:1:complete"))
    assert (tmp_path / RUN / step_log.LOG_FILE).stat().st_size == size
    # A new store (a restart) reads the keys from the index.
    again = history_store(tmp_path)
    await again.save_snapshot(_snap([*messages, *_step(2)], 2, key="0:1:complete"))
    assert (tmp_path / RUN / step_log.LOG_FILE).stat().st_size == size


@pytest.mark.parametrize("cut", ["log", "index", "both"])
async def test_a_crash_during_a_save_loses_only_that_save(
    tmp_path: Path, cut: str
) -> None:
    """AC2: a save that a crash cut (part of the record in the log, part of
    its index line, or both) does not count. The run continues from the
    record before it, with no git. A new store (the restart) cuts the
    files back and writes a base."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    await store.save_snapshot(_snap([*messages, *_step(2)], 2))
    log, index = (
        tmp_path / RUN / step_log.LOG_FILE,
        tmp_path / RUN / step_log.INDEX_FILE,
    )
    entries = _entries(tmp_path)
    if cut in ("log", "both"):
        os.truncate(log, entries[-1].end - 10)
    if cut in ("index", "both"):
        os.truncate(index, index.stat().st_size - 5)
    restarted = history_store(tmp_path)
    found = await restarted.latest_snapshot(run_id=RUN)
    assert found is not None and _bytes(found.messages) == _bytes(messages)
    after = [*messages, *_step(3)]
    await restarted.save_snapshot(_snap(after, 3))
    assert _bytes((await _latest(restarted)).messages) == _bytes(after)
    assert [(e.seq, e.keep) for e in _entries(tmp_path)] == [(0, 0), (1, 0)]


async def test_a_changed_log_on_disk_makes_the_next_save_a_base(
    tmp_path: Path,
) -> None:
    """The writer keeps its message hashes only while the files have the
    sizes of its last save."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    other = history_store(tmp_path)
    await other.save_snapshot(_snap([*messages, *_step(2)], 2))
    final = [*messages, *_step(2), *_step(3)]
    await store.save_snapshot(_snap(final, 3))
    assert [e.keep for e in _entries(tmp_path)] == [0, 0, 0]
    assert _bytes((await _latest(store)).messages) == _bytes(final)


async def test_a_record_that_does_not_match_its_index_is_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = history_store(tmp_path)
    await store.save_snapshot(_snap(_start() + _step(1), 1))
    log = tmp_path / RUN / step_log.LOG_FILE
    data = log.read_bytes()
    log.write_bytes(data.replace(b'"seq": 0', b'"seq": 9', 1))
    assert await store.latest_snapshot(run_id=RUN) is None
    assert await store.list_snapshots(run_id=RUN) == []
    assert "Skipping unreadable step log record 0" in caplog.text


async def test_a_run_of_an_older_version_still_loads(tmp_path: Path) -> None:
    """AC5: a run with snapshot files of the harness store (an older
    version) loads as before. Nothing converts it. A later save of the same
    run (a resumed turn) goes to the step log, and the log wins."""
    messages = _start() + _step(1)
    old = FileStepStore(tmp_path, media_store=None, max_snapshots_per_run=1)
    await old.save_snapshot(_snap(messages, 1))
    store = history_store(tmp_path)
    assert await store.latest_snapshot(run_id=RUN) == await old.latest_snapshot(
        run_id=RUN
    )
    assert await store.complete_snapshot_saved(RUN)
    assert not (tmp_path / RUN / step_log.LOG_FILE).exists()
    after = [*messages, *_step(2)]
    await store.save_snapshot(_snap(after, 2))
    assert _bytes((await _latest(store)).messages) == _bytes(after)


async def test_no_secret_reaches_the_log_and_new_secrets_write_a_base(
    tmp_path: Path,
) -> None:
    """Redaction (TASK-176): the log holds no form of a secret value. A new
    secret value can change the text of an older message, so the next save
    writes a base."""
    secrets: list[str] = []
    store = history_store(tmp_path, lambda: secrets)
    messages = _start() + _step(1, SECRET)
    await store.save_snapshot(_snap(messages, 1))
    secrets.append(SECRET)
    messages += _step(2, SECRET)
    await store.save_snapshot(_snap(messages, 2))
    assert [e.keep for e in _entries(tmp_path)] == [0, 0]
    newest = _entries(tmp_path)[-1]
    data = (tmp_path / RUN / step_log.LOG_FILE).read_bytes()[newest.offset :]
    assert SECRET.encode() not in data
    assert REDACTED.encode() in data
    messages += _step(3)
    await store.save_snapshot(_snap(messages, 3))
    assert _entries(tmp_path)[-1].keep == len(messages) - 2


async def test_a_log_with_many_rewrites_is_written_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A log above ``REWRITE_FACTOR`` times the history (many changes of an
    old message) is written again as one base."""
    monkeypatch.setattr(step_log, "REWRITE_MIN_BYTES", 2_000)
    store = history_store(tmp_path)
    messages = _start() + [m for step in range(1, 6) for m in _step(step)]
    for round_ in range(12):
        messages[2] = _step(1, f"pruned {round_}")[1]
        await store.save_snapshot(_snap(messages, round_))
        assert _bytes((await _latest(store)).messages) == _bytes(messages)
    size = (tmp_path / RUN / step_log.LOG_FILE).stat().st_size
    history = len(_bytes(messages))
    assert size < step_log.REWRITE_FACTOR * history + 2_000
    assert _entries(tmp_path)[0].seq > 0
    assert not list((tmp_path / RUN).glob("*.tmp"))


async def test_a_long_turn_writes_the_bytes_of_its_history_once(
    tmp_path: Path,
) -> None:
    """AC6 (write volume): 40 steps on a history of 60 steps write a log of
    about the size of the history, not 40 copies of it."""
    store = history_store(tmp_path)
    messages = _start() + [m for step in range(60) for m in _step(step, "y" * 2000)]
    for step in range(60, 100):
        messages += _step(step, "y" * 2000)
        await store.save_snapshot(replace(_snap(messages, step)))
    size = (tmp_path / RUN / step_log.LOG_FILE).stat().st_size
    assert size < 1.2 * len(_bytes(messages))


async def test_the_transcript_mark_changes_with_each_save(tmp_path: Path) -> None:
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    first = snapshot_mark(tmp_path, RUN)
    await store.save_snapshot(_snap([*messages, *_step(2)], 2))
    second = snapshot_mark(tmp_path, RUN)
    assert first is not None and second is not None and first != second


def test_the_commit_reads_the_log_up_to_the_snapshot_limit() -> None:
    run = f"{brain.HISTORY_DIR}/run-1"
    assert brain.file_limit(f"{run}/{step_log.LOG_FILE}") == brain.MAX_SNAPSHOT_BYTES
    assert brain.file_limit(f"{run}/{step_log.INDEX_FILE}") == brain.MAX_FILE_BYTES
    assert brain.file_limit(f"{run}/x/{step_log.LOG_FILE}") == brain.MAX_FILE_BYTES


def test_the_index_holds_no_message_text(tmp_path: Path) -> None:
    """The index is run metadata: numbers, the state and the key."""
    entry = step_log.Entry(0, 0, 10, 0, 1, "complete", 3, "0:3:complete")
    assert set(json.loads(entry.line())) == {
        "seq",
        "offset",
        "length",
        "keep",
        "count",
        "state",
        "step_index",
        "key",
    }
