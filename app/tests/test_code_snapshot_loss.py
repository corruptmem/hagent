"""Tests of TASK-207: a code agent stops saving conversation snapshots.

Live, a turn failed when the harness ``FileStepStore`` parsed a line of
``events.jsonl`` that another thread did not finish. The later turns of the
agent ended ok, but saved no snapshot. The tests prove:

- AC4: a reader of a JSON Lines log of the step store never sees a line
  that another thread did not finish (``LockedFileStepStore``). The test
  fails with the harness ``FileStepStore``.
- AC2: after a turn that fails like the live turn (a background command
  runs, and the event append of a model request fails on a partial line),
  each later turn saves a snapshot and continues from the newest one.
- AC3: a turn that ends ok but saves no complete snapshot logs an error
  and shows a note in the transcript, with the first point where the
  history breaks the tool pairing (``pairing_break``).
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import threading
import types
from datetime import UTC, datetime
from typing import Any

import pytest
from hagent_app.code import history, step_log
from hagent_app.code.conversation import run_id
from hagent_app.code.history import (
    SNAPSHOT_MISSING,
    LockedFileStepStore,
    pairing_break,
)
from hagent_app.code.transcript import refusal_notes
from helpers.code import PLAIN_CAPABILITIES
from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    FileStepStore,
    StepEvent,
    ToolEffectRecord,
    _store,
)
from test_code_conversation import _chat, _text
from test_code_files import Rig
from test_code_files import rig as files_rig  # noqa: F401 - the fixture

HISTORY = ".hagent/history"
RUN = "run-1"
T0 = datetime(2026, 12, 7, 13, 29, tzinfo=UTC)


@pytest.fixture
def rig(files_rig: Rig) -> Rig:  # noqa: F811 - the fixture argument
    return files_rig


# ------------------------------------------------------------ AC4


def _event(index: int) -> StepEvent:
    return StepEvent(
        run_id=RUN,
        kind="tool_call_started",
        step_index=11,
        timestamp=T0,
        tool_call_id=f"call-{index}",
        idempotency_key=f"{index}:11:tool_call_started:call-{index}",
    )


def _effect(index: int) -> ToolEffectRecord:
    return ToolEffectRecord(
        tool_call_id=f"call-{index}",
        tool_name="run_command",
        run_id=RUN,
        status="started",
    )


class _SlowLine:
    """A file that writes each line in two chunks. Between them, it lets
    the reader run (``half``) and waits up to 0.5 s for it (``read``)."""

    def __init__(self, file: Any, half: threading.Event, read: threading.Event):
        self._file = file
        self._half = half
        self._read = read

    def __enter__(self) -> _SlowLine:
        return self

    def __exit__(self, *exc: object) -> None:
        self._file.close()

    def write(self, text: str) -> int:
        cut = len(text) // 2
        self._file.write(text[:cut])
        self._file.flush()
        self._half.set()
        self._read.wait(0.5)
        return int(self._file.write(text[cut:]))


def _slow_first_write(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[threading.Event, threading.Event]:
    """Make the first append to the log ``name`` a slow two-chunk write."""
    half, read = threading.Event(), threading.Event()
    real = pathlib.Path.open
    state = {"done": False}

    def open_(self: pathlib.Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        file = real(self, mode, *args, **kwargs)
        if self.name == name and mode == "a" and not state["done"]:
            state["done"] = True
            return _SlowLine(file, half, read)
        return file

    monkeypatch.setattr(pathlib.Path, "open", open_)
    return half, read


def _race(
    store: FileStepStore,
    write: Any,
    read: Any,
    events: tuple[threading.Event, threading.Event],
) -> BaseException | None:
    """Run ``write`` (slow) and ``read`` in two threads; ``read`` starts
    when half the line is on disk. Return the error of ``read``."""
    half, done = events
    errors: list[BaseException] = []

    def reader() -> None:
        half.wait(5)
        try:
            read()
        except BaseException as err:
            errors.append(err)
        finally:
            done.set()

    thread = threading.Thread(target=reader)
    thread.start()
    write()
    thread.join(5)
    return errors[0] if errors else None


@pytest.mark.parametrize("log", ["events.jsonl", "tool_effects.jsonl"])
@pytest.mark.parametrize("locked", [True, False])
def test_a_reader_never_sees_a_line_that_another_thread_writes(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    log: str,
    locked: bool,
) -> None:
    """AC4: a background tool writes a line of a log while the turn checks
    or reads that log. With ``LockedFileStepStore`` the reader waits for the
    whole line. The harness ``FileStepStore`` parses the half line, as in
    the live turn 815 ("EOF while parsing a string")."""
    cls = LockedFileStepStore if locked else FileStepStore
    store = cls(tmp_path, media_store=None, max_snapshots_per_run=1)
    (tmp_path / RUN).mkdir()
    events = _slow_first_write(monkeypatch, log)
    if log == "events.jsonl":
        error = _race(
            store,
            lambda: store._sync_append_event(_event(1)),
            lambda: store._sync_append_event(_event(2)),
            events,
        )
    else:
        error = _race(
            store,
            lambda: store._sync_record_tool_effect(_effect(1)),
            lambda: store._sync_get_tool_effect(RUN, "call-1"),
            events,
        )
    if locked:
        assert error is None
        if log == "events.jsonl":
            keys = [e.idempotency_key for e in store._sync_list_events(RUN)]
            assert keys == [_event(1).idempotency_key, _event(2).idempotency_key]
        else:
            assert store._sync_get_tool_effect(RUN, "call-1") is not None
    else:
        assert isinstance(error, ValidationError | ValueError)
        assert "EOF while parsing" in str(error)


async def _async_race(
    write: Any, read: Any, events: tuple[threading.Event, threading.Event]
) -> BaseException | None:
    """Run the coroutine functions ``write`` (slow) and ``read`` in two
    tasks; ``read`` starts when half the line is on disk. Return the error
    of ``read``."""
    half, done = events

    async def reader() -> BaseException | None:
        await asyncio.to_thread(half.wait, 5)
        try:
            await read()
        except Exception as err:
            return err
        finally:
            done.set()
        return None

    task = asyncio.create_task(reader())
    await write()
    return await task


@pytest.mark.parametrize("case", ["append_event", "list_events", "get_tool_effect"])
@pytest.mark.parametrize("locked", [True, False])
async def test_the_public_store_api_takes_the_lock(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    locked: bool,
) -> None:
    """Review S2: the race through the public async methods, as the
    harness calls them from two tasks. A harness update that routes a
    public method past an overridden private method fails this test."""
    cls = LockedFileStepStore if locked else FileStepStore
    store = cls(tmp_path, media_store=None, max_snapshots_per_run=1)
    (tmp_path / RUN).mkdir()
    if case == "get_tool_effect":
        events = _slow_first_write(monkeypatch, "tool_effects.jsonl")
        error = await _async_race(
            lambda: store.record_tool_effect(_effect(1)),
            lambda: store.get_tool_effect(run_id=RUN, tool_call_id="call-1"),
            events,
        )
    else:
        events = _slow_first_write(monkeypatch, "events.jsonl")
        read = (
            (lambda: store.append_event(_event(2)))
            if case == "append_event"
            else (lambda: store.list_events(run_id=RUN))
        )
        error = await _async_race(lambda: store.append_event(_event(1)), read, events)
    if locked:
        assert error is None
    else:
        assert isinstance(error, ValidationError | ValueError)
        assert "EOF while parsing" in str(error)


def test_each_overridden_method_exists_in_the_harness() -> None:
    """Review S2: ``LockedFileStepStore`` overrides private methods of the
    harness store. Each one must still exist there, else the override
    is dead code and the lock does nothing."""
    overridden = [
        name
        for name in vars(LockedFileStepStore)
        if name.startswith("_sync_") and name != "_sync_complete_saved"
    ]
    assert len(overridden) == 7
    for name in overridden:
        assert callable(vars(FileStepStore).get(name)), name


def test_each_store_on_one_folder_shares_the_lock(tmp_path: pathlib.Path) -> None:
    """The transcript opens its own store on the history folder: its reads
    take the lock of the turn store."""
    one = LockedFileStepStore(tmp_path, media_store=None)
    two = LockedFileStepStore(tmp_path, media_store=None)
    assert one._lock(RUN) is two._lock(RUN)


# ------------------------------------------------------------ pairing


def _call(call_id: str) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart("run_command", {}, tool_call_id=call_id)])


def _return(call_id: str) -> ModelRequest:
    return ModelRequest(
        parts=[ToolReturnPart("run_command", "ok", tool_call_id=call_id)]
    )


PROMPT = ModelRequest(parts=[UserPromptPart("work")])


def test_pairing_break_names_the_first_break() -> None:
    """``pairing_break`` follows the rules of the harness
    ``is_provider_valid`` and names the message, its run and the call."""
    good: list[ModelMessage] = [PROMPT, _call("a"), _return("a"), _text("done")]
    assert pairing_break(good) is None
    orphan = pairing_break([PROMPT, _return("x"), _text("done")])
    assert orphan is not None
    assert "message 1 (ModelRequest" in orphan
    assert "x (run_command) with no open call" in orphan
    open_call = pairing_break([PROMPT, _call("a"), _text("done")])
    assert open_call is not None
    assert "a (run_command) with no return" in open_call
    repeated = pairing_break([PROMPT, _call("a"), _call("a"), _return("a")])
    assert repeated is not None
    assert "repeats the open tool call ID a" in repeated
    twice = ModelResponse(
        parts=[
            ToolCallPart("run_command", {}, tool_call_id="b"),
            ToolCallPart("run_command", {}, tool_call_id="b"),
        ]
    )
    assert pairing_break([PROMPT, twice]) is not None


# ------------------------------------------------------------ the turns


def _steps(turn: int, *steps: tuple[str, dict[str, Any]]) -> Any:
    """A reply that makes the tool calls ``steps`` one after the other with
    IDs of their own, then ends."""
    left = list(steps)

    def reply(_messages: Any, _info: Any) -> ModelResponse:
        if not left:
            return _text(f"done {turn}")
        name, args = left.pop(0)
        call_id = f"t{turn}-{len(left)}"
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=call_id)])

    return reply


def _snapshots(rig: Rig, agent: Any, turn: int) -> list[int]:
    """The sequences of the complete records of the step log of a turn."""
    run = rig.tree(agent) / HISTORY / run_id(agent.id, turn)
    return [e.seq for e in step_log.read_index(run).entries if e.state == "complete"]


async def test_turns_after_a_failed_append_save_snapshots_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: a turn fails like the live turn 815: a background command runs
    and the event append of a later model request fails on a partial line.
    Each later turn saves a complete snapshot, and the next turn continues
    from the newest one."""
    agent = await rig.agent(
        capabilities={**PLAIN_CAPABILITIES, "background_tools": True}
    )
    rig.write(agent, "notes.md", "hello")
    rig.tests.limit = 100
    command = rig.tests.command

    async def slow(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.2)
        return await command(*args, **kwargs)

    monkeypatch.setattr(rig.tests, "command", slow)
    real = LockedFileStepStore._sync_append_event
    failed: list[str] = []

    def append(self: LockedFileStepStore, event: StepEvent) -> None:
        if (
            event.run_id == run_id(agent.id, 2)
            and event.kind == "model_request_started"
            and event.step_index > 1
            and not failed
        ):
            failed.append(event.run_id)
            _store._event_from_dict(_store._load_json_object('{"run_id": "code-'))
        real(self, event)

    monkeypatch.setattr(LockedFileStepStore, "_sync_append_event", append)
    work = (
        ("run_command", {"command": "pytest -q"}),
        ("read_file", {"path": "notes.md"}),
    )
    for turn in range(1, 5):
        rig.script.reply = _steps(turn, *work)
        outcome = await rig.runner(agent, _chat(f"MESSAGE_{turn}"), turn)
        assert outcome.ok is (turn != 2), outcome.error
    assert failed
    for turn in (1, 3, 4):
        assert _snapshots(rig, agent, turn), turn
        snapshot = await rig.runner.store(agent.id).latest_snapshot(
            run_id=run_id(agent.id, turn)
        )
        assert snapshot is not None, turn
    history = await rig.runner.history(agent.id)
    text = " ".join(str(m) for m in history.messages)
    assert "MESSAGE_4" in text
    assert "MESSAGE_3" in text


async def test_an_ok_turn_with_no_snapshot_is_an_error_with_a_note(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC3: a turn that ends ok but saves no complete snapshot logs an
    error and records ``snapshot_missing``. The transcript shows it as a
    note of the turn."""
    agent = await rig.agent()
    assert (await rig.runner(agent, _chat("FIRST"), 1)).ok
    monkeypatch.setattr(LockedFileStepStore, "_write_log", lambda *_args: None)
    with caplog.at_level(logging.ERROR):
        outcome = await rig.runner(agent, _chat("SECOND"), 2)
    assert outcome.ok, outcome.error
    [record] = [r for r in caplog.records if "saved no complete" in r.message]
    assert record.levelno == logging.ERROR
    assert "unknown (the history keeps the tool pairing)" in record.getMessage()
    events = [
        e for e in await rig.repos.events(agent.id) if e["kind"] == SNAPSHOT_MISSING
    ]
    assert len(events) == 1
    notes = await rig.h.db.run(lambda c: refusal_notes(c, agent.id, 2))
    [note] = [n for n in notes if n["name"] == SNAPSHOT_MISSING]
    assert note["kind"] == "note"
    assert "saved no snapshot" in note["text"]
    assert await rig.h.db.run(lambda c: refusal_notes(c, agent.id, 1)) == []


async def test_a_turn_with_a_snapshot_records_no_note(rig: Rig) -> None:
    """AC3: a normal turn records no ``snapshot_missing`` event."""
    agent = await rig.agent()
    assert (await rig.runner(agent, _chat("FIRST"), 1)).ok
    events = await rig.repos.events(agent.id)
    assert SNAPSHOT_MISSING not in [e["kind"] for e in events]


def _no_full_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a full JSON parse in ``history`` fail."""

    def loads(*_args: object, **_kwargs: object) -> object:
        msg = "the check parsed the whole snapshot file"
        raise AssertionError(msg)

    monkeypatch.setattr(history, "json", types.SimpleNamespace(loads=loads))


async def test_the_snapshot_check_reads_only_the_state(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: the check of an ok turn reads the file names and the
    ``state`` of the snapshot files, not the messages."""
    store = LockedFileStepStore(tmp_path, media_store=None, max_snapshots_per_run=1)
    assert not await store.complete_snapshot_saved(RUN)
    messages: list[ModelMessage] = [PROMPT, _text("x" * 100_000)]
    snapshot = ContinuableSnapshot(
        run_id=RUN, step_index=1, messages=messages, state="interrupted"
    )
    await store.save_snapshot(snapshot)
    with monkeypatch.context() as patch:
        _no_full_parse(patch)
        assert not await store.complete_snapshot_saved(RUN)
    await store.save_snapshot(
        ContinuableSnapshot(run_id=RUN, step_index=2, messages=messages)
    )
    with monkeypatch.context() as patch:
        _no_full_parse(patch)
        assert await store.complete_snapshot_saved(RUN)


def test_a_snapshot_file_of_another_layout_is_parsed(tmp_path: pathlib.Path) -> None:
    """A file with the messages before the state, or with no state, falls
    back to a full parse. A file with no state is complete, as in the
    harness."""
    folder = tmp_path / RUN / "snapshots"
    folder.mkdir(parents=True)
    store = LockedFileStepStore(tmp_path, media_store=None)
    path = folder / "0.json"
    path.write_text('{"messages": [], "state": "interrupted"}')
    assert history._snapshot_state(path) == "interrupted"
    path.write_text('{"messages": []}')
    assert history._snapshot_state(path) == "complete"
    path.write_text("{not json")
    assert not store._sync_complete_saved(RUN)
