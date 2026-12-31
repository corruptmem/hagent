"""The OpenRouter upstream of Anthropic models (TASK-198).

With ``openrouter_anthropic_first_party`` on (the default), each OpenRouter
call of an ``anthropic/*`` model asks for the first-party Anthropic upstream
only (``provider`` routing in the request body). The meter records the
upstream that OpenRouter names in each response. The tests send the
requests through ``ProvidersComponent.chat_model``, so the body is the body
that the production chat model sends (streamed).
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from typing import Any

from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

OPUS = "anthropic/claude-opus-5.5"
PINNED = {"order": ["anthropic"], "allow_fallbacks": False}


def _openrouter_reply(upstream: str) -> Reply:
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openrouter")["response"])
    body["provider"] = upstream
    return Reply(json_body=body)


async def _body(
    env: ProvidersEnv,
    provider: str,
    model: str,
    *,
    run_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one chat request of ``model`` and return its request body."""
    if provider == "openai":
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    else:
        env.fake.reply(
            route("openrouter", "/chat/completions"), _openrouter_reply("Anthropic")
        )
    metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
    await Agent(metered).run("Colour?", model_settings=run_settings)  # type: ignore[arg-type]
    body: dict[str, Any] = env.fake.seen[-1].body
    return body


async def test_an_anthropic_model_on_openrouter_goes_to_anthropic_only(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    body = await _body(env, "openrouter", OPUS)
    assert body["stream"] is True
    assert body["provider"] == PINNED
    # The routing merges with the session of TASK-197.
    assert body["session_id"] == f"hagent-a1-{OPUS}"


async def test_the_setting_off_removes_the_routing(providers_env: StartEnv) -> None:
    env = await providers_env(openrouter_anthropic_first_party=False)
    body = await _body(env, "openrouter", OPUS)
    assert "provider" not in body
    assert body["session_id"] == f"hagent-a1-{OPUS}"


async def test_the_meter_records_the_upstream(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openrouter", "/chat/completions"),
        _openrouter_reply("Amazon Bedrock"),
    )
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    for provider, model in (("openrouter", OPUS), ("openai", "gpt-4o-mini")):
        metered = env.component.chat_model(provider, model, agent_id="a1")  # type: ignore[arg-type]
        await Agent(metered).run("Colour?")
    openrouter, openai = await env.calls()
    assert (openrouter["provider"], openrouter["upstream"]) == (
        "openrouter",
        "Amazon Bedrock",
    )
    assert (openai["provider"], openai["upstream"]) == ("openai", None)
