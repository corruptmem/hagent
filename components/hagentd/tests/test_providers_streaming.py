"""Streamed chat requests (TASK-76).

``ProvidersComponent.chat_model`` gives a ``MeteredModel`` that sends each
request as a streamed request. The read timeout of the HTTP client then
limits the wait for each chunk, and ``request_timeout`` limits the whole
request. The tests with ``SSEServer`` use a real socket, because
``httpx2.MockTransport`` does not apply the read timeout. A timeout that
must fire is short (1 s). A timeout that must not fire is 5 s or more, so
that a slow test machine does not fail the test. A test that waits for such
a timeout uses ``jump_clock``. No test checks a duration.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import pytest
from hagent_app.providers.retry import RetryingModel, RetryPolicy, model_retries
from helpers.fake_providers import Reply, fixture, route
from helpers.jump_clock import jump_clock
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
VOLATILE = {"id", "started_at", "finished_at", "stream_stats"}


# gpt-4o-mini: USD 0.15 per million input tokens, in pico-USD per token.
INPUT_PUSD = 150_000


def _input_estimate(row: dict[str, Any]) -> None:
    """A call that ended with no usage and no output (TASK-175): the cost
    is the input of the reservation at the uncached input rate, at most the
    reservation, with no output part."""
    assert row["cost_source"] == "estimated"
    estimate = _stream(row)["estimate"]
    assert estimate["output_tokens"] == 0
    assert estimate["input_tokens"] > 0
    cost = min(int(estimate["input_tokens"]) * INPUT_PUSD, int(row["reserved_pusd"]))
    assert row["cost_pusd"] == cost > 0


def _stream(row: dict[str, Any]) -> dict[str, Any]:
    """The stream statistics of a call record (TASK-110)."""
    stats: dict[str, Any] = json.loads(row["stream_stats"])
    return stats


async def _no_sleep(_delay: float) -> None:
    return None


# The two retry paths (``providers/retry.py``): the capability of an agent
# that the app builds, and the model that a capability gives to its own agent.
RETRY_FORMS = ["capability", "model"]


def _retrying_agent(metered: Any, form: str, **kwargs: Any) -> Agent[None, str]:
    """An agent whose requests to ``metered`` retry, with no waits."""
    policy = RetryPolicy(attempts=3, base_delay=0)
    if form == "capability":
        return Agent(metered, capabilities=[model_retries(policy)], **kwargs)
    return Agent(RetryingModel(metered, policy, sleep=_no_sleep), **kwargs)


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
    assert _stream(unstreamed_row) == {"streamed": False}
    # The wrapper of the event iterator saw the events (TASK-110).
    stats = _stream(streamed_row)
    assert stats["streamed"] is True
    assert stats["events"] > 0
    assert 0 <= stats["first_event_s"] <= stats["last_event_s"]
    assert stats["silent_s"] >= 0
    assert stats["parts"]["text"] == 1
    text_bytes = len(second.text.encode()) if second.text else 0
    thinking_bytes = sum(
        len(p.content.encode()) for p in second.parts if isinstance(p, ThinkingPart)
    )
    # The signature (encrypted reasoning) does not count.
    assert stats["bytes"] == text_bytes + thinking_bytes
    assert stats["estimated_output_tokens"] == -(-stats["bytes"] // 4)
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


def _first_chunk(provider: str) -> str:
    """The events of a real stream up to its first output."""
    if provider == "openrouter":
        text: str = fixture("chat-openrouter-stream")["response_text"]
        return text.split("\n\n", maxsplit=1)[0] + "\n\n"
    events = fixture("chat-openai-stream")["response_text"].split("\n\n")
    first = next(i for i, e in enumerate(events) if "output_text.delta" in e)
    return "\n\n".join(events[: first + 1]) + "\n\n"


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("case", [OPENAI, OPENROUTER])
async def test_stalled_stream_fails_with_a_timeout(
    providers_env: StartEnv,
    case: tuple[str, str, str],
    opened: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stream stalls before or after its first chunk. The read timeout
    comes after the send, so the meter records an estimate either way
    (TASK-169, TASK-175). Before the first chunk, the estimate has no
    output part."""
    provider, model, _path = case
    first = _first_chunk(provider) if opened else ""
    async with SSEServer([stall(first)]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client,
            base_urls={provider: server.base_url},
            chat_read_timeout_seconds=1.0,
        )
        metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
        with (
            jump_clock(monkeypatch),
            pytest.raises(ModelAPIError, match=r"(?i)timed out|timeout") as info,
        ):
            await Agent(metered).run("Colour?")
        assert not isinstance(info.value, ModelRequestTimeout)
        [row] = await env.calls()
        assert row["status"] == "error"
        assert "Timeout" in row["error"] or "timed out" in row["error"]
        if opened:
            assert row["cost_source"] == "estimated"
            assert 0 < row["cost_pusd"] < row["reserved_pusd"]
        else:
            _input_estimate(row)
        assert await env.reservations() == 0
        # The trace tells a stream that never gave output from one that
        # stopped after its output (TASK-110).
        stats = _stream(row)
        assert stats["streamed"] is True
        if opened:
            assert stats["events"] > 0
            assert stats["parts"].get("text") == 1
            assert stats["bytes"] > 0
            assert stats["estimated_output_tokens"] > 0
            # The read timeout (1 s) ran after the last event.
            assert stats["silent_s"] >= 0.5
        else:
            assert stats["events"] == 0
            assert stats["first_event_s"] is None
            assert stats["last_event_s"] is None
            assert (stats["parts"], stats["bytes"]) == ({}, 0)
            assert stats["silent_s"] >= 0.5


async def test_cancel_before_the_first_chunk_records_an_estimate(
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
        # The stream did not open, but the provider got the request
        # (TASK-175): the input at the uncached rate, with no output part.
        _input_estimate(row)
        assert await env.reservations() == 0


async def test_cancel_after_the_first_event_closes_the_stream(
    providers_env: StartEnv,
) -> None:
    script = keep_alive(
        "OPENROUTER PROCESSING",
        every=0.05,
        for_seconds=None,
        first=_first_chunk("openrouter"),
    )
    async with SSEServer([script]) as server, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client, base_urls={"openrouter": server.base_url}
        )
        metered = env.component.chat_model(
            "openrouter", "openai/gpt-4o-mini", agent_id="a1"
        )
        got_event = asyncio.Event()

        async def read() -> None:
            async with metered.request_stream(
                [ModelRequest.user_text_prompt("Colour?")],
                None,
                ModelRequestParameters(),
            ) as stream:
                async for _event in stream:
                    got_event.set()

        task = asyncio.create_task(read())
        await asyncio.wait_for(got_event.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(server.client_closed.wait(), 30)
        [row] = await env.calls()
        assert row["status"] == "error"
        assert "CancelledError" in row["error"]
        # The provider can bill the tokens that it made: an estimate counts.
        assert row["cost_source"] == "estimated"
        assert 0 < row["cost_pusd"] < row["reserved_pusd"]
        assert await env.reservations() == 0


def _failed_openai_stream(usage: dict[str, Any] | None = None) -> str:
    """A Responses stream that fails before its first event. The failed
    event carries ``usage``."""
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
            "usage": usage,
            "error": {"code": "server_error", "message": "The server had an error."},
        },
    }
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in (created, failed)
    )


# Only the capability: ``RetryingModel`` retries a stream only when it
# fails to open. Here the stream opens and its first event is an error.
@pytest.mark.parametrize("form", ["capability"])
async def test_stream_is_retried_before_its_first_event(
    providers_env: StartEnv, form: str
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(text=_failed_openai_stream()),
        Reply("chat-openai"),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    agent = _retrying_agent(metered, form, instructions="One word.")
    async with agent.run_stream("Colour?") as run:
        assert await run.get_output() == "Blue."
    failed, ok = await env.calls()
    assert failed["status"] == "error"
    # An error event inside the open stream, with no usage and no output:
    # the provider read the input and can have reasoned (TASK-175).
    _input_estimate(failed)
    assert ok["status"] == "ok"
    assert ok["cost_source"] == "price_table"
    assert await env.reservations() == 0


@pytest.mark.parametrize("form", RETRY_FORMS)
async def test_stream_is_not_retried_after_its_first_event(
    providers_env: StartEnv, form: str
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
    with pytest.raises(ModelAPIError):
        async with _retrying_agent(metered, form).run_stream("Colour?") as run:
            await run.get_output()
    assert len(env.fake.seen) == 1
    [row] = await env.calls()
    assert row["status"] == "error"
    # An error after output, with no usage: an estimate counts.
    assert row["cost_source"] == "estimated"
    assert await env.reservations() == 0
