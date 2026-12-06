"""Chat adapter tests: Pydantic AI models with recorded responses."""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable

import pytest
from hagent_app.providers import BudgetExceededError, MeteredModel
from hagent_app.providers.chat import CHARS_PER_TOKEN, RequestShape, current_shapes
from hagent_app.providers.reasoning import SummaryFallbackModel
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.openrouter import OpenRouterModel

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

CASES = [
    ("openai", "gpt-4o-mini", "/responses", "chat-openai"),
    ("openrouter", "openai/gpt-4o-mini", "/chat/completions", "chat-openrouter"),
]


async def _run(model: MeteredModel, *, stream: bool) -> str:
    agent = Agent(model, instructions="Answer in one word.")
    if stream:
        async with agent.run_stream("Name a primary colour.") as result:
            return await result.get_output()
    run = await agent.run("Name a primary colour.")
    return run.output


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("provider", "model", "path", "name"), CASES)
async def test_chat_on_both_providers(  # noqa: PLR0913, PLR0917 - parametrized
    providers_env: StartEnv,
    provider: str,
    model: str,
    path: str,
    name: str,
    stream: bool,
) -> None:
    env = await providers_env()
    fixture_name = f"{name}-stream" if stream else name
    env.fake.reply(route(provider, path), Reply(fixture_name))
    metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
    expected = OpenAIResponsesModel if provider == "openai" else OpenRouterModel
    # The summary fallback (TASK-81) wraps the provider model.
    assert isinstance(metered.wrapped, SummaryFallbackModel)
    assert isinstance(metered.wrapped.wrapped, expected)

    output = await _run(metered, stream=stream)
    assert output.startswith("Blue")
    assert env.fake.seen[0].url.endswith(path)

    [row] = await env.calls()
    assert row["call_type"] == "chat"
    assert row["agent_id"] == "a1"
    assert row["status"] == "ok"
    assert row["input_tokens"] == 21
    assert row["reserved_pusd"] > row["cost_pusd"] > 0
    if provider == "openai":
        assert row["cost_source"] == "price_table"
        # gpt-4o-mini: USD 0.15 per million input, 0.60 per million output.
        assert row["cost_pusd"] == 21 * 150_000 + 3 * 600_000
    else:
        assert row["cost_source"] == "provider"
        reported = 4_306_500 if not stream else 3_712_500
        assert row["provider_cost_pusd"] == reported
        # OpenRouter bills 0.99 x the listed price (task-3).
        assert row["drift"] == pytest.approx(-0.01)
    assert await env.reservations() == 0


async def test_shared_http_client_survives_runs(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    for _ in range(2):
        model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
        assert await _run(model, stream=False) == "Blue."
    assert len(await env.calls()) == 2


async def test_reservation_uses_max_tokens(providers_env: StartEnv) -> None:
    # USD 0.001 is too small for the default output limit (4,096 tokens x
    # USD 0.60 per million), so the request fails before any HTTP call.
    env = await providers_env(agent_daily_budget_usd=0.001)
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    with pytest.raises(BudgetExceededError):
        await _run(model, stream=False)
    assert env.fake.seen == []
    # A small max_tokens setting fits in the same budget.
    agent = Agent(model, instructions="Answer in one word.")
    run = await agent.run("Name a primary colour.", model_settings={"max_tokens": 1})
    assert run.output == "Blue."


async def test_a_refused_request_gives_its_shape_with_the_same_estimate(
    providers_env: StartEnv,
) -> None:
    """TASK-164: the recorder of ``current_shapes`` gets the shape of each
    request before the meter reserves, so a refused request gives it too.
    Its estimate with the same history is the amount that the meter
    refused, so the budget check and the real reservation cannot drift."""
    env = await providers_env(agent_daily_budget_usd=0.001)
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    shapes: list[RequestShape] = []
    token = current_shapes.set(shapes.append)
    try:
        with pytest.raises(BudgetExceededError):
            await _run(model, stream=False)
    finally:
        current_shapes.reset(token)
    [refused] = shapes
    assert refused.model is model
    assert refused.params.instruction_parts is not None
    prompt = refused.prompt()
    assert prompt is not None

    def needed(conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT needed_pusd FROM budget_holds").fetchone()[0])

    # The first request of the run: no history, then the prompt.
    assert refused.pusd([prompt]) == await env.db.run(needed)
    # A longer history costs more, and a cap on the input costs less.
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("x" * 30_000)]),
        ModelResponse(parts=[TextPart("ok")]),
        prompt,
    ]
    assert refused.pusd(history) > await env.db.run(needed)
    assert refused.pusd(history, max_input_tokens=1) < refused.pusd(history)
    # With no recorder, no shape.
    with pytest.raises(BudgetExceededError):
        await _run(model, stream=False)
    assert len(shapes) == 1


async def test_openai_cache_tokens_reach_the_record(providers_env: StartEnv) -> None:
    env = await providers_env()
    body = fixture("chat-openai")["response"]
    usage = body["usage"]
    usage["input_tokens"] = 2571
    usage["input_tokens_details"]["cached_tokens"] = 2432
    usage["output_tokens"] = 1
    env.fake.reply(route("openai", "/responses"), Reply(json_body=body))
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    await _run(model, stream=False)
    [row] = await env.calls()
    assert row["input_tokens"] == 2571
    assert row["cache_read_tokens"] == 2432
    # The observed upstream cost of this usage was USD 0.00020385 (task-3).
    assert row["cost_pusd"] == 203_850_000


async def test_openrouter_cache_tokens_reach_the_record(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = fixture("chat-openrouter")["response"]
    details = body["usage"]["prompt_tokens_details"]
    body["usage"]["prompt_tokens"] = 4000
    details["cached_tokens"] = 1000
    details["cache_write_tokens"] = 2500
    env.fake.reply(route("openrouter", "/chat/completions"), Reply(json_body=body))
    model = env.component.chat_model("openrouter", "openai/gpt-4o-mini", agent_id="a1")
    await _run(model, stream=False)
    [row] = await env.calls()
    assert row["input_tokens"] == 4000
    assert row["cache_read_tokens"] == 1000
    assert row["cache_write_tokens"] == 2500
    assert row["cost_source"] == "provider"


async def test_stream_without_usage_counts_an_estimate(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    text = fixture("chat-openrouter-stream")["response_text"]
    first_chunk = text.split("\n\n")[0]
    env.fake.reply(
        route("openrouter", "/chat/completions"),
        Reply(text=f"{first_chunk}\n\ndata: [DONE]\n\n"),
    )
    model = env.component.chat_model("openrouter", "openai/gpt-4o-mini", agent_id="a1")
    async with Agent(model).run_stream("hi") as result:
        await result.get_output()
    [row] = await env.calls()
    # TASK-169: an estimate from the input and the streamed output.
    assert row["cost_source"] == "estimated"
    assert 0 < row["cost_pusd"] < row["reserved_pusd"]


async def test_unmetered_paths_are_refused(providers_env: StartEnv) -> None:
    env = await providers_env()
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    with pytest.raises(NotImplementedError, match="batch"):
        await model.batch_create([])


@pytest.mark.parametrize(
    ("provider", "model", "path", "name", "details"),
    [
        ("openai", "gpt-4o-mini", "/responses", "chat-openai", "output_tokens_details"),
        (
            "openrouter",
            "openai/gpt-4o-mini",
            "/chat/completions",
            "chat-openrouter",
            "completion_tokens_details",
        ),
    ],
)
async def test_chat_records_reasoning_tokens(  # noqa: PLR0913, PLR0917 - parametrized
    providers_env: StartEnv,
    provider: str,
    model: str,
    path: str,
    name: str,
    details: str,
) -> None:
    env = await providers_env()
    body = fixture(name)["response"]
    output = "output_tokens" if provider == "openai" else "completion_tokens"
    body["usage"][output] = 40
    body["usage"][details]["reasoning_tokens"] = 37
    env.fake.reply(route(provider, path), Reply(json_body=body))
    metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
    await _run(metered, stream=False)
    [row] = await env.calls()
    # Reasoning tokens are part of the output tokens.
    assert (row["output_tokens"], row["reasoning_tokens"]) == (40, 37)
    assert row["purpose"] is None
    if provider == "openai":
        # genai-prices: gpt-4o-mini costs USD 0.15 per million input tokens.
        assert row["input_rate_pusd"] == 150_000_000_000
        assert row["output_rate_pusd"] == 600_000_000_000


def _history(requests: int, instructions: str) -> list[ModelMessage]:
    """A history of ``requests`` answered requests. Each request keeps its
    own copy of the instructions, as Pydantic AI stores them."""
    history: list[ModelMessage] = []
    for n in range(requests):
        history.append(
            ModelRequest(
                parts=[UserPromptPart(f"Question {n}.")], instructions=instructions
            )
        )
        history.append(ModelResponse(parts=[TextPart(f"Answer {n}.")]))
    return history


async def test_reservation_counts_the_sent_instructions_once(
    providers_env: StartEnv,
) -> None:
    # TASK-163: the reservation counted the instructions of each earlier
    # request, although the provider gets only the current ones. 40 copies
    # of 30,000 characters reserved about USD 0.06 for a call of about
    # USD 0.00001, and the installation budget of USD 0.01 refused it.
    env = await providers_env(
        agent_daily_budget_usd=1.0, installation_daily_budget_usd=0.01
    )
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    rules = "Follow the house rules. " * 1250
    history = _history(40, rules)
    for instructions in ("Answer in one word.", rules):
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
        agent = Agent(model, instructions=instructions)
        run = await agent.run("Name a primary colour.", message_history=history)
        assert run.output == "Blue."
    short, long = await env.calls()
    # gpt-4o-mini: USD 0.15 per million input and 0.60 per million output.
    # The current instructions count once: 30,000 characters are 10,000
    # estimated tokens.
    assert long["reserved_pusd"] - short["reserved_pusd"] >= 9_900 * 150_000
    assert long["reserved_pusd"] >= 10_000 * 150_000 + 4096 * 600_000
    # The history copies do not count: 40 copies would be 400,000 tokens
    # (USD 0.06). The JSON of 80 short messages is about 13,000 tokens.
    assert long["reserved_pusd"] < 10_000_000_000
    assert await env.reservations() == 0


async def test_reservation_input_is_at_most_the_context_window(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    model = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    window = model.context_window
    assert window is not None
    # A prompt of more estimated tokens than the window.
    await Agent(model).run("x" * (window * CHARS_PER_TOKEN * 2))
    [row] = await env.calls()
    # gpt-4o-mini: USD 0.15 per million input and 0.60 per million output.
    assert row["reserved_pusd"] == window * 150_000 + 4096 * 600_000
