"""TASK-287: a machine agent makes decision calls through the channel
(``POST /llm/openai/v1/decisions``, design-machine section 5.1).

The body and the answer have the native form of OpenAI. The checks, the budget and
the record are those of each other model call.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import aiohttp
import httpx2
import pytest
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine.bodies import MODEL_BODIES
from hagent_app.machine.json_worker import JsonWorker
from hagent_app.providers.prices import PriceTable, TokenUsage, to_pusd
from helpers.fake_providers import OPENAI_BASE, OPENAI_KEY, fixture
from helpers.wait import WAIT_SECONDS, polls, wait_until
from test_allowed_models import _Settings

# These names are fixtures.
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_models import (  # noqa: F401
    AGENT,
    URL,
    Env,
    _json,
    _no_key,
    make_env,
    place,
)
from test_machine_responses import Calls, calls  # noqa: F401
from test_machine_traces import env  # noqa: F401

MakeEnv = Callable[..., Awaitable[Env]]
PATH = "/llm/openai/v1/decisions"
LUNA = "openai/gpt-6-luna"
RECORDED = fixture("decision-openai")
BODY: dict[str, Any] = {**RECORDED["request"], "model": LUNA}
ANSWER: dict[str, Any] = RECORDED["response"]
# USD 0.10 for a million tokens.
PUSD = 100_000


def _large_answer() -> dict[str, Any]:
    """The most answers of one request: 400 questions with 255 choices each."""
    chances = [{"value": f"é{n}", "probability": 0.0039} for n in range(255)]
    answer = {"type": "choice", "choice": "é1", "probabilities": chances}
    answers = [{**answer, "name": str(n), "confidence": 0.1} for n in range(400)]
    return {**ANSWER, "answers": answers}


async def test_a_decision_goes_out_and_back_in_the_native_form(
    make_env: MakeEnv,
) -> None:
    env = await make_env()
    # The bytes of the answer do not change.
    text = json.dumps(ANSWER, indent=3).encode()
    headers = {"content-type": "application/json", "x-request-id": "r1"}
    env.upstream.reply = lambda _r: httpx2.Response(200, content=text, headers=headers)
    status, raw, got = await env.call("POST", PATH, BODY)
    assert (status, raw) == (200, text)
    assert got["Hagent-Request"]
    assert got["x-request-id"] == "r1"
    assert got["content-type"].startswith("application/json")
    _no_key(raw, got)
    (sent,) = env.upstream.seen
    assert str(sent.url) == f"{OPENAI_BASE}/decisions"
    assert sent.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert env.upstream.body() == RECORDED["request"]
    (row,) = await env.rows()
    assert (row["agent_id"], row["provider"], row["model"]) == (
        AGENT,
        "openai",
        "gpt-6-luna",
    )
    assert (row["call_type"], row["purpose"], row["status"]) == (
        "decision",
        "machine",
        "ok",
    )
    assert (row["input_tokens"], row["cost_source"]) == (469, "price_table")
    assert row["cost_pusd"] == 469 * PUSD
    assert row["reserved_pusd"] > 0
    assert await env.providers.reservations() == 0
    meter = env.providers.component.meter
    assert (await meter.budget_state(AGENT)).spent_usd > 0
    assert (await meter.budget_state("harness:machine")).spent_usd > 0


async def test_a_model_with_no_provider_is_a_model_of_openai(make_env: MakeEnv) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    status, _, _ = await env.call("POST", PATH, {**BODY, "model": "gpt-6-luna"})
    assert status == 200
    assert env.upstream.body()["model"] == "gpt-6-luna"


# ------------------------------------------------------------- the refusals


@pytest.mark.parametrize(
    "model",
    [
        "openai/gpt-4o-mini",  # a normal chat model
        "gpt-5.2",
        "openai/no-such-model",
        "openrouter/typesafe/jev-1.14",  # a decision model with another endpoint
        "openrouter/openai/gpt-6-luna",
        "typesafe/jev-1.14",
        "anthropic/claude-opus-5-5",
    ],
)
async def test_another_model_gets_the_names_of_the_decision_models(
    make_env: MakeEnv, model: str
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    status, raw, headers = await env.call("POST", PATH, {**BODY, "model": model})
    assert status == 403
    assert headers["x-should-retry"] == "false"
    error = json.loads(raw)["error"]
    assert error["code"] == "model_not_allowed"
    assert model in error["message"]
    assert error["message"].endswith(f"Models that work: {LUNA}")
    assert ("OpenRouter" in error["message"]) == model.startswith("openrouter/")
    assert env.upstream.seen == []
    assert await env.rows() == []


async def test_the_list_of_allowed_models_applies(make_env: MakeEnv) -> None:
    env = await make_env()
    settings: Any = _Settings(("openai/gpt-4o-mini",))
    env.providers.component._settings = settings
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    found = {}
    for model in (LUNA, "openai/gpt-4o-mini"):
        status, raw, _ = await env.call("POST", PATH, {**BODY, "model": model})
        error = json.loads(raw)["error"]
        assert (status, error["code"]) == (403, "model_not_allowed")
        found[model] = error["message"]
    assert "allowed_models does not allow" in found[LUNA]
    assert "none in this installation" in found["openai/gpt-4o-mini"]
    assert env.upstream.seen == []


async def test_a_spent_budget_refuses_before_the_provider(make_env: MakeEnv) -> None:
    env = await make_env(agent_daily_budget_usd=0.000001)
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    status, raw, headers = await env.call("POST", PATH, BODY)
    assert (status, headers["x-should-retry"]) == (402, "false")
    assert json.loads(raw)["error"]["code"] == "budget_spent"
    assert env.upstream.seen == []
    assert await env.providers.reservations() == 0


async def test_a_body_with_no_model_is_a_bad_request(make_env: MakeEnv) -> None:
    env = await make_env()
    body = {k: v for k, v in BODY.items() if k != "model"}
    status, raw, _ = await env.call("POST", PATH, body)
    assert (status, json.loads(raw)["error"]["code"]) == (400, "bad_request")
    assert env.upstream.seen == []


_EFFORT_DATA = {"type": "input_json", "data": {"effort": "max"}}


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        # The API has no field for the effort, so a request cannot name one.
        ({}, 200),
        ({"prompt_cache_key": "k", "safety_identifier": "s"}, 200),
        # The word in the data of the agent is no control.
        ({"input": [{"role": "user", "content": [_EFFORT_DATA]}]}, 200),
        # A field that hagent does not know can change the effort.
        ({"reasoning": {"effort": "high"}}, 403),
        ({"reasoning": {"effort": "minimal"}}, 403),
        ({"reasoning_effort": "low"}, 403),
        ({"input": [{"type": "configuration_update"}]}, 403),
        ({"questions": [{"type": "predicate", "reasoning": {"effort": "high"}}]}, 403),
        ({"questions": [{"type": "predicate", "output_config": {}}]}, 403),
    ],
)
async def test_the_effort_cap_of_the_model_applies(
    calls: Calls, fields: dict[str, Any], status: int
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent(machine__effort_caps={LUNA: "low"})
    upstream.reply = lambda _r: _json(200, ANSWER)
    got, reply = await env.call(agent.id, "POST", PATH, {**BODY, **fields})
    assert got == status, reply
    assert len(upstream.seen) == (status == 200)
    if status == 403:
        assert reply["error"]["code"] == "model_not_allowed"


async def test_a_good_decision_does_not_hide_a_refused_effort(calls: Calls) -> None:
    """A chat call of the same model still has too much effort."""
    env, upstream, providers = calls
    agent = await env.machine_agent(machine__effort_caps={LUNA: "low"})
    upstream.reply = lambda _r: _json(200, ANSWER)
    relay = env.machine._model_relay()
    assert relay is not None
    seen: list[str | None] = []
    relay.on_effort_checked = lambda _agent, _key, cause: seen.append(cause)
    chat = {"model": LUNA, "input": "Hi", "reasoning": {"effort": "high"}}
    await env.call(agent.id, "POST", "/llm/openai/v1/responses", chat)
    status, _ = await env.call(agent.id, "POST", PATH, BODY)
    assert status == 200
    assert len(seen) == 1
    assert seen[0] is not None
    assert providers.meter is not None


# --------------------------------------------------- the record and the cost


async def test_an_answer_with_no_usage_costs_the_estimate(make_env: MakeEnv) -> None:
    env = await make_env()
    for usage in ({}, {"usage": None}, {"usage": "many"}):
        answer = {k: v for k, v in ANSWER.items() if k != "usage"} | usage
        env.upstream.reply = lambda _r, a=answer: _json(200, a)
        status, raw, _ = await env.call("POST", PATH, BODY)
        assert (status, json.loads(raw)) == (200, answer)
        row = (await env.rows())[-1]
        assert row["cost_source"] == "estimated"
        assert 0 < row["cost_pusd"] <= row["reserved_pusd"]
    assert await env.providers.reservations() == 0


async def test_an_error_of_the_provider_passes_and_costs_nothing(
    make_env: MakeEnv,
) -> None:
    env = await make_env()
    error = {"error": {"message": "too many questions", "type": "invalid", "code": "x"}}
    env.upstream.reply = lambda _r: _json(400, error)
    status, raw, _ = await env.call("POST", PATH, BODY)
    assert (status, json.loads(raw)) == (400, error)
    (row,) = await env.rows()
    assert (row["status"], row["cost_source"], row["cost_pusd"]) == (
        "error",
        "refused",
        0,
    )
    assert await env.providers.reservations() == 0


@pytest.mark.parametrize("answer", [b"not json", b'{"usage": NaN}', b""])
async def test_an_answer_that_is_not_json_is_an_error_with_a_cost(
    make_env: MakeEnv, answer: bytes
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: httpx2.Response(200, content=answer)
    status, raw, headers = await env.call("POST", PATH, BODY)
    assert (status, headers["x-should-retry"]) == (502, "false")
    assert json.loads(raw)["error"]["code"] == "upstream_error"
    (row,) = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert await env.providers.reservations() == 0


async def test_a_cut_answer_ends_the_reservation(make_env: MakeEnv) -> None:
    env = await make_env()

    async def cut() -> AsyncIterator[bytes]:
        yield b'{"model": '
        raise httpx2.ReadError("cut")

    env.upstream.reply = lambda _r: httpx2.Response(200, content=cut())
    status, raw, _ = await env.call("POST", PATH, BODY)
    assert (status, json.loads(raw)["error"]["code"]) == (502, "upstream_error")
    (row,) = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert await env.providers.reservations() == 0


async def test_an_agent_that_goes_away_still_pays(make_env: MakeEnv) -> None:
    env = await make_env()
    go, started = asyncio.Event(), asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        started.set()
        await go.wait()
        yield json.dumps(ANSWER).encode()

    env.upstream.reply = lambda _r: httpx2.Response(200, content=slow())
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        call = asyncio.create_task(session.post(URL + PATH, json=BODY))
        await asyncio.wait_for(started.wait(), WAIT_SECONDS)
        assert await env.providers.reservations() == 1
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
    go.set()
    rows: list[dict[str, Any]] = []
    for _ in polls():
        if rows := await env.rows():
            break
        await asyncio.sleep(0.01)
    assert rows[0]["cost_pusd"] > 0
    assert await env.providers.reservations() == 0


def test_a_decision_has_the_cache_rates_of_its_model() -> None:
    """OpenAI guide "Decisions": the input and cache rates are the normal ones, and
    the output is free. A long prompt has the higher rates."""
    prices = PriceTable()

    def cost(usage: TokenUsage) -> int:
        return to_pusd(prices.cost("openai-decisions", "gpt-6-luna", usage).usd)

    mixed = TokenUsage(
        input_tokens=10_000,
        cache_read_tokens=6000,
        cache_write_tokens=3000,
        output_tokens=500,
    )
    assert cost(mixed) == 1000 * PUSD + 6000 * PUSD // 10 + 3000 * PUSD * 5 // 4
    assert cost(TokenUsage(input_tokens=300_000)) == 300_000 * 2 * PUSD
    long = TokenUsage(input_tokens=300_000, cache_read_tokens=300_000)
    assert cost(long) == 300_000 * 2 * PUSD // 10


@pytest.mark.parametrize("known", ["cache_read", "cache_write"])
def test_one_known_cache_rate_does_not_hide_the_other(
    monkeypatch: pytest.MonkeyPatch, known: str
) -> None:
    """genai-prices can get the two cache rates of the decisions one by one."""
    prices, find = PriceTable(), PriceTable._genai_prices

    def later(self: PriceTable, provider: str, model: str, usage: TokenUsage) -> Any:
        found = find(self, provider, model, usage)
        if provider != "openai-decisions":
            return found
        assert found.rates is not None
        rate = Decimal("0.05")
        if known == "cache_read":
            rates = replace(found.rates, cache_read=rate)
        else:
            rates = replace(found.rates, cache_write=rate)
        return replace(found, rates=rates)

    monkeypatch.setattr(PriceTable, "_genai_prices", later)
    usage = TokenUsage(input_tokens=1000, cache_read_tokens=500, cache_write_tokens=500)
    rates = prices.cost("openai-decisions", "gpt-6-luna", usage).rates
    assert rates is not None
    want = {"cache_read": Decimal("0.01"), "cache_write": Decimal("0.125")}
    want[known] = Decimal("0.05")
    assert {"cache_read": rates.cache_read, "cache_write": rates.cache_write} == want


async def test_the_reservation_covers_a_cold_cache_and_no_output(
    make_env: MakeEnv,
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    await env.call("POST", PATH, BODY)
    (row,) = await env.rows()
    size = len(json.dumps(RECORDED["request"]))
    assert row["reserved_pusd"] == (size // 3 + 1) * PUSD * 5 // 4


async def test_an_image_in_a_question_has_the_estimate_of_an_image(
    make_env: MakeEnv,
) -> None:
    env = await make_env()
    env.upstream.reply = lambda _r: _json(200, ANSWER)
    header = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x40" * 2
    data = base64.b64encode(header + b"\x00" * 300_000).decode()
    image = {"type": "input_image", "image_url": f"data:image/png;base64,{data}"}
    question = {"type": "predicate", "name": "q", "instructions": [image]}
    message = {"role": "user", "content": [image]}
    body = {"model": LUNA, "input": [message], "questions": [question]}
    status, _, _ = await env.call("POST", PATH, body)
    assert status == 200
    (row,) = await env.rows()
    assert 0 < row["reserved_pusd"] < 1000 * PUSD


# ------------------------------------------------------- the size of an answer


async def test_the_largest_answer_arrives_and_its_parse_is_in_the_worker(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = await make_env()
    text = json.dumps(_large_answer(), ensure_ascii=False).encode()
    assert len(text) > 4 * bodies_module.MIB
    env.upstream.reply = lambda _r: httpx2.Response(200, content=text)
    steps: list[str] = []
    run = JsonWorker.run

    async def worker(self: JsonWorker, step: Any, *args: Any) -> Any:
        steps.append(step.__name__)
        return await run(self, step, *args)

    monkeypatch.setattr(JsonWorker, "run", worker)
    status, raw, _ = await env.call("POST", PATH, BODY)
    assert (status, raw) == (200, text)
    assert steps.count("answer") == 1
    (row,) = await env.rows()
    assert (row["input_tokens"], row["cost_source"]) == (469, "price_table")


@pytest.mark.parametrize("limit", ["answer", "held"])
async def test_an_answer_above_a_limit_has_a_cost_and_no_retry(
    make_env: MakeEnv, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    env = await make_env()
    monkeypatch.setattr(bodies_module, "SMALL_BYTES", 0)
    resize = bodies_module.Hold.resize

    def full(self: bodies_module.Hold, size: int) -> None:
        if size > 100_000:
            raise bodies_module.BodyError("rate_limited", "too much memory")
        resize(self, size)

    if limit == "answer":
        monkeypatch.setattr(bodies_module, "MAX_ANSWER_BYTES", 100_000)
    else:
        monkeypatch.setattr(bodies_module.Hold, "resize", full)
    env.upstream.reply = lambda _r: _json(200, _large_answer())
    status, raw, headers = await env.call("POST", PATH, BODY)
    assert (status, headers["x-should-retry"]) == (413, "false")
    error = json.loads(raw)["error"]
    assert error["code"] == "too_large"
    assert "it has a cost" in error["message"]
    (row,) = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert row["cost_pusd"] > 0
    assert await env.providers.reservations() == 0


async def test_the_bytes_of_an_answer_count_until_the_agent_has_them(
    make_env: MakeEnv,
) -> None:
    """The agent does not read. The record of the call is complete, and the bytes
    still count."""
    env = await make_env()
    text = json.dumps(_large_answer()).encode()
    env.upstream.reply = lambda _r: httpx2.Response(200, content=text)
    app = env.server._sites[AGENT].runner.app
    assert app is not None
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        response = await session.post(URL + PATH, json=BODY)
        assert len(await env.rows()) == 1
        assert await env.providers.reservations() == 0
        assert app[MODEL_BODIES].held >= len(text)
        assert await response.read() == text
        await wait_until(lambda: app[MODEL_BODIES].held == 0)


# ------------------------------------------------------------- the model list


async def test_the_model_list_tells_which_models_decide(make_env: MakeEnv) -> None:
    env = await make_env(
        decision_models=[
            {"provider": "openai", "model": "decider-x"},
            {"provider": "openrouter", "model": "vendor/decider"},
        ]
    )
    component = env.providers.component

    async def models() -> dict[str, bool]:
        _, raw, _ = await env.call("GET", "/llm/openai/v1/models")
        return {m["id"]: m["decisions"] for m in json.loads(raw)["data"]}

    found = await models()
    assert found["openai/gpt-4o-mini"] is False
    assert {key for key, decides in found.items() if decides} == {
        LUNA,
        "openai/decider-x",
    }
    settings: Any = _Settings(("openai/gpt-4o*",))
    component._settings = settings
    found = await models()
    assert found
    assert not any(found.values())
