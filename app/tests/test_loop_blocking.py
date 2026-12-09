"""TASK-220: no file I/O of the guard and skill paths runs on the event loop,
and the step store keeps the loop free for a large history.

A **slow file system fake** (``helpers/slow_disk.py``) patches the file
calls of the code under test. A patched call that runs on the event loop
thread is recorded in ``on_loop``, and the test asserts that this list is
empty. A patched call in a worker thread sleeps, so a slow disk costs the
loop no time.

The tests assert where the work runs (the thread of each call), not a wall
time: the TASK-220 notes keep the measured loop lag.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.code import history as history_module
from hagent_app.code.history import ThreadedConversationSearch, history_store
from hagent_app.code.message_pieces import (
    dump_message_bytes,
    dump_messages,
    load_messages,
)
from hagent_app.common.threads import run_to_end
from hagent_app.repos import accepted
from hagent_app.repos.accepted import ACCEPTED_FILE, Snapshot
from hagent_app.skills.fetch import GitFetcher
from helpers.slow_disk import on_loop, slow_disk
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai_harness._history import STORED_HISTORY_CONTEXT
from pydantic_ai_harness.conversation_search import (
    ConversationSearch,
    SnapshotHistorySource,
)
from pydantic_ai_harness.conversation_search._toolset import (
    ConversationSearchToolset,
)
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    FileStepStore,
    RunRecord,
)

# ------------------------------------------------------ the accepted record


class FakeGit:
    """The blob store of a repository with no commit."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    async def head(self) -> str | None:
        return None

    async def store_blob(self, data: bytes) -> str:
        sha = f"{len(self.blobs):040d}"
        self.blobs[sha] = data
        return sha

    async def read_blob(self, sha: str) -> bytes:
        return self.blobs[sha]


async def test_the_accepted_record_is_read_and_written_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1: the load, the accept, the check of the stored ID and the update
    of the app read and write the record in a worker thread."""
    git: Any = FakeGit()
    with slow_disk(tmp_path, monkeypatch) as disk:
        snap = await Snapshot.load(git, tmp_path, lambda _p: True)
        await snap.accept("AGENTS.md", b"one")
        sha = await snap.sha("AGENTS.md")
        await accepted.update(git, tmp_path, {"AGENTS.md": lambda _old: b"two"})
        assert await snap.sha("AGENTS.md") != sha
        assert await accepted.load_record(tmp_path) is not None
    assert {"read_text", "write_text", "replace", "chmod"} <= set(disk.calls)
    assert disk.on_loop == []
    assert (tmp_path / ACCEPTED_FILE).stat().st_mode & 0o777 == 0o600


async def test_writes_of_the_record_in_many_threads_stay_whole(
    tmp_path: Path,
) -> None:
    """The lock of the record file: each write in a thread uses the same
    temporary file, so the writes must not mix."""
    records = [{f"p{i}": f"{i:040d}"} for i in range(40)]
    await asyncio.gather(*(accepted.save_record(tmp_path, r) for r in records))
    assert accepted.read_record(tmp_path) in records
    assert not (tmp_path / f"{ACCEPTED_FILE}.tmp").exists()


# ------------------------------------------------------ the skill import


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed arguments
        [  # noqa: S607 - git from PATH, as the app uses it
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
    )


async def test_the_skill_clone_folder_is_made_and_removed_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1: the import makes the clone folder, and removes it with each file
    of the clone, in a worker thread."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    source = tmp_path / "source"
    (source / "skills" / "demo").mkdir(parents=True)
    (source / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n")
    _git(source, "init", "-q", "-b", "main")
    _git(source, "add", "-A")
    _git(source, "commit", "-q", "-m", "skill")
    work = tmp_path / "work"
    fetcher = GitFetcher(work_dir=work, allow_file=True)
    with slow_disk(tmp_path, monkeypatch) as disk:
        tree = await fetcher.fetch(source.as_uri(), "main", "skills/demo")
    assert set(tree.files) == {"SKILL.md"}
    assert {"mkdir", "mkdtemp", "rmtree"} <= set(disk.calls)
    assert disk.on_loop == []
    assert list(work.iterdir()) == []


# ------------------------------------------------------ the step store


def _history(steps: int = 148, lines: int = 280) -> list[ModelMessage]:
    """A history like the history of a long code turn: thinking, text and
    three tool calls with dict arguments in each response, and tool results
    as JSON text (the code tools return text). It holds about 8 MB."""
    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[UserPromptPart(content="wake " * 2000)], instructions="rules"
        )
    ]
    for step in range(steps):
        calls = [
            ToolCallPart(
                tool_name="read_file",
                args={"path": f"f{step}_{k}.py", "offset": k, "limit": 200},
                tool_call_id=f"c{step}_{k}",
            )
            for k in range(3)
        ]
        messages.append(
            ModelResponse(
                parts=[
                    ThinkingPart(content="think " * 150, signature="s" * 300),
                    TextPart(content="text " * 40),
                    *calls,
                ],
                model_name="model",
            )
        )
        content = json.dumps(
            [{"n": n, "text": f"    value_{n} = compute({n})"} for n in range(lines)]
        )
        messages.append(
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="read_file",
                        content=content,
                        tool_call_id=call.tool_call_id,
                    )
                    for call in calls
                ],
                instructions="rules",
            )
        )
    return messages


def _snapshot(messages: list[ModelMessage], step: int) -> ContinuableSnapshot:
    return ContinuableSnapshot(
        run_id="run",
        step_index=step,
        messages=messages,
        conversation_id="code:a",
        parent_run_id=None,
        agent_name="agent",
        timestamp=datetime(2026, 12, 9, 10, 0, step, tzinfo=UTC),
        state="complete",
        idempotency_key=f"{step}:{step}:complete",
    )


def test_the_pieces_give_the_result_of_the_whole_call() -> None:
    """The dump and the validation in pieces give the same data and
    messages as the whole call, with the shared instructions text."""
    messages = _history(steps=4, lines=5)
    data = dump_messages(messages)
    assert data == json.loads(ModelMessagesTypeAdapter.dump_json(messages))
    loaded = load_messages(data, STORED_HISTORY_CONTEXT)
    whole = ModelMessagesTypeAdapter.validate_python(
        data, context=STORED_HISTORY_CONTEXT
    )
    assert loaded == whole == messages
    texts = [m.instructions for m in loaded if isinstance(m, ModelRequest)]
    assert len({id(t) for t in texts}) == 1
    with pytest.raises(ValueError, match="validation error"):
        load_messages({"not": "a list"}, STORED_HISTORY_CONTEXT)


async def test_the_app_store_reads_the_files_of_the_harness(
    tmp_path: Path,
) -> None:
    """The app store reads a snapshot file of the harness store (a run of an
    older version, TASK-200) as the harness reads it. Its own saves go to
    the step log, and it reads them back as the same messages."""
    messages = _history(steps=3, lines=5)
    theirs = FileStepStore(tmp_path, media_store=None, max_snapshots_per_run=1)
    await theirs.save_snapshot(_snapshot(messages, 1))
    ours = history_store(tmp_path)
    assert await ours.latest_snapshot(run_id="run") == await theirs.latest_snapshot(
        run_id="run"
    )
    assert await ours.list_snapshots(run_id="run") == await theirs.list_snapshots(
        run_id="run"
    )
    assert await ours.latest_snapshot(run_id="none") is None
    assert await ours.list_snapshots(run_id="none") == []
    saved = _snapshot(messages, 1)
    await ours.save_snapshot(replace(saved, run_id="new"))
    found = await ours.latest_snapshot(run_id="new")
    assert found == replace(saved, run_id="new")
    assert not (tmp_path / "new" / "snapshots").exists()


async def test_an_unparsable_snapshot_is_skipped_in_the_list(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = history_store(tmp_path)
    folder = tmp_path / "run" / "snapshots"
    folder.mkdir(parents=True)
    (folder / "1.json").write_text('{"messages": [], "state": "complete"}')
    assert await store.list_snapshots(run_id="run") == []
    assert "Skipping unparsable snapshot for run run" in caplog.text


async def test_a_large_history_keeps_the_loop_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: the save, the read of the newest snapshot and the list of the
    snapshots (``ConversationSearch``) of a history of about 8 MB. Each
    dump and each validation runs in a worker thread: two saves, one read
    and one list give four calls, none on the loop."""
    threads: list[str] = []

    def record(call: Callable[..., Any]) -> Callable[..., Any]:
        def recorded(*args: Any, **kwargs: Any) -> Any:
            threads.append("loop" if on_loop() else "worker")
            return call(*args, **kwargs)

        return recorded

    # The store looks the functions up in its module at each call.
    monkeypatch.setattr(
        history_module, "dump_message_bytes", record(dump_message_bytes)
    )
    monkeypatch.setattr(history_module, "load_messages", record(load_messages))
    messages = _history()
    store = history_store(tmp_path)
    for step in (1, 2):
        await store.save_snapshot(_snapshot(messages, step))
    found = await store.latest_snapshot(run_id="run")
    listed = await store.list_snapshots(run_id="run")
    assert found is not None and found.messages == messages
    assert [s.step_index for s in listed] == [2]
    assert threads == ["worker"] * 4


# ------------------------------------------------------ cancel during a write


class Gate:
    """Holds a call in its worker thread until the test opens the gate."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.opened = threading.Event()

    def hold(self, call: Callable[..., Any]) -> Callable[..., Any]:
        def held(*args: Any, **kwargs: Any) -> Any:
            self.entered.set()
            assert self.opened.wait(30), "the test did not open the gate"
            return call(*args, **kwargs)

        return held

    async def cancel_inside(self, task: asyncio.Task[Any]) -> None:
        """Cancel ``task`` while its thread is held, then open the gate. The
        task must not end before the thread ends."""
        assert await asyncio.to_thread(self.entered.wait, 30)
        task.cancel()
        for _ in range(20):
            await asyncio.sleep(0)
        assert not task.done(), "the cancel did not wait for the thread"
        self.opened.set()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_a_cancelled_save_writes_its_snapshot_before_the_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1 of the TASK-220 review: a turn stop during a save. The cancel
    waits for the worker thread, so the file of the step is on disk before
    the caller sees the cancel. A save after the cancel (the frontier save of
    the step persistence capability) then gets the higher sequence number
    and stays the newest snapshot."""
    gate = Gate()
    monkeypatch.setattr(
        history_module, "dump_message_bytes", gate.hold(dump_message_bytes)
    )
    messages = _history(steps=4, lines=5)
    store = history_store(tmp_path)
    task = asyncio.create_task(store.save_snapshot(_snapshot(messages[:3], 1)))
    await gate.cancel_inside(task)
    saved = await store.latest_snapshot(run_id="run")
    assert saved is not None and saved.step_index == 1
    await store.save_snapshot(_snapshot(messages, 2))
    newest = await store.latest_snapshot(run_id="run")
    assert newest is not None and newest.step_index == 2
    assert newest.messages == messages


async def test_a_cancelled_record_write_ends_before_the_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1 of the TASK-220 review: a cancel during a write of the accepted
    record. The callers hold ``repos.lock`` around the read and the write,
    so the write must end before the cancel releases the lock."""
    gate = Gate()
    monkeypatch.setattr(accepted, "store_record", gate.hold(accepted.store_record))
    record = {"AGENTS.md": "1" * 40}
    task = asyncio.create_task(accepted.save_record(tmp_path, record))
    await gate.cancel_inside(task)
    assert accepted.read_record(tmp_path) == record


async def test_the_search_runs_off_the_loop_with_the_same_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ThreadedConversationSearch`` gives the answer of the harness search,
    and ranks the runs in a worker thread."""
    store = history_store(tmp_path)
    full = _history(steps=6, lines=5)
    for run in range(3):
        rid = f"run{run}"
        await store.register_run(
            RunRecord(
                run_id=rid,
                conversation_id="code:a",
                started_at=datetime(2026, 12, 9, 10, run, tzinfo=UTC),
            )
        )
        part = full[: 1 + 4 * (run + 1)]
        await store.save_snapshot(replace(_snapshot(part, 1), run_id=rid))
    ctx: Any = SimpleNamespace(conversation_id="code:a")
    threads: list[str] = []
    loop_thread = threading.get_ident()
    real = ConversationSearchToolset._render_matches

    def render(self: Any, *args: Any) -> str:
        # The worker thread runs its own event loop: compare the thread.
        main = threading.get_ident() == loop_thread
        threads.append("loop" if main else "worker")
        return real(self, *args)

    monkeypatch.setattr(ConversationSearchToolset, "_render_matches", render)
    source = SnapshotHistorySource(store)
    theirs = await ConversationSearch(source, scope="conversation")._search(
        ctx, "value_3 compute", None
    )
    ours = await ThreadedConversationSearch(source, scope="conversation")._search(
        ctx, "value_3 compute", None
    )
    assert ours == theirs
    assert "run: run2" in ours
    assert threads == ["loop", "worker"]


async def test_a_second_cancel_does_not_stop_the_wait_for_the_thread() -> None:
    """``run_to_end`` waits for the thread through each cancel."""
    gate = Gate()
    done: list[str] = []
    task = asyncio.create_task(run_to_end(gate.hold(lambda: done.append("x"))))
    assert await asyncio.to_thread(gate.entered.wait, 30)
    for _ in range(3):
        task.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        assert not task.done()
    gate.opened.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done == ["x"]
