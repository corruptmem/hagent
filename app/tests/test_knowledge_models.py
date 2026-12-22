"""The embedding model, the queue and the payer of each agent type
(TASK-231.6)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.knowledge.embedder import EmbeddingModel
from hagent_app.providers.errors import (
    BudgetExceededError,
    MissingKeyError,
    ProviderHTTPError,
    ProviderResponseError,
)
from helpers.jump_clock import jump_clock
from helpers.knowledge import ANY_COST, MODEL, KnowledgeEnv, knowledge_env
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


async def test_a_restart_makes_no_call(tmp_path: Path) -> None:
    async with knowledge_env(tmp_path, model=MODEL) as k:
        await _file(k, "code", "The pump is green.")
        await k.agent("One")
        await k.idle()
    async with knowledge_env(tmp_path) as k:
        await k.idle()
        assert k.embeddings.calls == []
        assert k.embedder().search_model == MODEL


async def test_the_catalogue_waits_for_an_agent_of_the_type(k: KnowledgeEnv) -> None:
    await k.idle()
    assert k.embeddings.calls == []
    await k.agent("One", kind="machine")
    await k.idle()
    assert any(t.startswith("light.hall") for t in k.embeddings.embedded_texts())
    assert set(k.embeddings.harnesses) == {"code"}


async def test_a_history_search_uses_the_model_of_the_read_agent(
    k: KnowledgeEnv,
) -> None:
    """The passages of an agent have vectors of the model of its type. The
    agent that searches pays."""
    await k.set_model(OTHER, "code")
    reader = await k.agent("Reader")
    coder = await k.agent("Coder", kind="machine")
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
    sid = await _file(k, "code", "The roof is red.")
    await k.rows("UPDATE search_passages SET charge_agent_id = ?", agent.id)
    await k.idle()
    k.embeddings.over_budget = {agent.id}
    await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
    await k.idle()
    assert k.embedder().search_model == OTHER
    await k.service.put_file(sid, "b.md", "The furnace is green.", None)
    await k.idle()
    result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
    assert [(h.text, h.matched) for h in result.hits] == [
        ("The furnace is green.", ("vector",))
    ]
    _, body = await k.request("GET", "/api/knowledge/status?kind=code")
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
    sid = await _file(k, "code", "The furnace is green.")
    await k.idle()
    embed = k.embeddings.embed

    async def only_the_old_model(provider: Any, model: str, *a: Any, **kw: Any) -> Any:
        if model == OTHER.model:
            msg = "the new model is down"
            raise RuntimeError(msg)
        return await embed(provider, model, *a, **kw)

    monkeypatch.setattr(k.embeddings, "embed", only_the_old_model)
    await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
    await k.idle()
    _, body = await k.request("GET", "/api/knowledge/status?kind=code")
    result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
    assert (body["search_mode"], body["fallback_reason"]) == ("hybrid", None)
    assert body["search_mode"] == result.mode
    assert body["last_error"] == "the new model is down"


def _bad_response() -> ProviderResponseError:
    """The error after a paid call."""
    return ProviderResponseError("embeddings response misses a vector")


async def test_only_a_try_that_cost_money_makes_the_next_wait_longer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection error, a missing key or a spent budget costs nothing, so
    the next try comes after the normal wait (N2, F1)."""
    free = [
        ProviderHTTPError("no connection"),
        ProviderHTTPError("server error", 503),
        MissingKeyError("no key"),
        BudgetExceededError("the type budget is spent", "installation"),
    ]
    paid = [_bad_response(), ProviderHTTPError("read timeout", sent=True)]
    async with knowledge_env(
        tmp_path, model=MODEL, options={"embed_retry_seconds": 60.0}
    ) as k:
        await k.idle()
        embedder = k.embedder()
        embedder._clock = lambda: datetime(2026, 12, 10, 12, tzinfo=UTC)
        waits: list[float] = []

        async def wait_for(awaitable: Any, seconds: float) -> Any:
            waits.append(seconds)
            return await awaitable

        monkeypatch.setattr("hagent_app.knowledge.embedder.asyncio.wait_for", wait_for)

        async def failed(error: Exception) -> None:
            """One failed try, after the wait of the try before it."""
            count = len(waits)
            k.embeddings.errors = {None: error}
            embedder._retry_now.set()
            embedder.wake()
            await wait_until(lambda: len(waits) > count)

        store = await k.service.create_store("notes", "", None, kind="machine")
        k.embeddings.errors = {None: free[0]}
        await k.service.put_file(store["id"], "a.md", "The pump is green.", None)
        await wait_until(lambda: len(waits) == 1)
        for error in [*free[1:], *paid, free[0], *paid]:
            await failed(error)
        assert waits == [60, 60, 60, 60, 60, 120, 60, 240, 480]
        # A failure after the answer cost money too.
        k.embeddings.errors = {}
        monkeypatch.setattr("hagent_app.knowledge.embedder._writer", lambda _: 1)
        embedder._retry_now.set()
        await wait_until(lambda: len(waits) == 10)
        assert waits[-1] == 960


async def test_the_wait_has_a_limit_and_ends_with_the_budget_day(
    k: KnowledgeEnv,
) -> None:
    embedder = k.embedder()
    embedder._retry = 60.0
    embedder._clock = lambda: datetime(2026, 12, 10, 12, tzinfo=UTC)
    waits = []
    for embedder._failures in (0, 1, 10, 5000):
        waits.append(embedder._wait_seconds(paid=True))
    assert waits == [60, 120, 3600, 3600]
    embedder._clock = lambda: datetime(2026, 12, 10, 23, 50, tzinfo=UTC)
    assert embedder._wait_seconds(paid=True) == 601


@pytest.mark.parametrize("end", ["settings", "query"])
async def test_an_event_ends_the_wait(tmp_path: Path, end: str) -> None:
    """A change of the settings or a query that works ends the wait, and the
    old error goes (F1)."""
    async with knowledge_env(
        tmp_path, model=MODEL, options={"embed_retry_seconds": 60.0}
    ) as k:
        k.embeddings.errors = {None: _bad_response()}
        sid = await _file(k, "code", "The pump is green.")
        await k.idle()
        assert await _modes(k, sid, search=False) == "keyword"
        k.embeddings.errors = {}
        if end == "settings":
            k.hub.publish("settings", "updated", "settings")
        else:
            await k.service.search_stores([sid], "pump", 5, kind="machine")
            assert k.embedder().search_error is None
        await k.idle()
        assert k.embedder().last_error is None
        assert "The pump is green." in k.embeddings.embedded_texts()


async def test_only_the_first_query_starts_a_try_that_costs_money(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text can give a bad response at each try while queries work. A busy
    search must not pay for it again and again."""
    async with knowledge_env(
        tmp_path, model=MODEL, options={"embed_retry_seconds": 60.0}
    ) as k:
        embed, tries = k.embeddings.embed, []

        async def bad_batch(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("purpose") != "recall":
                tries.append(args)
                raise _bad_response()
            return await embed(*args, **kwargs)

        monkeypatch.setattr(k.embeddings, "embed", bad_batch)
        sid = await _file(k, "code", "The pump is green.")
        await k.idle()
        assert len(tries) == 1
        for query in ("one", "two", "three"):
            await k.service.search_stores([sid], query, 5, kind="machine")
            await k.idle()
        assert len(tries) == 2
        assert k.embedder().last_error is not None


async def _modes(k: KnowledgeEnv, sid: str, *, search: bool) -> str:
    """The mode of the status, after a search or with no search."""
    if search:
        result = await k.service.search_stores([sid], "boiler", 5, kind="machine")
    _, body = await k.request("GET", "/api/knowledge/status?kind=code")
    assert (body["fallback_reason"] is None) == (body["search_mode"] == "hybrid")
    if search:
        assert body["search_mode"] == result.mode
    return str(body["search_mode"])


@pytest.mark.parametrize("search", [True, False])
@pytest.mark.parametrize(
    ("change", "broken", "mode"),
    [
        (True, [OTHER.model], "hybrid"),
        (True, [MODEL.model, OTHER.model], "keyword"),
        (False, [MODEL.model], "keyword"),
        (False, [], "hybrid"),
        ("off", [], "keyword"),
    ],
)
async def test_the_status_and_the_search_have_the_same_mode(
    tmp_path: Path, search: bool, change: bool | str, broken: list[str], mode: str
) -> None:
    """Each row of the table of the review (F2), with the last query and with
    no query. In the second row, the old model failed before the change."""
    async with knowledge_env(
        tmp_path, model=MODEL, options={"embed_retry_seconds": 60.0}
    ) as k:
        sid = await _file(k, "code", "The furnace is green.")
        await k.idle()
        k.embeddings.errors = {m: ProviderHTTPError("down") for m in broken}
        await _file(k, "code", "The roof is red.", name="more")
        await k.idle()
        if change == "off":
            await _put(k, "code", embedding=None)
        elif change:
            await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
        await k.idle()
        assert await _modes(k, sid, search=search) == mode


async def test_the_status_follows_the_last_query(k: KnowledgeEnv) -> None:
    """The provider works again, and then it fails for a query only (F2)."""
    k.embedder()._retry = 60.0
    sid = await _file(k, "code", "The furnace is green.")
    await k.idle()
    k.embeddings.errors = {None: ProviderHTTPError("down")}
    await _file(k, "code", "The roof is red.", name="more")
    await k.idle()
    assert await _modes(k, sid, search=False) == "keyword"
    k.embeddings.errors = {}
    assert await _modes(k, sid, search=True) == "hybrid"
    await k.idle()
    k.embeddings.errors = {None: ProviderHTTPError("down")}
    with_error = await k.service.search_stores([sid], "new", 5, kind="machine")
    assert with_error.mode == "keyword"
    assert await _modes(k, sid, search=False) == "keyword"
    # The spent budget of one agent does not change the mode of the type.
    k.embeddings.errors = {}
    await k.service.search_stores([sid], "again", 5, kind="machine")
    agent = await k.agent("Spent")
    k.embeddings.over_budget = {agent.id}
    result = await k.service.search_stores(
        [sid], "more", 5, kind="machine", agent_id=agent.id
    )
    assert result.mode == "keyword"
    assert await _modes(k, sid, search=False) == "hybrid"


async def _spent_agent(k: KnowledgeEnv, text: str) -> str:
    """An agent that pays for one text."""
    agent = await k.agent("Spent")
    await _file(k, "code", text, name="own")
    await k.rows(
        "UPDATE search_passages SET charge_agent_id = ? WHERE text = ?", agent.id, text
    )
    await k.idle()
    return agent.id


async def test_a_short_refusal_does_not_complete_the_change(k: KnowledgeEnv) -> None:
    """A running turn holds the rest of the budget. The search keeps the old
    model until the turn ends (F3)."""
    agent = await _spent_agent(k, "The roof is red.")
    k.embeddings.reserved = {agent}
    await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
    await k.idle()
    assert k.embedder().search_model == MODEL
    _, body = await k.request("GET", "/api/knowledge/status?kind=code")
    assert (body["budget_skipped_agents"], body["pending_embeddings"]) == ([], 1)
    k.embeddings.reserved = set()
    await wait_until(lambda: k.embedder().search_model == OTHER)


async def test_a_text_that_the_type_refuses_does_not_stop_the_other_payers(
    k: KnowledgeEnv,
) -> None:
    """The batch of one payer is too large for the rest of the budget of the
    type. The texts of the others still fit (N1)."""
    refused = await _spent_agent(k, "The roof is red.")
    other = await k.agent("Other")
    await _file(k, "code", "The door is blue.", name="other")
    await k.rows(
        "UPDATE search_passages SET charge_agent_id = ? WHERE text = ?",
        other.id,
        "The door is blue.",
    )
    await _file(k, "code", "The pump is green.", name="document")
    await k.idle()
    for payer, waiting in (
        (refused, "The roof is red."),
        (None, "The pump is green."),
    ):
        await k.set_model(MODEL, "code")
        await wait_until(lambda: k.embedder().search_model == MODEL)
        await k.idle()
        k.embeddings.calls.clear()
        k.embeddings.type_refuses = {payer}
        await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
        await wait_until(
            lambda: (
                {"The roof is red.", "The door is blue.", "The pump is green."}
                - set(k.embeddings.embedded_texts())
                == {waiting}  # noqa: B023 - the wait ends in this round
            )
        )
        await k.idle()
        # The refusal is an error of the type, and the change is not complete.
        assert k.embedder().last_error == "the type budget is spent"
        assert k.embedder().search_model == MODEL
        k.embeddings.type_refuses = set()
        await wait_until(lambda: k.embedder().search_model == OTHER)
        assert k.embedder().last_error is None


async def test_a_refusal_of_the_type_waits_for_the_next_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue asks one time for each payer, then it waits (N1)."""
    options = {"embed_retry_seconds": 60.0}
    async with knowledge_env(tmp_path, model=MODEL, options=options) as k:
        agent = await _spent_agent(k, "The roof is red.")
        k.embedder()._clock = lambda: datetime(2026, 12, 10, 12, tzinfo=UTC)
        with jump_clock(monkeypatch):
            start = time.monotonic()
            k.embeddings.type_refuses = {agent, None}
            await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=ANY_COST)
            await asyncio.sleep(600)
            tries = k.embeddings.refusals.count(agent)
            assert 2 <= tries <= (time.monotonic() - start) / 60 + 1
            assert k.embeddings.refusals.count(None) <= tries + 1


# ------------------------------------------------------------ the estimate


def _seen(refusal: Any) -> dict[str, Any]:
    """The confirmation of the estimate in a refusal, as the UI sends it."""
    details = refusal["error"]["details"]
    return {"texts": details["texts"], "cost_usd": details["cost_usd"]}


async def test_an_equal_cost_is_confirmed(k: KnowledgeEnv) -> None:
    await _file(k, "code", "The pump is green.")
    await k.idle()
    _, body = await _put(k, "code", embedding=OTHER.to_data())
    seen = _seen(body)
    status, _ = await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=seen)
    assert status == 200


async def test_an_old_client_gets_a_clear_answer(k: KnowledgeEnv) -> None:
    """Only ``confirm: true`` names no amount. The old UI shows this error; with
    the code of the question, it would ask the same question again."""
    await _file(k, "code", "The pump is green.")
    await k.idle()
    k.embeddings.calls.clear()
    status, body = await _put(k, "code", embedding=OTHER.to_data(), confirm=True)
    assert (status, body["error"]["code"]) == (400, "confirm_estimate_required")
    assert "confirm_estimate" in body["error"]["message"]
    assert body["error"]["details"]["texts"] == 1
    await k.idle()
    assert (k.embedder().model, k.embeddings.calls) == (MODEL, [])
    # A change that costs nothing needs no confirmation.
    assert (await _put(k, "code", embedding=None, confirm=True))[0] == 200


@pytest.mark.parametrize(
    "seen",
    [
        True,
        {},
        {"texts": 1},
        {"cost_usd": 1},
        {"texts": -1, "cost_usd": 1},
        {"texts": 1, "cost_usd": -1},
        {"texts": 1, "cost_usd": True},
        {"texts": 1, "cost_usd": "1"},
        {"texts": 1, "cost_usd": 10**400},
        {"texts": 1, "cost_usd": float("inf")},
        {"texts": 1, "cost_usd": float("nan")},
    ],
)
async def test_a_bad_confirmation_is_refused(k: KnowledgeEnv, seen: Any) -> None:
    await _file(k, "code", "The pump is green.")
    status, _ = await _put(k, "code", embedding=OTHER.to_data(), confirm_estimate=seen)
    assert status == 400
    assert k.embedder().model == MODEL


@pytest.mark.parametrize(
    ("left", "priced", "over"),
    [("1", True, False), ("0.000001", True, True), ("0", False, True)],
)
async def test_the_estimate_names_an_agent_that_cannot_pay(
    k: KnowledgeEnv, left: str, priced: bool, over: bool
) -> None:
    """The operator sees before the change whose texts must wait (F3)."""
    agent = await _spent_agent(k, "The roof is red.")
    k.costs.agent_left = {agent: Decimal(left)}
    k.costs.priced, k.costs.reserve = priced, True
    _, body = await _put(k, "code", embedding=OTHER.to_data())
    payers = body["error"]["details"]["payers"]
    assert {p["agent_id"]: p["over_budget"] for p in payers} == {
        None: False,
        agent: over,
    }


async def test_a_model_that_the_app_cannot_use_is_refused(k: KnowledgeEnv) -> None:
    await _file(k, "code", "The pump is green.")
    k.costs.keys = {"openai"}
    body = {"embedding": OTHER.to_data(), "confirm_estimate": ANY_COST}
    status, error = await _put(k, "code", **body)
    assert (status, error["error"]["code"]) == (422, "no_api_key")
    k.costs.keys.add("openrouter")
    k.costs.priced = False
    status, error = await _put(k, "code", **body)
    assert (status, error["error"]["code"]) == (422, "price_unknown")
    assert k.embedder().model == MODEL
    # The option unknown_price_reserve_usd permits the model, with no cost.
    k.costs.reserve = True
    status, error = await _put(k, "code", embedding=OTHER.to_data())
    assert status == 409 and error["error"]["details"]["cost_usd"] is None
    # The operator confirms the number of texts: the price has no amount.
    seen = {"texts": error["error"]["details"]["texts"], "cost_usd": None}
    for wrong in ({**seen, "texts": 0}, ANY_COST):
        status, error = await _put(
            k, "code", embedding=OTHER.to_data(), confirm_estimate=wrong
        )
        assert (status, error["error"]["code"]) == (409, "reindex_confirm_required")
    body["confirm_estimate"] = seen
    assert (await _put(k, "code", **body))[0] == 200


async def test_a_machine_has_no_model(k: KnowledgeEnv) -> None:
    status, body = await k.request("GET", SETTINGS + "machine")
    assert (status, body["error"]["code"]) == (422, "stores_not_supported")


async def test_a_change_of_nothing_writes_nothing(k: KnowledgeEnv) -> None:
    """The old values in a PATCH make no new time and no event (F10)."""
    sid = await _file(k, "code", "The pump is green.")
    await k.idle()
    before = await k.service.store(sid)
    path = f"/api/knowledge/stores/{sid}"
    k.events.clear()
    for body in ({"agent_kind": "code"}, {"name": before["name"]}):
        assert await k.request("PATCH", path, body) == (200, before)
    assert k.events == []
    _, after = await k.request(
        "PATCH", path, {"agent_kind": "code", "description": "x"}
    )
    assert after["updated_at"] > before["updated_at"]
    assert len(k.events) == 1
