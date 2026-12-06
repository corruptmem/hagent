"""The cost of a failed provider call (TASK-169).

- The provider refuses the request before it processes it (an HTTP 4xx
  such as a spent quota or a rate limit): cost 0, ``cost_source``
  ``refused``.
- A stream that a cancel, a timeout or a cut connection ends after it
  opened, or a stream with no usage event: ``cost_source`` ``estimated``.
  The estimate is the input of the reservation at the uncached input rate,
  plus the streamed output estimate, at most the reservation.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from hagent_app.providers.cache import CacheUse
from hagent_app.providers.errors import ProviderHTTPError, provider_refused
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from helpers.sse_server import SSEServer, keep_alive, reset
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelServerError,
)
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models import ModelRequestParameters

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

# gpt-4o-mini: USD 0.15 per million input tokens, 0.60 per million output
# tokens, in pico-USD per token.
INPUT_PUSD = 150_000
OUTPUT_PUSD = 600_000

QUOTA = {
    "error": {
        "type": "insufficient_quota",
        "code": "insufficient_quota",
        "message": "You exceeded your current quota.",
        "param": None,
    }
}
RATE = {
    "error": {
        "type": "requests",
        "code": "rate_limit_exceeded",
        "message": "Rate limit reached.",
        "param": None,
    }
}


def _stream(row: dict[str, Any]) -> dict[str, Any]:
    stats: dict[str, Any] = json.loads(row["stream_stats"])
    return stats


async def _ask(model: Any) -> None:
    await model.request(
        [ModelRequest.user_text_prompt("Name a primary colour.")],
        None,
        ModelRequestParameters(),
    )


def _first_chunk(provider: str) -> str:
    if provider == "openrouter":
        text: str = fixture("chat-openrouter-stream")["response_text"]
        return text.split("\n\n", maxsplit=1)[0] + "\n\n"
    events = fixture("chat-openai-stream")["response_text"].split("\n\n")
    first = next(i for i, e in enumerate(events) if "output_text.delta" in e)
    return "\n\n".join(events[: first + 1]) + "\n\n"


def _estimate_pusd(row: dict[str, Any]) -> int:
    """The estimate of a cut stream of gpt-4o-mini (module docstring)."""
    stats = _stream(row)
    estimate = stats["estimate"]
    assert estimate["output_tokens"] == stats["estimated_output_tokens"]
    cost = int(estimate["input_tokens"]) * INPUT_PUSD + (
        int(estimate["output_tokens"]) * OUTPUT_PUSD
    )
    return min(cost, int(row["reserved_pusd"]))


# ------------------------------------------------------------ the classifier


@pytest.mark.parametrize(
    ("err", "refused"),
    [
        (ModelQuotaExceededError("m", "quota"), True),
        (ModelRateLimitError("m", "rate"), True),
        (ModelRequestRejectedError("m", "bad"), True),
        (ModelAuthenticationError("m", "key"), True),
        (ModelHTTPError(400, "m"), True),
        (ModelHTTPError(401, "m"), True),
        (ModelHTTPError(403, "m"), True),
        (ModelHTTPError(404, "m"), True),
        (ModelHTTPError(429, "m"), True),
        (ModelHTTPError(408, "m"), False),
        (ModelHTTPError(500, "m"), False),
        # An error event inside an open stream: the provider read the input
        # (review S1).
        (
            ModelHTTPError.for_category(
                ModelRateLimitError, status_code=429, model_name="m", in_stream=True
            ),
            False,
        ),
        (
            ModelHTTPError.for_category(
                ModelRequestRejectedError,
                status_code=400,
                model_name="m",
                in_stream=True,
            ),
            False,
        ),
        (ModelServerError("m", "down"), False),
        (ModelAPIError("m", "lost"), False),
        (ProviderHTTPError("bad", status=400), True),
        (ProviderHTTPError("busy", status=429), True),
        (ProviderHTTPError("down", status=502), False),
        (ProviderHTTPError("conn", status=None), False),
        (TimeoutError(), False),
        (asyncio.CancelledError(), False),
    ],
)
def test_provider_refused(err: BaseException, refused: bool) -> None:
    assert provider_refused(err) is refused


# ---------------------------------------------------------- refused calls


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("status", "body"), [(429, QUOTA), (429, RATE), (400, {})])
async def test_refused_call_costs_nothing(
    providers_env: StartEnv, stream: bool, status: int, body: dict[str, Any]
) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply(status=status, json_body=body))
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    metered.stream = stream
    with pytest.raises(ModelAPIError):
        await _ask(metered)
    [row] = await env.calls()
    assert row["status"] == "error"
    assert (row["cost_source"], row["cost_pusd"]) == ("refused", 0)
    assert row["reserved_pusd"] > 0
    assert await env.reservations() == 0
    spent = await env.component.meter.budget_state("a1")
    assert spent.spent_usd == Decimal(0)


async def test_server_error_is_not_a_refusal(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply(status=500, json_body={}))
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    with pytest.raises(ModelAPIError):
        await _ask(metered)
    [row] = await env.calls()
    assert (row["cost_source"], row["cost_pusd"]) == ("none", 0)


# ---------------------------------------------------------- estimated calls


async def test_cancel_after_the_stream_opened_records_an_estimate(
    providers_env: StartEnv,
) -> None:
    """The cancel comes after the first event. The cost is the estimate,
    not the reservation."""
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
        assert "CancelledError" in row["error"]
        assert row["cost_source"] == "estimated"
        assert 0 < row["cost_pusd"] < row["reserved_pusd"]
        assert row["cost_pusd"] == _estimate_pusd(row)
        # The token columns hold reported usage only.
        assert (row["input_tokens"], row["output_tokens"]) == (0, 0)
        spent = await env.component.meter.budget_state("a1")
        assert spent.spent_usd == Decimal(row["cost_pusd"]) / 10**12


async def test_cut_stream_records_an_estimate(providers_env: StartEnv) -> None:
    async with (
        SSEServer([reset(_first_chunk("openai"))]) as server,
        httpx2.AsyncClient() as client,
    ):
        env = await providers_env(
            http_client=client,
            base_urls={"openai": server.base_url},
            chat_read_timeout_seconds=5.0,
        )
        metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
        with pytest.raises(ModelAPIError):
            await Agent(metered).run("Colour?")
        [row] = await env.calls()
        assert row["cost_source"] == "estimated"
        assert _stream(row)["estimated_output_tokens"] > 0
        assert row["cost_pusd"] == _estimate_pusd(row)


async def test_stream_with_no_usage_event_records_an_estimate(
    providers_env: StartEnv,
) -> None:
    """The stream ends normally, but it has no usage event."""
    text = fixture("chat-openai-stream")["response_text"]
    events = [e for e in text.split("\n\n") if "response.completed" not in e]
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply(text="\n\n".join(events)))
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    async with metered.request_stream(
        [ModelRequest.user_text_prompt("Colour?")], None, ModelRequestParameters()
    ) as stream:
        async for _event in stream:
            pass
    [row] = await env.calls()
    assert row["error"] == "the provider did not report usage"
    assert row["cost_source"] == "estimated"
    assert row["cost_pusd"] == _estimate_pusd(row)


async def test_estimate_is_at_most_the_reservation(providers_env: StartEnv) -> None:
    """A streamed output longer than the output of the reservation: the
    estimate stops at the reservation."""
    env = await providers_env()
    meter = env.component.meter
    spec = CallSpec("a1", "openai", "chat", "gpt-4o-mini", "openai")
    async with meter.call(spec, TokenUsage(input_tokens=10, output_tokens=1)) as call:
        call.stream = {"streamed": True, "estimated_output_tokens": 1000}
        call.usage_unknown()
    [row] = await env.calls()
    assert row["cost_source"] == "estimated"
    assert row["cost_pusd"] == row["reserved_pusd"] == 10 * INPUT_PUSD + OUTPUT_PUSD


async def test_estimate_with_no_price_counts_the_reservation(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.5)
    meter = env.component.meter
    spec = CallSpec("a1", "openai", "chat", "no-such-model", "openai")
    async with meter.call(spec, TokenUsage(input_tokens=100, output_tokens=50)) as call:
        call.stream = {"streamed": True, "estimated_output_tokens": 10}
        call.usage_unknown()
    [row] = await env.calls()
    assert row["cost_source"] == "reserved"
    assert row["cost_pusd"] == row["reserved_pusd"] == 500_000_000_000


async def test_meter_estimate_prices_input_as_uncached(
    providers_env: StartEnv,
) -> None:
    """With a prompt cache, the reservation prices the input as cache
    writes. The estimate prices it at the uncached input rate."""
    env = await providers_env()
    meter = env.component.meter
    spec = CallSpec(
        "a1",
        "openai",
        "chat",
        "gpt-4o-mini",
        "openai",
        cache=CacheUse("24h", sent=True),
    )
    async with meter.call(
        spec, TokenUsage(input_tokens=1000, output_tokens=500)
    ) as call:
        call.stream = {"streamed": True, "estimated_output_tokens": 20}
        call.usage_unknown()
    [row] = await env.calls()
    assert row["cost_source"] == "estimated"
    assert row["cost_pusd"] == 1000 * INPUT_PUSD + 20 * OUTPUT_PUSD
    assert _stream(row)["estimate"] == {"input_tokens": 1000, "output_tokens": 20}


async def test_meter_refusal_with_usage_keeps_the_usage(
    providers_env: StartEnv,
) -> None:
    """A refusal that still reports usage: the usage counts."""
    env = await providers_env()
    meter = env.component.meter
    spec = CallSpec("a1", "openai", "chat", "gpt-4o-mini", "openai")
    with pytest.raises(ModelRateLimitError):
        async with meter.call(spec, TokenUsage(input_tokens=100)) as call:
            call.complete(TokenUsage(input_tokens=10))
            raise ModelRateLimitError("gpt-4o-mini", "rate")
    [row] = await env.calls()
    assert (row["cost_source"], row["cost_pusd"]) == ("price_table", 10 * INPUT_PUSD)
