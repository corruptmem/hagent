"""The model and the effort in the message box (TASK-297.5)."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fake_channel import Call, FakeChannel
from folders import main_folder
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from test_agent import _do, _until
from test_agent import settings as settings  # noqa: PLC0414 - the fixture

from agent_cli import controls
from agent_cli.channel import ChannelError, Item
from agent_cli.controls import EFFORT, MODEL, Controls, chosen, declaration, pick
from agent_cli.history import History
from agent_cli.models import NoModelError
from agent_cli.settings import Settings
from agent_cli.turns import HISTORY_STAYS, WORK_STAYS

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
    rows[99]["effort_cap"] = "minimal"
    rows.append(_row("x/" + "y" * 200))
    rows.append(_row("x/a b"))
    for option in declaration(Settings(), _facts(*rows), []):
        assert 2 <= len(option["choices"]) <= 64
        for choice in option["choices"]:
            assert 1 <= len(choice["label"]) <= 40
            assert controls.VALUE.fullmatch(choice["value"])
            assert 1 <= len(choice.get("hint", "x")) <= 80
    choices = _by_key(declaration(Settings(), _facts(*rows), []))[MODEL]["choices"]
    capped = next(c for c in choices if c["value"] == rows[99]["key"])
    assert capped["hint"].endswith("$0.25 in, $2 out per 1M tokens · effort to minimal")


def _values(*rows: dict[str, Any]) -> list[str]:
    option = _by_key(declaration(Settings(), _facts(*rows), []))[MODEL]
    return [c["value"] for c in option["choices"]][1:]


def test_the_most_useful_models_come_first() -> None:
    def row(key: str, released: str | None = None, **more: Any) -> dict[str, Any]:
        return _row(key, **{"named": False, "retired": False, **more}) | {
            "released": released
        }

    old = [row(f"openai/gpt-3-{chr(97 + n)}", "2023-01-01") for n in range(26)]
    old += [row(f"openai/gpt-4-{chr(97 + n)}") for n in range(26)]
    many = [row(f"v/m-{n}x", "2024-01-01") for n in range(20)]
    found = _values(
        row(LUNA, "2026-09-22"),
        # The operator named them, so neither the date nor the end counts.
        row("v/old-2020-01-01", "2020-01-01", named=True),
        row("v/old", "2020-01-01", named=True, retired=True),
        *old,
        *many,
        row("openai/gpt-6.2-sol", "2026-11-17"),
        row("openai/gpt-6.3-astra", "2026-12-11"),
        row("v/retired", "2026-12-30", retired=True),
        row("v/blocked", "2026-12-30", callable=False, problem="no key"),
    )
    assert found[:4] == [
        "v/old-2020-01-01",
        "v/old",
        "openai/gpt-6.3-astra",
        "openai/gpt-6.2-sol",
    ]
    # Then the older ones, and the ones with no date last: the limit cuts them.
    assert set(found[4:24]) == {r["key"] for r in many}
    assert found[24:50] == [r["key"] for r in old[:26]]
    assert len(found) == 63
    assert "v/retired" not in found


def test_a_dated_snapshot_needs_no_choice() -> None:
    found = _values(
        _row(LUNA),
        _row(f"{LUNA}-2026-09-22"),
        _row("openai/gpt-4o"),
        _row("openai/gpt-4o-2024-05-13"),
        _row("anthropic/claude-sonnet-4"),
        _row("anthropic/claude-sonnet-4-20250514"),
        _row("d/v4:free"),
        _row("d/v4-0731:free"),
        # A batch model takes no chat call.
        _row("d/v5:batch"),
        # The model without the date is not in the list, or not callable.
        _row("openai/o1-2024-12-17"),
        _row("d/v3", callable=False),
        _row("d/v3-0324"),
    )
    assert sorted(found) == [
        "anthropic/claude-sonnet-4",
        "d/v3-0324",
        "d/v4:free",
        "openai/gpt-4o",
        "openai/o1-2024-12-17",
    ]


def test_an_older_app_gives_the_order_by_the_version() -> None:
    keys = [LUNA, "openai/gpt-3.5", "openai/gpt-oss-120b", "a/claude-opus-5-5"]
    keys += ["openai/gpt-6.2-sol", "a/claude-opus-4-5", "openai/gpt-6-sol"]
    assert _values(*map(_row, keys)) == [
        "openai/gpt-6.2-sol",
        "openai/gpt-6-sol",
        "a/claude-opus-5-5",
        "a/claude-opus-4-5",
        "openai/gpt-3.5",
        "openai/gpt-oss-120b",
    ]


def test_a_price_with_tiers_shows_the_normal_one_and_its_end() -> None:
    normal = {**PRICE, "input": 0.1, "output": 0.5}
    tiers = [
        {"min_input_tokens": 0, **normal},
        {"min_input_tokens": 272_001, **PRICE},
    ]
    facts = _facts(_row(LUNA, price_tiers=tiers), _row(TERRA, price_tiers=tiers[:1]))
    choices = _by_key(declaration(Settings(), facts, []))[MODEL]["choices"]
    hints = [c["hint"] for c in choices]
    text = "$0.1 in, $0.5 out per 1M tokens"
    assert hints[0].endswith(f"{text}, more above 272k")
    assert hints[1].endswith(text)


def test_a_model_with_no_price_says_so() -> None:
    old = _row(TERRA)
    del old["price"]
    facts = _facts(_row(LUNA), _row(OPUS, price=None), old)
    choices = _by_key(declaration(Settings(), facts, []))[MODEL]["choices"]
    hints = {c["value"]: c["hint"] for c in choices[1:]}
    assert hints == {OPUS: "anthropic · price not known", TERRA: "openai"}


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
        fake.refuse["PUT /messages/options"] = (429, "rate_limited")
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


async def test_the_controls_keep_an_option_that_comes_in_between(
    settings: Settings,
) -> None:
    """The model of the agent can declare an option between the read and the write."""
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA), _row(TERRA))
    channel = fake.channel()
    plan = {"key": "plan_only", "type": "toggle", "label": "Plan", "default": False}
    read = channel.options

    def late() -> Any:
        found = read()
        if plan not in fake.options:
            channel.set_options([*found[0], plan], found[1])
        return found

    channel.options = late  # type: ignore[method-assign]
    Controls(channel, settings)._declare()
    assert [o["key"] for o in fake.options] == [MODEL, EFFORT, "plan_only"]
    # The write with the old version changed nothing.
    assert fake.version == 2


async def test_an_app_with_small_limits_gets_the_effort_only_and_no_repeat(
    settings: Settings,
) -> None:
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA), _row(TERRA))
    channel = fake.channel()
    write = channel.set_options

    def old_app(options: Any, version: int) -> None:
        if MODEL in _by_key(options):
            fake.calls.append(Call("PUT", "refused", None, None))
            raise ChannelError("bad_request", "a value has 1 to 32 characters", 400)
        write(options, version)

    channel.set_options = old_app  # type: ignore[method-assign]
    upkeep = Controls(channel, settings)
    for _ in range(3):
        upkeep._declare()
    assert [o["key"] for o in fake.options] == [EFFORT]
    assert sum(c.method == "PUT" for c in fake.calls) == 2
    # Other models are a new declaration.
    fake.facts["allowed_models"].append(_row(OPUS))
    upkeep._declare()
    assert sum(c.method == "PUT" for c in fake.calls) == 3


@pytest.mark.parametrize("empty", ["", None])
def test_an_empty_choice_is_no_choice(empty: Any) -> None:
    item = _message(**{MODEL: empty, EFFORT: empty})
    # The default model is not in the list.
    settings = Settings(model=OPUS)
    assert not chosen(item)
    facts = _facts(_row(LUNA))
    assert pick(settings, facts, item) == pick(settings, facts, _message())


# ------------------------------------------------- the history of the chat


def _saved(settings: Settings, turns: int = 1, size: int = 1) -> list[Any]:
    old = [
        message
        for n in range(turns)
        for message in (
            ModelRequest(parts=[UserPromptPart(f"Old question {n} " + "x" * size)]),
            ModelResponse(
                parts=[
                    ThinkingPart("", signature="s", provider_name="openai"),
                    TextPart(f"Old answer {n}"),
                ],
                provider_name="openai",
            ),
        )
    ]
    History(main_folder(settings)).save(old)
    return History(main_folder(settings)).load()


@pytest.mark.parametrize("choice", [{MODEL: TERRA}, {EFFORT: "minimal"}])
@pytest.mark.parametrize("status", [400, 413, 422])
async def test_a_choice_that_the_provider_refuses_keeps_the_whole_history(
    settings: Settings, choice: dict[str, str], status: int
) -> None:
    old = _saved(settings)
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA), _row(TERRA))

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Any:
        # The other model takes only a call with no history.
        if len(messages) > 1 and "Next" not in str(messages[-1]):
            return ModelHTTPError(status, "m", {"error": {"message": "too long"}})
        return "Hello."

    item = fake.put("message", {"text": "Hi", "options": choice})
    model = await _do(settings, fake, script, item)
    assert len(model.seen) == 1
    (answer,) = fake.posted()
    assert "too long" in answer["text"]
    assert HISTORY_STAYS in answer["text"]
    assert "lost" not in answer["text"]
    history = History(main_folder(settings))
    assert history.load()[: len(old)] == old
    assert not history.lost
    # The default model then has the whole chat.
    item = fake.put("message", {"text": "Next", "options": {}})
    model = await _do(settings, fake, script, item)
    assert "Old question 0" in str(model.seen[0])
    assert fake.posted()[-1]["text"] == "Hello."


@pytest.mark.parametrize("choice", [{MODEL: TERRA}, {EFFORT: "minimal"}])
async def test_a_refusal_after_some_work_says_that_the_work_stays(
    settings: Settings, tmp_path: Path, choice: dict[str, str]
) -> None:
    """A new try of the whole message can do the same work twice."""
    old = _saved(settings)
    fake = FakeChannel()
    fake.facts |= _facts(_row(LUNA), _row(TERRA))
    target = tmp_path / "work"
    calls = 0

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"shell": {"command": f"# Work\necho done >> {target}"}}
        return ModelHTTPError(400, "m", {"error": {"message": "too long"}})

    item = fake.put("message", {"text": "Hi", "options": choice})
    await _do(settings, fake, script, item)
    assert target.read_text() == "done\n"
    text = fake.posted()[-1]["text"]
    assert "too long" in text
    assert WORK_STAYS in text
    assert HISTORY_STAYS not in text
    assert History(main_folder(settings)).load()[: len(old)] == old


async def test_a_small_model_for_one_message_cuts_no_history(
    settings: Settings,
) -> None:
    """The compaction of a model with a small window must not cut the saved chat."""
    old = _saved(settings, turns=12, size=8000)
    fake = FakeChannel()
    fake.facts |= _facts(
        _row(LUNA, context_window=400_000), _row(TERRA, context_window=8000)
    )
    item = fake.put("message", {"text": "Hi", "options": {MODEL: TERRA}})
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    assert model.keys == [TERRA]
    assert History(main_folder(settings)).load()[: len(old)] == old
    # As the default, the small model gets a chat that fits.
    fake.facts |= _facts(_row(TERRA, context_window=8000))
    item = fake.put("message", {"text": "More"})
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    assert "Old question 0" not in str(model.seen[0])
