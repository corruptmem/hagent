"""Hybrid search, embeddings, fallback and the turn context (design 13.3, 13.4)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.knowledge import vectors
from hagent_app.knowledge.embedder import EmbeddingModel
from hagent_app.knowledge.entities import entity_texts
from hagent_app.knowledge.index import Scope
from helpers.knowledge import MODEL, KnowledgeEnv, knowledge_env
from helpers.wait import wait_until

MODEL_2 = EmbeddingModel("openrouter", "openai/text-embedding-3-large", 32)


async def _store(k: KnowledgeEnv, name: str, description: str = "") -> str:
    created = await k.service.create_store(name, description, None, kind="machine")
    return str(created["id"])


# ------------------------------------------------------------------ AC 4


async def test_knowledge_search_is_hybrid_and_limited_to_attached_stores(
    tmp_path: Path,
) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        mine = await _store(k, "mine")
        other = await _store(k, "other")
        await k.service.put_file(
            mine, "service.md", "The furnace gets a service in May.", None
        )
        await k.service.put_file(
            mine, "pump.md", "The pump needs a boiler check.", None
        )
        await k.service.put_file(other, "x.md", "boiler boiler boiler service", None)
        await k.idle()
        agent = await k.agent("Seeker", [{"store_id": mine}])

        result = await k.call(agent, "knowledge.search", {"query": "boiler"})
        assert result.ok, result
        paths = [r["path"] for r in result.data]
        assert set(paths) == {"service.md", "pump.md"}
        assert all(r["store_id"] == mine for r in result.data)
        # The furnace passage has no keyword match; the vector search finds it.
        furnace = next(r for r in result.data if r["path"] == "service.md")
        assert furnace["matched"] == ["vector"]
        assert "search_mode" not in furnace
        direct = await k.service.search_stores([mine], "boiler", 5, kind="machine")
        assert direct.mode == "hybrid"

        # A search query embedding is a recall; document passages are not.
        assert "recall" in k.embeddings.purposes
        assert "embedding" in k.embeddings.purposes
        # Naming a store that is not attached fails before any store or
        # provider call.
        before = len(k.embeddings.calls)
        denied = await k.call(
            agent, "knowledge.search", {"query": "boiler", "store_ids": [other]}
        )
        assert denied.error_code == "store_not_attached"
        assert len(k.embeddings.calls) == before


async def test_knowledge_tools_out_of_scope_never_reach_the_store(
    tmp_path: Path,
) -> None:
    async with knowledge_env(tmp_path) as k:
        sid = await _store(k, "guarded")
        await k.service.put_file(sid, "a.md", "secret", None)
        reader = await k.agent("Reader", [{"store_id": sid, "access": "read"}])
        stranger = await k.agent("Stranger")
        before = await k.rows("SELECT * FROM knowledge_item_versions")
        calls: list[tuple[Any, str, dict[str, Any]]] = [
            (stranger, "knowledge.read", {"store_id": sid, "path": "a.md"}),
            (stranger, "knowledge.list", {"store_id": sid}),
            (stranger, "knowledge.search", {"query": "secret", "store_ids": [sid]}),
            (
                reader,
                "knowledge.write",
                {"store_id": sid, "path": "a.md", "mode": "append", "content": "x"},
            ),
            (reader, "knowledge.delete", {"store_id": sid, "path": "a.md"}),
        ]
        for agent, tool, args in calls:
            result = await k.call(agent, tool, args)
            assert result.error_code in {"store_not_attached", "read_only"}, tool
        assert await k.rows("SELECT * FROM knowledge_item_versions") == before
        # The stranger has no store (a code agent has no private store): its
        # search with no store list reaches no store.
        own = await k.call(stranger, "knowledge.search", {"query": "secret"})
        assert own.error_code == "store_not_attached"


async def test_find_entities_ranks_only_entities_in_scope(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        catalog = k.component.catalog
        assert catalog is not None
        await catalog.rebuild(k.h.registry.current())
        await k.idle()
        texts = entity_texts(k.h.registry.current(), k.h.states)
        assert "area: Kitchen" in texts["light.kitchen"][1]
        assert "labels: heating" in texts["climate.lounge"][1]

        in_scope = ["light.kitchen", "light.hall", "lock.front"]
        scope = {"level": "read", "scope": {"entities": in_scope}}
        agent = await k.agent("Finder", tools__ha=scope)
        # The first agent of the type starts the vectors of the catalogue.
        await k.idle()
        result = await k.call(agent, "ha.find_entities", {"query": "kitchen lamp"})
        assert result.ok, result
        found = [r["entity_id"] for r in result.data]
        # light.kitchen_spot and switch.kettle (kitchen) rank high, but they
        # are outside the scope.
        assert found[0] == "light.kitchen"
        # lock.front is in scope but unrelated: the distance cutoff drops it.
        assert set(found) == {"light.kitchen", "light.hall"}

        # No word of the query is in the text; the vector search finds it.
        result = await k.call(agent, "ha.find_entities", {"query": "bulb"})
        bulb = {r["entity_id"] for r in result.data}
        assert bulb == {"light.kitchen", "light.hall"}

        # The ranker gets only the scope-filtered candidates.
        ranked = await catalog.rank_entities(
            "kitchen", ["light.hall"], 10, kind="machine"
        )
        assert set(ranked) <= {"light.hall"}


async def test_find_entities_uses_the_word_match_without_a_catalogue(
    tmp_path: Path,
) -> None:
    async with knowledge_env(tmp_path) as k:
        catalog = k.component.catalog
        assert catalog is not None
        catalog.size = 0
        scope = {"level": "read", "scope": {"areas": ["kitchen"]}}
        agent = await k.agent("Finder", tools__ha=scope)
        result = await k.call(agent, "ha.find_entities", {"query": "kettle"})
        assert [r["entity_id"] for r in result.data] == ["switch.kettle"]
        result = await k.call(agent, "ha.find_entities", {"query": "hall"})
        assert result.data == []


# ------------------------------------------------------------------ AC 5


# ------------------------------------------------------------------ AC 6


async def test_keyword_only_without_a_model(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path) as k:
        sid = await _store(k, "plain")
        await k.service.put_file(
            sid, "a.md", "The furnace is old.\n\nThe boiler is new.", None
        )
        result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
        assert result.mode == "keyword"
        assert result.fallback_reason == "no embedding model is set"
        assert [h.matched for h in result.hits] == [("keyword",)]
        status, body = await k.request(
            "GET", "/api/knowledge/search", params={"q": "boiler"}
        )
        assert status == 200 and body["mode"] == "keyword"
        assert len(body["results"]) == 1
        agent = await k.agent("A", [{"store_id": sid}])
        tool = await k.call(agent, "knowledge.search", {"query": "boiler"})
        assert tool.ok and tool.data[0]["search_mode"] == "keyword"
        assert k.embeddings.calls == []


async def test_keyword_only_when_sqlite_vec_is_off(tmp_path: Path) -> None:
    options = {"load_sqlite_vec": False}
    async with knowledge_env(tmp_path, options=options, model=MODEL) as k:
        sid = await _store(k, "plain")
        await k.service.put_file(sid, "a.md", "The boiler is new.", None)
        result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
        assert result.mode == "keyword"
        assert "sqlite-vec" in (result.fallback_reason or "")
        assert len(result.hits) == 1
        _, body = await k.request("GET", "/api/knowledge/status?kind=code")
        assert body["sqlite_vec"] is False and body["search_mode"] == "keyword"
        assert k.embeddings.calls == []


async def test_keyword_only_when_the_provider_fails(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        k.embeddings.fail = True
        sid = await _store(k, "plain")
        await k.service.put_file(sid, "a.md", "The boiler is new.", None)
        await k.idle()
        result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
        assert result.mode == "keyword"
        assert "provider failed" in (result.fallback_reason or "")
        assert len(result.hits) == 1
        _, body = await k.request("GET", "/api/knowledge/status?kind=code")
        assert body["search_mode"] == "keyword"
        assert "fake provider is down" in body["last_error"]
        embedder = k.embedder()
        assert await embedder.pending() > 0
        assert await k.rows("SELECT * FROM search_embeddings") == []
        # The provider comes back: the embedder retries on its own (after
        # embed_retry_seconds), and the queue empties.
        waiting = await embedder.pending()
        k.embeddings.fail = False
        await wait_until(lambda: embedder.embedded_texts >= waiting)
        assert await embedder.pending() == 0
        stored = await k.rows("SELECT COUNT(*) FROM search_embeddings")
        assert stored[0][0] == waiting
        result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
        assert result.mode == "hybrid"
        assert result.hits[0].matched == ("keyword", "vector")


def test_load_failure_gives_a_reason() -> None:
    class NoExtensions(sqlite3.Connection):
        def enable_load_extension(self, enabled: bool, /) -> None:
            msg = "not built with extension support"
            raise AttributeError(msg)

    conn = sqlite3.connect(":memory:", factory=NoExtensions)
    try:
        reason = vectors.load(conn)
    finally:
        conn.close()
    assert reason is not None and "extension support" in reason


def test_sqlite_vec_loads_here() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        assert vectors.load(conn) is None
    finally:
        conn.close()


@pytest.mark.parametrize("bad", ['"', "AND OR NOT", "x*:-", "NEAR(a b)"])
async def test_query_syntax_never_breaks_search(tmp_path: Path, bad: str) -> None:
    async with knowledge_env(tmp_path) as k:
        sid = await _store(k, "plain")
        await k.service.put_file(sid, "a.md", "and or not near", None)
        index = k.component.index
        assert index is not None
        result = await index.search(
            Scope(("knowledge",), store_ids=(sid,)), bad, 5, kind="machine"
        )
        assert result.mode == "keyword"


# ------------------------------------------------------------------ AC 7


async def test_turn_context_index_size_option(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path) as k:
        sid = await _store(k, "few")
        for name in ("c.md", "a.md", "b.md"):
            await k.service.put_file(sid, name, "x", None)
        agent = await k.agent("Reader", [{"store_id": sid}])
        context = await k.component.turn_context(agent.definition, 2)
        store = next(s for s in context.stores if s.store_id == sid)
        assert store.entries == ("a.md", "b.md")
        assert "- ... 1 more (3 entries in total" in context.text
