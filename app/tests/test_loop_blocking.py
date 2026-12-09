"""TASK-220: no file I/O of the guard and skill paths runs on the event loop,
and the step store keeps the loop free for a large history.

A **slow file system fake** patches the file calls of the code under test.
Each patched call fails when it runs on the event loop thread, and sleeps
when it runs in a worker thread. So a file call that runs on the loop fails
the test, and a slow disk costs the loop no time.

The **loop lag** of a time is the most that a 1 ms sleep on the loop
overshoots in it: the longest time in which the loop ran no callback.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import history as history_module
from hagent_app.code.history import history_store
from hagent_app.code.message_pieces import dump_messages, load_messages
from hagent_app.repos import accepted
from hagent_app.repos.accepted import ACCEPTED_FILE, Snapshot
from hagent_app.skills.fetch import GitFetcher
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
from pydantic_ai_harness.step_persistence import ContinuableSnapshot, FileStepStore

# The sleep of each slow file call in a worker thread.
SLOW_SECONDS = 0.02
# The loop lag limit of TASK-220 AC2.
MAX_LAG_SECONDS = 0.2


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class SlowDisk:
    """The slow file system fake: it records each file call that ran on the
    loop."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.on_loop: list[str] = []
        self.calls: list[str] = []

    def wrap(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def slow(*args: Any, **kwargs: Any) -> Any:
            if self._ours(args):
                self.calls.append(name)
                if _on_loop():
                    self.on_loop.append(name)
                else:
                    time.sleep(SLOW_SECONDS)
            return call(*args, **kwargs)

        return slow

    def _ours(self, args: tuple[Any, ...]) -> bool:
        if not args:
            return True
        try:
            return Path(args[0]).resolve().is_relative_to(self.root)
        except TypeError:
            return True


@contextlib.contextmanager
def slow_disk(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowDisk]:
    disk = SlowDisk(root)
    for name in ("read_text", "write_text", "replace", "chmod", "mkdir"):
        monkeypatch.setattr(Path, name, disk.wrap(name, getattr(Path, name)))
    monkeypatch.setattr(shutil, "rmtree", disk.wrap("rmtree", shutil.rmtree))
    monkeypatch.setattr(tempfile, "mkdtemp", disk.wrap("mkdtemp", tempfile.mkdtemp))
    yield disk
    monkeypatch.undo()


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


async def test_the_app_store_reads_and_writes_the_files_of_the_harness(
    tmp_path: Path,
) -> None:
    """The app store writes the same snapshot file as the harness store, and
    each store reads the file of the other the same way."""
    messages = _history(steps=3, lines=5)
    ours = history_store(tmp_path / "ours")
    theirs = FileStepStore(
        tmp_path / "theirs", media_store=None, max_snapshots_per_run=1
    )
    for store in (ours, theirs):
        await store.save_snapshot(_snapshot(messages, 1))
    [ours_file] = (tmp_path / "ours" / "run" / "snapshots").glob("*.json")
    [theirs_file] = (tmp_path / "theirs" / "run" / "snapshots").glob("*.json")
    assert ours_file.read_bytes() == theirs_file.read_bytes()
    mixed = FileStepStore(tmp_path / "ours", media_store=None)
    assert await ours.latest_snapshot(run_id="run") == await mixed.latest_snapshot(
        run_id="run"
    )
    assert await ours.list_snapshots(run_id="run") == await mixed.list_snapshots(
        run_id="run"
    )
    assert await ours.latest_snapshot(run_id="none") is None
    assert await ours.list_snapshots(run_id="none") == []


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
    snapshots (``ConversationSearch``) of a history of about 8 MB. The dump
    and the validation run in a worker thread, and the loop lag stays
    under 0.2 s."""
    threads: list[str] = []

    def record(call: Callable[..., Any]) -> Callable[..., Any]:
        def recorded(*args: Any, **kwargs: Any) -> Any:
            threads.append("loop" if _on_loop() else "worker")
            return call(*args, **kwargs)

        return recorded

    # The store looks the functions up in its module at each call.
    monkeypatch.setattr(history_module, "dump_messages", record(dump_messages))
    monkeypatch.setattr(history_module, "load_messages", record(load_messages))
    messages = _history()
    store = history_store(tmp_path)
    worst = 0.0
    stop = threading.Event()

    async def probe() -> None:
        nonlocal worst
        while not stop.is_set():
            start = time.perf_counter()
            await asyncio.sleep(0.001)
            worst = max(worst, time.perf_counter() - start - 0.001)

    task = asyncio.create_task(probe())
    await asyncio.sleep(0.01)
    try:
        for step in (1, 2):
            await store.save_snapshot(_snapshot(messages, step))
        found = await store.latest_snapshot(run_id="run")
        listed = await store.list_snapshots(run_id="run")
    finally:
        stop.set()
        await task
    assert found is not None and found.messages == messages
    assert [s.step_index for s in listed] == [2]
    assert threads and set(threads) == {"worker"}
    assert worst < MAX_LAG_SECONDS, f"loop lag {worst:.3f} s"
