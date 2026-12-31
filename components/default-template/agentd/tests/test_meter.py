"""The meter at the end of each model call."""

from __future__ import annotations

import asyncio
import re
import threading
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from fake_channel import FakeChannel
from fake_provider import Provider, without_meter
from folders import main_folder, main_turns
from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage
from test_agent import SILENT, FakeModel, _do, _returned
from test_context import settings as settings  # noqa: PLC0414 - a fixture
from test_models import ANTHROPIC, OPENAI, OPENROUTER, _models, _turn
from test_spending import PRICE, _priced, _read

from agent_cli import meter as meters
from agent_cli.channel import ChannelUnavailableError
from agent_cli.history import History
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


def _text(messages: list[ModelMessage]) -> str:
    part = messages[-1].parts[-1]
    assert isinstance(part, UserPromptPart)
    assert isinstance(part.content, list)
    assert isinstance(part.content[-1], str)
    return part.content[-1]


async def test_a_value_that_nobody_knows_is_unknown() -> None:
    """AC 1."""
    found = _fields(_text(await _meter().add([])))
    assert found.pop("now").endswith(" UTC")
    assert found == {
        "turn": "12, started 2026-12-31 10:00:02 UTC",
        "model": "openai/x",
        "cost today": "unknown of unknown USD",
        "cost of this turn": "unknown USD",
        "messages": "about 0 tokens",
        "context window": UNKNOWN,
        "last call": UNKNOWN,
    }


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
    sent = await meter.add(messages)
    # The messages of the run do not change.
    assert messages == before
    assert sent[:2] == before[:2]
    assert len(before[2].parts) == 1
    found = _fields(_text(sent))
    assert found["cost today"] == "0.1234 of 0.5000 USD"
    assert found["cost of this turn"] == "0.0100 USD"
    assert found["context window"] == "400000 tokens"
    assert found["last call"] == "30000 tokens of input, 28000 of them cached"
    assert 100 <= int(found["messages"].split()[1]) < 200
    assert found["context edit"] == "used"
    # A note goes when a model answered.
    meter.answered()
    assert "context edit" not in _text(await meter.add(messages))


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
            found = _fields(_text(await meter.add([])))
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


async def test_a_repeated_call_has_one_new_meter(settings: Settings) -> None:
    """An empty answer makes the program ask again."""
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if _returned(messages) is None:
            return {"shell": {"command": "echo ok"}}
        return "" if len(model_calls) < 2 else "Done."

    model_calls: list[int] = []

    def counted(messages: list[ModelMessage], info: AgentInfo) -> Any:
        found = script(messages, info)
        model_calls.append(1)
        return found

    model = await _do(settings, fake, counted, item)
    assert len(model.meters) >= 3
    assert all(m.startswith("<meter>") for m in model.meters)
    assert "<meter>" not in str([m.parts for seen in model.seen for m in seen])
    assert "<meter>" not in str(History(main_folder(settings)).load())


async def test_the_cost_of_the_turn_grows(settings: Settings) -> None:
    provider = Provider(cost=0.25)
    async with _models(settings, provider) as make:
        await _turn(settings, FakeChannel(), make, OPENROUTER)
    costs = [_fields(m)["cost of this turn"] for m in provider.meters]
    assert costs == ["0.0000 USD", "0.2500 USD"]


def test_the_mark_stands_before_the_meter() -> None:
    meter = replace(_meter(), mark=CachePoint(ttl="1h"))
    sent = asyncio.run(meter.add([ModelRequest(parts=[UserPromptPart("Hi")])]))
    part = sent[-1].parts[-1]
    assert isinstance(part, UserPromptPart)
    assert part.content[0] == CachePoint(ttl="1h")
    assert _text(sent).startswith("<meter>")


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
        found = _fields(_text(await meter.add(messages)))
        assert found["last call"].startswith(last)
    assert found["cost of this turn"] == "unknown USD"
    assert used.cost_usd is not None
    assert used.cost_usd > 0.0055


async def test_a_note_stays_until_a_call_has_an_answer() -> None:
    meter = _meter()
    meter.notes.append("context edit: refused")
    for _ in range(2):
        assert "context edit" in _text(await meter.add([]))
    meter.notes.append("context edit: new")
    meter.answered()
    text = _text(await meter.add([]))
    assert "refused" not in text
    assert "context edit: new" in text


async def test_the_first_meter_after_the_check_of_a_room_has_its_cost(
    settings: Settings,
) -> None:
    """The small model answered, and the app counted it."""
    fake = _priced()
    key = "openai/gpt-5-nano"
    row = {"key": key, "callable": True, "problem": None, "price": PRICE}
    fake.facts["allowed_models"].append(row)
    fake.facts["budget"] = {"daily_usd": 1.0, "spent_today_usd": 0.01}
    fake.members = [{"kind": "agent", "id": fake.facts["agent_id"], "name": "Me"}]
    for text in ("Old", "Heating off"):
        fake.write("room-1", {"kind": "person", "id": "p", "name": "Test"}, text)
    item = fake.news(2, 2)

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if len(model.seen) == 1:
            fake.facts["budget"]["spent_today_usd"] = 0.02
            return "yes"
        return SILENT

    model = FakeModel(script)
    small = replace(settings, small_model=key)
    turns = main_turns(small, fake.channel(), model.make)
    await turns.chat(_read(fake, item), reply=False)
    assert len(model.seen) == 2
    found = _fields(model.meters[-1])
    assert found["cost today"] == "0.0200 of 1.0000 USD"
    assert found["last call"] != UNKNOWN
    assert float(found["cost of this turn"].split()[0]) > 0
