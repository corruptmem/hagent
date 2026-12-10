"""The model APIs of the default agent: the requests that reach the channel."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from itertools import permutations
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_channel import TRACE, FakeChannel
from fake_provider import CHAT, MESSAGES, RESPONSES, SECRET, SIGNATURE, Provider
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from hagent_agent.models import KEY_REFUSED, build_model, call_refused, model_client
from hagent_agent.settings import Settings
from hagent_agent.turns import Turns
from hagent_machine import trace_context

OPENAI = "openai/gpt-5.6-luna"
OPENROUTER = "openrouter/deepseek/deepseek-v4"
ANTHROPIC = "anthropic/claude-opus-5-5"
# A history of image 4 and older: an OpenAI model in chat completions.
OLD = "old openai/gpt-5.2"
PATHS = {OPENAI: RESPONSES, OPENROUTER: CHAT, ANTHROPIC: MESSAGES, OLD: CHAT}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(state=tmp_path / "state", metadata=tmp_path / "hagent")


@asynccontextmanager
async def _models(
    settings: Settings, provider: Provider
) -> AsyncIterator[Callable[[str], Model]]:
    async with (
        model_client() as real,
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(provider.handle),
            event_hooks=real.event_hooks,
        ) as http,
    ):

        def make(key: str) -> Model:
            if key != OLD:
                return build_model(key, settings, http)
            base = settings.openai_base_url
            old = OpenAIProvider(base_url=base, api_key="hagent", http_client=http)
            return OpenAIChatModel(key.removeprefix("old "), provider=old)

        yield make


async def _turn(
    settings: Settings, fake: FakeChannel, make: Callable[[str], Model], key: str
) -> str:
    """One turn in a new process: the history comes from its file."""
    fake.facts["chat_model"]["key"] = key
    channel = fake.channel()
    fake.put("message", {"text": f"How warm is it, {key}?"})
    (item,) = channel.read()
    before = len(fake.posted())
    with trace_context(item):
        await Turns(settings, channel, make).chat(item, reply=True)
    (answer,) = fake.posted()[before:]
    return str(answer["text"])


@pytest.mark.parametrize("key", [OPENAI, OPENROUTER])
async def test_each_openai_compatible_model_gets_its_api(
    settings: Settings, key: str
) -> None:
    provider = Provider()
    async with _models(settings, provider) as make:
        assert await _turn(settings, FakeChannel(), make, key) == "Done 2."
    assert [path for path, _, _ in provider.seen] == [PATHS[key]] * 2
    for _, headers, body in provider.seen:
        assert headers["traceparent"].startswith(f"00-{TRACE}-")
        assert body["stream"] is True
        # The channel sends an ID without a prefix to OpenAI (section 5.1).
        assert body["model"] == key.removeprefix("openai/")
        tools = [tool.get("function") or tool for tool in body["tools"]]
        assert "shell" in {tool["name"] for tool in tools}
    if key == OPENAI:
        # The output limit stays with the app, as before.
        assert "max_output_tokens" not in body


async def test_reasoning_continues_and_nothing_stays_at_openai(
    settings: Settings,
) -> None:
    provider = Provider()
    fake = FakeChannel()
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, OPENAI)
        await _turn(settings, fake, make, OPENAI)
    bodies = provider.bodies(RESPONSES)
    assert len(bodies) == 4
    for body in bodies:
        assert body["store"] is False
        assert "previous_response_id" not in body
        assert body["include"] == ["reasoning.encrypted_content"]
        assert body["reasoning"] == {"context": "all_turns"}
    kept = [
        [i["encrypted_content"] for i in body["input"] if i.get("type") == "reasoning"]
        for body in bodies
    ]
    # Over the tool call of a turn, then over the turns.
    assert kept == [[f"{SECRET}{n}" for n in range(1, last + 1)] for last in range(4)]


@pytest.mark.parametrize(
    ("first", "second"),
    [pair for pair in permutations(PATHS, 2) if pair[1] != OLD],
)
async def test_a_history_survives_a_change_of_the_model(
    settings: Settings, first: str, second: str
) -> None:
    """``Provider`` refuses a history that the real API refuses."""
    provider = Provider()
    fake = FakeChannel()
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, first)
        assert await _turn(settings, fake, make, second) == "Done 4."
        # And back: the parts of both forms are in one history now.
        if first != OLD:
            assert await _turn(settings, fake, make, first) == "Done 6."
    body = provider.seen[2][2]
    assert provider.seen[2][0] == PATHS[second]
    text = json.dumps(body)
    assert f"How warm is it, {first}?" in text
    assert "Done 2." in text
    # The tool call and its result.
    assert text.count("4 degrees") == 2
    assert SECRET not in text
    assert SIGNATURE not in text


async def test_a_change_between_openai_models_keeps_the_history(
    settings: Settings,
) -> None:
    provider = Provider()
    fake = FakeChannel()
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, OPENAI)
        # This model has no reasoning.
        assert await _turn(settings, fake, make, "openai/gpt-4.1") == "Done 4."
    body = provider.seen[2][2]
    assert "Done 2." in json.dumps(body)
    assert "include" not in body
    assert body["store"] is False


@pytest.mark.parametrize(
    ("status", "message", "refused"),
    [
        (400, "Function tools with reasoning_effort are not supported", True),
        (401, "no", True),
        (403, "no price is known for openai/x", True),
        (404, "no such model", True),
        (502, f"{KEY_REFUSED} (HTTP 401)", True),
        (402, "the budget is spent", False),
        (408, "no", False),
        (429, "no", False),
        (500, "no", False),
        (502, "the provider reply is not JSON", False),
        (503, "no", False),
    ],
)
@pytest.mark.parametrize("key", [OPENAI, OPENROUTER, ANTHROPIC])
async def test_only_an_error_that_stays_is_a_refused_call(
    settings: Settings, key: str, status: int, message: str, *, refused: bool
) -> None:
    error: dict[str, Any] = {"type": "x", "message": message}

    def handle(_request: httpx2.Request) -> httpx2.Response:
        headers = {"x-should-retry": "false"}
        return httpx2.Response(status, json={"error": error}, headers=headers)

    transport = httpx2.MockTransport(handle)
    async with httpx2.AsyncClient(transport=transport) as http:
        with pytest.raises(ModelHTTPError) as caught:
            await Agent(build_model(key, settings, http)).run("Hi")
    assert call_refused(caught.value) is refused
