"""The maintenance mode blocks each model call at the meter (TASK-288): the chat
models, the decision models and the relay of the channel, for each payer."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import pytest
from hagent_app.maintenance import MaintenanceError
from hagent_app.providers import DecisionModel, DecisionRequest
from helpers.fake_providers import QUESTIONS, VALUES, Reply, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from test_machine_models import ANTHROPIC_MODEL, KEYS, Env
from test_machine_models import make_env as make_env  # noqa: PLC0414 - the fixture

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

ASK = [{"role": "user", "content": "Hi"}]
FAMILIES = {
    "/llm/openai/v1/chat/completions": {
        "model": "openai/gpt-4o-mini",
        "messages": ASK,
    },
    "/llm/openai/v1/responses": {"model": "openai/gpt-4o-mini", "input": "Hi"},
    "/llm/anthropic/v1/messages": {
        "model": ANTHROPIC_MODEL,
        "messages": ASK,
        "max_tokens": 10,
    },
    "/llm/openai/v1/decisions": {
        "model": "openai/gpt-6-luna",
        "input": "Hi",
        "questions": [{"id": "q", "type": "predicate", "instructions": "Is it?"}],
    },
}


async def test_no_model_call_leaves_the_app(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.component.gate.close()
    chat = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    with pytest.raises(MaintenanceError):
        await Agent(chat).run("Colour?")
    request = DecisionRequest(DecisionModel("openai", "gpt-6-luna"), VALUES, QUESTIONS)
    with pytest.raises(MaintenanceError):
        await env.component.decisions.decide(request, agent_id="a1")
    assert env.fake.seen == []
    # No record and no reservation stays.
    assert await env.calls() == []
    assert await env.reservations() == 0
    # The end of the mode opens the calls again.
    env.component.gate.open()
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    await Agent(chat).run("Colour?")
    assert len(env.fake.seen) == 1


@pytest.mark.parametrize("path", FAMILIES)
async def test_the_relay_refuses_each_family(
    make_env: Callable[..., Awaitable[Env]], path: str
) -> None:
    """The channel serves the agent until its machine stops, but not the models."""
    env = await make_env(anthropic_api_key=KEYS[2])
    env.providers.component.gate.close()
    status, raw, headers = await env.call("POST", path, FAMILIES[path])
    body = json.loads(raw)
    assert status == 503, body
    assert "maintenance mode" in body["error"]["message"]
    # The SDK of the agent must not try again in a loop.
    assert headers["x-should-retry"] == "false"
    assert env.upstream.seen == []
    assert await env.rows() == []
