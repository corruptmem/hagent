"""The meter at the end of each model call."""

from __future__ import annotations

import asyncio
import re
import threading
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from fake_channel import FakeChannel
from fake_provider import Provider, without_meter
from folders import main_folder
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.usage import RequestUsage
from test_agent import FakeModel
from test_context import settings as settings  # noqa: PLC0414 - a fixture
from test_models import ANTHROPIC, OPENAI, OPENROUTER, _models, _turn

from agent_cli import meter as meters
from agent_cli.channel import ChannelUnavailableError
from agent_cli.meter import RULE, UNKNOWN, Meter, Used, context_window
from agent_cli.settings import Settings
from agent_cli.spending import MeteredModel, Price, _Call

START = datetime(2026, 12, 31, 10, 0, 2, tzinfo=UTC)


def _fields(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert (lines[0], lines[-1]) == ("<meter>", "</meter>")
    return dict(line.split(": ", 1) for line in lines[1:-1])


def _meter(**budget: Any) -> Meter:
    used = Used(cost_usd=None)
    return Meter("12", START, "openai/x", None, used, lambda: budget)


PRICE = Price(1, 0.1, 1.25, 10)


def _text(messages: list[ModelMessage]) -> str:
    part = messages[-1].parts[-1]
    assert isinstance(part, UserPromptPart)
    assert isinstance(part.content, list)
    assert isinstance(part.content[-1], str)
    return part.content[-1]


async def test_the_meter_has_each_value() -> None:
    """AC 1."""
    meter = _meter(spent_today_usd=0.12344, daily_usd=0.5)
    meter.window, meter.used.cost_usd = 400_000, 0.01
    meter.notes.append("context edit: used")
    usage = RequestUsage(input_tokens=30_000, cache_read_tokens=28_000)
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("word " * 100)]),
        ModelResponse(parts=[TextPart("Hi")], usage=usage),
        ModelRequest(parts=[UserPromptPart("More")], instructions="x" * 9000),
    ]
    before = list(messages)
    sent = await meter.add(messages, PRICE.cost, 100_000)
    # The messages of the run do not change.
    assert messages == before
    assert sent[:2] == before[:2]
    assert len(before[2].parts) == 1
    found = _fields(_text(sent))
    assert found["cost today"] == "0.1234 of 0.5000 USD"
    assert found["cost of this turn"] == "0.0100 USD"
    # The input of the last call and the new message, of the 300000 tokens that the
    # answer leaves free.
    assert found["context window"] == "400000 tokens, about 10 % used"
    assert found["last call"] == "30000 tokens of input, 28000 of them cached"
    assert 100 <= int(found["messages"].split()[1]) < 200
    size = int(found["messages"].split()[1])
    assert found["cost of the messages in each call"] == (
        f"about {size * 1e-7:.4f} USD from the cache,"
        f" {size * 1.25e-6:.4f} USD without it"
    )
    assert found["context edit"] == "used"
    assert "warning" not in found
    # A note goes when a model answered.
    meter.answered()
    assert "context edit" not in _text(await meter.add(messages, PRICE.cost))


@pytest.mark.parametrize(
    ("tokens", "window", "daily", "text"),
    [
        (39_000, 1_000_000, 9, None),
        (41_000, 1_000_000, 9, "more than 40000 tokens of messages. Make your context"),
        (7100, 10_000, 9, "71 % of the context window is full"),
        (8600, 10_000, 9, "the context window is almost full (86 %)"),
        (101_000, 1_000_000, 9, "more than 100000 tokens of messages"),
        (21_000, 1_000_000, 0.1, "one call without the cache costs 26 % of your"),
    ],
)
async def test_the_meter_warns_in_steps(
    monkeypatch: pytest.MonkeyPatch,
    tokens: int,
    window: int,
    daily: float,
    text: str | None,
) -> None:
    """AC 7."""
    monkeypatch.setattr(meters, "size_of", lambda _: tokens)
    meter = _meter(daily_usd=daily)
    meter.window = window
    found = _fields(_text(await meter.add([], PRICE.cost))).get("warning")
    assert (found or "").startswith(text or "")
    assert (found is None) is (text is None)


@pytest.mark.parametrize("slow", [True, False])
async def test_an_app_that_does_not_answer_gives_no_cost(
    monkeypatch: pytest.MonkeyPatch, *, slow: bool
) -> None:
    monkeypatch.setattr(meters, "BUDGET_SECONDS", 0.05)

    go = threading.Event()

    def budget() -> dict[str, Any]:
        if slow:
            go.wait(60)
            return {"spent_today_usd": 1, "daily_usd": 1}
        raise ChannelUnavailableError("unavailable", "no")

    meter = _meter()
    meter.budget = budget
    try:
        async with asyncio.timeout(30):
            found = _fields(_text(await meter.add([], PRICE.cost)))
    finally:
        go.set()
    assert found["cost today"] == "unknown of unknown USD"


def test_the_window_of_the_app_wins() -> None:
    facts = {"allowed_models": [{"key": "a", "context_window": 5}, {"key": "b"}]}
    assert context_window(facts, "a", 9) == 5
    assert context_window(facts, "b", 9) == 9
    assert context_window({}, "a", None) is None


@pytest.mark.parametrize("key", [ANTHROPIC, OPENAI, OPENROUTER])
async def test_each_call_ends_with_the_meter(settings: Settings, key: str) -> None:
    """AC 1 and 2, with the real bodies: the last part is a prompt or a tool result."""
    provider = Provider()
    fake = FakeChannel()
    fake.facts["budget"] = {"spent_today_usd": 0.1, "daily_usd": 0.5}
    async with _models(settings, provider) as make:
        for _ in range(2):
            await _turn(settings, fake, make, key)
    assert len(provider.seen) == 4
    for number, (_, _, body) in enumerate(provider.seen):
        rest, text = without_meter(body)
        found = _fields(text)
        assert found["turn"].startswith(f"{number // 2 + 1}, started ")
        assert found["model"] == key
        assert found["cost today"] == "0.1000 of 0.5000 USD"
        # The rule is in the instructions, and no old meter is in the messages.
        assert str(rest).count("<meter>") == 1
        assert RULE.split("`")[2] in str(rest)
    assert _fields(provider.meters[0])["last call"] == UNKNOWN
    assert re.match(r"\d+ tokens of input", _fields(provider.meters[2])["last call"])
    assert b"<meter>" not in (main_folder(settings) / "context.json").read_bytes()


async def test_a_call_with_no_usage_makes_the_last_call_and_the_cost_unknown() -> None:
    """The numbers of an earlier call must not come again. The sum for the limit keeps
    the estimate."""
    used = Used()
    meter = _meter()
    meter.used = used
    model = MeteredModel(
        FakeModel(lambda *_: "ok").make("k"),
        "k",
        Price(10, 1, 12.5, 10),
        Mock(limit=None),
        used,
        max_requests=9,
        meter=meter,
    )
    known = RequestUsage(input_tokens=1000, cache_read_tokens=500)
    for usage, last in ((known, "1000 tokens of input"), (RequestUsage(), UNKNOWN)):
        reply = ModelResponse(parts=[TextPart("ok")], usage=usage)
        messages: list[ModelMessage] = [
            ModelRequest(parts=[UserPromptPart("Hi")]),
            ModelResponse(parts=[TextPart("ok")], usage=known),
        ]
        model._count(messages, _Call(response=reply, whole=True), 1)
        found = _fields(_text(await meter.add(messages, PRICE.cost)))
        assert found["last call"].startswith(last)
    assert found["cost of this turn"] == "unknown USD"
    assert used.cost_usd is not None
    assert used.cost_usd > 0.0055
