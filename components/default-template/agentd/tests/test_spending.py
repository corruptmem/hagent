"""The tokens and the cost of a turn and of a session, and the cost limit."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from fake_channel import FakeChannel
from folders import main_folder
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import Reply, _do, _fast, _returned, settings
from test_record import _steps, _turns

from agent_cli.settings import Settings
from agent_cli.store import Store

__all__ = ["_fast", "settings"]

KEY = "openai/gpt-4o-mini"
# One USD for each 1000 tokens, in any direction.
PRICE = {"input": 1000.0, "cache_read": 100.0, "cache_write": 1250.0, "output": 1000.0}


def _priced(price: Any = PRICE, key: str = KEY) -> FakeChannel:
    fake = FakeChannel()
    row = {"key": key, "callable": True, "problem": None, "price": price}
    fake.facts["allowed_models"] = [row]
    return fake


def _facts(settings: Settings) -> dict[str, Any]:
    text = (main_folder(settings) / "session.json").read_text()
    return dict(json.loads(text))


def _limit(settings: Settings, usd: float) -> None:
    session = Store(settings.state).session("main")
    session.facts["max_cost_usd"] = usd
    session.save()
    session.close()


def _tool_first(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    if _returned(messages) is None:
        return {"shell": {"command": "true"}}
    return "Hello."


async def test_a_turn_tells_its_tokens_and_its_cost(settings: Settings) -> None:
    fake = _priced()
    await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    end = _steps(_turns(settings)[0])[-1]
    tokens = end["tokens"]
    assert tokens["input"] > 0
    assert tokens["output"] > 0
    usd = (tokens["input"] + tokens["output"]) / 1000
    assert end["cost_usd"] == pytest.approx(usd)
    facts = _facts(settings)
    assert facts["cost_usd"] == pytest.approx(usd)
    assert facts["input_tokens"] == tokens["input"]
    # The next turn has its own numbers, and the session has the sum.
    await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    second = _steps(_turns(settings)[1])[-1]["cost_usd"]
    assert _facts(settings)["cost_usd"] == pytest.approx(usd + second)


async def test_a_model_with_no_price_shows_no_cost(settings: Settings) -> None:
    fake = _priced(None, "other/model")
    await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    end = _steps(_turns(settings)[0])[-1]
    assert end["cost_usd"] is None
    assert end["tokens"]["input"] > 0


async def test_the_limit_stops_the_next_call_also_after_a_restart(
    settings: Settings,
) -> None:
    _limit(settings, 0.001)
    fake = _priced()
    # The first call runs, and it goes past the limit. The second one does not run.
    model = await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert len(model.seen) == 1
    text = fake.posted()[-1]["text"]
    assert "the cost limit of this session (0.001 USD) is reached" in text
    model = await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert model.seen == []
    assert _steps(_turns(settings)[1])[-1]["type"] == "turn_failed"


async def test_an_invocation_counts_too(settings: Settings) -> None:
    fake = _priced()
    await _do(settings, fake, lambda *_: "3", fake.put("invocation", {"text": "Add"}))
    assert _facts(settings)["cost_usd"] > 0


async def test_a_limit_needs_a_price(settings: Settings) -> None:
    """A limit that cannot hold is worse than a clear failure."""
    _limit(settings, 5)
    fake = _priced(None, "other/model")
    model = await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert model.seen == []
    assert "no price is known for other/model" in fake.posted()[-1]["text"]


async def test_an_older_app_gives_no_price(settings: Settings) -> None:
    """Then the price list of Pydantic AI counts."""
    _limit(settings, 5)
    fake = FakeChannel()
    small = replace(settings, model=KEY)
    model = await _do(small, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert len(model.seen) == 2
    assert 0 < _facts(settings)["cost_usd"] < 0.01
