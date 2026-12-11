"""The embedding model, the queue and the payer of each agent type
(TASK-231.6)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.knowledge.embedder import EmbeddingModel
from hagent_app.providers.errors import BudgetExceededError
from helpers.knowledge import MODEL, KnowledgeEnv, knowledge_env
from helpers.wait import wait_until

OTHER = EmbeddingModel("openrouter", "vendor/model:free", 32)
SETTINGS = "/api/knowledge/settings/"


@pytest.fixture
async def k(tmp_path: Path) -> AsyncIterator[KnowledgeEnv]:
    async with knowledge_env(tmp_path, model=MODEL) as env:
        yield env


async def _file(k: KnowledgeEnv, kind: str, text: str, name: str = "notes") -> str:
    """A store of a type with one file."""
    store = await k.service.create_store(name, "", None, kind=kind)
    await k.service.put_file(store["id"], "a.md", text, None)
    return str(store["id"])


async def _models(k: KnowledgeEnv) -> set[str]:
    rows = await k.rows("SELECT DISTINCT model FROM search_embeddings")
    return {r[0] for r in rows}


async def _put(k: KnowledgeEnv, kind: str, **body: Any) -> tuple[int, Any]:
    return await k.request("PUT", SETTINGS + kind, body)


def test_a_model_key_gives_the_model_back() -> None:
    for model in (MODEL, OTHER, EmbeddingModel("openai", "m")):
        assert EmbeddingModel.from_key(model.key) == model


async def test_a_change_embeds_only_the_texts_of_its_type(k: KnowledgeEnv) -> None:
    await _file(k, "pipeline", "The pump is green.")
    await _file(k, "code", "The roof is red.")
    await k.idle()
    k.embeddings.calls.clear()
    k.embeddings.harnesses.clear()
    status, _ = await _put(k, "code", embedding=OTHER.to_data(), confirm=True)
    assert status == 200
    await k.idle()
    assert k.embeddings.calls == [(OTHER.model, ("The roof is red.",), None)]
    assert k.embeddings.harnesses == ["code"]
    # The vectors of the other type stay, and its search uses them.
    assert await _models(k) == {MODEL.key, OTHER.key}
    _, body = await k.request("GET", SETTINGS + "pipeline")
    assert body == {"embedding": MODEL.to_data()}


async def test_two_types_with_one_model_share_the_vector(k: KnowledgeEnv) -> None:
    await _file(k, "pipeline", "The pump is green.")
    await _file(k, "code", "The pump is green.")
    await k.idle()
    assert k.embeddings.embedded_texts().count("The pump is green.") == 1


async def test_two_queues_do_not_pay_for_one_text_at_the_same_time(
    k: KnowledgeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both types wait for the same text while the provider is slow."""
    await k.set_model(None)
    await _file(k, "pipeline", "The pump is green.")
    await _file(k, "code", "The pump is green.")
    embed = k.embeddings.embed

    async def slow(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.05)
        return await embed(*args, **kwargs)

    monkeypatch.setattr(k.embeddings, "embed", slow)
    k.embeddings.calls.clear()
    await k.set_model(MODEL)
    await k.idle()
    assert k.embeddings.embedded_texts() == ["The pump is green."]


async def test_the_search_keeps_the_old_model_until_the_new_one_is_complete(
    k: KnowledgeEnv,
) -> None:
    sid = await _file(k, "pipeline", "The furnace is green.")
    await k.idle()
    k.embeddings.fail = True
    await _put(k, "pipeline", embedding=OTHER.to_data(), confirm=True)
    await k.idle()
    _, body = await k.request("GET", "/api/knowledge/status?kind=pipeline")
    assert body["embedding"] == OTHER.to_data()
    assert body["search_embedding"] == MODEL.to_data()
    assert body["pending_embeddings"] == 1
    assert await _models(k) == {MODEL.key}

    # The way back costs nothing: the old vectors are still there.
    k.embeddings.fail = False
    k.embeddings.calls.clear()
    _, estimate = await k.request(
        "GET",
        SETTINGS + "pipeline/estimate",
        params={"provider": "openai", "model": MODEL.model, "dimensions": "32"},
    )
    assert estimate["texts"] == 0
    assert (await _put(k, "pipeline", embedding=MODEL.to_data()))[0] == 200
    await k.idle()
    assert k.embeddings.calls == []
    result = await k.service.search_stores([sid], "boiler", 5, kind="pipeline")
    assert [h.matched for h in result.hits] == [("vector",)]


async def test_the_switch_deletes_a_model_that_no_type_uses(k: KnowledgeEnv) -> None:
    await _file(k, "pipeline", "The pump is green.")
    await _file(k, "code", "The roof is red.")
    await k.idle()
    for kind, left in (("code", {MODEL.key, OTHER.key}), ("pipeline", {OTHER.key})):
        await _put(k, kind, embedding=OTHER.to_data(), confirm=True)
        await k.idle()
        assert await _models(k) == left
        assert k.embedder(kind).search_model == OTHER
        rows = await k.rows(
            "SELECT value FROM knowledge_settings WHERE key = ?",
            f"{kind}.embedded_model",
        )
        assert rows[0][0] == OTHER.key


async def test_vector_search_off_keeps_the_vectors(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        await _file(k, "pipeline", "The pump is green.")
        await k.idle()
        assert (await _put(k, "pipeline", embedding=None))[0] == 200
        # The queue of the other type prunes. It must not delete them.
        await _put(k, "code", embedding=OTHER.to_data(), confirm=True)
        await k.idle()
        assert MODEL.key in await _models(k)
    async with knowledge_env(tmp_path) as k:
        await k.idle()
        assert k.embedder().model is None
        assert MODEL.key in await _models(k)
        # On again: no confirmation, because no text needs a vector.
        assert (await _put(k, "pipeline", embedding=MODEL.to_data()))[0] == 200
        await k.idle()
        assert k.embeddings.calls == []


async def test_a_restart_makes_no_call(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        await _file(k, "pipeline", "The pump is green.")
        await k.agent("One")
        await k.idle()
    async with knowledge_env(tmp_path) as k:
        await k.idle()
        assert k.embeddings.calls == []
        assert k.embedder().search_model == MODEL


@pytest.mark.parametrize("reason", ["budget", "key"])
async def test_a_stopped_type_does_not_stop_the_other_type(
    k: KnowledgeEnv, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    embed = k.embeddings.embed

    async def one_type(*args: Any, **kwargs: Any) -> Any:
        if kwargs["harness"] == "pipeline":
            if reason == "budget":
                msg = "daily budget of the pipeline harness is spent"
                raise BudgetExceededError(msg, "installation")
            msg = "no API key"
            raise RuntimeError(msg)
        return await embed(*args, **kwargs)

    monkeypatch.setattr(k.embeddings, "embed", one_type)
    await _file(k, "pipeline", "The pump is green.")
    await _file(k, "code", "The roof is red.")
    await k.idle()
    assert k.embeddings.embedded_texts() == ["The roof is red."]
    _, mine = await k.request("GET", "/api/knowledge/status?kind=pipeline")
    _, theirs = await k.request("GET", "/api/knowledge/status?kind=code")
    assert (mine["search_mode"], mine["pending_embeddings"]) == ("keyword", 1)
    assert (theirs["search_mode"], theirs["last_error"]) == ("hybrid", None)


async def test_the_catalogue_waits_for_an_agent_of_the_type(k: KnowledgeEnv) -> None:
    await k.idle()
    assert k.embeddings.calls == []
    await k.agent("One", kind="code")
    await k.idle()
    assert any(t.startswith("light.hall") for t in k.embeddings.embedded_texts())
    assert set(k.embeddings.harnesses) == {"code"}


async def test_only_a_live_agent_of_the_type_pays_for_its_text(
    k: KnowledgeEnv,
) -> None:
    """A migrated or moved store can hold text of an agent of the other
    type, or of a deleted agent. Then the type of the store pays."""
    await k.set_model(None)
    live, gone = await k.agent("Live"), await k.agent("Gone")
    coder = await k.agent("Coder", kind="code")
    sid = await _file(k, "pipeline", "Text 0.")
    for i, agent in enumerate((live, gone, coder), start=1):
        await k.service.put_file(sid, f"{i}.md", f"Text {i}.", None)
        await k.rows(
            "UPDATE search_passages SET charge_agent_id = ? WHERE text = ?",
            agent.id,
            f"Text {i}.",
        )
    await k.h.agents.delete(gone.id, "keep")
    missing = await k.embedder().missing(MODEL)
    assert [(p.agent_id, p.texts) for p in missing if p.agent_id] == [(live.id, 1)]
    k.embeddings.calls.clear()
    await k.set_model(MODEL, "pipeline")
    await k.idle()
    payers = {t: a for _, batch, a in k.embeddings.calls for t in batch}
    assert {t: payers[t] for t in payers if t.startswith("Text")} == {
        "Text 0.": None,
        "Text 1.": live.id,
        "Text 2.": None,
        "Text 3.": None,
    }
    assert set(k.embeddings.harnesses) == {"pipeline"}


async def test_a_history_search_uses_the_model_of_the_read_agent(
    k: KnowledgeEnv,
) -> None:
    """The passages of an agent have vectors of the model of its type. The
    agent that searches pays."""
    await k.set_model(OTHER, "code")
    reader = await k.agent("Reader")
    coder = await k.agent("Coder", kind="code")
    history = k.component.history
    assert history is not None
    await history.index_record(
        coder.id, "r1", "The furnace is on.", kind="turn", at="2026-12-10T00:00:00Z"
    )
    await k.idle()
    k.embeddings.calls.clear()
    found = await history.search_history(
        coder.id, "boiler", {}, 5, charge_agent_id=reader.id
    )
    assert len(found) == 1
    assert k.embeddings.calls == [(OTHER.model, ("boiler",), reader.id)]


# ------------------------------------------- a change that does not go well


async def test_an_agent_with_no_budget_does_not_stop_the_change(
    k: KnowledgeEnv,
) -> None:
    """The search finds new text after the change. The text of the agent
    waits for its budget, and the type does not pay for it (S3)."""
    agent = await k.agent("Spent")
    sid = await _file(k, "pipeline", "The roof is red.")
    await k.rows("UPDATE search_passages SET charge_agent_id = ?", agent.id)
    await k.idle()
    k.embeddings.over_budget = {agent.id}
    await _put(k, "pipeline", embedding=OTHER.to_data(), confirm=True)
    await k.idle()
    assert k.embedder().search_model == OTHER
    await k.service.put_file(sid, "b.md", "The furnace is green.", None)
    await k.idle()
    result = await k.service.search_stores([sid], "boiler", 5, kind="pipeline")
    assert [(h.text, h.matched) for h in result.hits] == [
        ("The furnace is green.", ("vector",))
    ]
    _, body = await k.request("GET", "/api/knowledge/status?kind=pipeline")
    assert body["budget_skipped_agents"] == [agent.id]
    assert body["pending_embeddings"] > 0
    red = [c for c in k.embeddings.calls if "The roof is red." in c[1]]
    assert OTHER.model not in {model for model, _, _ in red}
    # The agent has budget again.
    k.embeddings.over_budget = set()
    await wait_until(lambda: k.embedder().budget_skipped == ())
    [last] = [
        c
        for c in k.embeddings.calls
        if c[0] == OTHER.model and "The roof is red." in c[1]
    ]
    assert last[2] == agent.id


async def test_an_error_of_the_new_model_does_not_change_the_search_mode(
    k: KnowledgeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status names the mode of the search and the error of the queue
    (S4)."""
    sid = await _file(k, "pipeline", "The furnace is green.")
    await k.idle()
    embed = k.embeddings.embed

    async def only_the_old_model(provider: Any, model: str, *a: Any, **kw: Any) -> Any:
        if model == OTHER.model:
            msg = "the new model is down"
            raise RuntimeError(msg)
        return await embed(provider, model, *a, **kw)

    monkeypatch.setattr(k.embeddings, "embed", only_the_old_model)
    await _put(k, "pipeline", embedding=OTHER.to_data(), confirm=True)
    await k.idle()
    _, body = await k.request("GET", "/api/knowledge/status?kind=pipeline")
    result = await k.service.search_stores([sid], "boiler", 5, kind="pipeline")
    assert (body["search_mode"], body["fallback_reason"]) == ("hybrid", None)
    assert body["search_mode"] == result.mode
    assert body["last_error"] == "the new model is down"


async def test_off_in_a_change_keeps_the_paid_vectors(tmp_path: Path) -> None:
    """The vectors of the new model stay, also after a restart. They go when
    the index of another model is complete (S5)."""
    third = EmbeddingModel("openai", "text-embedding-3-large", 32)
    async with knowledge_env(tmp_path, model=MODEL) as k:
        await _file(k, "pipeline", "The pump is green.")
        sid = await _file(k, "pipeline", "The roof is red.", name="more")
        await k.idle()
        # One text has a paid vector of the new model, and one waits.
        await k.rows(
            "INSERT INTO search_embeddings SELECT content_hash, ?, dims, vector, "
            "created_at FROM search_embeddings WHERE content_hash IN "
            "(SELECT content_hash FROM search_passages WHERE store_id <> ?)",
            OTHER.key,
            sid,
        )
        k.embeddings.fail = True
        await _put(k, "pipeline", embedding=OTHER.to_data(), confirm=True)
        await k.idle()
        assert (await _put(k, "pipeline", embedding=None))[0] == 200
        k.embeddings.fail = False
        # The queue of the other type deletes what no type keeps.
        await _file(k, "code", "The door is blue.")
        await k.idle()
        assert await _models(k) == {MODEL.key, OTHER.key}
    async with knowledge_env(tmp_path) as k:
        await _file(k, "code", "The wall is grey.", name="wall")
        await k.idle()
        assert await _models(k) == {MODEL.key, OTHER.key}
        await _put(k, "code", embedding=third.to_data(), confirm=True)
        await k.idle()
        assert await _models(k) == {MODEL.key, OTHER.key, third.key}
        await _put(k, "pipeline", embedding=third.to_data(), confirm=True)
        await k.idle()
        assert await _models(k) == {third.key}


async def test_a_failed_try_makes_the_next_wait_longer(tmp_path: Path) -> None:
    """A bad response costs money at each try (N2)."""
    async with knowledge_env(
        tmp_path, model=MODEL, options={"embed_retry_seconds": 60.0}
    ) as k:
        embedder = k.embedder()
        waits = []
        for embedder._failures in (0, 1, 2, 3, 10, 5000):
            waits.append(embedder._wait_seconds())
        assert waits == [60, 120, 240, 480, 3600, 3600]
        embedder._failures = 0
        k.embeddings.fail = True
        await _file(k, "pipeline", "The pump is green.")
        await k.idle()
        assert embedder._failures == 1
        # A change of the settings ends the wait.
        k.embeddings.fail = False
        k.hub.publish("settings", "updated", "settings")
        await k.idle()
        assert (embedder._failures, embedder.last_error) == (0, None)
        assert "The pump is green." in k.embeddings.embedded_texts()


# ------------------------------------------------------------ the estimate


async def test_a_change_needs_a_confirmed_estimate(k: KnowledgeEnv) -> None:
    text = "The pump is green."
    await _file(k, "pipeline", text)
    await _file(k, "pipeline", text, name="same-text")
    await k.idle()
    k.embeddings.calls.clear()
    status, body = await _put(k, "pipeline", embedding=OTHER.to_data())
    assert (status, body["error"]["code"]) == (409, "reindex_confirm_required")
    tokens = len(text) // 3 + 1
    expected = {
        "embedding": OTHER.to_data(),
        "texts": 1,
        "tokens": tokens,
        "cost_usd": pytest.approx(tokens / 1e6),
        "payers": [
            {
                "agent_id": None,
                "texts": 1,
                "tokens": tokens,
                "cost_usd": pytest.approx(tokens / 1e6),
            }
        ],
        "budget_usd": 10.0,
        "budget_left_usd": 4.0,
    }
    assert body["error"]["details"] == expected
    query = {"provider": OTHER.provider, "model": OTHER.model, "dimensions": "32"}
    status, body = await k.request("GET", SETTINGS + "pipeline/estimate", params=query)
    assert (status, body) == (200, expected)
    await k.idle()
    assert k.embedder().model == MODEL
    assert k.embeddings.calls == []


async def test_the_estimate_names_what_each_agent_pays(k: KnowledgeEnv) -> None:
    await k.set_model(None)
    agent = await k.agent("Writer")
    assert agent.private_store is not None
    result = await k.call(
        agent,
        "knowledge.write",
        {
            "store_id": agent.private_store.id,
            "path": "a.md",
            "mode": "create",
            "content": "The pump is green.",
        },
    )
    assert result.ok
    _, body = await k.request(
        "GET",
        SETTINGS + "pipeline/estimate",
        params={"provider": "openai", "model": MODEL.model},
    )
    payers = {p["agent_id"]: p["texts"] for p in body["payers"]}
    assert payers[agent.id] == 1
    # The type pays for the entity catalogue.
    assert payers[None] == body["texts"] - 1 > 0


async def test_a_model_that_the_app_cannot_use_is_refused(k: KnowledgeEnv) -> None:
    await _file(k, "pipeline", "The pump is green.")
    k.costs.keys = {"openai"}
    body = {"embedding": OTHER.to_data(), "confirm": True}
    status, error = await _put(k, "pipeline", **body)
    assert (status, error["error"]["code"]) == (422, "no_api_key")
    k.costs.keys.add("openrouter")
    k.costs.priced = False
    status, error = await _put(k, "pipeline", **body)
    assert (status, error["error"]["code"]) == (422, "price_unknown")
    assert k.embedder().model == MODEL
    # The option unknown_price_reserve_usd permits the model, with no cost.
    k.costs.reserve = True
    status, error = await _put(k, "pipeline", embedding=OTHER.to_data())
    assert status == 409 and error["error"]["details"]["cost_usd"] is None
    assert (await _put(k, "pipeline", **body))[0] == 200


async def test_a_machine_has_no_model(k: KnowledgeEnv) -> None:
    status, body = await k.request("GET", SETTINGS + "machine")
    assert (status, body["error"]["code"]) == (422, "stores_not_supported")


async def test_a_store_move_needs_a_confirmed_estimate(k: KnowledgeEnv) -> None:
    sid = await _file(k, "pipeline", "The pump is green.")
    await k.set_model(OTHER, "code")
    await k.idle()
    path = f"/api/knowledge/stores/{sid}"
    status, body = await k.request("PATCH", path, {"agent_kind": "code"})
    assert (status, body["error"]["code"]) == (409, "reindex_confirm_required")
    assert body["error"]["details"]["texts"] == 1
    k.embeddings.calls.clear()
    status, body = await k.request(
        "PATCH", path, {"agent_kind": "code", "confirm": True}
    )
    assert (status, body["agent_kind"]) == (200, "code")
    await wait_until(lambda: k.embeddings.calls != [])
    await k.idle()
    assert k.embeddings.calls == [(OTHER.model, ("The pump is green.",), None)]
    # The way back costs a vector of the first model again, or nothing while
    # that vector is in the database.
    await k.set_model(MODEL, "code")
    await k.idle()
    status, body = await k.request("PATCH", path, {"agent_kind": "pipeline"})
    assert (status, body["agent_kind"]) == (200, "pipeline")


async def test_one_request_moves_and_changes_a_store(k: KnowledgeEnv) -> None:
    """A refusal changes nothing, and it comes before the question about the
    cost (S6)."""
    sid = await _file(k, "pipeline", "The pump is green.")
    await k.service.create_store("notes", "", None, kind="code")
    await k.service.create_store("taken", "", None, kind="code")
    await k.set_model(OTHER, "code")
    await k.idle()
    k.embeddings.calls.clear()
    path = f"/api/knowledge/stores/{sid}"
    before = await k.service.store(sid)
    for body, code in (
        ({"name": "taken", "confirm": True}, "name_conflict"),
        ({"name": "taken"}, "name_conflict"),
        # The old name is in use in the other type.
        ({"description": "x", "confirm": True}, "name_conflict"),
        ({"name": "free", "size_limit": 1000}, "reindex_confirm_required"),
    ):
        status, error = await k.request("PATCH", path, {"agent_kind": "code", **body})
        assert (status, error["error"]["code"]) == (409, code), body
        assert await k.service.store(sid) == before
    assert k.embeddings.calls == []
    status, after = await k.request(
        "PATCH",
        path,
        {
            "agent_kind": "code",
            "name": "free",
            "description": "x",
            "size_limit": 2000,
            "confirm": True,
        },
    )
    assert status == 200
    changed = {key for key in after if after[key] != before[key]}
    assert changed == {"agent_kind", "name", "description", "size_limit", "updated_at"}
