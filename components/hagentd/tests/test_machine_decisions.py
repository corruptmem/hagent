"""TASK-287: a machine agent makes decision calls through the channel
(``POST /llm/openai/v1/decisions``, design-machine section 5.1).

The body and the answer have the native form of OpenAI. The checks, the budget and
the record are those of each other model call.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import aiohttp
import httpx2
import pytest
from helpers.fake_providers import OPENAI_BASE, OPENAI_KEY, fixture
from helpers.wait import WAIT_SECONDS, polls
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


# ------------------------------------------------------------- the refusals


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


_EFFORT_DATA = {"type": "input_json", "data": {"effort": "max"}}


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, 200),
        ({"input": [{"role": "user", "content": [_EFFORT_DATA]}]}, 200),
        ({"reasoning": {"effort": "high"}}, 403),
        ({"reasoning_effort": "low"}, 403),
        ({"input": [{"type": "configuration_update"}]}, 403),
        ({"questions": [{"type": "predicate", "reasoning": {"effort": "high"}}]}, 403),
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


# ------------------------------------------------------- the size of an answer


# ------------------------------------------------------------- the model list
