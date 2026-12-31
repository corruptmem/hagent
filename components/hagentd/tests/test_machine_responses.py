"""TASK-210.36: the Responses API of the machine channel in the app records,
and the problems that stop the model calls of a machine agent."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast

import httpx2
import pytest
from hagent_app.providers.prices import TokenUsage, to_pusd
from hagent_app.providers.service import ProvidersComponent
from helpers.fake_providers import OPENAI_KEY, provider_options, sse_from_json
from test_machine_chat import Env as ChatEnv

# These names are fixtures.
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_models import (  # noqa: F401
    ANTHROPIC_MODEL,
    KEYS,
    Env,
    Upstream,
    _chat_reply,
    _json,
    make_env,
)
from test_machine_traces import env  # noqa: F401

MODEL = "openai/gpt-5.2"
OTHER = "openai/gpt-5-mini"
PATH = "/llm/openai/v1/responses"
USAGE = {
    "input_tokens": 1000,
    "input_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 0},
    "output_tokens": 50,
    "output_tokens_details": {"reasoning_tokens": 30},
    "total_tokens": 1050,
}
TOKENS = TokenUsage(
    input_tokens=1000, cache_read_tokens=600, output_tokens=50, reasoning_tokens=30
)


def _answer(*output: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-5.2",
        "output": list(output),
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": USAGE,
        **fields,
    }


def _text(text: str) -> dict[str, Any]:
    part = {"type": "output_text", "text": text, "annotations": []}
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [part],
    }


def _stream(
    body: dict[str, Any], *, end: str = "response.completed"
) -> httpx2.Response:
    text = sse_from_json(body)
    assert text is not None
    text = text.replace("response.completed", end)
    return httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


def _provider(request: httpx2.Request) -> httpx2.Response:
    """Reasoning and a shell command, then an answer."""
    body = json.loads(request.content)
    if body["input"][-1].get("type") == "function_call_output":
        return _stream(_answer(_text("It is 4 degrees.")))
    reasoning = {
        "id": "rs_1",
        "type": "reasoning",
        "summary": [],
        "encrypted_content": "encrypted-1",
    }
    call = {
        "id": "fc_1",
        "type": "function_call",
        "call_id": "call_1",
        "name": "shell",
        "arguments": json.dumps({"command": "echo 4", "summary": "Read it"}),
        "status": "completed",
    }
    return _stream(_answer(reasoning, call))


def _content(path: str) -> dict[str, Any]:
    """The content of a stream request that shows each event of the provider."""
    if path.endswith("/responses"):
        return {"input": "Hi"}
    return {"messages": [], "stream_options": {"include_usage": True}}


async def _reserved(env: Env, **fields: Any) -> int:
    body = {"model": "gpt-5.2", "input": "Hi", **fields}
    status, raw, _ = await env.call("POST", PATH, body)
    assert status == 200, raw
    return int((await env.rows())[-1]["reserved_pusd"])


async def test_the_output_limit_of_a_responses_call_sets_its_reservation(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """With no limit, the app reserves the limit that it adds."""
    env = await make_env(chat_max_output_tokens=40_000, agent_daily_budget_usd=5.0)
    env.upstream.reply = lambda _r: _json(200, _answer(_text("Hi")))
    prices = env.providers.component.meter.prices

    def output(tokens: int) -> int:
        usage = TokenUsage(output_tokens=tokens)
        return to_pusd(prices.cost("openai", "gpt-5.2", usage).usd)

    small, none = await _reserved(env, max_output_tokens=100), await _reserved(env)
    # The input of the two requests differs by some characters.
    assert none - small == pytest.approx(output(40_000) - output(100), rel=0.01)


async def test_a_failed_responses_stream_has_its_real_cost_and_its_error(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    error = {"code": "server_error", "message": "The model stopped"}
    body = _answer(_text("Cut"), status="failed", error=error)
    env.upstream.reply = lambda _r: _stream(body, end="response.failed")
    await _reserved(env, stream=True)
    [row] = await env.rows()
    assert (row["cost_source"], row["output_tokens"]) == ("price_table", 50)
    assert row["status"] == "error"
    assert row["error"].startswith(
        "UpstreamError: the provider sent an error in the stream: "
    )
    assert "The model stopped" in row["error"]

    # With no usage, the call has an estimate: the provider read the input.
    body["usage"] = None
    await _reserved(env, stream=True)
    row = (await env.rows())[-1]
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert row["cost_pusd"] > 0


# ------------------------------------------------------------ the problems


@pytest.fixture
async def calls(chat_env: ChatEnv) -> Any:
    """The machine chat with the real relay and the real meter."""
    upstream = Upstream()
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream.handle))
    providers = ProvidersComponent(http_client=client)
    config = chat_env.ctx.config
    options = {
        **config.options,
        "providers": provider_options(anthropic_api_key=KEYS[2]),
    }
    ctx = replace(chat_env.ctx, config=replace(config, options=options))
    await providers.start(ctx)
    chat_env.machine._providers = providers
    try:
        yield chat_env, upstream, providers
    finally:
        await providers.stop()


async def _problems(env: ChatEnv, agent_id: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/problems")
    assert response.status == 200
    return cast("dict[str, Any]", await response.json())


type Calls = tuple[ChatEnv, Upstream, ProvidersComponent]


CHAT = "/llm/openai/v1/chat/completions"
MESSAGES = "/llm/anthropic/v1/messages"
OPUS = "anthropic/claude-opus-5-5"
OPUS_45 = "anthropic/claude-opus-4-5"
HAIKU_45 = "anthropic/claude-haiku-4-5"
ROUTED = "openrouter/openai/gpt-5.2"
LOW = {"output_config": {"effort": "low"}}


async def _capped(
    calls: Calls, path: str, key: str, fields: dict[str, Any], cap: str = "low"
) -> tuple[int, Any]:
    """The answer to one call of a model with the cap ``cap``."""
    env, upstream, _ = calls
    agent = await env.machine_agent(machine__effort_caps={key: cap})
    upstream.reply = _works
    body = {"model": key, "max_tokens": 4096, "messages": [], **fields}
    if path == PATH:
        del body["max_tokens"], body["messages"]
    return await env.call(agent.id, "POST", path, body)


def _thinks(budget: Any) -> dict[str, Any]:
    return {"thinking": {"type": "enabled", "budget_tokens": budget}}


@pytest.mark.parametrize(
    ("path", "key", "fields"),
    [
        (CHAT, MODEL, {"reasoning_effort": "low", "verbosity": "high"}),
        (PATH, MODEL, {"reasoning": {"effort": "none", "summary": "auto"}}),
        (CHAT, ROUTED, {"reasoning": {"max_tokens": 2048}}),
        (PATH, ROUTED, {"reasoning": {"enabled": False}}),
        (MESSAGES, OPUS, LOW),
        (MESSAGES, OPUS_45, {**LOW, **_thinks(2048)}),
        (MESSAGES, HAIKU_45, _thinks(2048)),
        (PATH, "openai/gpt-4o-mini", {}),
    ],
)
async def test_effort_at_the_cap_reaches_the_provider(
    calls: Calls, path: str, key: str, fields: dict[str, Any]
) -> None:
    status, reply = await _capped(calls, path, key, fields)
    assert status == 200, reply
    assert len(calls[1].seen) == 1


_UPDATE = {"type": "configuration_update", "reasoning": {"effort": "max"}}
_EFFORT_MESSAGE = {"role": "system", "content": [], "output_config": {"effort": "max"}}


@pytest.mark.parametrize(
    ("path", "key", "fields"),
    [
        (CHAT, MODEL, {"reasoning_effort": "high"}),
        (PATH, MODEL, {"reasoning": {"effort": "medium"}}),
        (PATH, MODEL, {"reasoning": {"effort": "unknown"}}),
        (PATH, MODEL, {}),
        (PATH, MODEL, {"reasoning": {"effort": "low", "mode": "pro"}}),
        (PATH, MODEL, {"reasoning": {"effort": "low"}, "input": [_UPDATE]}),
        (PATH, MODEL, {"reasoning": {"effort": "low"}, "previous_response_id": "r"}),
        (CHAT, ROUTED, {"reasoning": {"max_tokens": 2049}}),
        (CHAT, ROUTED, {"reasoning": {"enabled": True}}),
        (
            CHAT,
            ROUTED,
            {
                "reasoning_effort": "low",
                "messages": [{"role": "system", "configuration_update": _UPDATE}],
            },
        ),
        (CHAT, MODEL, {"reasoning": {"effort": "low"}}),
        (CHAT, ROUTED, {"reasoning": {"effort": "low"}, "verbosity": "max"}),
        (MESSAGES, OPUS, {}),
        (MESSAGES, OPUS, {"thinking": {"type": "adaptive"}}),
        (MESSAGES, OPUS, {"output_config": {"effort": "max"}}),
        (MESSAGES, OPUS, {**LOW, "messages": [_EFFORT_MESSAGE]}),
        (MESSAGES, OPUS, {**LOW, "thread": {"type": "create"}}),
        (MESSAGES, OPUS_45, _thinks(1024)),
        (MESSAGES, OPUS_45, {**LOW, **_thinks(2049)}),
        (MESSAGES, HAIKU_45, {"thinking": {"type": "adaptive"}}),
        (MESSAGES, OPUS, {**LOW, "future": 1}),
    ],
)
async def test_effort_cap_stops_the_call_before_the_provider(
    calls: Calls, path: str, key: str, fields: dict[str, Any]
) -> None:
    status, error = await _capped(calls, path, key, fields)
    assert status == 403
    assert "at or below low" in error["error"]["message"]
    assert not calls[1].seen


async def test_effort_cap_changes_on_the_next_call(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent(machine__effort_caps={MODEL: "medium"})
    upstream.reply = _works
    body = {"model": "gpt-5.2", "reasoning": {"effort": "medium"}, "input": "Hi"}
    assert (await env.call(agent.id, "POST", PATH, body))[0] == 200
    machine = agent.definition.machine.model_copy(
        update={"effort_caps": {MODEL: "low"}}
    )
    await env.h.agents.update(
        agent.id, agent.definition.model_copy(update={"machine": machine})
    )
    assert (await env.call(agent.id, "POST", PATH, body))[0] == 403
    assert len(upstream.seen) == 1


async def _model_call(env: ChatEnv, agent_id: str, model: str) -> int:
    body = {"model": model, "input": "Hi"}
    return (await env.call(agent_id, "POST", PATH, body))[0]


def _works(_request: httpx2.Request) -> httpx2.Response:
    return _json(200, _answer(_text("Hi")))


def _error(status: int, message: str) -> Callable[[httpx2.Request], httpx2.Response]:
    # A long body: the meter cuts it, so it is no JSON any more.
    error = {"message": message, "type": "x", "extra": "y" * 900}
    return lambda _r: _json(status, {"error": error})


async def test_a_refused_model_call_shows_its_cause_until_a_call_works(
    calls: Calls,
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    key = OTHER
    nothing = {"problems": [], "waiting": 0, "last_read": None}
    assert await _problems(env, agent.id) == nothing

    cause = 'Function tools are not "supported"; use /v1/responses'
    upstream.reply = _error(400, cause)
    assert await _model_call(env, agent.id, key) == 400
    inbox = env.machine.inbox
    assert inbox is not None
    for n in range(3):
        await inbox.put(agent.id, "peer", "peer", "Peer", {"text": f"{n}"})
    found = await _problems(env, agent.id)
    assert found["waiting"] == 3
    (problem,) = found["problems"]
    assert problem["code"] == "model_call_refused"
    assert problem["message"] == (
        f"The provider refused the call of {key} (HTTP 400): {cause}"
    )
    assert datetime.fromisoformat(problem["since"]).tzinfo is not None

    # While items wait, a helper model can work even when another fails.
    upstream.reply = lambda _r: _json(200, _answer(_text("Hi")))
    assert await _model_call(env, agent.id, "openai/gpt-5.2") == 200
    assert len((await _problems(env, agent.id))["problems"]) == 1
    assert await _model_call(env, agent.id, key) == 200
    assert (await _problems(env, agent.id))["problems"] == []


TOO_LONG = {"code": "context_length_exceeded", "message": "Too long"}
NO_QUOTA = {"code": "insufficient_quota", "message": "Buy more"}
STREAM_ERRORS: list[tuple[str, dict[str, Any], str | None]] = [
    (PATH, {"type": "error", **TOO_LONG}, "(HTTP 400): Too long"),
    (
        PATH,
        {"type": "response.failed", "response": {"error": NO_QUOTA}},
        "(HTTP 429). This is not a budget of hagent: Buy more",
    ),
    (
        "/llm/openai/v1/chat/completions",
        {"error": {"code": 402, "message": "Buy more"}},
        "(HTTP 402). This is not a budget of hagent: Buy more",
    ),
    # These errors pass, or no status is known.
    (PATH, {"type": "error", "code": "server_error", "message": "x"}, None),
    (
        "/llm/openai/v1/chat/completions",
        {"error": {"code": 502, "message": "x"}},
        None,
    ),
]


@pytest.mark.parametrize(("path", "event", "cause"), STREAM_ERRORS)
async def test_an_error_inside_a_stream_is_in_the_records(
    calls: Calls, path: str, event: dict[str, Any], cause: str | None
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    text = f"data: {json.dumps(event)}\n\n"
    headers = {"content-type": "text/event-stream"}
    upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers=headers
    )
    body = {"model": OTHER, "stream": True, **_content(path)}
    assert (await env.call(agent.id, "POST", path, body))[0] == 200
    rows = await env.ctx.db.run(
        lambda c: c.execute("SELECT * FROM provider_calls").fetchall()
    )
    (row,) = rows
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert " in the stream: " in row["error"]
    problems = (await _problems(env, agent.id))["problems"]
    if cause is None:
        assert problems == []
    else:
        assert problems[0]["message"].endswith(cause)


# ------------------------------------------ which refused call is a problem


# ------------------------------------------------- the text of the provider


async def test_a_refused_key_never_shows_the_key(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(401, f"Incorrect API key: sk-...{OPENAI_KEY[-4:]}")
    body = {"model": OTHER, "input": "Hi"}
    status, reply = await env.call(agent.id, "POST", PATH, body)
    assert status == 502
    # A part of the contract: agent programs compare the start of this text.
    assert reply["error"]["message"].startswith("the provider refused the key ")
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["message"] == (
        f"The provider refused the key or the access for {OTHER} (HTTP 401)"
    )
    assert OPENAI_KEY[-4:] not in json.dumps(problem)


async def test_a_spent_budget_blocks_all_models(
    calls: Calls,
) -> None:
    env, upstream, providers = calls
    agent = await env.machine_agent()
    upstream.reply = lambda _r: _json(200, _answer(_text("Hi")))
    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    assert await _model_call(env, agent.id, OTHER) == 402
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["code"] == "budget_spent"
    assert problem["message"].startswith("The daily budget of this agent is spent")
    until = datetime.fromisoformat(problem["until"])
    assert until - datetime.now(until.tzinfo) <= timedelta(days=1, hours=1)

    status, facts = await env.call(agent.id, "GET", "/self")
    assert status == 200
    assert all(not row["callable"] for row in facts["allowed_models"])
    assert "budget" in facts["allowed_models"][0]["problem"]
    assert facts["chat_model"]["problem"] is None
