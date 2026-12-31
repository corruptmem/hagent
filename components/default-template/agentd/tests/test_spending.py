"""The tokens and the cost of a turn and of a session, and the cost limit."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from fake_provider import Provider
from folders import main_folder, main_turns
from pydantic_ai import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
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
from agent_cli.meter import Used
from agent_cli.settings import Settings
from agent_cli.spending import (
    MOST_OUTPUT,
    UNKNOWN,
    CostLimitError,
    MeteredModel,
    Price,
    Spending,
    price_of,
    set_limit,
)
from agent_cli.store import Session, Store, StoreError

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


async def _call(
    settings: Settings, reply: ModelResponse, price: Any, text: str = "Hi"
) -> dict[str, Any]:
    """One call of a model that gives ``reply``. Return the facts of the session."""
    session = Session(main_folder(settings))
    model = FunctionModel(lambda *_: reply)
    key = "openrouter/vendor/model"
    meter = MeteredModel(model, key, price, Spending(session), Used(), max_requests=5)
    ask: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart(text)])]
    await meter.request(ask, None, ModelRequestParameters())
    return _facts(settings)


CHEAP = Price(*PRICE.values())


async def test_two_calls_at_the_same_time_hold_the_limit(settings: Settings) -> None:
    """The check and the note of the call are one step. The second call waits for the
    cost of the first one."""
    _limit(settings, 0.001)
    spending = Spending(Session(main_folder(settings)))
    running, most = 0, 0

    async def answer(*_: object) -> ModelResponse:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1
        return ModelResponse(parts=[TextPart("Hello.")])

    calls = [
        MeteredModel(
            FunctionModel(answer), KEY, CHEAP, spending, Used(), max_requests=5
        ).request(
            [ModelRequest(parts=[UserPromptPart("Hi")])], None, ModelRequestParameters()
        )
        for _ in range(3)
    ]
    done = await asyncio.gather(*calls, return_exceptions=True)
    assert most == 1
    assert [type(d) for d in done] == [ModelResponse, CostLimitError, CostLimitError]
    assert _facts(settings)["pending"] == {}


@pytest.mark.parametrize("place", ["save", "count", "last save"])
async def test_each_way_out_of_a_call_frees_its_room(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """The next call waited for ever."""
    _limit(settings, 0.001)
    session = Session(main_folder(settings))
    spending, save, saves = Spending(session), Session.save, 0

    def fails(*_: object) -> bool:
        nonlocal saves
        saves += 1
        if saves == (2 if place == "last save" else 1):
            msg = "broken"
            raise RuntimeError(msg)
        return save(session)

    if place == "count":
        monkeypatch.setattr(MeteredModel, "_count", fails)
    else:
        monkeypatch.setattr(Session, "save", fails)
    answer = FunctionModel(lambda *_: ModelResponse(parts=[TextPart("Hello.")]))
    meter = MeteredModel(answer, KEY, CHEAP, spending, Used(), max_requests=5)
    ask: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Hi")])]
    calls = [meter.request(ask, None, ModelRequestParameters()) for _ in range(2)]
    async with asyncio.timeout(60):
        first, _ = await asyncio.gather(*calls, return_exceptions=True)
    assert isinstance(first, RuntimeError)
    assert session.facts["pending"] == {}


async def test_a_call_that_stops_before_its_start_leaves_nothing_on_the_disk(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start refused each call, because the cost of this one was unknown."""
    _limit(settings, 50)
    session = Session(main_folder(settings))
    save, wrote = Session.save, threading.Event()

    def slow(self: Session) -> bool:
        done = save(self)
        wrote.set()
        time.sleep(0.1)
        return done

    monkeypatch.setattr(Session, "save", slow)
    model = FakeModel(lambda *_: "Hello.")
    meter = MeteredModel(
        model.make(KEY), KEY, CHEAP, Spending(session), Used(), max_requests=5
    )
    ask: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Hi")])]
    task = asyncio.create_task(meter.request(ask, None, ModelRequestParameters()))
    await _until(wrote.is_set)
    assert _facts(settings)["pending"]
    # The second cancel comes before a thread can take the last save.
    pool = concurrent.futures.ThreadPoolExecutor(1)
    asyncio.get_running_loop().set_default_executor(pool)
    pool.submit(time.sleep, 0.3)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.seen == []
    assert _facts(settings)["pending"] == {}


@pytest.mark.parametrize("key", ["anthropic/claude-sonnet-4-5", KEY])
async def test_a_price_that_the_app_does_not_know_holds_no_limit(
    settings: Settings, key: str
) -> None:
    """The price list of Pydantic AI knows these models. The app says ``null``."""
    _limit(settings, 5)
    fake = _priced(None, key)
    small = replace(settings, model=key)
    model = await _do(small, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert model.seen == []
    assert f"no price is known for {key}" in fake.posted()[-1]["text"]


def test_only_an_app_without_the_field_gives_no_price() -> None:
    rows: list[dict[str, Any]] = [{"key": KEY}, {"key": "a/b"}]
    facts = {"allowed_models": rows}
    assert price_of(facts, KEY) is None
    assert price_of({}, KEY) is None
    rows[1]["price"] = None
    assert price_of(facts, KEY) == price_of(facts, "a/b") == UNKNOWN
    rows[0]["price"] = {"input": 1}
    assert price_of(facts, KEY) == UNKNOWN


TIERED = json.loads(
    Path(__file__)
    .parents[3]
    .joinpath("hagentd/tests/fixtures/tiered_price.json")
    .read_text()
)


async def test_the_sum_is_the_one_of_the_app_below_and_above_a_tier(
    settings: Settings,
) -> None:
    """The app tests the same file (``test_a_row_has_the_tiers_of_a_price``)."""
    row = {k: TIERED[k] for k in ("key", "price", "price_tiers")}
    price = price_of({"allowed_models": [row]}, TIERED["key"])
    assert isinstance(price, Price)
    total = 0.0
    for call in TIERED["calls"]:
        usage = RequestUsage(**{k: n for k, n in call.items() if k != "usd"})
        reply = ModelResponse(parts=[TextPart("Hi")], usage=usage)
        total += call["usd"]
        facts = await _call(settings, reply, price)
        assert facts["cost_usd"] == pytest.approx(total)


async def test_a_limit_stops_at_the_real_cost_and_reserves_the_highest(
    settings: Settings,
) -> None:
    normal = dict.fromkeys(PRICE, 1000.0)
    high = dict.fromkeys(PRICE, 2000.0)
    tiers = [
        {"min_input_tokens": 0, **normal},
        {"min_input_tokens": 1_000_000, **high},
    ]
    row = {"key": KEY, "price": high, "price_tiers": tiers}
    price = price_of({"allowed_models": [row]}, KEY)
    assert isinstance(price, Price)
    _limit(settings, 150)
    # 100 USD: with the highest price it would be 200, and the next call would not run.
    usage = RequestUsage(input_tokens=99_000, output_tokens=1000)
    whole = ModelResponse(parts=[TextPart("Hi")], usage=usage)
    assert (await _call(settings, whole, price))["cost_usd"] == pytest.approx(100)
    assert (await _call(settings, whole, price))["cost_usd"] == pytest.approx(200)
    with pytest.raises(CostLimitError):
        await _call(settings, whole, price)
    # A call with no number for its input counts with the most, so with the highest.
    _limit(settings, 1e9)
    text = "word " * 1000
    lost = ModelResponse(parts=[TextPart("Hi")], usage=RequestUsage(output_tokens=1))
    cost = (await _call(settings, lost, price, text))["cost_usd"] - 200
    assert cost > 2000 * MOST_OUTPUT / 1e6


@pytest.mark.parametrize("tiers", [None, [], "x", [{"input": 1}], [3]])
def test_without_good_tiers_the_highest_price_counts(tiers: Any) -> None:
    """An older app does not send them."""
    row = {"key": KEY, "price": PRICE, "price_tiers": tiers}
    assert price_of({"allowed_models": [row]}, KEY) == CHEAP


def test_a_long_cache_entry_costs_more_in_each_tier() -> None:
    row = {k: TIERED[k] for k in ("price", "price_tiers")}
    key = "anthropic/claude-x"
    price = price_of({"allowed_models": [{"key": key, **row}]}, key, "1h")
    assert isinstance(price, Price)
    for size, usd in ((1000, 0.002), (200_000, 0.8)):
        usage = RequestUsage(input_tokens=size, cache_write_tokens=size)
        assert price.cost(usage) == pytest.approx(usd)


def test_the_price_list_has_the_price_of_a_long_cache_entry(
    settings: Settings,
) -> None:
    key = "anthropic/claude-sonnet-4-5"
    spending = Spending(Session(main_folder(settings)))
    costs = [
        MeteredModel(
            FunctionModel(lambda *_: ModelResponse(parts=[])),
            key,
            None,
            spending,
            Used(),
            max_requests=1,
            hour=hour,
        )._cost(RequestUsage(input_tokens=1000, cache_write_tokens=1000))
        for hour in (False, True)
    ]
    # 1.25 and 2 times the price of the input.
    assert costs[0] is not None
    assert costs[1] == pytest.approx(costs[0] * 2 / 1.25)


async def test_a_reply_without_its_input_counts_with_the_most(
    settings: Settings,
) -> None:
    text = "word " * 12_000
    reply = ModelResponse(parts=[TextPart("Hi")], usage=RequestUsage(output_tokens=1))
    guess = (await _call(settings, reply, CHEAP, text))["cost_usd"]
    # 15,000 tokens of input, and not only the one token of the output.
    assert guess == pytest.approx(15, rel=0.05)
    _limit(settings, 500)
    most = (await _call(settings, reply, CHEAP, text))["cost_usd"]
    assert most > 2 * guess


@pytest.mark.parametrize(("price", "usd"), [(1000.0, 50.5), (0.0, 0.0)])
async def test_a_charge_of_nothing_counts_the_tokens(
    settings: Settings, price: float, usd: float
) -> None:
    reply = ModelResponse(
        parts=[TextPart("Hi")],
        usage=RequestUsage(input_tokens=50_000, output_tokens=500),
        provider_details={"cost": 0},
    )
    _limit(settings, 500)
    facts = await _call(settings, reply, Price(price, price, price, price))
    assert facts["cost_usd"] == pytest.approx(usd)


async def test_a_first_limit_counts_the_stopped_calls_before_it(
    settings: Settings,
) -> None:
    fake = _priced()

    async def stops(*_: object) -> ModelResponse:
        raise asyncio.CancelledError

    session = Session(main_folder(settings))
    meter = MeteredModel(
        FunctionModel(stops), KEY, CHEAP, Spending(session), Used(), max_requests=5
    )
    ask: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Hi")])]
    with pytest.raises(asyncio.CancelledError):
        await meter.request(ask, None, ModelRequestParameters())
    facts = _facts(settings)
    assert facts["cost_usd"] == 0
    unsure = facts["unsure_usd"]
    assert unsure > 30
    # A process that died in a call left the same question.
    session = Store(settings.state).session("main")
    session.facts["pending"] = {"a": 7.0}
    session.save()
    assert Spending(session).cost_usd == 0
    set_limit(session, unsure + 1)
    session.close()
    assert _facts(settings)["cost_usd"] == pytest.approx(unsure + 7)
    model = await _do(settings, fake, _tool_first, fake.put("message", {"text": "Hi"}))
    assert model.seen == []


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


@pytest.mark.parametrize(("own", "caller"), [(1, 600), (600, 1), (None, 1)])
async def test_the_earlier_deadline_of_an_invocation_counts(
    settings: Settings, own: int | None, caller: int
) -> None:
    fake = FakeChannel()
    limited = replace(settings, invocation_seconds=own)
    model = FakeModel(lambda *_: {"shell": {"command": "sleep 600"}})
    item = fake.put("invocation", {"text": "Wait"}, deadline=_in(caller))
    turns = main_turns(limited, fake.channel(), model.make)
    task = asyncio.create_task(turns.invocation(_read(fake, item)))
    # Only a guard: with the later deadline, the turn takes 600 s.
    done, _ = await asyncio.wait({task}, timeout=60)
    task.cancel()
    assert done
    with pytest.raises(TimeoutError):
        task.result()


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
