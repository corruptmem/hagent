"""Streamed chat requests (TASK-76).

``ProvidersComponent.chat_model`` gives a ``MeteredModel`` that sends each
request as a streamed request. The read timeout of the HTTP client then
limits the wait for each chunk, and ``request_timeout`` limits the whole
request. The tests with ``SSEServer`` use a real socket, because
``httpx2.MockTransport`` does not apply the read timeout. Their timeouts are
short (1 to 2 s); no test checks a duration.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import pytest
from hagent_app.providers import BudgetExceededError
from hagent_app.router.retry import RetryingModel, RetryPolicy
from helpers.fake_providers import Reply, fixture, route, sse_from_json
from helpers.providers_env import ProvidersEnv
from helpers.sse_server import SSEServer, keep_alive, stall
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, ModelRequestTimeout
from pydantic_ai.messages import ModelRequest, ModelResponse, ThinkingPart
from pydantic_ai.models import ModelRequestParameters

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

OPENAI = ("openai", "gpt-4o-mini", "/responses")
OPENROUTER = ("openrouter", "openai/gpt-4o-mini", "/chat/completions")
# Columns that differ between two calls with the same usage.
VOLATILE = {"id", "started_at", "finished_at"}


async def _no_sleep(_delay: float) -> None:
    return None


def _openai_body() -> dict[str, Any]:
    """A Responses body with cache tokens, reasoning tokens and a reasoning
    item with a signature."""
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openai")["response"])
    body["output"].insert(
        0,
        {
            "id": "rs_1",
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "Think of colours."}],
            "encrypted_content": "ENCRYPTED-1",
        },
    )
    usage = body["usage"]
    usage["input_tokens"] = 2571
    usage["input_tokens_details"]["cached_tokens"] = 2432
    usage["output_tokens"] = 40
    usage["output_tokens_details"]["reasoning_tokens"] = 37
    return body


def _openrouter_body() -> dict[str, Any]:
    """A chat completion with cache tokens, reasoning tokens and a cost."""
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openrouter")["response"])
    usage = body["usage"]
    usage["prompt_tokens"] = 4000
    usage["prompt_tokens_details"]["cached_tokens"] = 1000
    usage["prompt_tokens_details"]["cache_write_tokens"] = 2500
    usage["completion_tokens"] = 40
    usage["completion_tokens_details"]["reasoning_tokens"] = 37
    return body


def _stable(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k not in VOLATILE}


async def _ask(model: Any) -> ModelResponse:
    response: ModelResponse = await model.request(
        [ModelRequest.user_text_prompt("Name a primary colour.")],
        None,
        ModelRequestParameters(),
    )
    return response


async def test_chat_model_streams_with_the_configured_timeouts(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(
        chat_read_timeout_seconds=30, chat_request_timeout_seconds=600
    )
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    env.fake.reply(route("openrouter", "/chat/completions"), Reply("chat-openrouter"))
    for provider, model, _path in (OPENAI, OPENROUTER):
        metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
        assert metered.stream
        assert metered.settings is not None
        assert metered.settings.get("timeout") == 30
        assert metered.settings.get("request_timeout") == 600
        run = await Agent(metered, instructions="Answer in one word.").run("Colour?")
        assert run.output.startswith("Blue")
    assert [seen.body["stream"] for seen in env.fake.seen] == [True, True]
    assert all(row["status"] == "ok" for row in await env.calls())
    assert await env.reservations() == 0


@pytest.mark.parametrize(
    ("case", "body"), [(OPENAI, _openai_body), (OPENROUTER, _openrouter_body)]
)
async def test_streamed_call_meters_like_an_unstreamed_call(
    providers_env: StartEnv,
    case: tuple[str, str, str],
    body: Callable[[], dict[str, Any]],
) -> None:
    provider, model, path = case
    env = await providers_env()
    env.fake.reply(route(provider, path), Reply(json_body=body()))
    streamed = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
    plain = copy.copy(streamed)
    plain.stream = False

    first = await _ask(plain)
    second = await _ask(streamed)

    assert env.fake.seen[0].body.get("stream") is not True
    assert env.fake.seen[1].body["stream"] is True
    unstreamed_row, streamed_row = await env.calls()
    assert _stable(streamed_row) == _stable(unstreamed_row)
    assert streamed_row["status"] == "ok"
    assert streamed_row["output_tokens"] == 40
    assert streamed_row["reasoning_tokens"] == 37
    if provider == "openai":
        assert streamed_row["cache_read_tokens"] == 2432
        assert streamed_row["cost_source"] == "price_table"
    else:
        assert (
            streamed_row["cache_read_tokens"],
            streamed_row["cache_write_tokens"],
        ) == (
            1000,
            2500,
        )
        assert streamed_row["cost_source"] == "provider"
    # The response is the same: text, usage, and the reasoning signature.
    assert first.usage == second.usage
    assert [type(p) for p in second.parts] == [type(p) for p in first.parts]
    assert second.text == first.text
    if provider == "openai":
        thinking = [p for p in second.parts if isinstance(p, ThinkingPart)]
        assert [p.signature for p in thinking] == ["ENCRYPTED-1"]
        assert second.provider_details is not None
        assert second.provider_details.get("input_transformations") == []
    assert await env.reservations() == 0


def _openrouter_sse() -> str:
    text = sse_from_json(fixture("chat-openrouter")["response"])
    assert text is not None
    return text


def _openai_sse() -> str:
    text = sse_from_json(fixture("chat-openai")["response"])
    assert text is not None
    return text


@pytest.mark.parametrize(
    ("case", "comment", "reply"),
    [
        (OPENAI, "keep-alive", _openai_sse),
        (OPENROUTER, "OPENROUTER PROCESSING", _openrouter_sse),
    ],
)
async def test_first_chunk_after_the_read_timeout_completes(
    providers_env: StartEnv,
    case: tuple[str, str, str],
    comment: str,
    reply: Callable[[], str],
) -> None:
    """The model thinks for twice the read timeout. The provider keeps the
    stream alive, so the turn completes. (With the old 60 s read timeout on
    an unstreamed request, it failed.)"""
    provider, model, _path = case
    script = keep_alive(comment, every=0.05, for_seconds=2.0, then=reply())
    async with SSEServer([script]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client,
            base_urls={provider: server.base_url},
            chat_read_timeout_seconds=1.0,
        )
        metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
        run = await Agent(metered, instructions="Answer in one word.").run("Colour?")
        assert run.output.startswith("Blue")
        assert server.requests[0]["stream"] is True
        [row] = await env.calls()
        assert row["status"] == "ok"
        assert row["input_tokens"] == 21
        assert await env.reservations() == 0


@pytest.mark.parametrize("case", [OPENAI, OPENROUTER])
async def test_stalled_stream_fails_with_a_timeout(
    providers_env: StartEnv, case: tuple[str, str, str]
) -> None:
    provider, model, _path = case
    async with SSEServer([stall()]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client,
            base_urls={provider: server.base_url},
            chat_read_timeout_seconds=1.0,
        )
        metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
        with pytest.raises(ModelAPIError, match=r"(?i)timed out|timeout") as info:
            await Agent(metered).run("Colour?")
        assert not isinstance(info.value, ModelRequestTimeout)
        [row] = await env.calls()
        assert row["status"] == "error"
        assert "Timeout" in row["error"] or "timed out" in row["error"]
        assert await env.reservations() == 0


async def test_request_timeout_ends_a_stream_that_never_answers(
    providers_env: StartEnv,
) -> None:
    """Keep-alive comments without end: the read timeout never fires, the
    overall request limit does. It is not retried."""
    script = keep_alive("OPENROUTER PROCESSING", every=0.05, for_seconds=None)
    async with SSEServer([script]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client,
            base_urls={"openrouter": server.base_url},
            chat_read_timeout_seconds=1.0,
            chat_request_timeout_seconds=2.0,
        )
        metered = env.component.chat_model(
            "openrouter", "openai/gpt-4o-mini", agent_id="a1"
        )
        model = RetryingModel(metered, RetryPolicy(attempts=3), sleep=_no_sleep)
        with pytest.raises(ModelRequestTimeout):
            await Agent(model).run("Colour?")
        assert len(server.requests) == 1
        [row] = await env.calls()
        assert row["status"] == "error"
        assert await env.reservations() == 0


async def test_cancel_closes_the_stream_and_frees_the_reservation(
    providers_env: StartEnv,
) -> None:
    script = keep_alive("OPENROUTER PROCESSING", every=0.05, for_seconds=None)
    async with SSEServer([script]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client, base_urls={"openrouter": server.base_url}
        )
        metered = env.component.chat_model(
            "openrouter", "openai/gpt-4o-mini", agent_id="a1"
        )
        task = asyncio.create_task(Agent(metered).run("Colour?"))
        await asyncio.wait_for(server.request_seen.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(server.client_closed.wait(), 30)
        [row] = await env.calls()
        assert row["status"] == "error"
        assert "CancelledError" in row["error"]
        assert await env.reservations() == 0


def _failed_openai_stream() -> str:
    """A Responses stream that fails before its first event."""
    start: dict[str, Any] = {
        **fixture("chat-openai")["response"],
        "status": "in_progress",
        "output": [],
        "usage": None,
    }
    created = {"type": "response.created", "sequence_number": 0, "response": start}
    failed = {
        "type": "response.failed",
        "sequence_number": 1,
        "response": {
            **start,
            "status": "failed",
            "error": {"code": "server_error", "message": "The server had an error."},
        },
    }
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in (created, failed)
    )


async def test_stream_is_retried_before_its_first_event(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(text=_failed_openai_stream()),
        Reply("chat-openai"),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    model = RetryingModel(metered, RetryPolicy(attempts=3), sleep=_no_sleep)
    async with Agent(model, instructions="One word.").run_stream("Colour?") as run:
        assert await run.get_output() == "Blue."
    failed, ok = await env.calls()
    assert failed["status"] == "error"
    assert ok["status"] == "ok"
    assert await env.reservations() == 0


async def test_request_is_retried_when_the_stream_fails(
    providers_env: StartEnv,
) -> None:
    """``request`` reads the whole stream before it returns, so a failed
    stream is retried as a failed request."""
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(text=_failed_openai_stream()),
        Reply("chat-openai"),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    model = RetryingModel(metered, RetryPolicy(attempts=3), sleep=_no_sleep)
    run = await Agent(model, instructions="One word.").run("Colour?")
    assert run.output == "Blue."
    assert [row["status"] for row in await env.calls()] == ["error", "ok"]


async def test_stream_is_not_retried_after_its_first_event(
    providers_env: StartEnv,
) -> None:
    text = fixture("chat-openai-stream")["response_text"]
    # Keep the events up to the first text delta, then fail.
    events = text.split("\n\n")
    first_delta = next(
        i for i, e in enumerate(events) if "response.output_text.delta" in e
    )
    error = (
        'event: error\ndata: {"type":"error","code":"server_error",'
        '"message":"lost","param":null,"sequence_number":99}\n\n'
    )
    broken = "\n\n".join(events[: first_delta + 1]) + "\n\n" + error
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply(text=broken))
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    model = RetryingModel(metered, RetryPolicy(attempts=3), sleep=_no_sleep)
    with pytest.raises(ModelAPIError):
        async with Agent(model).run_stream("Colour?") as run:
            await run.get_output()
    assert len(env.fake.seen) == 1
    [row] = await env.calls()
    assert row["status"] == "error"
    assert await env.reservations() == 0


async def test_budget_refusal_is_unchanged(providers_env: StartEnv) -> None:
    env = await providers_env(agent_daily_budget_usd=0.001)
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    model = RetryingModel(metered, RetryPolicy(attempts=3), sleep=_no_sleep)
    with pytest.raises(BudgetExceededError):
        await Agent(model).run("Colour?")
    with pytest.raises(BudgetExceededError):
        async with Agent(model).run_stream("Colour?") as run:
            await run.get_output()
    assert env.fake.seen == []
    assert await env.calls() == []
    assert await env.reservations() == 0
