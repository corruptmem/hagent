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


# Fix round of the part 1 review (S1, S2, S3 and the nits).


def _zero(root: Path, entry: step_log.Entry) -> None:
    """Zeros over the bytes of the record ``entry``: the index line is on
    disk, the data is not (a power cut with no ordered data writes)."""
    log = root / RUN / step_log.LOG_FILE
    data = bytearray(log.read_bytes())
    data[entry.offset : entry.end] = bytes(entry.length)
    log.write_bytes(bytes(data))


async def test_a_bad_newest_record_falls_back_to_the_record_before_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """S1: a bad newest record does not hide the older good records of the
    run. The read, the list and the TASK-207 check use the record before
    it."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    await store.save_snapshot(_snap([*messages, *_step(2)], 2))
    _zero(tmp_path, _entries(tmp_path)[-1])
    found = await _latest(store)
    assert found.step_index == 1
    assert _bytes(found.messages) == _bytes(messages)
    listed = await store.list_snapshots(run_id=RUN, include_interrupted=True)
    assert [s.step_index for s in listed] == [1]
    assert await store.complete_snapshot_saved(RUN)
    assert "Skipping unreadable step log record 1" in caplog.text


async def test_a_bad_base_falls_back_past_the_records_after_it(
    tmp_path: Path,
) -> None:
    """S1: the records after a bad base are bad too. The read goes back
    to the record before that base."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    reset = [ModelRequest(parts=[SystemPromptPart(content="cleared")]), *_step(2)]
    await store.save_snapshot(_snap(reset, 2))
    await store.save_snapshot(_snap([*reset, *_step(3)], 3))
    entries = _entries(tmp_path)
    assert [e.keep for e in entries] == [0, 0, 3]
    _zero(tmp_path, entries[1])
    found = await _latest(store)
    assert found.step_index == 1
    assert _bytes(found.messages) == _bytes(messages)


async def test_a_complete_record_with_zeros_does_not_count_as_saved(
    tmp_path: Path,
) -> None:
    """S1 (TASK-207 check): the check reads the header of each record of
    the chain. A record with zeros does not count, so the operator gets the
    ``snapshot_missing`` event."""
    store = history_store(tmp_path)
    await store.save_snapshot(_snap(_start() + _step(1), 1))
    _zero(tmp_path, _entries(tmp_path)[0])
    assert not await store.complete_snapshot_saved(RUN)
    assert await store.latest_snapshot(run_id=RUN) is None


def _large_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(step_log, "REWRITE_MIN_BYTES", 2_000)


async def _rewritten(store: LockedFileStepStore, rounds: int) -> list[ModelMessage]:
    """Saves of edits of an old message until the log is written again."""
    messages = _start() + [m for step in range(1, 6) for m in _step(step)]
    for round_ in range(rounds):
        messages[2] = _step(1, f"pruned {round_}")[1]
        await store.save_snapshot(_snap(messages, round_))
    return messages


@pytest.mark.parametrize("crash", ["before_log", "between"])
async def test_a_crash_during_write_files_keeps_the_run_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash: str
) -> None:
    """S2 and N4: a crash before the log goes into place keeps the old
    pair. A crash between the two renames leaves the new index as a
    temporary file: the next read moves it into place. No temporary file
    stays."""
    _large_log(monkeypatch)
    store = history_store(tmp_path)
    messages = await _rewritten(store, 3)
    assert _entries(tmp_path)[0].seq == 0
    real = Path.replace
    target = step_log.LOG_FILE if crash == "before_log" else step_log.INDEX_FILE

    def cut(self: Path, other: Path) -> Path:
        if self.name == target + step_log.TEMP_SUFFIX:
            raise OSError("crash")
        return real(self, other)

    monkeypatch.setattr(Path, "replace", cut)
    with pytest.raises(OSError, match="crash"):
        await _rewritten(store, 12)
    monkeypatch.setattr(Path, "replace", real)
    temps = sorted(p.name for p in (tmp_path / RUN).glob("*.tmp"))
    assert temps
    restarted = history_store(tmp_path)
    found = await restarted.latest_snapshot(run_id=RUN)
    assert found is not None
    assert not list((tmp_path / RUN).glob("*.tmp"))
    if crash == "between":
        assert _entries(tmp_path)[0].seq > 0
    else:
        assert _entries(tmp_path)[0].seq == 0
    # The next save continues the run.
    messages += _step(6)
    await restarted.save_snapshot(_snap(messages, 99))
    assert _bytes((await _latest(restarted)).messages) == _bytes(messages)


async def test_a_new_secret_leaves_no_older_record_with_its_value(
    tmp_path: Path,
) -> None:
    """S3: a new secret value is in no record of the live run after the
    next save. The older records stay and read with the value replaced."""
    secrets: list[str] = []
    store = history_store(tmp_path, lambda: secrets)
    messages = _start() + _step(1, SECRET)
    await store.save_snapshot(_snap(messages, 1))
    messages += _step(2)
    await store.save_snapshot(_snap(messages, 2, state="interrupted"))
    secrets.append(SECRET)
    messages += _step(3)
    await store.save_snapshot(_snap(messages, 3, state="interrupted"))
    log = (tmp_path / RUN / step_log.LOG_FILE).read_bytes()
    assert SECRET.encode() not in log
    assert [e.seq for e in _entries(tmp_path)] == [0, 1, 2]
    complete = await _latest(store)
    assert complete.step_index == 1
    assert REDACTED in _bytes(complete.messages).decode()


async def test_a_restart_with_no_secret_in_the_log_appends(tmp_path: Path) -> None:
    """S3: after a restart the store does not know the forms of the last
    save. It writes the records again only when the log holds a form."""
    secrets = [SECRET]
    store = history_store(tmp_path, lambda: secrets)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    before = (tmp_path / RUN / step_log.LOG_FILE).stat().st_ino
    restarted = history_store(tmp_path, lambda: secrets)
    await restarted.save_snapshot(_snap([*messages, *_step(2)], 2))
    assert (tmp_path / RUN / step_log.LOG_FILE).stat().st_ino == before
    assert [e.seq for e in _entries(tmp_path)] == [0, 1]


async def test_a_new_log_keeps_the_keys_and_the_newest_complete_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N1: the new log of ``write_files`` carries the keys of the records
    that it drops, so a save with an older key writes nothing. The new log
    keeps the newest complete record when the new record is interrupted."""
    _large_log(monkeypatch)
    store = history_store(tmp_path)
    messages = _start() + [m for step in range(1, 6) for m in _step(step)]
    await store.save_snapshot(_snap(messages, 0))
    for round_ in range(1, 12):
        messages[2] = _step(1, f"pruned {round_}")[1]
        await store.save_snapshot(_snap(messages, round_, state="interrupted"))
    entries = _entries(tmp_path)
    assert entries[0].seq > 0
    assert entries[0].keys
    complete = await _latest(store)
    assert complete.step_index == 0
    size = (tmp_path / RUN / step_log.LOG_FILE).stat().st_size
    restarted = history_store(tmp_path)
    await restarted.save_snapshot(_snap(messages, 0))
    assert (tmp_path / RUN / step_log.LOG_FILE).stat().st_size == size


async def test_the_keys_of_an_older_version_count(tmp_path: Path) -> None:
    """N1: a run that an older version started keeps its keys in
    ``snapshot-keys.jsonl``. A save with such a key writes nothing."""
    old = FileStepStore(tmp_path, media_store=None, max_snapshots_per_run=1)
    messages = _start() + _step(1)
    await old.save_snapshot(_snap(messages, 1, key="0:1:complete"))
    store = history_store(tmp_path)
    await store.save_snapshot(_snap([*messages, *_step(2)], 2, key="0:1:complete"))
    assert not (tmp_path / RUN / step_log.LOG_FILE).exists()


async def test_a_log_above_the_absolute_bound_is_written_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N3: a log above ``REWRITE_MAX_BYTES`` is written again, also below
    ``REWRITE_FACTOR`` times the history. So the log stays below the file
    limit of the brain commit."""
    monkeypatch.setattr(step_log, "REWRITE_MIN_BYTES", 2_000)
    monkeypatch.setattr(step_log, "REWRITE_FACTOR", 100)
    monkeypatch.setattr(step_log, "REWRITE_MAX_BYTES", 8_000)
    store = history_store(tmp_path)
    messages = await _rewritten(store, 12)
    assert _entries(tmp_path)[0].seq > 0
    # Below the bound plus one record of the whole history.
    size = (tmp_path / RUN / step_log.LOG_FILE).stat().st_size
    assert size < 8_000 + len(_bytes(messages))


async def test_the_messages_are_read_with_no_run_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N2: the read holds the run lock for the index only, so a read of a
    large history does not hold up the step save of the run."""
    store = history_store(tmp_path)
    await store.save_snapshot(_snap(_start() + _step(1), 1))
    lock = store._lock(RUN)
    held: list[bool] = []
    real = step_log.read_record

    def spy(*args: object) -> tuple[dict[str, object], list[str]]:
        held.append(lock.locked())
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(step_log, "read_record", spy)
    await _latest(store)
    await store.list_snapshots(run_id=RUN)
    assert held and not any(held)


async def test_the_list_of_a_mixed_run_holds_the_old_complete_snapshot(
    tmp_path: Path,
) -> None:
    """N5: a run that an older version started and the new release resumed
    with only interrupted records: the list with interrupted records holds
    the complete snapshot file and the newest record of the log."""
    old = FileStepStore(tmp_path, media_store=None, max_snapshots_per_run=1)
    messages = _start() + _step(1)
    await old.save_snapshot(_snap(messages, 1))
    store = history_store(tmp_path)
    await store.save_snapshot(_snap([*messages, *_step(2)], 2, state="interrupted"))
    both = await store.list_snapshots(run_id=RUN, include_interrupted=True)
    assert [(s.step_index, s.state) for s in both] == [
        (1, "complete"),
        (2, "interrupted"),
    ]


async def test_a_temporary_index_that_does_not_fit_the_log_is_dropped(
    tmp_path: Path,
) -> None:
    """S2: a copy of the files (a brain commit that skipped the large
    temporary log) holds the old pair and only the new temporary index.
    The roll forward does not put that index on the old log."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    await store.save_snapshot(_snap([*messages, *_step(2)], 2))
    header = {
        "seq": 7,
        "keep": 0,
        "count": 1,
        "step_index": 9,
        "state": "complete",
        "idempotency_key": None,
    }
    _, index, _ = step_log.encode([(header, ["{}"], ())])
    (tmp_path / RUN / (step_log.INDEX_FILE + step_log.TEMP_SUFFIX)).write_bytes(index)
    found = await history_store(tmp_path).latest_snapshot(run_id=RUN)
    assert found is not None and found.step_index == 2
    assert not list((tmp_path / RUN).glob("*.tmp"))


async def test_interrupted_saves_above_the_absolute_bound_rewrite_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N3: the new log of an interrupted record holds the complete record
    too, so it is about twice the history. The absolute bound applies to a
    complete record only, so the next saves do not write the log again."""
    store = history_store(tmp_path)
    messages = _start() + [m for step in range(1, 6) for m in _step(step)]
    history = len(_bytes(messages))
    monkeypatch.setattr(step_log, "REWRITE_MIN_BYTES", 2_000)
    monkeypatch.setattr(step_log, "REWRITE_FACTOR", 100)
    monkeypatch.setattr(step_log, "REWRITE_MAX_BYTES", history * 3 // 2)
    await store.save_snapshot(_snap(messages, 0))
    rewrites: list[bool] = []
    for round_ in range(1, 16):
        before = _entries(tmp_path)[0].seq
        messages[2] = _step(1, f"pruned {round_}")[1]
        state = "complete" if round_ % 4 == 0 else "interrupted"
        await store.save_snapshot(_snap(messages, round_, state=state))
        rewrites.append(_entries(tmp_path)[0].seq != before)
        assert _bytes((await _latest(store, include_interrupted=True)).messages) == (
            _bytes(messages)
        )
    assert any(rewrites)
    assert not any(a and b for a, b in itertools.pairwise(rewrites))


async def test_bad_message_data_in_each_record_fails_the_read(
    tmp_path: Path,
) -> None:
    """S1 keeps the TASK-207 rule: when the records read but none parses
    (bad message data in the base), the read fails. The turn does not
    continue from an older run with no notice."""
    store = history_store(tmp_path)
    messages = _start() + _step(1)
    await store.save_snapshot(_snap(messages, 1))
    await store.save_snapshot(_snap([*messages, *_step(2)], 2))
    log = tmp_path / RUN / step_log.LOG_FILE
    lines = log.read_bytes().split(b"\n")
    bad = b'{"kind": "no such kind"}'
    lines[1] = bad + b" " * (len(lines[1]) - len(bad))
    log.write_bytes(b"\n".join(lines))
    with pytest.raises(ValueError, match="kind"):
        await store.latest_snapshot(run_id=RUN)
    assert await store.complete_snapshot_saved(RUN)
