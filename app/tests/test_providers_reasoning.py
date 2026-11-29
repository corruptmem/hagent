"""Reasoning effort (task-40): the request forms and the call records.

The request tests send each request to the fake provider API and read the
JSON body. No test calls a provider API.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from hagent_app.agents.definition import ModelRef
from hagent_app.providers.reasoning import EFFORTS, reasoning_settings
from hagent_app.turns.component import provider_chat_model
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent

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


def _without_effort(provider: str, body: dict[str, Any]) -> dict[str, Any]:
    """The body with the effort fields taken out."""
    body = copy.deepcopy(body)
    if provider == "openrouter":
        body.pop("reasoning", None)
        return body
    reasoning = body.get("reasoning") or {}
    reasoning.pop("effort", None)
    if not reasoning:
        body.pop("reasoning", None)
    return body


def test_settings_use_the_unified_thinking_field() -> None:
    assert EFFORTS == ("minimal", "low", "medium", "high")
    assert reasoning_settings(None) == {}
    assert reasoning_settings("low") == {"thinking": "low"}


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
    ("provider", "model"),
    [
        ("openai", "gpt-5.4"),
        ("openai", "gpt-6-luna"),
        ("openai", "gpt-4.1"),
        ("openrouter", "openai/gpt-5.4"),
        ("openrouter", "anthropic/claude-sonnet-4.6"),
    ],
)
async def test_unset_effort_sends_no_effort(
    providers_env: StartEnv, provider: str, model: str
) -> None:
    """Unset sends no effort parameter. The rest of the body is the same as
    the body of a request with an effort."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    unset = await _send(env, provider, model, None)
    assert _sent_effort(provider, unset) is None
    if provider == "openrouter":
        assert "reasoning" not in unset
    with_effort = await _send(env, provider, model, "high")
    assert _without_effort(provider, with_effort) == unset
    [first, _] = await env.calls()
    assert (first["reasoning_effort"], first["reasoning_effort_sent"]) == (None, 0)


async def test_effort_and_cache_lifetime_go_together(providers_env: StartEnv) -> None:
    env = await providers_env()
    body = await _send(env, "openai", "gpt-6-luna", "low", cache_lifetime="12h")
    assert body["reasoning"]["effort"] == "low"
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "12h"}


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


class _RecordingProviders:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def chat_model(self, provider: str, model: str, **kwargs: Any) -> Any:
        self.calls.append({"provider": provider, "model": model, **kwargs})
        return object()


def test_the_app_factory_sends_the_effort_of_the_reference() -> None:
    providers = _RecordingProviders()
    ref = ModelRef(provider="openrouter", model="x/y", reasoning_effort="medium")
    provider_chat_model(providers, ref, "a1", "1h")  # type: ignore[arg-type]
    plain = ModelRef(provider="openai", model="gpt-5-mini")
    provider_chat_model(providers, plain, "a1", None)  # type: ignore[arg-type]
    assert providers.calls == [
        {
            "provider": "openrouter",
            "model": "x/y",
            "agent_id": "a1",
            "cache_lifetime": "1h",
            "reasoning_effort": "medium",
        },
        {
            "provider": "openai",
            "model": "gpt-5-mini",
            "agent_id": "a1",
            "cache_lifetime": None,
            "reasoning_effort": None,
        },
    ]
