"""The parts of a large file join to its exact text (task-54).

The management UI loads a file in parts and joins them for a whole-file
edit. This test holds the server side of that contract: the parts that the
read route sends join to the stored text, with the stored size.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import quote

import pytest
from hagent_app.knowledge.service import READ_PART_CHARS
from helpers.knowledge import KnowledgeEnv, knowledge_env


@pytest.fixture
async def k(tmp_path: Path) -> AsyncIterator[KnowledgeEnv]:
    async with knowledge_env(tmp_path) as env:
        yield env


def _text() -> str:
    # A multi-byte character exactly at the end of part 1, an emoji (two
    # UTF-16 units in the browser) at the start of part 2, CRLF and CR line
    # ends, and a trailing newline.
    head = "a\r\n" * ((READ_PART_CHARS - 1) // 3)
    head += "x" * (READ_PART_CHARS - 1 - len(head)) + "é"
    assert len(head) == READ_PART_CHARS
    tail = "\U0001f600 line\r\nold mac\rend " + "€" * 30_000 + "\n"
    return head + tail


async def test_parts_join_to_the_stored_text(k: KnowledgeEnv) -> None:
    status, data = await k.request(
        "POST",
        "/api/knowledge/stores",
        {"agent_kind": "pipeline", "name": "notes", "size_limit": 10_000_000},
    )
    assert status == 201, data
    sid = str(data["id"])
    text = _text()
    base = f"/api/knowledge/stores/{sid}"
    status, written = await k.request("PUT", f"{base}/files/big.md", {"content": text})
    assert status == 200, written

    status, first = await k.request("GET", f"{base}/items/big.md")
    assert status == 200, first
    parts = int(first["parts"])
    assert parts == 3
    assert first["part"] == 1

    texts: list[str] = []
    for number in range(1, parts + 1):
        status, part = await k.request(
            "GET", f"{base}/items/big.md?section={quote(f'part {number}')}"
        )
        assert status == 200, part
        assert (part["part"], part["parts"]) == (number, parts)
        assert part["version"] == first["version"] == written["version"]
        texts.append(str(part["content"]))

    joined = "".join(texts)
    assert joined == text
    assert texts[0].endswith("é")
    assert texts[1].startswith("\U0001f600")
    assert "\r\n" in joined
    assert "\r" in joined.replace("\r\n", "")
    assert joined.endswith("\n")
    size = len(text.encode("utf-8"))
    assert first["size"] == size == written["size"]
    # Every part but the last has READ_PART_CHARS characters.
    assert [len(t) for t in texts[:-1]] == [READ_PART_CHARS] * (parts - 1)
