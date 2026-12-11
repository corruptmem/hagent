"""The folder listing of a knowledge store and the outline of a read (task-49)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers.knowledge import KnowledgeEnv, knowledge_env


@pytest.fixture
async def k(tmp_path: Path) -> AsyncIterator[KnowledgeEnv]:
    async with knowledge_env(tmp_path) as env:
        yield env


async def _store(k: KnowledgeEnv, name: str = "notes") -> str:
    status, data = await k.request(
        "POST",
        "/api/knowledge/stores",
        {"agent_kind": "pipeline", "name": name, "size_limit": 10_000_000},
    )
    assert status == 201, data
    return str(data["id"])


async def _folder(k: KnowledgeEnv, store_id: str, query: str = "") -> dict[str, Any]:
    status, data = await k.request(
        "GET", f"/api/knowledge/stores/{store_id}/folders{query}"
    )
    assert status == 200, data
    return data  # type: ignore[no-any-return]


async def test_folder_lists_direct_entries_with_counts(k: KnowledgeEnv) -> None:
    sid = await _store(k)
    for path, text in [
        ("MAIN.md", "main"),
        ("rooms/kitchen.md", "kitchen text"),
        ("rooms/living room.md", "sofa"),
        ("rooms/upstairs/bath.md", "bath"),
        ("zz.md", "z"),
    ]:
        await k.service.put_file(sid, path, text, None)

    top = await _folder(k, sid)
    assert [(e["name"], e["kind"]) for e in top["entries"]] == [
        ("rooms", "dir"),
        ("MAIN.md", "file"),
        ("zz.md", "file"),
    ]
    rooms = top["entries"][0]
    assert rooms["path"] == "rooms"
    assert rooms["entries"] == 3
    assert rooms["total_bytes"] == len("kitchen text") + len("sofa") + len("bath")
    assert rooms["version"] is None
    main = top["entries"][1]
    assert main["path"] == "MAIN.md"
    assert main["version"] == 1
    assert main["size"] == 4
    assert main["updated_by_agent_id"] is None
    assert (top["count"], top["folders"], top["items"]) == (3, 1, 5)
    assert top["truncated"] is False
    assert top["next_offset"] is None

    # Encode each part of the path. The listing is not recursive.
    sub = await _folder(k, sid, "/rooms")
    assert [e["path"] for e in sub["entries"]] == [
        "rooms/upstairs",
        "rooms/kitchen.md",
        "rooms/living room.md",
    ]
    deep = await _folder(k, sid, "/rooms/upstairs")
    assert [e["path"] for e in deep["entries"]] == ["rooms/upstairs/bath.md"]

    # A folder with no items is empty, not an error.
    empty = await _folder(k, sid, "/nothing")
    assert empty["entries"] == []
    assert empty["count"] == 0

    # The existing items route stays.
    status, data = await k.request("GET", f"/api/knowledge/stores/{sid}/items")
    assert status == 200
    assert len(data["items"]) == 5


async def test_folder_names_ignore_case_and_wildcards(k: KnowledgeEnv) -> None:
    sid = await _store(k)
    for path in ["Notes/a.md", "notes/b.md", "my_dir/x.md", "myXdir/y.md", "notes"]:
        await k.service.put_file(sid, path, "t", None)

    top = await _folder(k, sid)
    # One folder for "Notes" and "notes"; the first path gives the name. A
    # file can have the name of a folder.
    assert [(e["name"], e["kind"], e.get("entries")) for e in top["entries"]] == [
        ("my_dir", "dir", 1),
        ("myXdir", "dir", 1),
        ("Notes", "dir", 2),
        ("notes", "file", None),
    ]
    # "_" is not a wildcard in the folder path.
    sub = await _folder(k, sid, "/my_dir")
    assert [e["path"] for e in sub["entries"]] == ["my_dir/x.md"]
    # The folder path does not depend on case.
    lower = await _folder(k, sid, "/NOTES")
    assert sorted(e["path"] for e in lower["entries"]) == ["Notes/a.md", "notes/b.md"]


async def test_folder_sorts_and_pages(k: KnowledgeEnv) -> None:
    sid = await _store(k)
    agent = await k.agent("Writer", [{"store_id": sid, "access": "read_write"}])
    await k.service.put_file(sid, "big.md", "x" * 50, None)
    await k.service.put_file(sid, "small.md", "x", None)
    await k.service.put_file(sid, "b/one.md", "x" * 500, None)
    wrote = await k.call(
        agent,
        "knowledge.write",
        {"store_id": sid, "path": "agent.md", "mode": "create", "content": "xx"},
    )
    assert wrote.ok, wrote
    await k.service.put_file(sid, "small.md", "y", 1)

    def names(data: dict[str, Any]) -> list[str]:
        return [e["name"] for e in data["entries"]]

    by_size = await _folder(k, sid, "?sort=size&order=desc")
    assert names(by_size) == ["b", "big.md", "agent.md", "small.md"]
    by_version = await _folder(k, sid, "?sort=version&order=desc")
    assert names(by_version)[:2] == ["b", "small.md"]
    by_author = await _folder(k, sid, "?sort=updated_by&order=desc")
    assert names(by_author)[:2] == ["b", "agent.md"]
    # User changes first, then agent changes; the name orders each group.
    by_author_asc = await _folder(k, sid, "?sort=updated_by")
    assert names(by_author_asc) == ["b", "big.md", "small.md", "agent.md"]
    by_name_desc = await _folder(k, sid, "?order=desc")
    assert names(by_name_desc) == ["b", "small.md", "big.md", "agent.md"]

    for bad in ["?sort=colour", "?order=up", "?limit=0", "?limit=1001", "?offset=-1"]:
        status, data = await k.request(
            "GET", f"/api/knowledge/stores/{sid}/folders{bad}"
        )
        assert (status, data["error"]["code"]) == (400, "invalid_query"), bad
    status, data = await k.request("GET", f"/api/knowledge/stores/{sid}/folders/a%21b")
    assert (status, data["error"]["code"]) == (422, "invalid_path")
    status, data = await k.request("GET", f"/api/knowledge/stores/{'f' * 32}/folders")
    assert (status, data["error"]["code"]) == (404, "not_found")


async def test_folder_of_thousands_of_items_pages_fast(k: KnowledgeEnv) -> None:
    sid = await _store(k)

    def fill(conn: Any) -> None:
        now = "2026-11-22T10:00:00+00:00"
        rows = [
            (sid, f"log/{i:05d}.md", "file", 1, 1, "x", now, now, None)
            for i in range(5000)
        ] + [
            (sid, f"dirs/d{i:03d}/n.md", "file", 1, 1, "x", now, now, None)
            for i in range(300)
        ]
        conn.executemany(
            "INSERT INTO knowledge_items (store_id, path, kind, version, size, "
            "content, created_at, updated_at, updated_by_agent_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    await k.service._db.run(fill)

    statements: list[str] = []
    await k.service._db.run(lambda c: c.set_trace_callback(statements.append))
    first = await _folder(k, sid, "/log")
    await k.service._db.run(lambda c: c.set_trace_callback(None))
    assert first["count"] == 5000
    assert len(first["entries"]) == 200
    assert first["truncated"] is True
    assert first["next_offset"] == 200
    # The page size above proves the paging. The count proves that the app
    # runs no query for each item.
    assert 0 < len(statements) < 10, len(statements)
    last = await _folder(k, sid, "/log?offset=4900&limit=1000")
    assert len(last["entries"]) == 100
    assert last["truncated"] is False
    assert last["entries"][-1]["name"] == "04999.md"

    top = await _folder(k, sid)
    assert [(e["name"], e["entries"]) for e in top["entries"]] == [
        ("dirs", 300),
        ("log", 5000),
    ]


async def test_api_read_has_the_outline_and_the_tool_read_does_not(
    k: KnowledgeEnv,
) -> None:
    sid = await _store(k)
    agent = await k.agent("Reader", [{"store_id": sid}])
    await k.service.put_file(
        sid, "MAIN.md", "# Boiler\nIn the loft.\n# Pump\nIn the cupboard.", None
    )
    status, data = await k.request("GET", f"/api/knowledge/stores/{sid}/items/MAIN.md")
    assert status == 200
    assert data["outline"] == [{"heading": "Boiler"}, {"heading": "Pump"}]
    assert "parts" not in data
    status, data = await k.request(
        "GET", f"/api/knowledge/stores/{sid}/items/MAIN.md?section=Pump"
    )
    assert data["content"] == "In the cupboard."
    assert data["outline"] == [{"heading": "Boiler"}, {"heading": "Pump"}]

    read = await k.call(agent, "knowledge.read", {"store_id": sid, "path": "MAIN.md"})
    assert read.ok
    assert "outline" not in read.data


async def test_heading_read_never_reads_a_part_or_a_page(k: KnowledgeEnv) -> None:
    sid = await _store(k)
    await k.service.put_file(
        sid, "plan.md", "# Part 2\nThe second step.\n# Page 3\nThe third.", None
    )
    base = f"/api/knowledge/stores/{sid}/items/plan.md"
    status, data = await k.request("GET", base + "?heading=Part%202")
    assert status == 200
    assert data["content"] == "The second step."
    status, data = await k.request("GET", base + "?heading=page%203&section=part%201")
    assert data["content"] == "The third."
    # As a section, "part 2" is a part: this small file has one part only.
    status, data = await k.request("GET", base + "?section=part%202")
    assert (status, data["error"]["code"]) == (404, "not_found")
