"""Least-recently-used eviction of agent workspaces (task-50).

The out-of-scope cases of ``workspace.pin`` and ``workspace.unpin`` are in
``test_tool_executor.py`` (``WORKSPACE_CASES``). The sandbox case with a
real run is in ``test_sandbox.py``. The tool-result cases are in
``test_tool_results.py``.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from hagent_app.pipeline.turns.prompt import _workspace_line
from hagent_app.workspace import AgentWorkspace, WorkspaceError, Workspaces
from hagent_app.workspace import files as files_module
from hagent_app.workspace.files import disk_size
from hagent_app.workspace.usage import (
    MAX_PINS,
    Candidate,
    Survey,
    UseIndex,
    last_use,
    plan,
    report,
    short,
)
from hagent_app.workspace.usage import remove as usage_remove
from helpers.tools import Harness, harness

AGENT = "a" * 32
OTHER = "b" * 32
WS = {"tools__workspace": True}
KIB = 1024


def _workspaces(tmp_path: Path, max_entries: int = 10_000) -> Workspaces:
    return Workspaces(
        tmp_path / "data" / "workspaces", lambda: 1, max_entries=lambda: max_entries
    )


def _age(ws: AgentWorkspace, path: str, seconds_ago: float) -> None:
    """Set every time of a file to ``seconds_ago``: mtime, atime, record."""
    stamp = time.time() - seconds_ago
    os.utime(ws.root / path, (stamp, stamp))
    ws.index.touch(path, stamp)


async def _fill(ws: AgentWorkspace, ages: dict[str, float], size: int) -> None:
    for path, age in ages.items():
        await ws.write_bytes(path, b"x" * size)
        _age(ws, path, age)


def _names(ws: AgentWorkspace) -> set[str]:
    return {str(p.relative_to(ws.root)) for p in ws.root.rglob("*") if p.is_file()}


def _usage(root: Path) -> int:
    return disk_size(root.lstat()) + sum(disk_size(p.lstat()) for p in root.rglob("*"))


# ------------------------------------------------------------ order


async def test_eviction_removes_the_least_recently_used_files_first(
    tmp_path: Path,
) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"old.bin": 300, "mid.bin": 200, "new.bin": 100}, 300 * KIB)
    result = await ws.write_bytes("next.bin", b"y" * (300 * KIB))
    assert result["evicted"] == ["old.bin"]
    assert result["evicted_count"] == 1
    assert _names(ws) == {"mid.bin", "new.bin", "next.bin"}
    # Two more files need two more evictions, oldest first.
    result = await ws.write_bytes("big.bin", b"z" * (600 * KIB))
    assert result["evicted"] == ["mid.bin", "new.bin"]
    assert _usage(ws.root) <= ws.quota_bytes
    # The index forgets the evicted files.
    assert ws.index.last_use("old.bin") is None


async def test_an_app_read_makes_a_file_recently_used(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    # A read of the oldest file: the app records it, so b.bin goes first.
    await ws.read("a.bin", 0, 10)
    result = await ws.write_bytes("d.bin", b"y" * (300 * KIB))
    assert result["evicted"] == ["b.bin"]
    # A preview and a download count too.
    _age(ws, "a.bin", 500)
    await ws.preview("a.bin", 0, 10)
    assert (ws.index.last_use("a.bin") or 0) > time.time() - 5
    _age(ws, "a.bin", 500)
    await ws.note_use("a.bin")
    assert (ws.index.last_use("a.bin") or 0) > time.time() - 5


async def test_mtime_and_atime_count_for_access_that_the_app_cannot_see(
    tmp_path: Path,
) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    # Sandbox code read a.bin (atime) and wrote b.bin (mtime) a moment ago.
    now = time.time()
    old = now - 300
    os.utime(ws.root / "a.bin", (now, old))
    os.utime(ws.root / "b.bin", (old, now))
    result = await ws.write_bytes("d.bin", b"y" * (300 * KIB))
    assert result["evicted"] == ["c.bin"]


def test_a_time_in_the_future_counts_as_now(tmp_path: Path) -> None:
    file = tmp_path / "f"
    file.write_bytes(b"1")
    future = time.time() + 10 * 365 * 86_400
    os.utime(file, (future, future))
    now = time.time()
    assert last_use(file.stat(), None, now) == now
    assert last_use(file.stat(), future, now) == now


def test_the_plan_takes_the_files_of_the_last_run_last() -> None:
    survey = Survey(
        used=1000,
        entries=3,
        candidates=[
            Candidate("run.bin", "run.bin", 400, 1.0, 1, late=True),
            Candidate("old.bin", "old.bin", 400, 5.0, 2),
            Candidate("new.bin", "new.bin", 400, 9.0, 3),
        ],
        present=set(),
        complete=True,
    )
    chosen = plan(survey, need_bytes=0, need_entries=0, quota=300, max_entries=10)
    assert chosen is not None
    assert [c.path for c in chosen] == ["old.bin", "new.bin"]
    assert plan(survey, need_bytes=0, need_entries=0, quota=2000, max_entries=10) == []
    assert (
        plan(survey, need_bytes=900, need_entries=0, quota=50, max_entries=10) is None
    )


# ------------------------------------------------------------ protection


async def test_pinned_files_folders_and_keep_are_never_evicted(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(
        ws,
        {
            "keep/a.bin": 900,
            "pinned.bin": 800,
            "data/b.bin": 700,
            "free.bin": 100,
        },
        200 * KIB,
    )
    assert (await ws.pin("pinned.bin"))["changed"] is True
    assert (await ws.pin("data"))["changed"] is True
    assert (await ws.pin("keep/a.bin"))["by"] == "keep"
    result = await ws.write_bytes("next.bin", b"y" * (300 * KIB))
    assert result["evicted"] == ["free.bin"]
    # Nothing else may go: the next large write fails and removes nothing.
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("huge.bin", b"y" * (500 * KIB))
    assert err.value.code == "workspace_quota"
    assert "pinned, under keep/" in err.value.message
    assert _names(ws) == {"keep/a.bin", "pinned.bin", "data/b.bin", "next.bin"}
    # Unpinned, the oldest pinned file goes first.
    await ws.unpin("pinned.bin")
    result = await ws.write_bytes("huge.bin", b"y" * (200 * KIB))
    assert result["evicted"] == ["pinned.bin"]
    with pytest.raises(WorkspaceError, match="always pinned"):
        await ws.unpin("keep/a.bin")


async def test_the_file_being_written_and_the_copy_source_stay(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"target.bin": 900, "source.bin": 800, "c.bin": 100}, 300 * KIB)
    # A replace of the oldest file: it is not a candidate, c.bin goes.
    result = await ws.write_bytes("target.bin", b"y" * (600 * KIB))
    assert result["evicted"] == ["source.bin"]
    await ws.write_bytes("source.bin", b"s" * (100 * KIB))
    _age(ws, "source.bin", 2000)
    _age(ws, "target.bin", 50)
    # A copy never evicts its source, even when the source is the oldest.
    result = await ws.copy("source.bin", "copy.bin")
    assert "source.bin" not in result.get("evicted", [])
    assert (ws.root / "copy.bin").read_bytes() == b"s" * (100 * KIB)


async def test_not_enough_to_evict_changes_nothing(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 200, "b.bin": 100}, 300 * KIB)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("big.bin", b"y" * (2000 * KIB))
    assert err.value.code == "workspace_quota"
    assert "Nothing was written" in err.value.message
    assert _names(ws) == {"a.bin", "b.bin"}


async def test_the_off_setting_refuses_and_evicts_nothing(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT, eviction="off")
    await _fill(ws, {"a.bin": 200, "b.bin": 100}, 400 * KIB)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("c.bin", b"y" * (400 * KIB))
    assert err.value.code == "workspace_quota"
    assert "Eviction" not in err.value.message
    assert _names(ws) == {"a.bin", "b.bin"}
    assert await ws.evict_after_run({"a.bin"}) == []
    assert (await ws.listing())["eviction"] == "off"


async def test_the_entry_limit_evicts_files_too(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path, max_entries=4).get(AGENT)
    await _fill(ws, {"a/one.csv": 300, "two.csv": 200, "three.csv": 100}, 1)
    # Four entries: a, a/one.csv, two.csv, three.csv. A new file needs one.
    result = await ws.write_bytes("four.csv", b"4")
    # The eviction also removes the folder that it left empty.
    assert result["evicted"] == ["a/one.csv"]
    assert not (ws.root / "a").exists()
    assert _names(ws) == {"two.csv", "three.csv", "four.csv"}
    # A write into a new folder needs two entries: three plus two is one
    # too many.
    result = await ws.write_bytes("b/five.csv", b"5")
    assert result["evicted"] == ["two.csv"]


async def test_eviction_keeps_the_folders_of_the_write(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path, max_entries=3).get(AGENT)
    await _fill(ws, {"d/old.csv": 300}, 1)
    await _fill(ws, {"x.csv": 100}, 1)
    # d/old.csv goes, but d stays: the write goes into it.
    result = await ws.write_bytes("d/new.csv", b"n")
    assert result["evicted"] == ["d/old.csv"]
    assert (ws.root / "d" / "new.csv").read_bytes() == b"n"


async def test_eviction_never_leaves_the_workspace(tmp_path: Path) -> None:
    workspaces = _workspaces(tmp_path)
    ws = workspaces.get(AGENT)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"s" * (300 * KIB))
    other = workspaces.get(OTHER)
    await other.write_bytes("theirs.bin", b"t" * (300 * KIB))
    _age(other, "theirs.bin", 10_000)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    # Sandbox code planted links: a symlink to a folder and one to a file.
    (ws.root / "dirlink").symlink_to(outside, target_is_directory=True)
    (ws.root / "filelink").symlink_to(outside / "secret.bin")
    old = time.time() - 50_000
    os.utime(ws.root / "dirlink", (old, old), follow_symlinks=False)
    os.utime(ws.root / "filelink", (old, old), follow_symlinks=False)
    result = await ws.write_bytes("d.bin", b"y" * (300 * KIB))
    # The links are entries of the workspace: eviction removes the links
    # themselves, never what they point to.
    assert "dirlink" in result["evicted"]
    assert (outside / "secret.bin").read_bytes() == b"s" * (300 * KIB)
    assert (other.root / "theirs.bin").exists()


# ------------------------------------------------------------ concurrency


async def test_a_write_waits_for_a_running_sandbox(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    # The sandbox holds the lock for the whole run (sandbox/service.py).
    async with ws.lock:
        task = asyncio.create_task(ws.write_bytes("d.bin", b"y" * (300 * KIB)))
        await asyncio.sleep(0.05)
        # While the run goes on, the write evicts nothing.
        assert not task.done()
        assert _names(ws) == {"a.bin", "b.bin", "c.bin"}
        (ws.root / "run.bin").write_bytes(b"r")
    result = await task
    assert result["evicted"] == ["a.bin"]
    assert (ws.root / "run.bin").exists()


async def test_parallel_writes_with_eviction_stay_within_the_quota(
    tmp_path: Path,
) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    results = await asyncio.gather(
        *(ws.write_bytes(f"f{i}.bin", b"x" * (300 * KIB)) for i in range(8)),
        return_exceptions=True,
    )
    assert not [r for r in results if isinstance(r, BaseException)]
    evicted = [p for r in results if isinstance(r, dict) for p in r.get("evicted", [])]
    # Each file goes at most once, and three files stay.
    assert len(evicted) == len(set(evicted)) == 5
    assert len(_names(ws)) == 3
    assert _names(ws).isdisjoint(evicted)
    assert _usage(ws.root) <= ws.quota_bytes


async def test_evict_after_run_needs_the_lock_and_takes_run_files_last(
    tmp_path: Path,
) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"old.bin": 100}, 300 * KIB)
    with pytest.raises(RuntimeError):
        await ws.evict_after_run(set())
    async with ws.lock:
        # The run wrote two files and passed the quota.
        (ws.root / "run1.bin").write_bytes(b"1" * (500 * KIB))
        (ws.root / "run2.bin").write_bytes(b"2" * (540 * KIB))
        stamp = time.time() - 5000
        for name in ("run1.bin", "run2.bin"):
            os.utime(ws.root / name, (stamp, stamp))
        evicted = await ws.evict_after_run({"run1.bin", "run2.bin"})
    # old.bin is newer than the run files, but it goes first.
    assert evicted == ["old.bin", "run1.bin"]
    assert _usage(ws.root) <= ws.quota_bytes


# ------------------------------------------------------------ the use index


async def test_the_index_is_outside_the_workspace_and_survives_a_restart(
    tmp_path: Path,
) -> None:
    workspaces = _workspaces(tmp_path)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.bin", b"1")
    await ws.write_bytes("dir/b.bin", b"2")
    await ws.pin("a.bin")
    file = tmp_path / "data" / "workspace-index" / f"{AGENT}.json"
    assert file.exists()
    assert not file.is_relative_to(ws.root)
    saved = json.loads(file.read_text())
    assert saved["pins"] == ["a.bin"]
    assert set(saved["used"]) == {"a.bin", "dir/b.bin"}
    again = _workspaces(tmp_path).get(AGENT)
    # The index loads in a worker thread on the first call.
    assert again.index.pins == []
    await again.index.load()
    assert again.index.pins == ["a.bin"]
    assert again.index.last_use("dir/b.bin") is not None
    listing = await again.listing()
    assert listing["pins"] == ["a.bin"]
    by_path = {f["path"]: f for f in listing["files"]}
    assert by_path["a.bin"]["pinned"] is True
    assert by_path["dir/b.bin"]["pinned"] is False
    assert by_path["dir/b.bin"]["last_used"] is not None
    assert by_path["dir"]["last_used"] is None


async def test_delete_clear_and_remove_clean_the_index(tmp_path: Path) -> None:
    workspaces = _workspaces(tmp_path)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("dir/a.bin", b"1")
    await ws.write_bytes("dir/b.bin", b"2")
    await ws.write_bytes("c.bin", b"3")
    await ws.pin("dir")
    await ws.delete("dir")
    assert ws.index.pins == []
    assert ws.index.snapshot().keys() == {"c.bin"}
    await ws.pin("c.bin")
    await ws.clear()
    assert ws.index.pins == []
    assert ws.index.snapshot() == {}
    await ws.write_bytes("d.bin", b"4")
    file = workspaces.index_dir / f"{AGENT}.json"
    assert file.exists()
    await workspaces.remove(AGENT)
    assert not file.exists()
    # An index file of a deleted agent goes at start.
    stale = workspaces.index_dir / f"{OTHER}.json"
    stale.write_text("{}")
    await workspaces.remove_orphans(set())
    assert not stale.exists()


def test_the_index_is_bounded(tmp_path: Path) -> None:
    index = UseIndex(tmp_path / "i.json", max_records=10)
    for number in range(50):
        index.touch(f"f{number}", float(number))
    assert len(index.snapshot()) <= 11
    assert index.last_use("f49") == 49.0
    assert index.last_use("f0") is None
    index.keep_only({"f49"})
    assert index.snapshot() == {"f49": 49.0}
    for number in range(MAX_PINS):
        index.pin(f"p{number}")
    with pytest.raises(ValueError, match="at most"):
        index.pin("one-more")


def test_a_broken_index_file_is_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    file = tmp_path / "i.json"
    file.write_text("not json")
    broken = UseIndex(file)
    broken.load_sync()
    assert broken.snapshot() == {}
    future = time.time() + 86_400
    file.write_text(json.dumps({"version": 1, "used": {"a": future}, "pins": [1]}))
    index = UseIndex(file)
    index.load_sync()
    assert (index.last_use("a") or 0) <= time.time()
    assert index.pins == []
    assert "not valid or above the limit" in caplog.text


async def test_pin_needs_an_existing_path(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    with pytest.raises(WorkspaceError) as err:
        await ws.pin("missing.bin")
    assert err.value.code == "not_found"
    with pytest.raises(WorkspaceError) as err:
        await ws.pin("../x")
    assert err.value.code == "workspace_path"
    assert ws.index.pins == []


# ------------------------------------------------------------ tools


@pytest.fixture
async def h(tmp_path: Path):  # type: ignore[no-untyped-def]
    async with harness(tmp_path) as value:
        yield value


async def test_pin_and_unpin_tools_and_the_copy_result(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert h.workspaces is not None
    ws = h.workspaces.for_agent(agent)
    await ws.write_bytes("a.bin", b"x" * (500 * KIB))
    await ws.write_bytes("b.bin", b"y" * (300 * KIB))
    _age(ws, "a.bin", 1000)
    _age(ws, "b.bin", 900)
    pinned = await h.call(agent, "workspace.pin", {"path": "a.bin"})
    assert pinned.ok, pinned.error
    assert pinned.data["pins"] == ["a.bin"]
    # The copy cannot evict the pinned file or its own source.
    copy = await h.call(
        agent, "workspace.copy", {"source": "b.bin", "destination": "c.bin"}
    )
    assert not copy.ok
    assert copy.error_code == "workspace_quota"
    unpinned = await h.call(agent, "workspace.unpin", {"path": "a.bin"})
    assert unpinned.ok, unpinned.error
    assert unpinned.data["pins"] == []
    copy = await h.call(
        agent, "workspace.copy", {"source": "b.bin", "destination": "c.bin"}
    )
    assert copy.ok, copy.error
    assert copy.data["evicted"] == ["a.bin"]
    listing = await h.call(agent, "workspace.list", {})
    assert listing.data["eviction"] == "lru"


async def test_output_file_result_lists_evicted_files(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert h.workspaces is not None
    ws = h.workspaces.for_agent(agent)
    # Fill the quota up to the last bytes, so that even a tiny output file
    # (an empty search result) needs an eviction. The first write makes the
    # workspace folder, and the quota counts it: one block on ext4, none on
    # tmpfs. So the fill leaves room for a folder of this file system
    # (TASK-211).
    probe = ws.root.parent / "folder-probe"
    probe.mkdir(parents=True)
    folder = disk_size(probe.lstat())
    probe.rmdir()
    await ws.write_bytes("old.bin", b"x" * (ws.quota_bytes - folder - 64))
    _age(ws, "old.bin", 1000)
    result = await h.call(
        agent, "memory.search", {"query": "q", "output_file": "h.json"}
    )
    assert result.ok, result.error
    assert result.data["written"] is True
    assert result.data["evicted"] == ["old.bin"]


# ------------------------------------------------------------ review fixes


async def test_a_failure_after_eviction_reports_and_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes: list[str] = []
    workspaces = Workspaces(
        tmp_path / "data" / "workspaces", lambda: 1, on_change=changes.append
    )
    ws = workspaces.get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    changes.clear()

    def no_space(_fd: int, _data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(files_module, "_write_all", no_space)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("d.bin", b"y" * (300 * KIB))
    assert err.value.code == "workspace_error"
    assert err.value.evicted == ("a.bin",)
    assert "eviction removed 1 least recently used files: 'a.bin'" in err.value.message
    assert ws.index.last_use("a.bin") is None
    assert changes == [AGENT]
    assert _names(ws) == {"b.bin", "c.bin"}


async def test_a_skipped_removal_still_reports_what_went(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    real = usage_remove

    def skip_b(root_fd: int, root_dev: int, candidate: Candidate, keep: Any) -> bool:
        if candidate.text == "b.bin":
            return False  # for example, sandbox code swapped the file
        return real(root_fd, root_dev, candidate, keep)

    monkeypatch.setattr(files_module, "remove", skip_b)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("d.bin", b"y" * (600 * KIB))
    assert err.value.code == "workspace_quota"
    assert err.value.evicted == ("a.bin",)
    assert ws.index.last_use("a.bin") is None


async def test_runaway_order_takes_the_run_files_first(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"old.bin": 5000}, 300 * KIB)
    async with ws.lock:
        for name in ("run1.bin", "run2.bin"):
            (ws.root / name).write_bytes(b"r" * (400 * KIB))
        evicted = await ws.evict_after_run({"run1.bin", "run2.bin"}, runaway=True)
    assert evicted == ["run1.bin"]
    assert (ws.root / "old.bin").exists()


async def test_note_run_files_makes_old_times_count_as_now(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"old.bin": 3600}, 300 * KIB)
    (ws.root / "unpacked.bin").write_bytes(b"u" * (300 * KIB))
    os.utime(ws.root / "unpacked.bin", (946_684_800, 946_684_800))
    await ws.note_run_files({"unpacked.bin", "bad\\xff.bin"})
    assert ws.index.last_use("bad\\xff.bin") is None
    await _fill(ws, {"mid.bin": 100}, 300 * KIB)
    result = await ws.write_bytes("next.bin", b"n" * (300 * KIB))
    assert result["evicted"] == ["old.bin"]


async def test_pin_changes_are_synced_and_writes_are_debounced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    workspaces = _workspaces(tmp_path)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.bin", b"1")
    assert synced == []
    await ws.pin("a.bin")
    # The file and its folder.
    assert len(synced) == 2
    file = workspaces.index_dir / f"{AGENT}.json"
    # A write within SAVE_SECONDS does not save at once.
    await ws.write_bytes("b.bin", b"2")
    assert "b.bin" not in json.loads(file.read_text())["used"]
    await workspaces.flush()
    assert "b.bin" in json.loads(file.read_text())["used"]
    await ws.delete("a.bin")
    assert len(synced) >= 5
    assert json.loads(file.read_text())["pins"] == []


async def test_a_corrupt_index_moves_aside_and_is_never_overwritten(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    workspaces = _workspaces(tmp_path)
    workspaces.index_dir.mkdir(parents=True)
    file = workspaces.index_dir / f"{AGENT}.json"
    file.write_text('{"version": 1, "pins": ["keep-me"')
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.bin", b"1")
    [aside] = list(workspaces.index_dir.glob(f"{AGENT}.json.corrupt-*"))
    assert "keep-me" in aside.read_text()
    assert "not valid" in caplog.text
    # An index that cannot be read stays as it is.
    other = workspaces.index_dir / f"{OTHER}.json"
    other.mkdir()
    ows = workspaces.get(OTHER)
    await ows.write_bytes("b.bin", b"2")
    await ows.pin("b.bin")
    await workspaces.flush()
    assert other.is_dir()
    assert "does not change it" in caplog.text


async def test_a_complete_survey_drops_pins_of_vanished_paths(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    await ws.pin("b.bin")
    # Sandbox code renamed the pinned file.
    (ws.root / "b.bin").rename(ws.root / "moved.bin")
    await ws.write_bytes("d.bin", b"y" * (300 * KIB))
    assert ws.index.pins == []


async def test_an_unreadable_folder_stops_eviction_and_keeps_records(
    tmp_path: Path,
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    ws = _workspaces(tmp_path).get(AGENT)
    await _fill(ws, {"a.bin": 300, "b.bin": 200, "c.bin": 100}, 300 * KIB)
    locked = ws.root / "locked"
    locked.mkdir()
    (locked / "x").write_bytes(b"x")
    locked.chmod(0)
    try:
        with pytest.raises(WorkspaceError) as err:
            await ws.write_bytes("d.bin", b"y" * (300 * KIB))
        assert err.value.code == "workspace_quota"
        assert ws.index.last_use("a.bin") is not None
        assert _names(ws) >= {"a.bin", "b.bin", "c.bin"}
    finally:
        locked.chmod(0o700)


async def test_remove_deletes_the_index_without_reading_it(tmp_path: Path) -> None:
    workspaces = _workspaces(tmp_path)
    await workspaces.get(AGENT).write_bytes("a.bin", b"1")
    workspaces.index_dir.mkdir(parents=True, exist_ok=True)
    file = workspaces.index_dir / f"{AGENT}.json"
    file.write_text("not json")
    await workspaces.remove(AGENT)
    assert list(workspaces.index_dir.iterdir()) == []


async def test_sweep_removes_left_over_index_saves(tmp_path: Path) -> None:
    workspaces = _workspaces(tmp_path)
    workspaces.index_dir.mkdir(parents=True)
    temp = workspaces.index_dir / f".{AGENT}.json.ab12cd34"
    temp.write_text("{}")
    aside = workspaces.index_dir / f"{AGENT}.json.corrupt-1"
    aside.write_text("{}")
    assert await workspaces.sweep() >= 1
    assert not temp.exists()
    assert aside.exists()


def test_long_names_are_cut_in_reports() -> None:
    name = "d/" * 150 + "f.bin"
    assert len(short(name)) == 200
    assert short(name).endswith("...")
    assert report([name])["evicted"] == [short(name)]
    assert short("a.bin") == "a.bin"


async def test_pin_under_keep_has_the_same_shape(tmp_path: Path) -> None:
    ws = _workspaces(tmp_path).get(AGENT)
    await ws.write_bytes("x.bin", b"1")
    await ws.pin("x.bin")
    result = await ws.pin("keep/notes.txt")
    assert result == {
        "pinned": "keep/notes.txt",
        "changed": False,
        "by": "keep",
        "pins": ["x.bin"],
    }
    assert set(await ws.pin("x.bin")) == set(result)


def test_the_prompt_names_keep_pins_and_eviction() -> None:
    assert "keep/" in _workspace_line("lru")
    assert "workspace.pin" in _workspace_line("lru")
    assert "fails" in _workspace_line("off")
