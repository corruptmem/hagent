"""The analysis workspace (task-35): files, quota, output files and tools.

The out-of-scope cases of the output file and the workspace tools are in
``test_tool_executor.py`` (``WORKSPACE_CASES``). This file tests the path
rules on disk, the quota, the content of the output files and the
management routes.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientPayloadError
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.definition import AgentDefinition
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.workspace import (
    AgentWorkspace,
    WorkspaceError,
    Workspaces,
    WorkspacesComponent,
    check_path,
)
from hagent_app.workspace import component as component_module
from hagent_app.workspace import files as files_module
from hagent_app.workspace.files import disk_size
from hagent_app.workspace.output import encode_rows, history_rows, statistics_rows
from helpers.tools import Harness, RecordingGate, harness

AGENT = "a" * 32
OTHER = "b" * 32
WS = {"tools__workspace": True}
READ_ALL = {"tools__ha": {"level": "read", "scope": {"all": True}}}
READ_HALL = {"tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}}}


def disk_usage(root: Path) -> int:
    """The quota size of the workspace: every entry and the folder itself.

    An entry counts with its disk blocks when they pass its size (review-36
    H1, review-36b H1-a), so a small file counts one block, and a folder
    counts its blocks.
    """
    return disk_size(root.lstat()) + sum(
        disk_size(p.lstat())
        for p in root.rglob("*")
        if not (
            p.name.startswith(".hagent-tmp-") and p.is_file() and not p.is_symlink()
        )
    )


def _workspace(
    tmp_path: Path, quota_mb: int = 1, eviction: str = "off"
) -> AgentWorkspace:
    """A workspace. Eviction is off by default here: these tests check the
    refuse-on-full rule. ``test_workspace_eviction.py`` tests eviction."""
    return Workspaces(tmp_path / "workspaces", lambda: quota_mb).get(
        AGENT, eviction=eviction
    )


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


# ------------------------------------------------------------- path rules


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../x.csv",
        "a/../../x.csv",
        "a//b.csv",
        "./a.csv",
        "a/./b.csv",
        "",
        "a\\b.csv",
        "a/b/c/d/e/f/g/h/i.csv",
        "~/x.csv",
        ".hagent-tmp-1",
    ],
)
def test_check_path_refuses_paths_that_can_leave(path: str) -> None:
    with pytest.raises(ValueError, match=r"path|name"):
        check_path(path)


def test_check_path_accepts_a_relative_path() -> None:
    assert check_path("history/kitchen 1.csv") == "history/kitchen 1.csv"


async def test_write_read_list_and_delete(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    result = await ws.write_bytes("data/a.csv", b"x,y\n1,2\n")
    # used_bytes also counts the folders (review-36b H1-a).
    assert result["path"] == "data/a.csv"
    assert result["bytes"] == 8
    assert result["used_bytes"] >= 8
    assert (ws.root / "data" / "a.csv").read_bytes() == b"x,y\n1,2\n"
    listing = await ws.listing()
    assert [(f["path"], f["kind"], f["size"]) for f in listing["files"]] == [
        ("data", "dir", 0),
        ("data/a.csv", "file", 8),
    ]
    assert listing["used_bytes"] == disk_usage(ws.root) >= 8
    assert listing["quota_bytes"] == 1024 * 1024
    read = await ws.read("data/a.csv")
    assert read["content"] == "x,y\n1,2\n"
    assert read["truncated"] is False
    assert await ws.delete("data") == {"deleted": "data", "kind": "dir"}
    assert not (ws.root / "data").exists()


async def test_clipped_read_ends_at_a_line_break(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    await ws.write_bytes("a.csv", b"line1\nline2\nline3\n")
    first = await ws.read("a.csv", 0, 10)
    assert first["content"] == "line1\n"
    assert first["truncated"] is True
    assert first["next_offset"] == 6
    second = await ws.read("a.csv", first["next_offset"], 100)
    assert second["content"] == "line2\nline3\n"
    assert second["next_offset"] is None


async def test_a_symlinked_file_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    ws.root.mkdir(parents=True)
    (ws.root / "link.txt").symlink_to(secret)
    with pytest.raises(WorkspaceError) as err:
        await ws.read("link.txt")
    assert err.value.code == "workspace_path"
    with pytest.raises(WorkspaceError):
        await ws.check("link.txt")
    with pytest.raises(WorkspaceError):
        await ws.copy("link.txt", "copy.txt")
    # A write replaces the link itself, never the target.
    await ws.write_bytes("link.txt", b"new")
    assert secret.read_text() == "secret"
    assert not (ws.root / "link.txt").is_symlink()


async def test_a_symlinked_folder_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    ws.root.mkdir(parents=True)
    (ws.root / "link").symlink_to(outside, target_is_directory=True)
    for call in (
        ws.read("link/secret.txt"),
        ws.write_bytes("link/new.txt", b"x"),
        ws.delete("link/secret.txt"),
        ws.check("link/new.txt"),
    ):
        with pytest.raises(WorkspaceError) as err:
            await call
        assert err.value.code == "workspace_path"
    assert sorted(p.name for p in outside.iterdir()) == ["secret.txt"]
    # Delete removes the link, not the folder that it points to.
    await ws.delete("link")
    assert (outside / "secret.txt").exists()


async def test_a_workspace_folder_that_is_a_symlink_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    ws.root.parent.mkdir(parents=True)
    ws.root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkspaceError):
        await ws.write_bytes("a.csv", b"x")
    assert list(outside.iterdir()) == []


async def test_a_fifo_is_not_read(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.root.mkdir(parents=True)
    os.mkfifo(ws.root / "pipe")
    with pytest.raises(WorkspaceError) as err:
        await asyncio.wait_for(ws.read("pipe"), 5)
    assert err.value.code == "not_a_file"
    listing = await ws.listing()
    assert listing["files"][0]["kind"] == "other"


async def test_a_write_over_the_quota_writes_nothing(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, quota_mb=1)
    await ws.write_bytes("a.bin", b"x" * 600_000)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("b.bin", b"y" * 600_000)
    assert err.value.code == "workspace_quota"
    assert "Nothing was written" in err.value.message
    assert sorted(p.name for p in ws.root.iterdir()) == ["a.bin"]
    # A replace counts the new size, not the old and the new together.
    await ws.write_bytes("a.bin", b"z" * 1_000_000)
    with pytest.raises(WorkspaceError):
        await ws.copy("a.bin", "c.bin")
    assert sorted(p.name for p in ws.root.iterdir()) == ["a.bin"]


async def test_parallel_writes_cannot_pass_the_quota(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, quota_mb=1)
    results = await asyncio.gather(
        *(ws.write_bytes(f"f{i}.bin", b"x" * 300_000) for i in range(5)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, WorkspaceError) for r in results) == 2
    assert await ws.usage() == disk_usage(ws.root) >= 900_000


async def test_clear_remove_and_orphans(tmp_path: Path) -> None:
    changes: list[str] = []
    workspaces = Workspaces(tmp_path / "w", lambda: 1, on_change=changes.append)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a/b.csv", b"1")
    await ws.write_bytes("c.csv", b"1")
    assert await ws.clear() == 2
    assert list(ws.root.iterdir()) == []
    await workspaces.get(OTHER).write_bytes("x.csv", b"1")
    assert await workspaces.remove_orphans({AGENT}) == [OTHER]
    assert not (workspaces.base / OTHER).exists()
    assert await workspaces.remove(AGENT) is True
    assert not ws.root.exists()
    assert await workspaces.remove("../etc") is False
    assert AGENT in changes and OTHER in changes


def test_an_agent_id_must_be_hexadecimal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="agent ID"):
        Workspaces(tmp_path, lambda: 1).get("../x")


async def test_workspace_gives_a_pydantic_ai_workspace(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    await ws.write_bytes("a.txt", b"hello")
    shared = ws.workspace
    assert await shared.working_dir() == str(ws.root.resolve())
    assert await shared.read_text(str(ws.root / "a.txt")) == "hello"


# ------------------------------------------------------------ the formats


def test_history_rows_use_iso_times() -> None:
    rows = history_rows(
        {"light.hall": [{"s": "on", "lu": 1_700_000_000.0}, {"s": "off", "lu": 1.0}]}
    )
    assert rows[0] == {
        "entity_id": "light.hall",
        "state": "on",
        "last_changed": "2023-11-14T22:13:20+00:00",
        "last_updated": "2023-11-14T22:13:20+00:00",
    }


def test_statistics_rows_use_iso_times() -> None:
    rows = statistics_rows({"sensor.t": [{"start": 1_700_000_000_000, "mean": 2}]})
    assert rows == [
        {"statistic_id": "sensor.t", "start": "2023-11-14T22:13:20+00:00", "mean": 2}
    ]


def test_csv_puts_nested_values_in_json_cells() -> None:
    encoded = encode_rows(
        [{"a": 1, "b": {"x": [1]}}, {"a": 2, "c": None}], "csv", time_keys=()
    )
    assert encoded.data.decode() == 'a,b,c\n1,"{""x"": [1]}",\n2,,\n'
    assert encoded.summary["columns"] == ["a", "b", "c"]
    assert encoded.summary["rows"] == 2


# ----------------------------------------------------- tools: output files


def _files(h: Harness, agent_id: str) -> dict[str, bytes]:
    assert h.workspaces is not None
    root = h.workspaces.base / agent_id
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


async def test_history_output_file_holds_only_permitted_entities(h: Harness) -> None:
    h.ha.handlers["history/history_during_period"] = lambda _ha, _m: {
        "light.hall": [{"s": "on", "lu": 1_700_000_000.0}],
        "lock.front": [{"s": "unlocked", "lu": 1_700_000_100.0}],
    }
    agent = await h.agent(**WS, **READ_HALL)
    result = await h.call(
        agent,
        "ha.get_history",
        {
            "entity_ids": ["light.hall"],
            "start": "2026-11-01T00:00:00Z",
            "output_file": "data/hall.csv",
        },
    )
    assert result.ok, result.error
    assert result.data["output_file"] == "data/hall.csv"
    assert result.data["rows"] == 1
    assert result.data["columns"] == [
        "entity_id",
        "state",
        "last_changed",
        "last_updated",
    ]
    assert result.data["time_range"]["start"] == "2023-11-14T22:13:20+00:00"
    assert result.data["entities"] == ["light.hall"]
    assert "unlocked" not in json.dumps(result.data)
    assert "lock.front" not in json.dumps(result.data)
    content = _files(h, agent.id)["data/hall.csv"].decode()
    assert "lock.front" not in content
    assert list(csv.reader(io.StringIO(content)))[1][:2] == ["light.hall", "on"]
    # The audit request names the output file; the HA command does not.
    [command] = h.ha.commands_of("history/history_during_period")
    assert "output_file" not in command


async def test_statistics_output_file_as_json(h: Harness) -> None:
    agent = await h.agent(**WS, **READ_ALL)
    result = await h.call(
        agent,
        "ha.get_statistics",
        {
            "statistic_ids": ["light.hall"],
            "start": "2026-11-01T00:00:00Z",
            "output_file": "s.json",
        },
    )
    assert result.ok, result.error
    assert result.data["format"] == "json"
    data = json.loads(_files(h, agent.id)["s.json"])
    assert data == [{"statistic_id": "light.hall", "mean": 1.0}]


async def test_without_output_file_the_tool_returns_the_data(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    result = await h.call(
        agent,
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": "2026-11-01T00:00:00Z"},
    )
    assert result.ok
    assert set(result.data) == {"light.hall"}


async def test_a_dry_run_writes_no_file(h: Harness) -> None:
    agent = await h.agent(**WS, **READ_HALL)
    result = await h.call(
        agent,
        "ha.get_history",
        {
            "entity_ids": ["light.hall"],
            "start": "2026-11-01T00:00:00Z",
            "output_file": "h.csv",
        },
        dry_run=True,
    )
    assert result.ok
    assert result.data["written"] is False
    assert result.data["dry_run"] is True
    assert h.workspace_files() == []


async def test_an_output_over_the_quota_fails_and_writes_nothing(h: Harness) -> None:
    big = [{"s": "x" * 1000, "lu": float(i)} for i in range(2000)]
    h.ha.handlers["history/history_during_period"] = lambda _ha, _m: {"light.hall": big}
    agent = await h.agent(**WS, **READ_HALL)
    result = await h.call(
        agent,
        "ha.get_history",
        {
            "entity_ids": ["light.hall"],
            "start": "2026-11-01T00:00:00Z",
            "output_file": "h.csv",
        },
    )
    assert not result.ok
    assert result.error_code == "workspace_quota"
    assert h.workspace_files() == []


async def test_definition_quota_overrides_the_default(h: Harness) -> None:
    big = [{"s": "x" * 1000, "lu": float(i)} for i in range(2000)]
    h.ha.handlers["history/history_during_period"] = lambda _ha, _m: {"light.hall": big}
    agent = await h.agent(**WS, **READ_HALL, workspace__quota_mb=5)
    result = await h.call(
        agent,
        "ha.get_history",
        {
            "entity_ids": ["light.hall"],
            "start": "2026-11-01T00:00:00Z",
            "output_file": "h.csv",
        },
    )
    assert result.ok, result.error
    assert result.data["rows"] == 2000


async def test_memory_tools_write_output_files(h: Harness) -> None:
    agent = await h.agent(**WS)
    h.history.owners["c" * 32] = agent.id
    h.history.owners["r1"] = agent.id
    turn = await h.call(
        agent, "memory.read_turn", {"turn_id": "c" * 32, "output_file": "t.json"}
    )
    assert turn.ok, turn.error
    assert ("read_turn", agent.id, "c" * 32, True) in h.history.calls
    assert json.loads(_files(h, agent.id)["t.json"]) == {"turn_id": "c" * 32}
    csv_turn = await h.call(
        agent, "memory.read_turn", {"turn_id": "c" * 32, "output_file": "t.csv"}
    )
    assert csv_turn.error_code == "output_format"
    stats = await h.call(
        agent, "memory.rule_stats", {"rule_id": "r1", "output_file": "r.json"}
    )
    assert stats.ok
    assert stats.data["keys"] == ["fires"]
    search = await h.call(
        agent, "memory.search", {"query": "q", "output_file": "hits.csv"}
    )
    assert search.ok
    assert search.data["rows"] == 0


async def test_export_invocations_uses_the_invocation_agent(h: Harness) -> None:
    agent = await h.agent(**WS)
    h.history.invocation_rows = [
        {
            "invocation_id": "i1",
            "source": "chat",
            "created_at": "2026-11-02T10:00:00+00:00",
            "status": "ok",
            "cost_usd": 0.01,
            "tool_calls": [{"tool": "ha.get_state", "ok": True}],
        }
    ]
    result = await h.call(
        agent,
        "memory.export_invocations",
        {
            "since": "2026-11-01T00:00:00Z",
            "until": "2026-11-03T00:00:00Z",
            "output_file": "inv.csv",
        },
    )
    assert result.ok, result.error
    assert result.data["rows"] == 1
    assert result.data["time_range"] == {
        "start": "2026-11-02T10:00:00+00:00",
        "end": "2026-11-02T10:00:00+00:00",
    }
    [call] = [c for c in h.history.calls if c[0] == "invocations"]
    assert call[1] == agent.id
    assert call[2] == "2026-11-01T00:00:00+00:00"
    rows = list(csv.DictReader(io.StringIO(_files(h, agent.id)["inv.csv"].decode())))
    assert json.loads(rows[0]["tool_calls"]) == [{"ok": True, "tool": "ha.get_state"}]


async def test_export_invocations_checks_the_range(h: Harness) -> None:
    agent = await h.agent(**WS)
    for args in (
        {"since": "2026-11-01T00:00:00", "output_file": "a.csv"},
        {
            "since": "2026-11-02T00:00:00Z",
            "until": "2026-11-01T00:00:00Z",
            "output_file": "a.csv",
        },
        {
            "since": "2024-01-01T00:00:00Z",
            "until": "2026-01-01T00:00:00Z",
            "output_file": "a.csv",
        },
    ):
        result = await h.call(agent, "memory.export_invocations", args)
        assert result.error_code == "invalid_arguments"
    assert h.store_calls() == []


async def test_knowledge_read_copies_the_full_file(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert agent.private_store is not None
    store = agent.private_store.id
    text = "day,kwh\n" + "".join(f"{i},{i * 2}\n" for i in range(5000))
    h.knowledge.contents[(store, "data/energy.csv")] = {"content": text, "version": 3}
    result = await h.call(
        agent,
        "knowledge.read",
        {"store_id": store, "path": "data/energy.csv", "output_file": "energy.csv"},
    )
    assert result.ok, result.error
    assert result.data["columns"] == ["day", "kwh"]
    assert result.data["rows"] == 5000
    assert result.data["source"]["version"] == 3
    assert _files(h, agent.id)["energy.csv"].decode() == text
    section = await h.call(
        agent,
        "knowledge.read",
        {
            "store_id": store,
            "path": "data/energy.csv",
            "section": "part 2",
            "output_file": "e.csv",
        },
    )
    assert section.error_code == "invalid_arguments"


async def test_knowledge_list_writes_the_items(h: Harness) -> None:
    agent = await h.agent(**WS)
    result = await h.call(agent, "knowledge.list", {"output_file": "stores.json"})
    assert result.ok, result.error
    assert result.data["rows"] == 1


# ------------------------------------------------------- workspace tools


async def test_workspace_tools(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert h.workspaces is not None
    ws = h.workspaces.for_agent(agent)
    await ws.write_bytes("a.csv", b"x\n1\n")
    listing = await h.call(agent, "workspace.list", {})
    assert [f["path"] for f in listing.data["files"]] == ["a.csv"]
    read = await h.call(agent, "workspace.read", {"path": "a.csv"})
    assert read.data["content"] == "x\n1\n"
    copy = await h.call(
        agent, "workspace.copy", {"source": "a.csv", "destination": "b/a.csv"}
    )
    assert copy.ok, copy.error
    deleted = await h.call(agent, "workspace.delete", {"path": "a.csv"})
    assert deleted.ok
    assert sorted(_files(h, agent.id)) == ["b/a.csv"]
    missing = await h.call(agent, "workspace.read", {"path": "a.csv"})
    assert missing.error_code == "not_found"


async def test_workspace_write_tools_do_nothing_in_a_dry_run(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert h.workspaces is not None
    await h.workspaces.for_agent(agent).write_bytes("a.csv", b"1")
    result = await h.call(agent, "workspace.delete", {"path": "a.csv"}, dry_run=True)
    assert result.ok and result.data["dry_run"] is True
    assert sorted(_files(h, agent.id)) == ["a.csv"]


async def test_save_to_store_writes_the_text(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert agent.private_store is not None and h.workspaces is not None
    await h.workspaces.for_agent(agent).write_bytes("r.md", "Résumé\n".encode())
    result = await h.call(
        agent,
        "workspace.save_to_store",
        {"path": "r.md", "store_id": agent.private_store.id, "store_path": "r.md"},
    )
    assert result.ok, result.error
    assert h.knowledge.calls == [("write", agent.private_store.id, "r.md", agent.id)]


async def test_save_to_store_refuses_binary_data(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert agent.private_store is not None and h.workspaces is not None
    await h.workspaces.for_agent(agent).write_bytes("b.bin", b"\xff\xfe\x00")
    result = await h.call(
        agent,
        "workspace.save_to_store",
        {"path": "b.bin", "store_id": agent.private_store.id, "store_path": "b.md"},
    )
    assert result.error_code == "not_text"
    assert h.knowledge.calls == []


@pytest.mark.parametrize("ref", ["knowledge", "knowledge.write", "workspace"])
async def test_knowledge_approval_rules_apply_to_save_to_store(
    tmp_path: Path, ref: str
) -> None:
    async with harness(tmp_path, approval=RecordingGate(False)) as h:
        agent = await h.agent(**WS, approval__tools=[ref])
        assert agent.private_store is not None and h.workspaces is not None
        await h.workspaces.for_agent(agent).write_bytes("r.md", b"x")
        result = await h.call(
            agent,
            "workspace.save_to_store",
            {"path": "r.md", "store_id": agent.private_store.id, "store_path": "r.md"},
        )
        assert result.error_code == "approval_rejected"
        assert h.knowledge.calls == []


async def test_workspace_group_is_off_by_default(h: Harness) -> None:
    agent = await h.agent()
    names = {spec.name for spec in h.executor.tools_for(agent.definition)}
    assert not any(n.startswith("workspace.") for n in names)
    agent = await h.agent(name="On", **WS)
    names = {spec.name for spec in h.executor.tools_for(agent.definition)}
    assert {"workspace.list", "workspace.save_to_store"} <= names


# --------------------------------------------------- component and routes


class _Reader:
    def __init__(self, agents: dict[str, Any]) -> None:
        self.agents = agents

    async def get(self, agent_id: str) -> Any:
        return self.agents.get(agent_id)

    async def list_agents(self) -> list[Any]:
        return list(self.agents.values())


class _Agent:
    def __init__(self, agent_id: str, quota_mb: int | None = None) -> None:
        self.id = agent_id
        data: dict[str, Any] = {
            "name": "A",
            "instructions": "x",
            "models": {"chat": {"provider": "openai", "model": "m"}},
        }
        if quota_mb is not None:
            data["workspace"] = {"quota_mb": quota_mb}
        self.definition = AgentDefinition.from_json(json.dumps(data))


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[tuple[TestClient[Any, Any], Any]]:
    events = ChangeEvents()
    component = WorkspacesComponent(events, default_quota_mb=lambda: 2)
    reader = _Reader({AGENT: _Agent(AGENT), OTHER: _Agent(OTHER, 7)})
    workspaces = Workspaces(
        tmp_path / "w", component.default_quota_mb, on_change=component._publish
    )
    component.handle.workspaces = workspaces
    component._reader = reader  # type: ignore[assignment]
    seen: list[Any] = []
    events.subscribe(seen.append)
    component._unsubscribe = events.subscribe(component._on_change)
    server = HttpServer()
    server.add_routes(component.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        yield client, (component, workspaces, events, seen)


async def test_api_lists_deletes_and_clears(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a/b.csv", b"123")
    await ws.write_bytes("c.csv", b"1")
    response = await client.get(f"/api/agents/{AGENT}/workspace")
    data = await response.json()
    assert response.status == 200
    assert data["used_bytes"] == disk_usage(ws.root) >= 4
    assert data["quota_mb"] == 2
    assert data["quota_source"] == "settings"
    assert [f["path"] for f in data["files"]] == ["a", "a/b.csv", "c.csv"]
    other = await (await client.get(f"/api/agents/{OTHER}/workspace")).json()
    assert other["quota_mb"] == 7
    assert other["quota_source"] == "definition"
    response = await client.delete(f"/api/agents/{AGENT}/workspace/files/a/b.csv")
    assert response.status == 200
    assert not (ws.root / "a" / "b.csv").exists()
    response = await client.delete(f"/api/agents/{AGENT}/workspace/files/a/..%2F..")
    assert response.status == 400
    response = await client.delete(f"/api/agents/{AGENT}/workspace/files/nope.csv")
    assert response.status == 404
    response = await client.delete(f"/api/agents/{AGENT}/workspace")
    assert (await response.json()) == {"cleared": True, "entries": 2}
    assert list(ws.root.iterdir()) == []
    missing = await client.get(f"/api/agents/{'c' * 32}/workspace")
    assert missing.status == 404


async def test_api_pins_and_unpins_and_shows_last_use(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    # task-50: the explorer shows the last use and the pinned state.
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("data/a.csv", b"1")
    await ws.write_bytes("keep/k.csv", b"2")
    base = f"/api/agents/{AGENT}/workspace"
    response = await client.put(f"{base}/pins/data/a.csv")
    assert response.status == 200
    assert (await response.json())["pins"] == ["data/a.csv"]
    folder = await (await client.get(f"{base}/folders/data")).json()
    [entry] = folder["entries"]
    assert entry["pinned"] is True
    assert entry["last_used"] is not None
    assert folder["pins"] == ["data/a.csv"]
    assert folder["eviction"] == "lru"
    keep = await (await client.get(f"{base}/folders/keep")).json()
    assert keep["entries"][0]["pinned"] is True
    by_use = await client.get(f"{base}/folders?sort=last_used&order=desc")
    assert by_use.status == 200
    response = await client.delete(f"{base}/pins/data/a.csv")
    assert (await response.json())["pins"] == []
    assert (await client.put(f"{base}/pins/nope.csv")).status == 404
    assert (await client.put(f"{base}/pins/a/..%2F..")).status == 400
    assert (await client.delete(f"{base}/pins/keep/k.csv")).status == 400
    # A download records a use.
    ws.index.touch("data/a.csv", 1.0)
    await (await client.get(f"{base}/download/data/a.csv")).read()
    assert (ws.index.last_use("data/a.csv") or 0) > 1.0


async def test_deleting_an_agent_removes_its_workspace(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    _client, (component, workspaces, events, seen) = api
    await workspaces.get(AGENT).write_bytes("a.csv", b"1")
    events.publish("agents", "deleted", AGENT)
    for _ in range(100):
        if not (workspaces.base / AGENT).exists():
            break
        await asyncio.sleep(0.01)
    assert not (workspaces.base / AGENT).exists()
    await component.stop()
    assert any(e.topic == "workspaces" and e.id == AGENT for e in seen)


# ------------------------------------- folder listing, preview, download


async def test_api_lists_one_folder_with_totals(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("data/a.csv", b"12345")
    await ws.write_bytes("data/deep/b.csv", b"123")
    await ws.write_bytes("top.txt", b"1")
    root = await (await client.get(f"/api/agents/{AGENT}/workspace/folders")).json()
    assert root["path"] == ""
    assert [(e["name"], e["kind"]) for e in root["entries"]] == [
        ("data", "dir"),
        ("top.txt", "file"),
    ]
    data = root["entries"][0]
    # data holds a.csv, deep and deep/b.csv.
    assert (data["entries"], data["total_bytes"]) == (3, 8)
    assert root["count"] == 2
    assert root["truncated"] is False
    assert root["next_offset"] is None
    assert root["used_bytes"] == disk_usage(ws.root)
    assert root["workspace_entries"] == 5
    assert root["quota_mb"] == 2
    assert root["quota_source"] == "settings"
    sub = await (
        await client.get(f"/api/agents/{AGENT}/workspace/folders/data?sort=size")
    ).json()
    # Folders first, then the files in the sort order.
    assert [e["path"] for e in sub["entries"]] == ["data/deep", "data/a.csv"]
    assert sub["entries"][0]["entries"] == 1


async def test_api_folder_pages_and_sorts(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    for index in range(25):
        await ws.write_bytes(f"many/f{index:02d}.txt", b"x" * index)
    url = f"/api/agents/{AGENT}/workspace/folders/many"
    page = await (await client.get(url + "?limit=10&offset=20")).json()
    assert [e["name"] for e in page["entries"]] == [f"f{i}.txt" for i in range(20, 25)]
    assert page["truncated"] is False
    first = await (await client.get(url + "?limit=10&sort=size&order=desc")).json()
    assert first["entries"][0]["name"] == "f24.txt"
    assert first["count"] == 25
    assert first["truncated"] is True
    assert first["next_offset"] == 10
    for query in ("?sort=owner", "?order=up", "?limit=x", "?limit=5000"):
        response = await client.get(url + query)
        assert response.status == 400
        assert (await response.json())["error"]["code"] == "invalid_query"


async def test_api_folder_refuses_paths_that_leave(
    api: tuple[TestClient[Any, Any], Any], tmp_path: Path
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.txt", b"1")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (ws.root / "link").symlink_to(outside, target_is_directory=True)
    base = f"/api/agents/{AGENT}/workspace"
    for path in ("link", "link/x", "a/..%2F..", "a.txt"):
        response = await client.get(f"{base}/folders/{path}")
        assert response.status == 400, path
        assert (await response.json())["error"]["code"] == "workspace_path"
    response = await client.get(f"{base}/folders/nope")
    assert response.status == 404
    # The symlink shows as an entry, but the listing never enters it.
    root = await (await client.get(f"{base}/folders")).json()
    assert {e["name"]: e["kind"] for e in root["entries"]} == {
        "link": "symlink",
        "a.txt": "file",
    }
    missing = await client.get(f"/api/agents/{'c' * 32}/workspace/folders")
    assert missing.status == 404
    # A workspace that no write created yet is an empty folder.
    other = await (await client.get(f"/api/agents/{OTHER}/workspace/folders")).json()
    assert other["entries"] == []
    assert other["count"] == 0


async def test_api_folder_hides_temp_files(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("d/a.txt", b"1")
    _orphan(ws, "d")
    _orphan(ws)
    root = await (await client.get(f"/api/agents/{AGENT}/workspace/folders")).json()
    assert [e["name"] for e in root["entries"]] == ["d"]
    assert root["entries"][0]["entries"] == 1


async def test_api_reads_a_text_file_in_parts(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    text = "é" * 10  # 20 bytes, 2 bytes for each character
    await ws.write_bytes("notes/a.md", text.encode())
    url = f"/api/agents/{AGENT}/workspace/files/notes/a.md"
    part = await (await client.get(url + "?length=7")).json()
    # The part stops before the split character.
    assert part["content"] == "ééé"
    assert part["length"] == 6
    assert part["truncated"] is True
    assert part["next_offset"] == 6
    assert part["binary"] is False
    assert part["content_type"] == "text/markdown"
    assert part["size"] == 20
    rest = await (await client.get(url + "?offset=6")).json()
    assert rest["content"] == "é" * 7
    assert rest["truncated"] is False
    assert rest["next_offset"] is None


async def test_api_reads_a_binary_file_without_content(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("img.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    await ws.write_bytes("blob", b"\xff\xfe\xfa")
    data = await (
        await client.get(f"/api/agents/{AGENT}/workspace/files/img.png")
    ).json()
    assert data["binary"] is True
    assert data["content"] is None
    assert data["content_type"] == "image/png"
    blob = await (await client.get(f"/api/agents/{AGENT}/workspace/files/blob")).json()
    assert blob["binary"] is True
    assert blob["content_type"] == "application/octet-stream"


async def test_api_read_and_download_keep_the_path_rules(
    api: tuple[TestClient[Any, Any], Any], tmp_path: Path
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.txt", b"1")
    secret = tmp_path / "options.json"
    secret.write_text('{"api_key": "secret"}')
    (ws.root / "link.json").symlink_to(secret)
    os.link(secret, ws.root / "hard.json")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "s.json").write_text("secret")
    (ws.root / "dirlink").symlink_to(outside, target_is_directory=True)
    os.mkfifo(ws.root / "pipe")
    (ws.root / "folder").mkdir()
    base = f"/api/agents/{AGENT}/workspace"
    cases = {
        "link.json": 400,
        "hard.json": 400,
        "dirlink/s.json": 400,
        "pipe": 400,
        "folder": 400,
        "a.txt/..%2F..%2Foptions.json": 400,
        "nope.txt": 404,
    }
    for route in ("files", "download"):
        for path, status in cases.items():
            response = await asyncio.wait_for(client.get(f"{base}/{route}/{path}"), 5)
            body = await response.read()
            assert response.status == status, (route, path)
            assert b"secret" not in body
    missing = await client.get(f"/api/agents/{'c' * 32}/workspace/files/a.txt")
    assert missing.status == 404


async def test_api_download_is_an_attachment_that_never_renders(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    page = b"<html><script>alert(1)</script></html>"
    await ws.write_bytes("out/page.html", page)
    response = await client.get(f"/api/agents/{AGENT}/workspace/download/out/page.html")
    assert response.status == 200
    assert await response.read() == page
    headers = response.headers
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Disposition"] == 'attachment; filename="page.html"'
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert headers["Content-Length"] == str(len(page))
    # The preview gives JSON, never the HTML as a page.
    preview = await client.get(f"/api/agents/{AGENT}/workspace/files/out/page.html")
    assert preview.headers["Content-Type"].startswith("application/json")


async def test_api_download_streams_a_large_file(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    data = os.urandom(files_module.DOWNLOAD_CHUNK_BYTES + 1234)
    await ws.write_bytes("big.bin", data)
    response = await client.get(f"/api/agents/{AGENT}/workspace/download/big.bin")
    assert await response.read() == data


async def test_folder_walks_stop_at_the_entry_limit(tmp_path: Path) -> None:
    # Review M1: sandbox code can make more entries than the limit.
    workspaces = Workspaces(tmp_path / "w", lambda: 10, max_entries=lambda: 5)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.txt", b"1")
    for index in range(8):
        (ws.root / f"f{index}.txt").write_bytes(b"x")
    (ws.root / "sub").mkdir()
    for index in range(8):
        (ws.root / "sub" / f"g{index}.txt").write_bytes(b"xy")
    ws.changed()
    root = await ws.folder("")
    assert root["listing_truncated"] is True
    assert root["count"] == 5
    assert root["used_partial"] is True
    assert root["workspace_entries"] == 5
    sub_parent = Workspaces(tmp_path / "w2", lambda: 10, max_entries=lambda: 5)
    ws2 = sub_parent.get(AGENT)
    await ws2.write_bytes("sub/a.txt", b"1")
    for index in range(8):
        (ws2.root / "sub" / f"g{index}.txt").write_bytes(b"xy")
    ws2.changed()
    data = await ws2.folder("")
    assert data["listing_truncated"] is False
    assert data["totals_truncated"] is True
    assert data["entries"][0]["entries"] == 5
    small = await ws2.folder("sub", limit=3)
    assert small["listing_truncated"] is True


async def test_folder_results_come_from_the_cache_until_a_change(
    tmp_path: Path,
) -> None:
    workspaces = Workspaces(tmp_path / "w", lambda: 10)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.txt", b"1")
    assert (await ws.folder(""))["count"] == 1
    # A file that the app does not see (sandbox code during a run).
    (ws.root / "b.txt").write_bytes(b"2")
    again = workspaces.get(AGENT)
    assert (await again.folder(""))["count"] == 1
    # A change of the workspace makes a new generation.
    again.changed()
    assert (await ws.folder(""))["count"] == 2
    # A result also expires after the time to live.
    (ws.root / "c.txt").write_bytes(b"3")
    monkey = workspaces._caches[AGENT]
    monkey.ttl = 0
    assert (await ws.folder(""))["count"] == 3


async def test_folder_marks_names_that_the_routes_cannot_name(
    tmp_path: Path,
) -> None:
    # Review L3: sandbox code can make names that check_path refuses.
    ws = _workspace(tmp_path)
    await ws.write_bytes("ok.txt", b"1")
    (ws.root / "bad:name.txt").write_bytes(b"2")
    (ws.root / os.fsdecode(b"raw\xff.txt")).write_bytes(b"3")
    ws.changed()
    entries = {e["name"]: e["addressable"] for e in (await ws.folder(""))["entries"]}
    assert entries == {
        "ok.txt": True,
        "bad:name.txt": False,
        "raw\\xff.txt": False,
    }


async def test_api_preview_always_moves_on(
    api: tuple[TestClient[Any, Any], Any],
) -> None:
    # Review L4: a part shorter than one character made no progress.
    client, (_component, workspaces, _events, _seen) = api
    await workspaces.get(AGENT).write_bytes("e.txt", "\U0001f600ab".encode())
    part = await (
        await client.get(f"/api/agents/{AGENT}/workspace/files/e.txt?length=1")
    ).json()
    assert part["content"] == "\U0001f600"
    assert part["length"] == 4
    assert part["next_offset"] == 4


async def test_api_download_fails_when_the_file_gets_shorter(
    api: tuple[TestClient[Any, Any], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review L2: a short read must not look like a whole file.
    client, (_component, workspaces, _events, _seen) = api
    ws = workspaces.get(AGENT)
    await ws.write_bytes("s.bin", b"x" * 100)
    original = AgentWorkspace.open_for_download

    def longer(self: AgentWorkspace, path: str) -> tuple[int, int]:
        fd, size = original(self, path)
        return fd, size + 50

    monkeypatch.setattr(AgentWorkspace, "open_for_download", longer)
    response = await client.get(f"/api/agents/{AGENT}/workspace/download/s.bin")
    assert response.headers["Content-Length"] == "150"
    with pytest.raises(ClientPayloadError):
        await response.read()


async def test_a_cancelled_download_open_closes_the_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    await ws.write_bytes("a.bin", b"1")
    opened: list[int] = []
    original = AgentWorkspace.open_for_download

    def slow(self: AgentWorkspace, path: str) -> tuple[int, int]:
        time.sleep(0.2)
        result = original(self, path)
        opened.append(result[0])
        return result

    monkeypatch.setattr(AgentWorkspace, "open_for_download", slow)
    task = asyncio.create_task(component_module._open_owned(ws, "a.bin"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if opened:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(opened[0])


# ------------------------------------------------- the invocation export


async def test_history_invocations_reads_own_records_only(h: Harness) -> None:
    from hagent_app.turns.history import TurnHistory  # noqa: PLC0415

    agent = await h.agent()
    other = await h.agent(name="Other")

    def fill(conn: Any) -> None:
        rows = [
            ("i1", agent, "2026-11-02T10:00:00+00:00", 0, "t1"),
            ("i2", agent, "2026-11-02T11:00:00+00:00", 1, None),
            ("i3", other, "2026-11-02T12:00:00+00:00", 0, "t3"),
            ("i4", agent, "2026-10-01T00:00:00+00:00", 0, None),
        ]
        for inv_id, owner, at, dry_run, turn_id in rows:
            conn.execute(
                "INSERT INTO invocations (id, agent_id, queue_key, source,"
                " source_key, dry_run, request, created_at, started_at,"
                " finished_at, status, path, result, agent_version, turn_id,"
                " cost_pusd) VALUES (?, ?, ?, 'chat', 'chat', ?, ?, ?, ?, ?,"
                " 'ok', 'agent_turn', ?, ?, ?, ?)",
                (
                    inv_id,
                    owner.id,
                    owner.id,
                    dry_run,
                    json.dumps({"data": {"q": inv_id}}),
                    at,
                    at,
                    at,
                    json.dumps("done"),
                    owner.version,
                    turn_id,
                    2 * 10**10,
                ),
            )
        for turn_id, owner, inv_id in (("t1", agent, "i1"), ("t3", other, "i3")):
            conn.execute(
                "INSERT INTO turns (id, agent_id, agent_version, invocation_id,"
                " source, source_key, dry_run, started_at, status, input,"
                " instructions_sha256, prompt) VALUES (?, ?, ?, ?, 'chat',"
                " 'chat', 0, '2026-11-02T10:00:00+00:00', 'ok', '{}', 'x', 'p')",
                (turn_id, owner.id, owner.version, inv_id),
            )
            conn.execute(
                "INSERT INTO turn_tool_calls (turn_id, seq, created_at, tool,"
                " arguments, ok, result, result_chars, cut) VALUES (?, 1,"
                " '2026-11-02T10:00:01+00:00', 'ha.get_state', ?, 1, '{}', 2, 0)",
                (turn_id, json.dumps({"entity_id": "light.hall"})),
            )

    await h.db.run(fill)
    history = TurnHistory(h.db)
    rows = await history.invocations(
        agent.id, "2026-11-01T00:00:00+00:00", "2026-11-03T00:00:00+00:00", 100
    )
    assert [r["invocation_id"] for r in rows] == ["i1"]
    [row] = rows
    assert row["cost_usd"] == 0.02
    assert row["input"] == {"data": {"q": "i1"}}
    assert row["tool_call_count"] == 1
    assert row["tool_calls"][0]["tool"] == "ha.get_state"
    assert row["tool_calls"][0]["arguments"] == {"entity_id": "light.hall"}


# ------------------------------------------------ security review (task-35)


async def test_a_hard_link_to_an_outside_file_is_never_read(tmp_path: Path) -> None:
    # M1: a hard link passes O_NOFOLLOW, so the read checks the link count.
    ws = _workspace(tmp_path)
    secret = tmp_path / "options.json"
    secret.write_text('{"api_key": "secret"}')
    ws.root.mkdir(parents=True)
    os.link(secret, ws.root / "x.json")
    for call in (
        ws.read("x.json"),
        ws.read_all("x.json", 1000),
        ws.copy("x.json", "y.json"),
        ws.check("x.json", must_exist=True, readable=True),
    ):
        with pytest.raises(WorkspaceError) as err:
            await call
        assert err.value.code == "workspace_path"
        assert "hard links" in err.value.message
    assert not (ws.root / "y.json").exists()
    # The agent can still delete the link, and a write replaces only the
    # directory entry, never the outside file.
    await ws.check("x.json", must_exist=True)
    await ws.write_bytes("x.json", b"new")
    assert secret.read_text() == '{"api_key": "secret"}'
    os.link(secret, ws.root / "z.json")
    await ws.delete("z.json")
    assert secret.exists()


async def test_a_file_on_another_file_system_is_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # M1: a bind mount puts a file of another device into the workspace.
    ws = _workspace(tmp_path)
    await ws.write_bytes("a.csv", b"1")
    monkeypatch.setattr(ws, "_foreign_device", lambda _info, _dev: True)
    for call in (
        ws.read("a.csv"),
        ws.copy("a.csv", "b.csv"),
        ws.check("a.csv", must_exist=True, readable=True),
    ):
        with pytest.raises(WorkspaceError) as err:
            await call
        assert err.value.code == "workspace_path"
        assert "another file system" in err.value.message


async def test_workspace_tools_deny_a_hard_link(h: Harness) -> None:
    agent = await h.agent(**WS)
    assert agent.private_store is not None and h.workspaces is not None
    ws = h.workspaces.for_agent(agent)
    await ws.write_bytes("keep.txt", b"x")
    secret = ws.root.parent.parent / "secret.txt"
    secret.write_text("secret")
    os.link(secret, ws.root / "link.txt")
    calls: list[tuple[str, dict[str, Any]]] = [
        ("workspace.read", {"path": "link.txt"}),
        ("workspace.copy", {"source": "link.txt", "destination": "c.txt"}),
        (
            "workspace.save_to_store",
            {
                "path": "link.txt",
                "store_id": agent.private_store.id,
                "store_path": "s.md",
            },
        ),
    ]
    for tool, args in calls:
        result = await h.call(agent, tool, args)
        assert result.error_code == "workspace_path", (tool, result.error)
    assert h.knowledge.calls == []
    assert not (ws.root / "c.txt").exists()


class _ChangingGate:
    """An approval gate that accepts, after it changes the file."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.requests: list[dict[str, Any]] = []

    async def request(self, ctx: Any, tool: str, prepared: Any) -> bool:
        self.requests.append(dict(prepared.request))
        if self.path is not None:
            self.path.write_text("other content\n")
        return True


async def test_save_to_store_fails_if_the_file_changes_during_approval(
    tmp_path: Path,
) -> None:
    # L1: the approval covers the content, not only the path.
    gate = _ChangingGate(None)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**WS, approval__tools=["workspace.save_to_store"])
        assert agent.private_store is not None and h.workspaces is not None
        ws = h.workspaces.for_agent(agent)
        await ws.write_bytes("r.md", b"approved\n")
        gate.path = ws.root / "r.md"
        result = await h.call(
            agent,
            "workspace.save_to_store",
            {"path": "r.md", "store_id": agent.private_store.id, "store_path": "r.md"},
        )
        assert result.error_code == "approval_stale", result.error
        assert h.knowledge.calls == []
        [request] = gate.requests
        assert request["content_chars"] == len("approved\n")
        assert len(request["content_sha256"]) == 64


async def test_save_to_store_writes_the_approved_content(tmp_path: Path) -> None:
    gate = _ChangingGate(None)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**WS, approval__tools=["workspace.save_to_store"])
        assert agent.private_store is not None and h.workspaces is not None
        await h.workspaces.for_agent(agent).write_bytes("r.md", b"approved\n")
        result = await h.call(
            agent,
            "workspace.save_to_store",
            {"path": "r.md", "store_id": agent.private_store.id, "store_path": "r.md"},
        )
        assert result.ok, result.error
        assert h.knowledge.written == {(agent.private_store.id, "r.md"): "approved\n"}
        assert result.data["content_sha256"] == gate.requests[0]["content_sha256"]


def _orphan(ws: AgentWorkspace, folder: str = "", size: int = 900_000) -> Path:
    path = ws.root / folder / ".hagent-tmp-0123456789abcdef"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


async def test_left_over_temp_files_do_not_use_the_quota(tmp_path: Path) -> None:
    # L2: a killed write leaves a temporary file behind.
    ws = _workspace(tmp_path, quota_mb=1)
    await ws.write_bytes("a.csv", b"1")
    orphan = _orphan(ws, "sub")
    assert await ws.usage() == disk_usage(ws.root) >= 1
    listing = await ws.listing()
    assert listing["used_bytes"] == disk_usage(ws.root)
    assert [f["path"] for f in listing["files"]] == ["a.csv", "sub"]
    # The next write passes the quota and removes the file under the lock.
    await ws.write_bytes("b.csv", b"y" * 600_000)
    assert not orphan.exists()


async def test_sweep_removes_left_over_temp_files(tmp_path: Path) -> None:
    workspaces = Workspaces(tmp_path / "w", lambda: 1)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a/b.csv", b"1")
    first = _orphan(ws)
    second = _orphan(ws, "a")
    assert await workspaces.sweep() == 2
    assert not first.exists() and not second.exists()
    assert (ws.root / "a" / "b.csv").exists()


async def test_a_folder_with_the_temp_prefix_still_counts(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, quota_mb=1)
    folder = ws.root / ".hagent-tmp-dir"
    folder.mkdir(parents=True)
    (folder / "data.bin").write_bytes(b"x" * 900_000)
    assert await ws.usage() == disk_usage(ws.root) >= 900_000
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("b.bin", b"y" * 200_000)
    assert err.value.code == "workspace_quota"
    assert (folder / "data.bin").exists()
    with pytest.raises(ValueError, match="reserved"):
        check_path(".hagent-tmp-dir/a.csv")


async def test_the_entry_limit_refuses_a_write_and_creates_no_folder(
    tmp_path: Path,
) -> None:
    # L3: folders and empty files use no quota bytes, so they count here.
    workspaces = Workspaces(tmp_path / "w", lambda: 1, max_entries=lambda: 4)
    ws = workspaces.get(AGENT, eviction="off")
    await ws.write_bytes("a/b.csv", b"")
    await ws.write_bytes("c.csv", b"")
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("d/e/f.csv", b"")
    assert err.value.code == "workspace_entries"
    assert not (ws.root / "d").exists()
    # A replace adds no entry.
    await ws.write_bytes("c.csv", b"1")
    await ws.write_bytes("a/g.csv", b"")
    with pytest.raises(WorkspaceError):
        await ws.copy("c.csv", "h.csv")
    assert (await ws.listing())["max_entries"] == 4


async def test_a_refused_quota_write_creates_no_folder(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, quota_mb=1)
    with pytest.raises(WorkspaceError) as err:
        await ws.write_bytes("a/b/c/x.bin", b"x" * 2_000_000)
    assert err.value.code == "workspace_quota"
    assert list(ws.root.iterdir()) == []


async def test_a_write_after_remove_does_not_recreate_the_folder(
    tmp_path: Path,
) -> None:
    # L4: a running turn still holds the workspace object of a deleted agent.
    workspaces = Workspaces(tmp_path / "w", lambda: 1)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.csv", b"1")
    assert await workspaces.remove(AGENT) is True
    for call in (ws.write_bytes("b.csv", b"1"), ws.read("a.csv"), ws.listing()):
        with pytest.raises(WorkspaceError) as err:
            await call
        assert err.value.code == "not_found"
    assert not ws.root.exists()
    with pytest.raises(WorkspaceError):
        workspaces.get(AGENT)


async def test_a_write_queued_behind_remove_creates_nothing(tmp_path: Path) -> None:
    workspaces = Workspaces(tmp_path / "w", lambda: 1)
    ws = workspaces.get(AGENT)
    await ws.write_bytes("a.csv", b"1")
    async with ws._lock:
        remove = asyncio.create_task(workspaces.remove(AGENT))
        write = asyncio.create_task(ws.write_bytes("b.csv", b"1"))
        await asyncio.sleep(0)
    assert await remove is True
    with pytest.raises(WorkspaceError):
        await write
    assert not ws.root.exists()


async def test_a_read_does_not_create_the_folder(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    assert (await ws.listing())["files"] == []
    with pytest.raises(WorkspaceError) as err:
        await ws.read("a.csv")
    assert err.value.code == "not_found"
    assert await ws.clear() == 0
    assert not ws.root.exists()


async def test_copy_moves_the_data_in_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # L5: no whole-file read into memory.
    monkeypatch.setattr(files_module, "COPY_CHUNK_BYTES", 7)
    reads: list[int] = []
    real_pread = os.pread

    def pread(fd: int, size: int, offset: int) -> bytes:
        reads.append(size)
        return real_pread(fd, size, offset)

    ws = _workspace(tmp_path)
    data = bytes(range(256)) * 3
    await ws.write_bytes("a.bin", data)
    monkeypatch.setattr(os, "pread", pread)
    result = await ws.copy("a.bin", "b.bin")
    assert (ws.root / "b.bin").read_bytes() == data
    assert result["bytes"] == len(data)
    assert max(reads) == 7


def test_copy_stops_at_the_checked_size(tmp_path: Path) -> None:
    source = tmp_path / "s"
    source.write_bytes(b"x" * 100)
    target = tmp_path / "t"
    src = os.open(source, os.O_RDONLY)
    dst = os.open(target, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        assert files_module._copy_range(src, dst, 40) == 40
    finally:
        os.close(src)
        os.close(dst)
    assert target.stat().st_size == 40


async def test_history_invocations_batches_the_tool_call_query(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # L5: the tool-call query reads only the selected invocations.
    from hagent_app.turns import history as history_module  # noqa: PLC0415
    from hagent_app.turns.history import TurnHistory  # noqa: PLC0415

    monkeypatch.setattr(history_module, "_ID_BATCH", 2)
    agent = await h.agent()
    statements: list[str] = []

    def fill(conn: Any) -> None:
        for n in range(5):
            at = f"2026-11-02T1{n}:00:00+00:00"
            conn.execute(
                "INSERT INTO invocations (id, agent_id, queue_key, source,"
                " source_key, dry_run, request, created_at, status, path,"
                " agent_version, turn_id) VALUES (?, ?, ?, 'chat', 'chat', 0,"
                " '{}', ?, 'ok', 'agent_turn', ?, ?)",
                (f"i{n}", agent.id, agent.id, at, agent.version, f"t{n}"),
            )
            conn.execute(
                "INSERT INTO turns (id, agent_id, agent_version, invocation_id,"
                " source, source_key, dry_run, started_at, status, input,"
                " instructions_sha256, prompt) VALUES (?, ?, ?, ?, 'chat',"
                " 'chat', 0, ?, 'ok', '{}', 'x', 'p')",
                (f"t{n}", agent.id, agent.version, f"i{n}", at),
            )
            for seq in (2, 1):
                conn.execute(
                    "INSERT INTO turn_tool_calls (turn_id, seq, created_at,"
                    " tool, arguments, ok, result, result_chars, cut) VALUES"
                    " (?, ?, ?, ?, '{}', 1, '{}', 2, 0)",
                    (f"t{n}", seq, at, f"tool.{seq}"),
                )
        conn.set_trace_callback(statements.append)

    await h.db.run(fill)
    rows = await TurnHistory(h.db).invocations(
        agent.id, "2026-11-01T00:00:00+00:00", None, 3
    )
    await h.db.run(lambda conn: conn.set_trace_callback(None))
    assert [r["invocation_id"] for r in rows] == ["i0", "i1", "i2"]
    for row in rows:
        assert [c["tool"] for c in row["tool_calls"]] == ["tool.1", "tool.2"]
        assert "seq" not in row["tool_calls"][0]
    call_queries = [s for s in statements if "turn_tool_calls" in s]
    assert len(call_queries) == 2
    assert all("IN (" in s and "'i3'" not in s for s in call_queries)


ACTION = "HAGENT_ACCEPT_" + "d" * 32


async def test_full_turn_and_export_files_are_redacted(h: Harness) -> None:
    # N2: the full records skip the clipping, so they pass the redaction.
    agent = await h.agent(**WS)
    h.history.owners["c" * 32] = agent.id

    async def read_turn(
        agent_id: str, turn_id: str, *, full: bool = False
    ) -> dict[str, Any]:
        return {"turn_id": turn_id, "tool_calls": [{"result": f"press {ACTION}"}]}

    h.history.read_turn = read_turn  # type: ignore[method-assign]
    h.history.invocation_rows = [
        {
            "invocation_id": "i1",
            "created_at": "2026-11-02T10:00:00+00:00",
            "result": {"text": ACTION},
        },
    ]
    turn = await h.call(
        agent, "memory.read_turn", {"turn_id": "c" * 32, "output_file": "t.json"}
    )
    assert turn.ok, turn.error
    export = await h.call(
        agent,
        "memory.export_invocations",
        {"since": "2026-11-01T00:00:00Z", "output_file": "i.json"},
    )
    assert export.ok, export.error
    files = _files(h, agent.id)
    for name in ("t.json", "i.json"):
        assert ACTION not in files[name].decode()
        assert "[redacted]" in files[name].decode()


async def test_full_turn_and_export_files_hide_the_api_keys(h: Harness) -> None:
    # N2: the manage reader replaces the link secret and the API keys.
    agent = await h.agent(**WS)
    h.history.owners["c" * 32] = agent.id
    key = "sk-test-secret"

    def redact(data: Any) -> Any:
        return json.loads(json.dumps(data).replace(key, "[key]"))

    async def read_turn(
        agent_id: str, turn_id: str, *, full: bool = False
    ) -> dict[str, Any]:
        return {"turn_id": turn_id, "error": f"401 for key {key}"}

    h.manage.redact = redact  # type: ignore[method-assign]
    h.history.read_turn = read_turn  # type: ignore[method-assign]
    h.history.invocation_rows = [
        {
            "invocation_id": "i1",
            "created_at": "2026-11-02T10:00:00+00:00",
            "error": f"401 for key {key}",
        },
    ]
    turn = await h.call(
        agent, "memory.read_turn", {"turn_id": "c" * 32, "output_file": "t.json"}
    )
    export = await h.call(
        agent,
        "memory.export_invocations",
        {"since": "2026-11-01T00:00:00Z", "output_file": "i.csv"},
    )
    assert turn.ok and export.ok, (turn.error, export.error)
    files = _files(h, agent.id)
    for name in ("t.json", "i.csv"):
        assert key not in files[name].decode()
        assert "[key]" in files[name].decode()


async def test_workspace_read_offset_has_an_upper_bound(h: Harness) -> None:
    # N3: a huge offset made os.pread raise OverflowError.
    agent = await h.agent(**WS)
    assert h.workspaces is not None
    await h.workspaces.for_agent(agent).write_bytes("a.csv", b"1")
    result = await h.call(agent, "workspace.read", {"path": "a.csv", "offset": 2**63})
    assert result.error_code == "invalid_arguments"
    ok = await h.call(agent, "workspace.read", {"path": "a.csv", "offset": 10})
    assert ok.ok and ok.data["content"] == ""


def test_the_entry_limit_default_matches_the_setting() -> None:
    from hagent_app.settings.model import (  # noqa: PLC0415
        DEFAULT_WORKSPACE_MAX_ENTRIES,
    )

    assert files_module.DEFAULT_MAX_ENTRIES == DEFAULT_WORKSPACE_MAX_ENTRIES
