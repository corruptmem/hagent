"""The model and the effort in the message box (TASK-297.5)."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from typing import Any

import pytest
from fake_channel import FakeChannel
from test_agent import _do, _until
from test_agent import settings as settings  # noqa: PLC0414 - the fixture

from agent_cli import controls
from agent_cli.channel import Item
from agent_cli.controls import EFFORT, MODEL, Controls, declaration, pick
from agent_cli.models import NoModelError
from agent_cli.settings import Settings

LUNA, TERRA, OPUS = "openai/gpt-6-luna", "openai/gpt-6.1-terra", "anthropic/claude-x"
PRICE = {"input": 0.25, "cache_read": 0.03, "cache_write": 0.25, "output": 2.0}


def _row(key: str, **fields: Any) -> dict[str, Any]:
    base = {"key": key, "callable": True, "problem": None, "problem_code": None}
    return {**base, "effort_cap": None, "price": PRICE, **fields}


def _facts(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"allowed_models": list(rows), "model_problem": None}


def _by_key(options: Any) -> dict[str, Any]:
    return {o["key"]: o for o in options}


def _message(**options: str) -> Item:
    return FakeItem(options).item


class FakeItem:
    def __init__(self, options: dict[str, str], kind: str = "message") -> None:
        fake = FakeChannel()
        ident = fake.put(kind, {"text": "Hi", "options": options})
        self.item = Item.of(fake.items[ident], fake.channel())


# ------------------------------------------------------- the declaration


def test_only_callable_models_and_the_present_choice_first() -> None:
    spent = {"callable": False, "problem_code": "budget_spent", "problem": "spent"}
    blocked = {"callable": False, "problem_code": "model_not_callable", "problem": "x"}
    facts = _facts(_row(LUNA), _row("x/no", **blocked), _row(TERRA, **spent))
    model = _by_key(declaration(Settings(), facts, []))[MODEL]
    assert model["label"] == "Model"
    assert model["default"] == "default"
    assert [c["value"] for c in model["choices"]] == ["default", TERRA]
    assert [c["label"] for c in model["choices"]] == ["gpt-6-luna", "gpt-6.1-terra"]
    assert model["choices"][0]["hint"] == (
        "Default · openai · $0.25 in, $2 out per 1M tokens"
    )
    # A local choice is the present one.
    model = _by_key(declaration(Settings(model=TERRA), facts, []))[MODEL]
    assert [c["value"] for c in model["choices"]] == ["default", LUNA]
    assert model["choices"][0]["label"] == "gpt-6.1-terra"


def test_a_blocked_default_still_shows_the_other_models() -> None:
    blocked = _row(LUNA, callable=False, problem="no key", problem_code="x")
    model = _by_key(declaration(Settings(), _facts(blocked, _row(TERRA)), []))[MODEL]
    assert [c["value"] for c in model["choices"]] == ["default", TERRA]
    assert model["choices"][0]["hint"].startswith("Default, no call works now")


def test_one_model_needs_no_control() -> None:
    assert set(_by_key(declaration(Settings(), _facts(_row(LUNA)), []))) == {EFFORT}
    assert declaration(Settings(), _facts(), []) == []


def test_the_effort_goes_to_the_highest_cap() -> None:
    def efforts(*caps: str | None) -> list[str]:
        rows = [_row(f"x/{n}", effort_cap=c) for n, c in enumerate(caps)]
        option = _by_key(declaration(Settings(), _facts(*rows), []))[EFFORT]
        return [c["value"] for c in option["choices"]]

    assert efforts(None) == ["default", "minimal", "low", "medium", "high"]
    assert efforts("low", "medium") == ["default", "minimal", "low", "medium"]
    assert efforts("low", None)[-1] == "high"
    assert efforts("minimal") == ["default", "minimal"]


def test_the_declaration_keeps_the_limits_of_the_app() -> None:
    rows = [_row(f"openrouter/{'v' * 60}/{'m' * 50}-{n}") for n in range(100)]
    rows[3]["effort_cap"] = "minimal"
    rows.append(_row("x/" + "y" * 200))
    rows.append(_row("x/a b"))
    for option in declaration(Settings(), _facts(*rows), []):
        assert 2 <= len(option["choices"]) <= 64
        for choice in option["choices"]:
            assert 1 <= len(choice["label"]) <= 40
            assert controls.VALUE.fullmatch(choice["value"])
            assert 1 <= len(choice.get("hint", "x")) <= 80
    capped = _by_key(declaration(Settings(), _facts(*rows), []))[MODEL]["choices"][3]
    assert capped["hint"].endswith("$0.25 in, $2 out per 1M tokens · effort to minimal")


def test_a_model_with_no_price_says_so() -> None:
    old = _row(TERRA)
    del old["price"]
    facts = _facts(_row(LUNA), _row(OPUS, price=None), old)
    hints = [
        c["hint"] for c in _by_key(declaration(Settings(), facts, []))[MODEL]["choices"]
    ]
    assert hints[1:] == ["anthropic · price not known", "openai"]


def test_the_options_of_the_agent_stay() -> None:
    facts = _facts(_row(LUNA), _row(TERRA))
    plan = {"key": "plan_only", "type": "toggle", "label": "Plan", "default": False}
    first = declaration(Settings(), facts, [plan])
    assert [o["key"] for o in first] == [MODEL, EFFORT, "plan_only"]
    assert declaration(Settings(), facts, first) == first
    # An own control of the agent wins.
    own = [{**plan, "key": "model"}]
    assert [o["key"] for o in declaration(Settings(), facts, own)] == [EFFORT, "model"]
    many = [{**plan, "key": f"k{n}"} for n in range(8)]
    assert declaration(Settings(), facts, many) == many


# -------------------------------------------------------- the choice


def test_no_choice_changes_nothing() -> None:
    facts = _facts(_row(LUNA, effort_cap="low"), _row(TERRA))
    for item in (
        _message(),
        _message(**{MODEL: "default", EFFORT: "default"}),
        _message(other="x"),
        # Only a message of the operator has these values.
        FakeItem({MODEL: TERRA}, "event").item,
    ):
        assert pick(Settings(), facts, item) == (LUNA, None)
        assert pick(Settings(effort="high"), facts, item) == (LUNA, "high")


@pytest.mark.parametrize(
    ("own", "model", "effort", "found"),
    [
        ("", TERRA, "default", (TERRA, None)),
        ("high", TERRA, "default", (TERRA, "high")),
        ("", TERRA, "medium", (TERRA, "medium")),
        ("", "default", "medium", (LUNA, "medium")),
        # The app refuses a call above the cap, and one with no effort.
        ("", OPUS, "high", (OPUS, "low")),
        ("high", OPUS, "default", (OPUS, "low")),
        ("", OPUS, "default", (OPUS, "low")),
        ("", OPUS, "minimal", (OPUS, "minimal")),
    ],
)
def test_the_choice_of_a_message(
    own: str, model: str, effort: str, found: tuple[str, str | None]
) -> None:
    facts = _facts(_row(LUNA), _row(TERRA), _row(OPUS, effort_cap="low"))
    # This effort is of the default model only.
    facts["chat_model"] = {"key": LUNA, "reasoning_effort": "minimal"}
    item = _message(**{MODEL: model, EFFORT: effort})
    assert pick(Settings(effort=own), facts, item) == found


def test_a_model_that_is_gone_has_a_clear_cause() -> None:
    blocked = _row(OPUS, callable=False, problem="no key", problem_code="x")
    facts = _facts(_row(LUNA), blocked)
    with pytest.raises(NoModelError, match=r"terra is not allowed any more.*Choose"):
        pick(Settings(), facts, _message(**{MODEL: TERRA}))
    with pytest.raises(NoModelError, match=r"claude-x is not callable now: no key\."):
        pick(Settings(), facts, _message(**{MODEL: OPUS}))
    # A blocked default stops only the default.
    facts = _facts(blocked, _row(TERRA))
    assert pick(Settings(), facts, _message(**{MODEL: TERRA})) == (TERRA, None)


async def test_a_message_uses_the_chosen_model(settings: Settings) -> None:
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA), _row(TERRA))
    first = fake.put("message", {"text": "A", "options": {MODEL: TERRA}})
    second = fake.put("message", {"text": "B", "options": {MODEL: "default"}})
    model = await _do(settings, fake, lambda *_: "Hi.", first, second)
    assert model.keys == [TERRA, LUNA]
    assert [m["text"] for m in fake.posted()] == ["Hi.", "Hi."]


async def test_the_operator_gets_the_cause_and_the_next_message_works(
    settings: Settings,
) -> None:
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA))
    first = fake.put("message", {"text": "A", "options": {MODEL: TERRA}})
    second = fake.put("message", {"text": "B", "options": {}})
    model = await _do(settings, fake, lambda *_: "Hi.", first, second)
    assert model.keys == [LUNA]
    bad, good = [m["text"] for m in fake.posted()]
    assert bad == (
        f"I could not finish this. Cause: the model {TERRA} is not allowed any more."
        " Choose another model in the message box, and send the message again."
    )
    assert good == "Hi."


# ---------------------------------------------------------- the upkeep


async def test_the_controls_follow_the_models(settings: Settings) -> None:
    fake = FakeChannel()
    plan = {"key": "plan_only", "type": "toggle", "label": "Plan", "default": False}
    fake.options = [plan]
    fake.facts |= _facts(_row(LUNA), _row(TERRA))
    upkeep = Controls(fake.channel(), replace(settings, model=""))

    def models() -> list[str]:
        option = _by_key(fake.options).get(MODEL)
        return [c["value"] for c in option["choices"]] if option else []

    def puts() -> int:
        return sum(c.method == "PUT" for c in fake.calls)

    task = asyncio.create_task(upkeep.run())
    try:
        await _until(lambda: models() == ["default", TERRA])
        assert plan in fake.options
        # No change: no write.
        calls = len(fake.calls)
        upkeep.look()
        await _until(lambda: len(fake.calls) >= calls + 2)
        assert puts() == 1
        # The app refuses the options, or is away: the next look tries again.
        fake.refuse["PUT /messages/options"] = (400, "bad_request")
        fake.facts |= _facts(_row(LUNA), _row(TERRA), _row(OPUS))
        upkeep.look()
        await _until(lambda: puts() == 2)
        fake.refuse.clear()
        fake.facts["allowed_models"].append(7)
        upkeep.look()
        await _until(lambda: models() == ["default", TERRA, OPUS])
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    json.dumps(fake.options)


async def test_an_older_app_gets_no_controls(settings: Settings) -> None:
    fake = FakeChannel()
    Controls(fake.channel(), settings)._declare()
    assert [c.path for c in fake.calls] == ["/self"]
