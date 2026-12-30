"""The tokens and the cost of a turn and of a session, and the cost limit."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fake_channel import FakeChannel
from fake_provider import Provider
from folders import main_folder, main_turns
from pydantic_ai import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    FakeModel,
    Reply,
    _do,
    _fast,
    _no_space,
    _returned,
    _running,
    _until,
    settings,
)
from test_models import _models
from test_record import _steps, _turns

from agent_cli.channel import Item
from agent_cli.settings import Settings
from agent_cli.spending import set_limit
from agent_cli.store import Store, StoreError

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


# ------------------------------------------------------------ a limit that holds


async def test_a_dead_call_stops_the_next_one(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process died while a call ran, so nobody knows what it cost."""
    _limit(settings, 50)
    fake = _priced()
    seen: list[dict[str, Any]] = []

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        seen.append(_facts(settings))
        return "Hello."

    await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    # Before the call, the disk knows about the limit and about the call.
    (bound,) = seen[0]["pending"].values()
    assert seen[0]["max_cost_usd"] == 50
    assert bound > _facts(settings)["cost_usd"]
    assert _facts(settings)["pending"] == {}

    path = main_folder(settings) / "session.json"
    path.write_text(json.dumps(seen[0]))
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert model.seen == []
    assert "the cost of 1 model call is not known" in fake.posted()[-1]["text"]

    # The same limit is no decision, but a higher one is.
    for limit, calls in ((50.0, 0), (99.0, 1)):
        session = Store(settings.state).session("main")
        set_limit(session, limit)
        session.close()
        model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
        assert len(model.seen) == calls
    assert _facts(settings)["cost_usd"] > bound


async def test_a_full_disk_stops_a_call_with_a_limit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _priced()
    with monkeypatch.context() as patch:
        _no_space(patch)
        model = await _do(
            settings, fake, _tool_first, fake.put("message", {"text": "Hi"})
        )
        assert len(model.seen) == 2
    _limit(settings, 50)
    _no_space(monkeypatch)
    model = await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert model.seen == []
    assert "cannot write the cost" in fake.posted()[-1]["text"]
    session = Store(settings.state).session("main")
    with pytest.raises(StoreError, match="cannot save the cost limit"):
        set_limit(session, 5)


@pytest.mark.parametrize(("status", "free"), [(400, True), (429, True), (502, False)])
async def test_a_refused_call_costs_nothing_and_a_cut_one_its_bound(
    settings: Settings, status: int, free: bool
) -> None:
    _limit(settings, 500)
    fake = _priced()

    refusal = ModelHTTPError(status, "m", None)
    async with _running(settings, fake, FakeModel(lambda *_: refusal)):
        fake.put("message", {"text": "Hi"})
        await _until((main_folder(settings) / "session.json").exists)
        await _until(lambda: "pending" in _facts(settings))
        await _until(lambda: _facts(settings)["pending"] == {})
    cost = _facts(settings).get("cost_usd", 0)
    assert (cost == 0) is free


async def test_the_charge_of_the_relay_counts_before_the_price(
    settings: Settings,
) -> None:
    key = "openrouter/vendor/model"
    provider, fake = Provider(cost=0.25), _priced(key=key)
    own = replace(settings, model=key)
    async with _models(own, provider) as make:
        item = fake.put("message", {"text": "Hi"})
        await main_turns(own, fake.channel(), make).chat(_read(fake, item), reply=True)
    assert _facts(own)["cost_usd"] == 0.25 * len(provider.seen)


# ------------------------------------------------------- one limit for each turn


async def test_a_repair_of_a_result_counts_as_a_request(settings: Settings) -> None:
    fake = FakeChannel()
    small = replace(settings, max_requests=2)
    model = FakeModel(lambda *_: "no number")
    data = {"text": "Add", "result_schema": {"type": "integer"}}
    item = fake.put("invocation", data, deadline=_in(60))
    turns = main_turns(small, fake.channel(), model.make)
    with pytest.raises(UsageLimitExceeded, match="request_limit of 2"):
        await turns.invocation(_read(fake, item))
    assert len(model.seen) == 2
    end = _steps(_turns(settings)[0])[-1]
    assert (end["type"], end["destination"]) == ("turn_failed", "caller")


@pytest.mark.parametrize(("own", "caller"), [(1, 60), (60, 1), (None, 1)])
async def test_the_earlier_deadline_of_an_invocation_counts(
    settings: Settings, own: int | None, caller: int
) -> None:
    fake = FakeChannel()
    limited = replace(settings, invocation_seconds=own)
    model = FakeModel(lambda *_: {"shell": {"command": "sleep 30"}})
    item = fake.put("invocation", {"text": "Wait"}, deadline=_in(caller))
    turns = main_turns(limited, fake.channel(), model.make)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await turns.invocation(_read(fake, item))
    assert time.monotonic() - start < 15


async def test_the_repairs_share_one_deadline(settings: Settings) -> None:
    """Each run of a repair started its time again."""
    fake = FakeChannel()

    class Slow(FakeModel):
        def call(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            time.sleep(0.45)
            return super().call(messages, info)

    model = Slow(lambda *_: "no number")
    limited = replace(settings, invocation_seconds=1)
    data = {"text": "Add", "result_schema": {"type": "integer"}}
    item = fake.put("invocation", data, deadline=_in(60))
    with pytest.raises(TimeoutError):
        await main_turns(limited, fake.channel(), model.make).invocation(
            _read(fake, item)
        )
    assert len(model.seen) < 4


async def test_the_quick_check_of_a_room_counts_too(settings: Settings) -> None:
    fake = _priced()
    small_model = "openai/gpt-5-nano"
    row = {"key": small_model, "callable": True, "problem": None}
    fake.facts["allowed_models"].append({**row, "price": PRICE})
    fake.members = [{"kind": "agent", "id": fake.facts["agent_id"], "name": "Me"}]
    for text in ("Old", "The heating is off."):
        fake.write("room-1", {"kind": "person", "id": "p", "name": "Ada"}, text)
    item = fake.news(2, 2)
    small = replace(settings, max_requests=1, small_model=small_model)
    model = FakeModel(lambda *_: "yes")
    turns = main_turns(small, fake.channel(), model.make)
    with pytest.raises(UsageLimitExceeded):
        await turns.chat(_read(fake, item), reply=False)
    assert len(model.seen) == 1
    end = _steps(_turns(settings)[0])[-1]
    assert end["cost_usd"] > 0


def _in(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def _read(fake: FakeChannel, item: str) -> Item:
    (found,) = [i for i in fake.channel().read() if i.id == item]
    return found
