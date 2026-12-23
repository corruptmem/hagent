"""TASK-210.36: the Responses API of the machine channel in the app records,
and the problems that stop the model calls of a machine agent."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.machine.problems import REFUSED
from hagent_app.providers.errors import provider_refused
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage, to_pusd
from hagent_app.providers.relay import UpstreamError
from hagent_app.providers.service import ProvidersComponent
from helpers.fake_providers import OPENAI_KEY, provider_options, sse_from_json
from helpers.other_kind import other_kind
from test_machine_chat import Env as ChatEnv

# These names are fixtures.
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_default_agent import (  # noqa: F401
    CHAT_MODEL,
    _agent,
    _until,
    python,
)
from test_machine_models import (  # noqa: F401
    ANTHROPIC_MODEL,
    KEYS,
    Env,
    Upstream,
    _chat_reply,
    _json,
    make_env,
)
from test_machine_traces import Env as TraceEnv
from test_machine_traces import env  # noqa: F401

MODEL = "openai/gpt-5.2"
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


async def test_the_real_agent_works_with_the_responses_api(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
) -> None:
    env.upstream.reply = _provider
    item = await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, MODEL):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    assert json.loads(raw)["messages"][-1]["text"] == "It is 4 degrees."
    assert {r.url.path for r in env.upstream.seen} == {"/v1/responses"}
    first, second = (env.upstream.body(n) for n in (0, 1))
    for body in (first, second):
        assert (body["model"], body["store"]) == ("gpt-5.2", False)
        assert body["include"] == ["reasoning.encrypted_content"]
    kept = [i for i in second["input"] if i.get("type") == "reasoning"]
    assert [i["encrypted_content"] for i in kept] == ["encrypted-1"]

    cost = to_pusd(
        env.providers.component.meter.prices.cost("openai", "gpt-5.2", TOKENS).usd
    )
    rows = await env.providers.calls()
    assert len(rows) == 2
    for row in rows:
        assert (row["status"], row["cost_source"]) == ("ok", "price_table")
        assert row["cost_pusd"] == cost
        assert (row["input_tokens"], row["cache_read_tokens"]) == (1000, 600)
        assert (row["output_tokens"], row["reasoning_tokens"]) == (50, 30)
    turn = (await env.trace(item.trace_id))["turn"]
    assert turn["model_calls"] == 2
    assert turn["cost_usd"] == pytest.approx(cost * 2 / 10**12)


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


async def test_the_records_show_the_prompt_cache_of_an_anthropic_agent(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
) -> None:
    """TASK-210.37: the real agent sets the marks, the channel passes them on,
    and the records have the cache tokens at their own prices."""
    env.upstream.reply = _cached_anthropic
    item = await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, f"anthropic/{ANTHROPIC_MODEL}"):
        await _until(ended)
    mark = {"type": "ephemeral", "ttl": "1h"}
    for index in (0, 1):
        body = env.upstream.body(index)
        places = (body, body["tools"][-1], body["system"][-1])
        assert [place["cache_control"] for place in places] == [mark] * 3
        assert json.dumps(body).count('"cache_control"') == 3
    rates = env.providers.component.meter.prices.cost(
        "anthropic", ANTHROPIC_MODEL, TokenUsage()
    ).rates
    assert rates is not None
    rows = await env.providers.calls()
    tokens = [(0, 4000), (4000, 100)]
    assert [(r["cache_read_tokens"], r["cache_write_tokens"]) for r in rows] == tokens
    for row, (read, write) in zip(rows, tokens, strict=True):
        usd = 3 * rates.input + read * rates.cache_read_rate + 20 * rates.output
        assert row["cost_pusd"] == to_pusd((usd + write * 2 * rates.input) / 10**6)
        assert row["cost_pusd"] < row["reserved_pusd"]
        assert (row["cache_lifetime"], row["status"]) == ("1h", "ok")
    trace = await env.trace(item.trace_id)
    assert trace["turn"]["model_calls"] == 2
    seen = json.dumps(trace)
    assert '"cache_write_tokens": 4000' in seen
    assert '"cache_read_tokens": 4000' in seen


@pytest.mark.parametrize("app", ["old", "small budget"])
async def test_the_marks_of_the_agent_work_with_each_app(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
    app: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-210.37. An old app passes the marks on, but its meter does not know
    them. With a small budget, the new app makes the lifetime shorter. In both
    cases the turn ends with no more requests than before."""
    component = env.providers.component
    if app == "old":
        monkeypatch.setattr(component.cache_table, "of_request", lambda *_, **__: None)
    else:
        real = component.meter.fits

        async def fits(spec: CallSpec, estimate: TokenUsage) -> bool:
            named = spec.cache.lifetime if spec.cache else None
            return named != "1h" and await real(spec, estimate)

        monkeypatch.setattr(component.meter, "fits", fits)
    env.upstream.reply = _cached_anthropic
    await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, f"anthropic/{ANTHROPIC_MODEL}"):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    assert json.loads(raw)["messages"][-1]["text"] == "It is 4 degrees."
    marks = [env.upstream.body(n)["cache_control"] for n in (0, 1)]
    mark = {"type": "ephemeral"}
    assert marks == [{**mark, "ttl": "1h"} if app == "old" else mark] * 2
    rows = await env.providers.calls()
    assert len(rows) == len(env.upstream.seen) == 2
    assert [r["cache_write_tokens"] for r in rows] == [4000, 100]
    lifetime = None if app == "old" else "5m"
    assert {(r["status"], r["cache_lifetime"]) for r in rows} == {("ok", lifetime)}


async def _reserved(env: Env, **fields: Any) -> int:
    body = {"model": "gpt-5.2", "input": "Hi", **fields}
    status, raw, _ = await env.call("POST", PATH, body)
    assert status == 200, raw
    return int((await env.rows())[-1]["reserved_pusd"])


async def test_the_output_limit_of_a_responses_call_sets_its_reservation(
    make_env: Callable[..., Awaitable[Env]],
) -> None:
    """With no limit, the app reserves ``chat_max_output_tokens``."""
    env = await make_env(chat_max_output_tokens=3000)
    env.upstream.reply = lambda _r: _json(200, _answer(_text("Hi")))
    prices = env.providers.component.meter.prices

    def output(tokens: int) -> int:
        usage = TokenUsage(output_tokens=tokens)
        return to_pusd(prices.cost("openai", "gpt-5.2", usage).usd)

    small, none = await _reserved(env, max_output_tokens=100), await _reserved(env)
    # The input of the two requests differs by some characters.
    assert none - small == pytest.approx(output(3000) - output(100), rel=0.01)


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
    options = {**config.options, "providers": provider_options()}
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


def _with_chat(definition: AgentDefinition, model: str) -> AgentDefinition:
    chat = definition.models.chat.model_copy(update={"model": model})
    models = definition.models.model_copy(update={"chat": chat})
    return definition.model_copy(update={"models": models})


async def _model_call(env: ChatEnv, agent_id: str, model: str) -> int:
    body = {"model": model, "input": "Hi"}
    return (await env.call(agent_id, "POST", PATH, body))[0]


def _key(agent: Agent) -> str:
    chat = agent.definition.models.chat
    return f"{chat.provider}/{chat.model}"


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
    chat = agent.definition.models.chat
    key = f"{chat.provider}/{chat.model}"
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

    # Another model that works does not hide the problem of the chat model.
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
    assert await _model_call(env, agent.id, _key(agent)) == status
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
    assert await _model_call(env, agent.id, _key(agent)) == status
    (problem,) = (await _problems(env, agent.id))["problems"]
    provider = agent.definition.models.chat.provider
    assert problem["message"] == (
        f"The account of the app at {provider} has no credit or no quota for"
        f" {_key(agent)} (HTTP {status}). This is not a budget of hagent:"
        " Buy more credit"
    )


async def test_the_default_agent_knows_the_budget_of_hagent(calls: Calls) -> None:
    """It tells a spent budget from an account with no credit by the text. An
    Anthropic error has no code for it."""
    env, upstream, providers = calls
    agent = await env.machine_agent()
    upstream.reply = _works
    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    body = {"model": _key(agent), "input": "Hi"}
    status, reply = await env.call(agent.id, "POST", PATH, body)
    assert status == 402
    models = Path(__file__).parents[3] / "machine-agent/src/hagent_agent/models.py"
    (start,) = re.findall(r'^BUDGET_SPENT = "(.*)"$', models.read_text(), re.M)
    assert reply["error"]["message"].startswith(start)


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
    body = {"model": MODEL, "input": "Hi", "messages": [], "stream": True}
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
    body = {"model": _key(agent), "input": "Hi", "messages": [], "stream": True}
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
    await _model_call(env, agent.id, _key(agent))
    await _age(env, 31)
    # No new call comes, so the app still shows the last one with its time.
    assert len((await _problems(env, agent.id))["problems"]) == 1
    await _wait(env, agent.id)
    assert (await _problems(env, agent.id))["problems"] == []
    await _age(env, 29)
    assert len((await _problems(env, agent.id))["problems"]) == 1


async def test_a_program_with_a_bad_call_is_a_problem_only_for_waiting_items(
    calls: Calls,
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _works
    await _model_call(env, agent.id, _key(agent))
    upstream.reply = _error(400, "A bad parameter")
    await _model_call(env, agent.id, MODEL)
    assert (await _problems(env, agent.id))["problems"] == []
    # It can also be the own model of the agent (``HAGENT_AGENT_MODEL``).
    await _wait(env, agent.id)
    assert len((await _problems(env, agent.id))["problems"]) == 1


async def test_an_old_refusal_ends_when_the_agent_uses_another_model(
    calls: Calls,
) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(400, "Old")
    await _model_call(env, agent.id, _key(agent))
    upstream.reply = _works
    await _model_call(env, agent.id, MODEL)
    assert (await _problems(env, agent.id))["problems"] == []
    # And after a change to the other model and back.
    await env.h.agents.update(agent.id, _with_chat(agent.definition, "gpt-5.2"))
    await env.h.agents.update(agent.id, agent.definition)
    assert (await _problems(env, agent.id))["problems"] == []


async def test_a_switched_off_agent_has_no_refused_call(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(400, "No")
    await _model_call(env, agent.id, _key(agent))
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
    await _model_call(env, agent.id, _key(agent))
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
    chat = agent.definition.models.chat
    body = {"model": f"{chat.provider}/{chat.model}", "input": "Hi"}
    status, reply = await env.call(agent.id, "POST", PATH, body)
    # The default agent knows the problem by this text (its ``KEY_REFUSED``).
    models = Path(__file__).parents[3] / "machine-agent/src/hagent_agent/models.py"
    assert status == 502
    source = models.read_text()
    (start,) = re.findall(r'^KEY_REFUSED = "(.*)"$', source, re.M)
    assert reply["error"]["message"].startswith(start)
    assert f"REFUSED = frozenset({{{', '.join(map(str, sorted(REFUSED)))}}})" in source
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["message"] == (
        f"The provider refused the key or the access for {_key(agent)} (HTTP 401)"
    )
    assert OPENAI_KEY[-4:] not in json.dumps(problem)


async def test_a_new_chat_model_ends_the_problem_of_the_old_one(calls: Calls) -> None:
    env, upstream, _ = calls
    agent = await env.machine_agent()
    upstream.reply = _error(404, "No such model")
    chat = agent.definition.models.chat
    await _model_call(env, agent.id, f"{chat.provider}/{chat.model}")
    assert len((await _problems(env, agent.id))["problems"]) == 1
    await env.h.agents.update(agent.id, _with_chat(agent.definition, "gpt-5.2"))
    assert (await _problems(env, agent.id))["problems"] == []
    # The agent has its own model (``HAGENT_AGENT_MODEL``): it calls it again.
    await _wait(env, agent.id)
    await _model_call(env, agent.id, f"{chat.provider}/{chat.model}")
    assert len((await _problems(env, agent.id))["problems"]) == 1


async def test_a_spent_budget_and_a_model_with_no_price_are_problems(
    calls: Calls,
) -> None:
    env, upstream, providers = calls
    agent = await env.machine_agent()
    upstream.reply = lambda _r: _json(200, _answer(_text("Hi")))
    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    chat = agent.definition.models.chat
    assert await _model_call(env, agent.id, f"{chat.provider}/{chat.model}") == 402
    (problem,) = (await _problems(env, agent.id))["problems"]
    assert problem["code"] == "budget_spent"
    assert problem["message"].startswith("The daily budget of this agent is spent")
    until = datetime.fromisoformat(problem["until"])
    assert until - datetime.now(until.tzinfo) <= timedelta(days=1, hours=1)

    changed = replace(agent, definition=_with_chat(agent.definition, "no-such"))
    found = await env.machine.problems(changed, waiting=False)
    assert found[0].code == "model_not_callable"


async def test_a_refused_openrouter_model_is_found_behind_a_model_that_works(
    calls: Calls,
) -> None:
    """The model ID of OpenRouter has a slash of its own."""
    env, upstream, _ = calls
    agent = await env.machine_agent()
    chat = agent.definition.models.chat.model_copy(
        update={"provider": "openrouter", "model": "openai/gpt-4o-mini"}
    )
    models = agent.definition.models.model_copy(update={"chat": chat})
    changed = agent.definition.model_copy(update={"models": models})
    await env.h.agents.update(agent.id, changed)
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


async def test_paid_work_stops_after_two_free_budgets(
    calls: Calls,
    python: Path,
    tmp_path: Path,
) -> None:
    """TASK-238 with the real agent, channel, relay and meter: a raise of the
    budget of all machine agents lets the work go on. Work that paid and met the
    spent budget again starts only two more times."""
    chat, upstream, providers = calls
    agent = await chat.machine_agent()
    meter, inbox = providers.meter, chat.machine.inbox
    assert inbox is not None
    budget, runs, done = 50.0, 0, False
    meter.harness_budget = lambda _kind: budget

    def provider(request: httpx2.Request) -> httpx2.Response:
        nonlocal budget, runs
        if done:
            arguments: dict[str, Any] = {}
            name = "end_silently"
        else:
            runs += 1
            # The second call of the run does not fit.
            budget = 0.0000001
            arguments = {"command": "true", "summary": "Work"}
            name = "shell"
        function = {"name": name, "arguments": json.dumps(arguments)}
        call = {"id": f"c{runs}", "type": "function", "function": function}
        reply = _chat_reply()
        reply["choices"][0] = {
            "index": 0,
            "message": {"role": "assistant", "content": None, "tool_calls": [call]},
            "finish_reason": "tool_calls",
        }
        return _json(200, reply)

    upstream.reply = provider
    await inbox.put(agent.id, "peer", "peer", "Peer", {"text": "Work"})

    async def spent() -> bool:
        _, facts = await chat.call(agent.id, "GET", "/self")
        return bool(facts["budget"]["spent"])

    async def refused() -> bool:
        return bool(chat.machine._refusals)

    async def told() -> bool:
        _, found = await chat.call(agent.id, "GET", "/messages")
        return any("waits for budget" in m["text"] for m in found["messages"])

    async def acked() -> bool:
        sql = "SELECT state FROM machine_inbox WHERE kind = 'peer'"
        row = await chat.ctx.db.run(lambda c: c.execute(sql).fetchone())
        return bool(row[0] == "acked")

    async with _agent(
        python,
        tmp_path,
        tmp_path,
        CHAT_MODEL,
        sock=chat.sock(agent.id),
        setup="from hagent_agent import worker\nworker.RENEW_SECONDS = 0.05",
    ):
        for number in (1, 2, 3):
            await _until(refused)
            assert runs == number
            assert await spent()
            # The message comes after the third run.
            assert number == 3 or not await told()
            chat.machine._refusals.clear()
            budget = 50.0
        await _until(told)
        # The budget of all machine agents is free, and the item still waits.
        assert not await spent()
        assert (runs, await acked()) == (3, False)

        # The operator changes the budget of the agent.
        done = True
        definition = agent.definition
        changed = definition.model_copy(
            update={"budget": definition.budget.model_copy(update={"daily_usd": 9.0})}
        )
        await chat.h.agents.update(agent.id, changed)
        await _until(acked)
    assert runs == 3
