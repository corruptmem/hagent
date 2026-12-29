"""The model APIs of the default agent: the requests that reach the channel."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fake_channel import TRACE, FakeChannel
from fake_provider import CHAT, MESSAGES, RESPONSES, SECRET, SIGNATURE, Provider
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from agentd.history import NO_REASONING
from agentd.models import (
    KEY_REFUSED,
    BlockedError,
    build_model,
    call_refused,
    effort_settings,
    model_client,
)
from agentd.settings import Settings
from agentd.trace import trace_context
from agentd.turns import Turns

OPENAI = "openai/gpt-5.6-luna"
OPENROUTER = "openrouter/deepseek/deepseek-v4"
ANTHROPIC = "anthropic/claude-opus-5-5"
# A history of image 4 and older: an OpenAI model in chat completions.
OLD = "old openai/gpt-5.2"
PATHS = {OPENAI: RESPONSES, OPENROUTER: CHAT, ANTHROPIC: MESSAGES, OLD: CHAT}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        state=tmp_path / "state", metadata=tmp_path / "hagent", workspace=tmp_path
    )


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
        # The channel sends an ID without a prefix to OpenAI.
        assert body["model"] == key.removeprefix("openai/")
        tools = [tool.get("function") or tool for tool in body["tools"]]
        assert "shell" in {tool["name"] for tool in tools}
    if key == OPENAI:
        # The output limit stays with the app, as before.
        assert "max_output_tokens" not in body


EFFORTS = {
    OPENAI: ("reasoning", {"effort": "high", "context": "all_turns"}),
    OPENROUTER: ("reasoning", {"effort": "high", "enabled": True}),
    ANTHROPIC: ("output_config", {"effort": "high"}),
}


@pytest.mark.parametrize("key", EFFORTS)
async def test_the_reasoning_effort_is_in_the_request_of_each_api(
    settings: Settings, key: str
) -> None:
    field, value = EFFORTS[key]
    provider = Provider()
    fake = FakeChannel()
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, key)
        fake.facts["chat_model"]["reasoning_effort"] = "high"
        await _turn(settings, fake, make, key)
        # The operator chose the effort for the chat model only.
        own = replace(settings, model=key)
        await _turn(own, fake, make, key)
    bodies = [body.get(field) for _, _, body in provider.seen]
    assert bodies[2:4] == [value] * 2
    assert bodies[:2] == bodies[4:]
    assert value not in bodies[:2]


async def test_an_effort_forces_no_tool_call_of_an_openrouter_model(
    settings: Settings,
) -> None:
    provider = Provider()
    fake = FakeChannel()
    fake.facts["chat_model"] = {"key": OPENROUTER, "reasoning_effort": "high"}
    schema = {"type": "object", "properties": {"warm": {"type": "boolean"}}}
    later = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    fake.put("invocation", {"result_schema": schema}, deadline=later)
    channel = fake.channel()
    (item,) = channel.read()
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(400, json={"error": {"message": "enough"}})

    provider.handle = handle  # type: ignore[method-assign]
    async with _models(settings, provider) as make:
        with pytest.raises(BlockedError):
            await Turns(settings, channel, make).invocation(item)
    (body,) = seen
    assert "final_result" in {tool["function"]["name"] for tool in body["tools"]}
    assert body["tool_choice"] == "auto"


NUMBER = {"type": "number"}
OPEN: list[dict[str, Any]] = [
    {"type": "object"},
    {"type": "object", "additionalProperties": NUMBER},
    {"type": "object", "properties": {"a": NUMBER}, "additionalProperties": True},
    {"type": "object", "properties": {"a": NUMBER}, "patternProperties": {"b": {}}},
    {"type": "object", "properties": {"a": {"type": "object"}}},
    {"type": "object", "properties": {"a": {"type": "array"}}},
    {
        "type": "object",
        "properties": {"a": {"type": "array", "items": {"type": "object"}}},
    },
    {"type": "object", "properties": {"a": {"anyOf": [NUMBER, {"type": "object"}]}}},
    {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/b"}},
        "$defs": {"b": {"type": "object"}},
    },
    {
        "type": "object",
        "properties": {"a": {"$ref": "#/definitions/b"}},
        "definitions": {"b": {"type": "object"}},
    },
    # A value of any type, and a list of types.
    {"type": "object", "properties": {"a": True}},
    {"type": "object", "properties": {"a": {"description": "Any value"}}},
    {"type": "object", "properties": {"a": {"type": ["number", "null"]}}},
]
CLOSED: list[dict[str, Any]] = [
    {"type": "object", "properties": {"a": NUMBER}},
    {"type": "object", "additionalProperties": False},
    # The names of the properties are not keywords.
    {"type": "object", "properties": {"properties": NUMBER, "type": NUMBER}},
    {
        "type": "object",
        "properties": {
            "a": {"type": "array", "items": {"$ref": "#/$defs/b"}},
            "c": {"enum": ["x", "y"]},
            "d": {"anyOf": [NUMBER, {"type": "null"}]},
        },
        "$defs": {"b": {"type": "object", "properties": {"e": NUMBER}}},
    },
]


@pytest.mark.parametrize("key", [ANTHROPIC, "anthropic/claude-haiku-4-5"])
@pytest.mark.parametrize(
    ("schema", "is_open"),
    [(s, True) for s in OPEN] + [(s, False) for s in CLOSED],
)
async def test_an_open_result_schema_goes_into_the_prompt(
    settings: Settings, key: str, schema: dict[str, Any], *, is_open: bool
) -> None:
    """The output format of Anthropic closes each object, so the model could
    return only ``{}`` for an open one."""
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(400, json={"error": {"message": "enough"}})

    provider = Provider()
    provider.handle = handle  # type: ignore[method-assign]
    fake = FakeChannel()
    fake.facts["chat_model"] = {"key": key, "reasoning_effort": "low"}
    later = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    fake.put("invocation", {"result_schema": schema}, deadline=later)
    channel = fake.channel()
    (item,) = channel.read()
    async with _models(settings, provider) as make:
        with pytest.raises(BlockedError):
            await Turns(settings, channel, make).invocation(item)
    (body,) = seen
    assert ("format" in body.get("output_config", {})) != is_open
    asked = body["messages"][-1]["content"][-1]["text"]
    assert (json.dumps(schema) in asked) == is_open


async def test_the_smaller_history_has_no_trace_of_the_reasoning(
    settings: Settings,
) -> None:
    """For example after a key of another organisation: OpenAI cannot read the
    old reasoning, and the IDs of the other parts need it."""
    provider = Provider()
    fake = FakeChannel()
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, OPENAI)
    good = provider.handle

    def handle(request: httpx2.Request) -> httpx2.Response:
        if f"{SECRET}1" not in request.content.decode():
            return good(request)
        error = {"code": "invalid_encrypted_content", "message": "Not verified"}
        return httpx2.Response(400, json={"error": error})

    provider.handle = handle  # type: ignore[method-assign]
    async with _models(settings, provider) as make:
        assert await _turn(settings, fake, make, OPENAI) == f"Done 4.\n\n{NO_REASONING}"
        assert await _turn(settings, fake, make, OPENAI) == "Done 6."
    items = provider.seen[2][2]["input"]
    assert [i.get("type", "message") for i in items][:3] == [
        "message",
        "function_call",
        "function_call_output",
    ]
    assert not any(i.get("id") for i in items)
    assert "Done 2." in json.dumps(items)


async def test_a_model_with_no_reasoning_gets_no_effort(settings: Settings) -> None:
    provider = Provider()
    fake = FakeChannel()
    fake.facts["chat_model"]["reasoning_effort"] = "high"
    async with _models(settings, provider) as make:
        await _turn(settings, fake, make, "openai/gpt-4.1")
    assert all("reasoning" not in body for _, _, body in provider.seen)


@pytest.mark.parametrize(
    ("effort", "limit", "budget"),
    [("low", 4096, 2048), ("high", 4096, 2048), ("high", 40_000, 16_384)],
)
async def test_the_effort_of_an_older_anthropic_model_stays_below_the_output_limit(
    settings: Settings, effort: str, limit: int, budget: int
) -> None:
    """Anthropic refuses a thinking budget that is not below ``max_tokens``."""
    provider = Provider()
    fake = FakeChannel()
    fake.facts["chat_model"]["reasoning_effort"] = effort
    limited = replace(settings, max_tokens=limit)
    async with _models(limited, provider) as make:
        await _turn(limited, fake, make, "anthropic/claude-haiku-4-5")
    for _, _, body in provider.seen:
        assert body["max_tokens"] == limit
        assert body["thinking"]["budget_tokens"] == budget


async def test_a_spent_quota_of_the_provider_is_a_refused_call(
    settings: Settings,
) -> None:
    """A rate limit has the same status, and it passes."""
    error = {"code": "insufficient_quota", "type": "insufficient_quota", "message": "x"}

    def handle(_request: httpx2.Request) -> httpx2.Response:
        headers = {"x-should-retry": "false"}
        return httpx2.Response(429, json={"error": error}, headers=headers)

    transport = httpx2.MockTransport(handle)
    async with httpx2.AsyncClient(transport=transport) as http:
        for key in (OPENAI, OPENROUTER):
            with pytest.raises(ModelHTTPError) as caught:
                await Agent(build_model(key, settings, http)).run("Hi")
            assert call_refused(caught.value)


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
        (502, f"{KEY_REFUSED}or the access of the app (HTTP 401)", True),
        (402, "daily budget of agent a is spent: 0.50 USD", False),
        (402, "Insufficient credits", True),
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


@pytest.mark.parametrize(
    ("key", "effort", "sent"),
    [
        ("openrouter/openai/gpt-5-mini", "minimal", "minimal"),
        ("openrouter/openai/gpt-5.2", "minimal", "low"),
        ("openrouter/vendor/model", "minimal", "low"),
        ("openrouter/openai/gpt-5-mini", "high", "high"),
    ],
)
async def test_an_openrouter_model_gets_minimal_only_if_it_has_it(
    settings: Settings, key: str, effort: str, sent: str
) -> None:
    async with model_client() as http:
        found = effort_settings(key, build_model(key, settings, http), effort, settings)
    assert found is not None
    body = cast("dict[str, Any]", found["extra_body"])
    assert body["reasoning"]["effort"] == sent


async def test_claude_opus_4_5_gets_an_effort_and_a_budget(settings: Settings) -> None:
    """With a budget only, its default effort applies: high."""
    key = "anthropic/claude-opus-4-5"
    async with model_client() as http:
        model = build_model(key, settings, http)
        found = effort_settings(key, model, "minimal", settings)
        assert found == {
            "anthropic_effort": "low",
            "anthropic_thinking": {"type": "enabled", "budget_tokens": 1024},
        }
        # The output limit is too small for a budget.
        small = replace(settings, max_tokens=1024)
        assert effort_settings(key, model, "low", small) == {"anthropic_effort": "low"}
