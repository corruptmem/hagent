"""TASK-210.36: the Responses API of the machine channel in the app records,
and the problems that stop the model calls of a machine agent."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from hagent_app.machine.problems import EffortChecks
from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.effort_cap import has_effort
from hagent_app.providers.errors import PriceUnknownError, provider_refused
from hagent_app.providers.openrouter_prices import ListFacts
from hagent_app.providers.prices import TokenUsage, to_pusd
from hagent_app.providers.relay import UpstreamError
from hagent_app.providers.service import ProvidersComponent
from helpers.fake_providers import OPENAI_KEY, provider_options, sse_from_json
from helpers.other_kind import other_kind
from test_allowed_models import _Settings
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


def _cached_anthropic(request: httpx2.Request) -> httpx2.Response:
    """The first call writes the cache, and the second one reads it."""
    body = json.loads(request.content)
    second = len(body["messages"]) > 1
    read, write = (4000, 100) if second else (0, 4000)
    split = {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": write}
    usage = {
        "input_tokens": 3,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "cache_creation": split,
        "output_tokens": 1,
    }
    args = json.dumps({"command": "echo 4", "summary": "Read it"})
    block: dict[str, Any] = {"type": "text", "text": ""}
    delta = {"type": "text_delta", "text": "It is 4 degrees."}
    if not second:
        block = {"type": "tool_use", "id": "toolu_1", "name": "shell", "input": {}}
        delta = {"type": "input_json_delta", "partial_json": args}
    message: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": ANTHROPIC_MODEL,
        "content": [],
        "stop_reason": None,
        "usage": usage,
    }
    stop = {"stop_reason": "end_turn" if second else "tool_use"}
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 20}},
        {"type": "message_stop"},
    ]
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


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


async def test_a_responses_stream_that_hits_its_output_limit_has_its_real_cost(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env()
    body = _answer(
        _text("Cut"),
        status="incomplete",
        incomplete_details={"reason": "max_output_tokens"},
    )
    env.upstream.reply = lambda _r: _stream(body, end="response.incomplete")
    await _reserved(env, stream=True, max_output_tokens=50)
    [row] = await env.rows()
    assert (row["status"], row["error"]) == ("ok", None)
    assert (row["cost_source"], row["output_tokens"]) == ("price_table", 50)
    assert (row["input_tokens"], row["cache_read_tokens"]) == (1000, 600)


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


async def test_a_removed_permission_does_not_switch_the_saved_model(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, upstream, providers = calls
    monkeypatch.setattr(providers, "_settings", _Settings((OTHER,)))
    agent = await env.machine_agent()

    def save(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "INSERT INTO machine_legacy_models VALUES (?, ?, 'medium')",
                (agent.id, MODEL),
            )

    await env.ctx.db.run(save)
    status, facts = await env.call(agent.id, "GET", "/self")
    assert status == 200
    assert facts["models"] == []
    assert facts["chat_model"]["key"] == MODEL
    assert facts["chat_model"]["reasoning_effort"] == "medium"
    assert facts["chat_model"]["problem"] == facts["model_problem"]
    assert MODEL in facts["model_problem"]
    assert [row["key"] for row in facts["allowed_models"]] == [OTHER]
    assert await _model_call(env, agent.id, MODEL) == 403
    assert not upstream.seen


async def test_a_copy_keeps_the_saved_model_and_effort(calls: Calls) -> None:
    """Review S2: a copy starts from the image of its source, which can read them."""
    env, _, _ = calls
    agent = await env.machine_agent()
    await _save_choice(env, agent.id, OPUS)
    copy = await env.h.agents.copy(agent.id, "Copy")
    facts = await env.machine.model_facts(copy, spent=False)
    assert facts["chat_model"]["key"] == OPUS
    assert facts["chat_model"]["reasoning_effort"] == "low"


async def test_permissions_show_the_same_models_as_the_channel(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, upstream, providers = calls
    agent = await env.machine_agent(machine__effort_caps={MODEL: "low"})
    relay = env.machine._model_relay()
    assert relay is not None
    ember = "openrouter/meta/muse-ember-1.1"
    luna = "openai/gpt-6-luna"
    allowed = [ember, luna, "openai/gpt-5.2*", MODEL]
    monkeypatch.setattr(relay, "_allowed", lambda _kind: allowed)
    status, facts = await env.call(agent.id, "GET", "/self")
    assert status == 200
    response = await env.api.get(f"/api/agents/{agent.id}/machine/models")
    assert response.status == 200
    rows = facts["allowed_models"]
    assert await response.json() == {"allowed_models": rows, "model_problem": None}
    keys = [row["key"] for row in rows]
    assert keys[:3] == [ember, luna, MODEL]
    assert len(keys) == len(set(keys))
    assert facts["chat_model"]["key"] == ember
    assert rows[2] == {
        "key": MODEL,
        "effort_cap": "low",
        "problem": None,
        "problem_code": None,
        "callable": True,
        "price": relay.price(MODEL),
        "price_tiers": relay.price_tiers(MODEL),
        "named": True,
        "released": None,
        "retired": False,
        "context_window": relay.context_window(MODEL),
    }
    assert [row["named"] for row in rows].count(True) == 3
    allowed.append("openai/*")
    assert relay.allowed_keys("machine")[0] == ember
    allowed[:] = [ember, "openai/*"]
    assert relay.allowed_keys("machine")[0] == luna
    assert relay.allowed_keys("machine", MODEL)[0] == MODEL
    assert "anthropic/unlisted" not in relay.allowed_keys(
        "machine", "anthropic/unlisted"
    )

    def no_price(*_args: Any) -> None:
        raise PriceUnknownError

    monkeypatch.setattr(providers.meter, "estimate", no_price)
    allowed[:] = [MODEL]
    _, facts = await env.call(agent.id, "GET", "/self")
    assert facts["chat_model"]["problem"] is None
    (row,) = facts["allowed_models"]
    assert not row["callable"]
    assert "no price" in row["problem"]
    assert not upstream.seen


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
        (CHAT, ROUTED, {"reasoning": {"effort": "low", "enabled": True}}),
        (CHAT, ROUTED, {"reasoning_effort": "low"}),
        (PATH, ROUTED, {"reasoning": {"enabled": False}}),
        (MESSAGES, OPUS, LOW),
        (MESSAGES, OPUS, {**LOW, "thinking": {"type": "adaptive"}}),
        (MESSAGES, OPUS_45, {**LOW, **_thinks(2048)}),
        # The arguments of a tool call and a schema are data of the agent.
        (
            MESSAGES,
            OPUS,
            {
                **LOW,
                "tools": [{"name": "t", "input_schema": {"effort": "max"}}],
                "messages": [
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "input": {"effort": "max"}}],
                    }
                ],
            },
        ),
        # These models have no effort (review S6).
        (MESSAGES, HAIKU_45, {}),
        (MESSAGES, HAIKU_45, _thinks(2048)),
        (PATH, "openai/gpt-4o-mini", {}),
        (CHAT, "openrouter/openai/gpt-4o-mini", {}),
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
        (PATH, MODEL, {"reasoning": {"effort": None}}),
        (PATH, MODEL, {}),
        # More work at the same effort, or an effort inside the conversation.
        (PATH, MODEL, {"reasoning": {"effort": "low", "mode": "pro"}}),
        (PATH, MODEL, {"reasoning": {"effort": "low", "experimental": {}}}),
        (PATH, MODEL, {"reasoning": {"effort": "low"}, "input": [_UPDATE]}),
        (PATH, MODEL, {"reasoning": {"effort": "low"}, "previous_response_id": "r"}),
        (
            PATH,
            MODEL,
            {
                "reasoning": {"effort": "low"},
                "tools": [{"type": "image_generation", "complexity": "high"}],
            },
        ),
        (CHAT, ROUTED, {"reasoning": {"max_tokens": 2049}}),
        (CHAT, ROUTED, {"reasoning": {"effort": "high", "enabled": True}}),
        (CHAT, ROUTED, {"reasoning": {"enabled": True}}),
        (
            CHAT,
            ROUTED,
            {
                "reasoning_effort": "low",
                "messages": [{"role": "system", "configuration_update": _UPDATE}],
            },
        ),
        # Review S4: a field of another API.
        (PATH, ROUTED, {"reasoning_effort": "low"}),
        (CHAT, MODEL, {"reasoning": {"effort": "low"}}),
        (PATH, MODEL, {"reasoning": {"effort": "low"}, "reasoning_effort": "low"}),
        (CHAT, ROUTED, {"reasoning": {"effort": "low"}, "verbosity": "max"}),
        (
            PATH,
            ROUTED,
            {"reasoning": {"effort": "low"}, "text": {"verbosity": "max"}},
        ),
        # Review M4: the default of the model, a budget only, and a message.
        (MESSAGES, OPUS, {}),
        (MESSAGES, OPUS, {"thinking": {"type": "disabled"}}),
        (MESSAGES, OPUS, {"thinking": {"type": "adaptive"}}),
        (MESSAGES, OPUS, {"output_config": {"effort": "max"}}),
        (MESSAGES, OPUS, {"output_config": "effort"}),
        (MESSAGES, OPUS, {**LOW, "messages": [_EFFORT_MESSAGE]}),
        (MESSAGES, OPUS, {**LOW, "thread": {"type": "create"}}),
        (MESSAGES, OPUS, {**LOW, "thinking": {"type": "new"}}),
        (MESSAGES, OPUS_45, _thinks(1024)),
        (MESSAGES, OPUS_45, {**LOW, **_thinks(2049)}),
        (MESSAGES, HAIKU_45, _thinks(2049)),
        (MESSAGES, HAIKU_45, _thinks(True)),
        (MESSAGES, HAIKU_45, {"thinking": {"type": "adaptive"}}),
        # A field that a provider adds later.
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


@pytest.mark.parametrize(
    ("path", "key", "effort", "status"),
    [
        (PATH, MODEL, "low", 200),
        (PATH, MODEL, "medium", 403),
        (PATH, "openai/gpt-5-mini", "minimal", 200),
        (PATH, "openai/gpt-5-mini", "low", 403),
        (PATH, "openrouter/openai/gpt-5-mini", "low", 403),
        (PATH, "openrouter/anthropic/claude-opus-5.5", "low", 200),
        (MESSAGES, OPUS, "low", 200),
        (MESSAGES, OPUS, "medium", 403),
    ],
)
async def test_the_cap_minimal_is_low_for_a_model_without_minimal(
    calls: Calls, path: str, key: str, effort: str, status: int
) -> None:
    """Review S6."""
    _, _, providers = calls
    facts = ListFacts(context_length=1000, reasoning=True, first_seen=None)
    providers.catalogue.set_openrouter({"anthropic/claude-opus-5.5": facts})
    field = "output_config" if path == MESSAGES else "reasoning"
    fields = {field: {"effort": effort}}
    assert (await _capped(calls, path, key, fields, "minimal"))[0] == status


@pytest.mark.parametrize(
    ("provider", "model", "found"),
    [
        *[
            ("anthropic", m, False)
            for m in (
                "claude-3-5-haiku-latest",
                "claude-opus-4-1",
                "claude-sonnet-4-20250514",
                "claude-sonnet-4-5-20250929",
                "claude-haiku-4-5",
            )
        ],
        *[
            ("anthropic", m, True)
            for m in (
                "claude-opus-4-5-20251101",
                "claude-sonnet-4-6",
                "claude-haiku-5-5",
                "claude-sonnet-9",
            )
        ],
        ("openai", "gpt-4.1-mini", False),
        ("openai", "gpt-4o-2024-05-13", False),
        # The profiles of Pydantic AI say "no reasoning" for these.
        ("openai", "gpt-6-cyber", True),
        ("openai", "gpt-oss-120b", True),
        ("openai", "gpt-9", True),
        ("openrouter", "vendor/plain", False),
        ("openrouter", "vendor/thinks", True),
        ("openrouter", "vendor/unknown", True),
        ("openrouter", "openrouter/auto", True),
    ],
)
def test_only_a_known_old_model_has_no_effort(
    provider: str, model: str, found: bool
) -> None:
    catalogue = ModelCatalogue()
    plain = ListFacts(context_length=1000, reasoning=False, first_seen=None)
    catalogue.set_openrouter(
        {
            "vendor/plain": plain,
            "vendor/thinks": replace(plain, reasoning=True),
            "openrouter/auto": plain,
        }
    )
    assert has_effort(catalogue, provider, model) is found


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


async def _wait(env: ChatEnv, agent_id: str) -> None:
    """Put an item into the inbox. It waits: no agent runs."""
    assert env.machine.inbox is not None
    await env.machine.inbox.put(agent_id, "peer", "peer", "Peer", {"text": "Hi"})


async def _age(env: ChatEnv, minutes: int) -> None:
    """Make each model call of the records older."""
    old = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()

    def run(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute("UPDATE provider_calls SET finished_at = ?", (old,))

    await env.ctx.db.run(run)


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


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (402, '"reason": "in_flight_budget_exhausted"'),
        (408, "Later"),
        (429, "Rate limit"),
        (500, "Later"),
        (503, "Later"),
    ],
)
async def test_an_error_that_can_pass_is_no_problem(
    calls: Calls, status: int, message: str
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(status, message)
    await _wait(env, agent.id)
    assert await _model_call(env, agent.id, OTHER) == status
    assert (await _problems(env, agent.id))["problems"] == []


@pytest.mark.parametrize(
    ("status", "code"), [(402, "402"), (429, "insufficient_quota")]
)
async def test_an_account_with_no_credit_is_a_problem(
    calls: Calls, status: int, code: str
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    error = {"message": "Buy more credit", "type": code, "code": code}
    upstream.reply = lambda _r: _json(status, {"error": error})
    assert await _model_call(env, agent.id, OTHER) == status
    (problem,) = (await _problems(env, agent.id))["problems"]
    provider = "openai"
    assert problem["message"] == (
        f"The account of the app at {provider} has no credit or no quota for"
        f" {OTHER} (HTTP {status}). This is not a budget of hagent:"
        " Buy more credit"
    )


async def test_a_spent_budget_of_hagent_has_its_own_text(calls: Calls) -> None:
    """An agent tells a spent budget from an account with no credit by the text. An
    Anthropic error has no code for it."""
    env, upstream, providers = calls
    agent = await env.machine_agent()
    upstream.reply = _works
    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    body = {"model": OTHER, "input": "Hi"}
    status, reply = await env.call(agent.id, "POST", PATH, body)
    assert status == 402
    # A part of the contract: agent programs compare the start of this text.
    assert reply["error"]["message"].startswith("daily budget of ")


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


CHAT_PATH = "/llm/openai/v1/chat/completions"
CHAT_USAGE = {"prompt_tokens": 5, "completion_tokens": 2}
SAID = {"index": 0, "delta": {"content": "Hi"}}
ERROR_FORMS: list[tuple[str, list[dict[str, Any]], str | None]] = [
    # The first error has the code.
    (
        PATH,
        [
            {"type": "error", **NO_QUOTA},
            {"type": "response.failed", "response": {"error": None}},
        ],
        "HTTP 429 in the stream: ",
    ),
    (
        PATH,
        [
            {"type": "error", **NO_QUOTA},
            {"type": "response.failed", "response": {"error": {"code": "other"}}},
        ],
        "HTTP 429 in the stream: ",
    ),
    # Only the second error has a code.
    (
        PATH,
        [
            {"type": "error", "message": "x"},
            {"type": "response.failed", "response": {"error": NO_QUOTA}},
        ],
        "HTTP 429 in the stream: ",
    ),
    (CHAT_PATH, [{"error": "upstream broke"}], "upstream broke"),
    (
        CHAT_PATH,
        [{"choices": [{**SAID, "error": {"code": 502, "message": "gone"}}]}],
        "HTTP 502 in the stream: ",
    ),
    # These streams have no error.
    (
        CHAT_PATH,
        [
            {"error": None, "choices": [{**SAID, "error": None}]},
            {"error": {}, "choices": [], "usage": CHAT_USAGE},
        ],
        None,
    ),
    (CHAT_PATH, [{"error": "", "choices": [SAID], "usage": CHAT_USAGE}], None),
]


@pytest.mark.parametrize(("path", "events", "found"), ERROR_FORMS)
async def test_each_form_of_a_stream_error_is_in_the_records(
    make_env: Callable[..., Awaitable[Env]],
    path: str,
    events: list[dict[str, Any]],
    found: str | None,
) -> None:
    env = await make_env()
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    headers = {"content-type": "text/event-stream"}
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers=headers
    )
    body = {"model": MODEL, "stream": True, **_content(path)}
    status, raw, _ = await env.call("POST", path, body)
    assert (status, raw.decode()) == (200, text)
    [row] = await env.rows()
    if found is None:
        assert (row["status"], row["error"]) == ("ok", None)
    else:
        assert row["status"] == "error"
        assert found in row["error"]


def test_an_error_inside_a_stream_is_no_refusal() -> None:
    """The provider read the input, so the call can cost money."""
    assert provider_refused(UpstreamError(400, "x"))
    assert not provider_refused(UpstreamError(400, "x", in_stream=True))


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


async def test_an_error_inside_an_anthropic_stream_is_in_the_records(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2])
    error = {"type": "overloaded_error", "message": "Overloaded"}
    text = f"event: error\ndata: {json.dumps({'type': 'error', 'error': error})}\n\n"
    headers = {"content-type": "text/event-stream"}
    env.upstream.reply = lambda _r: httpx2.Response(
        200, content=text.encode(), headers=headers
    )
    body = {"model": ANTHROPIC_MODEL, "max_tokens": 9, "messages": []}
    path = "/llm/anthropic/v1/messages"
    status, raw, _ = await env.call("POST", path, {**body, "stream": True})
    assert (status, raw.decode()) == (200, text)
    [row] = await env.rows()
    assert (row["status"], row["cost_source"]) == ("error", "estimated")
    assert "in the stream: " in row["error"]
    assert "Overloaded" in row["error"]


# ------------------------------------------ which refused call is a problem


async def test_with_waiting_items_only_a_new_refusal_is_a_problem(
    calls: Calls,
) -> None:
    """The agent tries again every 10 minutes."""
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(400, "No")
    await _model_call(env, agent.id, OTHER)
    await _age(env, 31)
    # No new call comes, so the app still shows the last one with its time.
    assert len((await _problems(env, agent.id))["problems"]) == 1
    await _wait(env, agent.id)
    assert (await _problems(env, agent.id))["problems"] == []
    await _age(env, 29)
    assert len((await _problems(env, agent.id))["problems"]) == 1


async def test_a_refusal_of_any_model_is_visible(
    calls: Calls,
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _works
    await _model_call(env, agent.id, OTHER)
    upstream.reply = _error(400, "A bad parameter")
    await _model_call(env, agent.id, MODEL)
    assert len((await _problems(env, agent.id))["problems"]) == 1
    await _wait(env, agent.id)
    assert len((await _problems(env, agent.id))["problems"]) == 1


async def test_an_old_refusal_ends_when_the_agent_uses_another_model(
    calls: Calls,
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(400, "Old")
    await _model_call(env, agent.id, OTHER)
    upstream.reply = _works
    await _model_call(env, agent.id, MODEL)
    assert (await _problems(env, agent.id))["problems"] == []
    # A later edit cannot revive the refusal.
    await env.h.agents.update(
        agent.id, agent.definition.model_copy(update={"operator_instructions": "New"})
    )
    await env.h.agents.update(agent.id, agent.definition)
    assert (await _problems(env, agent.id))["problems"] == []


async def _save_choice(env: ChatEnv, agent_id: str, key: str) -> None:
    def run(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "INSERT INTO machine_legacy_models VALUES (?, ?, 'low')",
                (agent_id, key),
            )

    await env.ctx.db.run(run)


async def test_a_row_has_the_price_of_its_model(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program with a cost limit of its own needs it. A wrong 0 would be worse than
    no price."""
    env, _, _ = calls
    relay = env.machine._model_relay()
    assert relay is not None
    allowed = (MODEL, "openai/no-such-model")
    monkeypatch.setattr(relay, "_allowed", lambda _kind: allowed)
    agent = await env.machine_agent()
    rows = (await env.machine.model_facts(agent, spent=False))["allowed_models"]
    price = {"input": 1.75, "cache_read": 0.175, "cache_write": 1.75, "output": 14.0}
    prices = {row["key"]: row["price"] for row in rows}
    assert prices[MODEL] == price
    assert prices["openai/no-such-model"] is None


async def test_a_row_has_the_tiers_of_a_price(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-297: the highest price made the meter of the agent show twice the cost. The
    agent counts the same file (``test_spending.py`` of the default agent)."""
    env, _, providers = calls
    known = json.loads(
        (Path(__file__).parent / "fixtures/tiered_price.json").read_text()
    )
    key = known["key"]
    provider, _, model = key.partition("/")
    prices = providers.meter.prices
    prices.set_openrouter({model: known["openrouter"]}, "v")
    relay = env.machine._model_relay()
    assert relay is not None
    allowed = (key, MODEL, "openai/no-such-model")
    monkeypatch.setattr(relay, "_allowed", lambda _kind: allowed)
    agent = await env.machine_agent()
    listed = (await env.machine.model_facts(agent, spent=False))["allowed_models"]
    rows = {row["key"]: row for row in listed}
    assert rows[key]["price"] == known["price"]
    assert rows[key]["price_tiers"] == known["price_tiers"]
    # With one price, there is one tier.
    assert rows[MODEL]["price_tiers"] == [
        {"min_input_tokens": 0, **rows[MODEL]["price"]}
    ]
    assert rows["openai/no-such-model"]["price_tiers"] is None
    for call in known["calls"]:
        tokens = {name: n for name, n in call.items() if name != "usd"}
        cost = prices.cost(provider, model, TokenUsage(**tokens)).usd
        assert float(cost) == pytest.approx(call["usd"])


async def test_a_row_has_the_context_window_of_its_model(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default agent compacts its history before the window is full."""
    env, _, _ = calls
    relay = env.machine._model_relay()
    assert relay is not None
    monkeypatch.setattr(relay, "_allowed", lambda _: (MODEL, "openai/no-such-model"))
    known = relay._catalogue.context_window
    monkeypatch.setattr(
        relay._catalogue,
        "context_window",
        lambda provider, model: (
            123_456 if f"{provider}/{model}" == MODEL else known(provider, model)
        ),
    )
    agent = await env.machine_agent()
    rows = (await env.machine.model_facts(agent, spent=False))["allowed_models"]
    windows = {row["key"]: row["context_window"] for row in rows}
    assert windows[MODEL] == 123_456
    assert windows["openai/no-such-model"] is None


@pytest.mark.parametrize("saved", [True, False])
async def test_a_blocked_first_choice_is_a_problem_next_to_a_callable_model(
    calls: Calls, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    """Review M1: the agent never skips its blocked choice, so it stops."""
    env, _, _ = calls
    relay = env.machine._model_relay()
    assert relay is not None
    keyed = relay._key
    monkeypatch.setattr(relay, "_key", lambda p: None if p == "anthropic" else keyed(p))
    agent = await env.machine_agent()
    if saved:
        await _save_choice(env, agent.id, OPUS)
    else:
        allowed = (OPUS, MODEL)
        monkeypatch.setattr(relay, "_allowed", lambda _kind: allowed)
    assert relay.call_problem(MODEL, agent.id) is None
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["code"] == "model_not_callable"
    assert "the provider anthropic is not set up" in problem["message"]
    assert "with its own setting can still work" in problem["message"]
    monkeypatch.setattr(relay, "_key", keyed)
    assert (await _problems(env, agent.id))["problems"] == []


async def test_a_saved_model_that_searches_the_web_says_why_it_is_blocked(
    calls: Calls,
) -> None:
    """The list of the agent and a call give the same answer."""
    env, upstream, providers = calls
    key = "openrouter/perplexity/sonar"
    price = {"prompt": "0.000001", "completion": "0.000001"}
    providers.meter.prices.set_openrouter({"perplexity/sonar": price}, "v")
    providers.catalogue.set_openrouter({"perplexity/sonar": ListFacts(128_000)})
    agent = await env.machine_agent()
    await _save_choice(env, agent.id, key)
    _, facts = await env.call(agent.id, "GET", "/self")
    row = next(r for r in facts["allowed_models"] if r["key"] == key)
    assert (row["callable"], row["problem_code"]) == (False, "model_not_callable")
    assert "searches the web" in row["problem"]
    assert facts["chat_model"]["key"] == key
    assert facts["chat_model"]["problem"] == row["problem"]
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert row["problem"] in problem["message"]
    relay = env.machine._model_relay()
    assert relay is not None
    assert key not in relay.models("machine")
    path = "/llm/openai/v1/chat/completions"
    status, reply = await env.call(
        agent.id, "POST", path, {"model": key, "messages": []}
    )
    assert status == 403
    assert reply["error"]["message"] == row["problem"]
    assert upstream.seen == []


async def test_a_refusal_by_the_effort_cap_is_a_problem(calls: Calls) -> None:
    """Review M1: the meter has no record of such a call."""
    env, upstream, _ = calls
    upstream.reply = _works
    agent = await env.machine_agent(machine__effort_caps={MODEL: "low"})
    body: dict[str, Any] = {"model": MODEL, "input": "Hi"}
    assert (await env.call(agent.id, "POST", PATH, body))[0] == 403
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["code"] == "model_call_refused"
    assert f"{MODEL} needs explicit effort at or below low" in problem["message"]
    assert problem["since"]

    # With no waiting item, only the last call counts. With one, each model counts.
    assert await _model_call(env, agent.id, OTHER) == 200
    assert (await _problems(env, agent.id))["problems"] == []
    await _wait(env, agent.id)
    assert len((await _problems(env, agent.id))["problems"]) == 1

    body["reasoning"] = {"effort": "low"}
    assert (await env.call(agent.id, "POST", PATH, body))[0] == 200
    assert (await _problems(env, agent.id))["problems"] == []


async def test_a_refusal_by_the_effort_cap_ends_with_a_change(calls: Calls) -> None:
    env, _, _ = calls
    agent = await env.machine_agent(machine__effort_caps={MODEL: "low"})
    assert await _model_call(env, agent.id, MODEL) == 403
    assert len((await _problems(env, agent.id))["problems"]) == 1
    machine = agent.definition.machine.model_copy(update={"effort_caps": {}})
    await env.h.agents.update(
        agent.id, agent.definition.model_copy(update={"machine": machine})
    )
    assert (await _problems(env, agent.id))["problems"] == []


def test_an_old_refusal_by_the_effort_cap_does_not_count() -> None:
    checks, now = EffortChecks(), datetime.now(UTC)
    changed = (now - timedelta(days=30)).isoformat()
    checks.add("a", MODEL, "x", now - timedelta(minutes=31))

    def found(*, waiting: bool, days: int = 0) -> bool:
        at, caps = now + timedelta(days=days), {MODEL: "low"}
        problem = checks.problem("a", caps, changed, None, at, waiting=waiting)
        return problem is not None

    assert not found(waiting=True)
    assert found(waiting=False)
    assert not found(waiting=False, days=7)


async def test_a_spent_budget_has_its_own_code_in_the_rows(calls: Calls) -> None:
    """Review M3: the agent must tell it from a blocked model."""
    env, _, _ = calls
    agent = await env.machine_agent()
    free = (await env.machine.model_facts(agent, spent=False))["allowed_models"][0]
    spent = (await env.machine.model_facts(agent, spent=True))["allowed_models"][0]
    assert (free["callable"], free["problem_code"]) == (True, None)
    assert (spent["callable"], spent["problem_code"]) == (False, "budget_spent")


async def test_a_switched_off_agent_has_no_refused_call(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(400, "No")
    await _model_call(env, agent.id, OTHER)
    await env.h.agents.set_enabled(agent.id, False)
    assert (await _problems(env, agent.id))["problems"] == []


async def test_before_the_providers_start_the_model_is_not_callable(
    calls: Calls,
) -> None:
    env, _, _ = calls
    agent = await env.machine_agent()
    env.machine._providers = None
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["code"] == "model_not_callable"
    assert "have not started" in problem["message"]


# ------------------------------------------------- the text of the provider


async def _cause_of(calls: Calls, body: bytes) -> str:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    headers = {"content-type": "application/json"}
    upstream.reply = lambda _r: httpx2.Response(400, content=body, headers=headers)
    await _model_call(env, agent.id, OTHER)
    (problem,) = (await _problems(env, agent.id))["problems"]
    return str(problem["message"]).partition("(HTTP 400): ")[2]


async def test_a_cut_between_the_halves_of_a_character_is_no_fault(
    calls: Calls,
) -> None:
    for pad in range(12):
        message = "x" * pad + "\U0001f600" * 60
        body = json.dumps({"error": {"message": message}}).encode()
        assert (await _cause_of(calls, body)).startswith("x" * pad + "\U0001f600")
    half = rb'{"error": {"message": "bad \ud83d"}}'
    assert await _cause_of(calls, half) == "bad ?"


async def test_the_cause_of_openrouter_is_the_one_of_the_real_provider(
    calls: Calls,
) -> None:
    for raw, cause in (
        (json.dumps({"error": {"message": "A wrong schema"}}), "A wrong schema"),
        ("plain text", "plain text"),
        ("", "Provider returned error"),
        (json.dumps({"error": {"message": "A " + "y" * 900}}), "A yyy"),
    ):
        metadata = {"raw": raw, "provider_name": "Z"}
        error = {"message": "Provider returned error", "code": 400}
        body = json.dumps({"error": {**error, "metadata": metadata}}).encode()
        assert (await _cause_of(calls, body)).startswith(cause)


async def test_the_cause_has_no_control_characters(calls: Calls) -> None:
    body = json.dumps({"error": {"message": "safe \u202eevil\u0007\n text"}}).encode()
    assert await _cause_of(calls, body) == "safe evil text"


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


async def test_a_definition_change_clears_an_old_refusal(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(404, "No such model")
    await _model_call(env, agent.id, OTHER)
    assert len((await _problems(env, agent.id))["problems"]) == 1
    await env.h.agents.update(
        agent.id, agent.definition.model_copy(update={"operator_instructions": "New"})
    )
    assert (await _problems(env, agent.id))["problems"] == []
    # A new refusal of the same model still counts.
    await _wait(env, agent.id)
    await _model_call(env, agent.id, OTHER)
    assert len((await _problems(env, agent.id))["problems"]) == 1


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


async def test_a_refused_openrouter_model_is_found_behind_a_model_that_works(
    calls: Calls,
) -> None:
    """The model ID of OpenRouter has a slash of its own."""
    env, upstream, _ = calls
    agent = await env.machine_agent()
    path = "/llm/openai/v1/chat/completions"
    body = {"model": "openrouter/openai/gpt-4o-mini", "messages": []}
    upstream.reply = _error(404, "No endpoints found")
    assert (await env.call(agent.id, "POST", path, body))[0] == 404
    upstream.reply = _works
    assert await _model_call(env, agent.id, MODEL) == 200
    await _wait(env, agent.id)
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["message"] == (
        "The provider refused the call of openrouter/openai/gpt-4o-mini"
        " (HTTP 404): No endpoints found"
    )


async def test_only_a_machine_agent_has_the_route(calls: Calls) -> None:
    env, _, _ = calls
    with other_kind() as kind:
        other = await env.h.agent(kind=kind)
        response = await env.api.get(f"/api/agents/{other.id}/machine/problems")
        assert response.status == 404
