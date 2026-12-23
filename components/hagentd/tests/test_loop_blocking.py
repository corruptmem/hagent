"""TASK-220: no file I/O of the skill import runs on the event loop.

A **slow file system fake** (``helpers/slow_disk.py``) patches the file
calls of the code under test. A patched call that runs on the event loop
thread is recorded in ``on_loop``, and the test asserts that this list is
empty. A patched call in a worker thread sleeps, so a slow disk costs the
loop no time.

The tests assert where the work runs (the thread of each call), not a wall
time.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.common.threads import run_to_end
from hagent_app.skills.fetch import GitFetcher
from helpers.slow_disk import slow_disk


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
