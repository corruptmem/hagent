"""Reasoning effort (task-40) and reasoning summaries (TASK-81): the
request forms and the call records.

The request tests send each request to the fake provider API and read the
JSON body. No test calls a provider API.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent

EFFORTS = ("minimal", "low", "medium", "high")
StartEnv = Callable[..., Awaitable[ProvidersEnv]]


def _openrouter_body() -> dict[str, Any]:
    body: dict[str, Any] = fixture("chat-openrouter")["response"]
    body.setdefault("provider", "Test")
    return body


async def _send(
    env: ProvidersEnv,
    provider: str,
    model: str,
    effort: str | None,
    *,
    cache_lifetime: str | None = None,
) -> dict[str, Any]:
    if provider == "openai":
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    else:
        env.fake.reply(
            route("openrouter", "/chat/completions"),
            Reply(json_body=_openrouter_body()),
        )
    metered = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
        cache_lifetime=cache_lifetime,
        reasoning_effort=effort,
    )
    agent = Agent(metered, instructions="Answer in one word.")
    await agent.run("Name a primary colour.")
    body = env.fake.seen[-1].body
    assert isinstance(body, dict)
    return body


def _sent_effort(provider: str, body: dict[str, Any]) -> Any:
    """The effort in a request body, in the form of the provider, or None."""
    if provider == "openai":
        assert "reasoning_effort" not in body
        return (body.get("reasoning") or {}).get("effort")
    reasoning = body.get("reasoning")
    return None if reasoning is None else reasoning.get("effort")


async def test_openai_sends_reasoning_effort(providers_env: StartEnv) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    # OpenAI refuses minimal on GPT-5.1 to GPT-5.5: Pydantic AI sends low.
    sent = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}
    for effort in EFFORTS:
        body = await _send(env, "openai", "gpt-5.4", effort)
        assert body["reasoning"]["effort"] == sent[effort]


async def test_openrouter_sends_the_reasoning_object(providers_env: StartEnv) -> None:
    """Pydantic AI sends minimal to OpenRouter as low."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    sent = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}
    for effort in EFFORTS:
        body = await _send(env, "openrouter", "openai/gpt-5.4", effort)
        assert body["reasoning"] == {"effort": sent[effort], "enabled": True}
        assert "reasoning_effort" not in body


@pytest.mark.parametrize(
    ("provider", "model", "effort", "expected"),
    [
        # OpenAI refuses minimal on GPT-5.1 to GPT-5.5, and GPT-5.6 has no
        # minimal level: Pydantic AI sends the nearest one.
        ("openai", "gpt-5.4", "minimal", "low"),
        # GPT-5.6 has no minimal level: Pydantic AI sends the nearest one.
        ("openai", "gpt-6-luna", "minimal", "low"),
        # A model without reasoning gets no effort.
        ("openai", "gpt-4.1", "high", None),
        ("openrouter", "openai/gpt-5.4", "medium", "medium"),
        # OpenRouter gets the effort for every model; the provider decides.
        ("openrouter", "mistralai/mistral-small", "low", "low"),
    ],
)
async def test_meter_records_the_effort_and_whether_it_was_sent(
    providers_env: StartEnv,
    provider: str,
    model: str,
    effort: str,
    expected: str | None,
) -> None:
    """The trace records the effort of each call. The sent flag matches the
    request body."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, provider, model, effort)
    assert _sent_effort(provider, body) == expected
    [row] = await env.calls()
    assert row["reasoning_effort"] == effort
    assert row["reasoning_effort_sent"] == int(expected is not None)


# Reasoning summaries (TASK-81).

# The refusal of OpenAI for an organization that is not verified.
_REFUSAL = {
    "error": {
        "message": (
            "Your organization must be verified to generate reasoning "
            "summaries. Please go to the organization settings."
        ),
        "type": "invalid_request_error",
        "param": "reasoning.summary",
        "code": "unsupported_value",
    }
}


def _summary(body: dict[str, Any]) -> Any:
    return (body.get("reasoning") or {}).get("summary")


async def _run(env: ProvidersEnv, model: str, effort: str | None = "low") -> Any:
    metered = env.component.chat_model(
        "openai", model, agent_id="a1", reasoning_effort=effort
    )
    return await Agent(metered, instructions="Answer in one word.").run("Colour?")


async def test_a_refused_summary_is_retried_without_it_and_remembered(
    providers_env: StartEnv, caplog: pytest.LogCaptureFixture
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=_REFUSAL),
        Reply(status=400, json_body=_REFUSAL),
        Reply("chat-openai"),
    )
    run = await _run(env, "gpt-5.4")
    assert run.output.startswith("Blue")
    bodies = [seen.body for seen in env.fake.seen]
    assert [_summary(b) for b in bodies if isinstance(b, dict)] == [
        "detailed",
        "auto",
        None,
    ]
    last = bodies[-1]
    assert isinstance(last, dict)
    assert last["reasoning"]["effort"] == "low"
    # The meter records one call for the request: the refusals had no cost.
    [call] = await env.calls()
    assert call["status"] == "ok"
    assert await env.reservations() == 0
    # A new chat model of the same provider and model skips the summary.
    await _run(env, "gpt-5.4")
    assert len(env.fake.seen) == 4
    fourth = env.fake.seen[3].body
    assert isinstance(fourth, dict)
    assert _summary(fourth) is None
    # Another model still asks for it.
    await _run(env, "gpt-6-luna")
    fifth = env.fake.seen[4].body
    assert isinstance(fifth, dict)
    assert _summary(fifth) == "detailed"
    assert env.component.summary_refusals.refused("openai", "gpt-5.4")
    assert not env.component.summary_refusals.refused("openai", "gpt-6-luna")
    logged = [r for r in caplog.records if "refused reasoning summaries" in r.message]
    assert len(logged) == 1
    assert logged[0].levelno == logging.WARNING
