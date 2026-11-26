"""Wire-level tests of the carried reasoning (task-60).

The OpenAI adapter of the app (``ProvidersComponent.chat_model``) maps the
history with replayed responses to Responses API request bodies, and a
fake provider records them. No test calls a provider.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from typing import Any

from hagent_app.agents.definition import ModelRef
from hagent_app.turns.reasoning import (
    Replay,
    capture,
    first_request_parts,
    history_messages,
    supports_replay,
)
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.capabilities import Caching
from test_collapse_wire import strip_marks

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
MODEL = "gpt-6-luna"
ENCRYPTED = "gAAAA-encrypted-"


def reasoned_reply(n: int) -> Reply:
    """A Responses API reply with a reasoning item and a message item."""
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openai")["response"])
    body["model"] = MODEL
    body["output"] = [
        {
            "type": "reasoning",
            "id": f"rs_{n}",
            "summary": [],
            "encrypted_content": ENCRYPTED + str(n),
        },
        {
            "type": "message",
            "id": f"msg_{n}",
            "status": "completed",
            "role": "assistant",
            "content": [
                {
                    "type": "output_text",
                    "annotations": [],
                    "logprobs": [],
                    "text": f"answer {n}",
                }
            ],
        },
    ]
    return Reply(json_body=body)


async def run_turns(
    env: ProvidersEnv, model: str, turns: int, *, replay_model: str = MODEL
) -> list[dict[str, Any]]:
    """Run ``turns`` turns as the turn runner builds them; return the bodies.

    Turn ``n`` has the entries of the turns before it. The entry of each
    earlier turn carries the replay of that turn, made with
    ``replay_model``.
    """
    env.fake.reply(
        route("openai", "/responses"), *[reasoned_reply(n) for n in range(turns)]
    )
    ref = ModelRef(provider="openai", model=model)
    entries: list[str] = []
    replays: list[Replay | None] = []
    seen = len(env.fake.seen)
    for n in range(turns):
        metered = env.component.chat_model("openai", model, agent_id="a1")
        agent = Agent(metered, instructions="Base prompt.", capabilities=[Caching()])
        history = history_messages(entries, replays, ref, metered)
        result = await agent.run(
            first_request_parts(history, f"invocation {n}"),
            message_history=list(history.messages) or None,
        )
        own = result.all_messages()[len(history.messages) :]
        replay = capture(own, ModelRef(provider="openai", model=replay_model), metered)
        entries.append(f"turn entry {n}")
        replays.append(replay)
    bodies = [s.body for s in env.fake.seen[seen:]]
    return [b for b in bodies if isinstance(b, dict)]


def items(body: dict[str, Any]) -> list[Any]:
    """The input items without cache marks and without the instructions."""
    return [i for i in strip_marks(body["input"]) if i.get("role") != "system"]


async def test_reasoning_item_goes_back_with_its_message(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    bodies = await run_turns(env, MODEL, 3)
    second = items(bodies[1])
    kinds = [i.get("type", i.get("role")) for i in second]
    # The entry of turn 0, its reasoning and message, then the invocation.
    assert kinds[1:3] == ["reasoning", "message"]
    reasoning = second[1]
    assert reasoning["id"] == "rs_0"
    assert reasoning["encrypted_content"] == ENCRYPTED + "0"
    assert second[2]["id"] == "msg_0"
    assert second[0]["role"] == "user"
    # Pydantic AI asks for the encrypted content and for all turns.
    for body in bodies:
        assert "reasoning.encrypted_content" in body["include"]
        assert body["reasoning"]["context"] == "all_turns"


async def test_next_turn_repeats_the_items_of_the_turn_before(
    providers_env: StartEnv,
) -> None:
    """AC2: the request of turn n+1 starts with the history of turn n."""
    env = await providers_env()
    bodies = await run_turns(env, MODEL, 3)
    second, third = items(bodies[1]), items(bodies[2])
    # All items of turn 1 before its own invocation message.
    assert third[: len(second) - 1] == second[:-1]
    # The instructions open each request in the same form.
    system = [strip_marks(b["input"][0]) for b in bodies]
    assert system[0]["role"] == "system"
    assert system[1:] == system[:1] * 2
    assert [i.get("id") for i in third if i.get("type") == "reasoning"] == [
        "rs_0",
        "rs_1",
    ]


async def test_replay_from_another_model_sends_text_entries(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    bodies = await run_turns(env, MODEL, 2, replay_model="gpt-6-sol")
    second = items(bodies[1])
    # One user message: the entry, then the invocation, as before task-60.
    assert len(second) == 1
    assert second[0]["role"] == "user"
    assert "reasoning" not in str(second)


async def test_model_without_reasoning_context_sends_text_entries(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    bodies = await run_turns(env, "gpt-5-mini", 2, replay_model="gpt-5-mini")
    assert len(items(bodies[1])) == 1


async def test_openrouter_route_never_replays(providers_env: StartEnv) -> None:
    """The OpenRouter replay form is not verified, so it is off."""
    env = await providers_env()
    metered = env.component.chat_model("openrouter", "openai/gpt-6-luna", agent_id="a1")
    assert metered.profile.get("openai_supports_encrypted_reasoning_content")
    assert not supports_replay(metered)
