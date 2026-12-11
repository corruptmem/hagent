"""Review B1 and I5 of TASK-210.30: the limits of the git runner of the
template check (``machine/template.py``) and of the skill import
(``skills/fetch.py``). Both share ``GitFetcher._run_bytes``.

A tree bomb and a delta bomb (``helpers/git_bombs.py``) are a few KiB on
the disk. Without the limits, each one takes many GiB of memory of the app
or of a git child. With the limits, each check ends at once with
``too_large``. Each test has its own time limit, so that the old code fails
the test and does not hang. Run a bomb test against old code only inside a
memory limit, for example ``systemd-run --user --scope -p MemoryMax=1500M -p
MemorySwapMax=0``.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from hagent_app.machine.template import TemplateError, TemplateGit
from hagent_app.skills.fetch import GIT_MEMORY_BYTES, FetchError, GitFetcher
from helpers.git_bombs import delta_bomb, tree_bomb

# The check must end long before the old code gets far.
LIMIT_SECONDS = 30
# Larger than ``GIT_MEMORY_BYTES``: index-pack must make this blob.
BOMB_BYTES = 1536 * 1024 * 1024


@pytest.fixture(scope="module")
def bombs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("bombs")
    return {
        "tree": tree_bomb(folder / "tree.git"),
        "delta": delta_bomb(folder / "delta.git", size=BOMB_BYTES),
    }


def _template(tmp_path: Path) -> TemplateGit:
    return TemplateGit(work_dir=tmp_path / "work", allow_file=True)


def _skills(tmp_path: Path) -> GitFetcher:
    return GitFetcher(work_dir=tmp_path / "work", allow_file=True)


async def test_a_tree_bomb_stops_the_template_check(
    tmp_path: Path, bombs: dict[str, Path]
) -> None:
    async with asyncio.timeout(LIMIT_SECONDS):
        with pytest.raises(TemplateError) as found:
            await _template(tmp_path).preview(f"file://{bombs['tree']}", "main")
    assert found.value.code == "too_large"
    assert "20000 files" in found.value.message


async def test_a_tree_bomb_stops_the_skill_import(
    tmp_path: Path, bombs: dict[str, Path]
) -> None:
    async with asyncio.timeout(LIMIT_SECONDS):
        with pytest.raises(FetchError) as found:
            await _skills(tmp_path).fetch(f"file://{bombs['tree']}", "main", "")
    assert found.value.code == "too_large"


async def test_a_delta_bomb_stops_the_template_check(
    tmp_path: Path, bombs: dict[str, Path]
) -> None:
    async with asyncio.timeout(LIMIT_SECONDS):
        with pytest.raises(TemplateError) as found:
            await _template(tmp_path).preview(f"file://{bombs['delta']}", "main")
    assert found.value.code == "too_large"
    assert "memory" in found.value.message


async def test_a_delta_bomb_stops_the_skill_import(
    tmp_path: Path, bombs: dict[str, Path]
) -> None:
    async with asyncio.timeout(LIMIT_SECONDS):
        with pytest.raises(FetchError) as found:
            await _skills(tmp_path).fetch(f"file://{bombs['delta']}", "main", "")
    assert found.value.code == "too_large"
    assert "memory" in str(found.value)


async def test_each_git_child_has_the_memory_limit(tmp_path: Path) -> None:
    out = await _skills(tmp_path)._run(
        ["sh", "-c", "ulimit -v"], {"PATH": os.environ["PATH"]}, repo=None
    )
    assert int(out) * 1024 == GIT_MEMORY_BYTES


async def test_the_output_has_a_limit_and_git_stops_at_it(tmp_path: Path) -> None:
    with pytest.raises(FetchError) as found:
        await _skills(tmp_path)._run(
            ["sh", "-c", "yes"], {"PATH": os.environ["PATH"]}, repo=None
        )
    assert found.value.code == "too_large"


async def test_a_large_error_output_does_not_block_git(tmp_path: Path) -> None:
    script = "head -c 1000000 /dev/zero >&2; echo done"
    async with asyncio.timeout(LIMIT_SECONDS):
        out = await _skills(tmp_path)._run(
            ["sh", "-c", script], {"PATH": os.environ["PATH"]}, repo=None
        )
    assert out.strip() == "done"


async def test_a_cancel_kills_git(tmp_path: Path) -> None:
    """Review I5: a cancel kills git and waits for it."""
    pid_file = tmp_path / "pid"
    script = f"echo $$ > {pid_file}; exec sleep 60"
    task = asyncio.create_task(
        _skills(tmp_path)._run(
            ["sh", "-c", script], {"PATH": os.environ["PATH"]}, repo=None
        )
    )
    for _ in range(500):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.01)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
