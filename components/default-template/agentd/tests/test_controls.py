"""The model and the effort in the message box (TASK-297.5)."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any

import pytest
from fake_channel import FakeChannel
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
from agent_cli.channel import Item
from agent_cli.controls import EFFORT, MODEL, Controls, declaration, pick
from agent_cli.history import History
from agent_cli.models import NoModelError
from agent_cli.options import TemplateSettings
from agent_cli.settings import Settings
from agent_cli.turns import HISTORY_STAYS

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
    assert [c["label"] for c in model["choices"]] == [
        "Default (gpt-6-luna)",
        "gpt-6.1-terra",
    ]
    assert model["choices"][0]["hint"] == (
        "Default · openai · $0.25 in, $2 out per 1M tokens"
    )
    # A local choice is the present one.
    model = _by_key(declaration(Settings(model=TERRA), facts, []))[MODEL]
    assert [c["value"] for c in model["choices"]] == ["default", LUNA]
    assert model["choices"][0]["label"] == "Default (gpt-6.1-terra)"


def test_the_effort_goes_to_the_highest_cap() -> None:
    def efforts(*caps: str | None) -> list[str]:
        rows = [_row(f"x/{n}", effort_cap=c) for n, c in enumerate(caps)]
        option = _by_key(declaration(Settings(), _facts(*rows), []))[EFFORT]
        return [c["value"] for c in option["choices"]]

    option = _by_key(declaration(Settings(effort="medium"), _facts(_row(LUNA)), []))
    assert option[EFFORT]["choices"][0]["label"] == "Default (medium)"
    option = _by_key(declaration(Settings(), _facts(_row(LUNA)), []))
    assert option[EFFORT]["choices"][0]["label"] == "Default"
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


# -------------------------------------------------------- the choice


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
    settings.metadata.mkdir()
    load = TemplateSettings({"AGENTD_METADATA": str(settings.metadata)})
    upkeep = Controls(fake.channel(), settings, refresh_settings=load)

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
        # The app swaps the set while the agent waits for its next item.
        folder = settings.metadata / ".new"
        folder.mkdir()
        (folder / "template.json").write_text(
            json.dumps({"settings": {"AGENTD_MODEL": TERRA, "AGENTD_EFFORT": "medium"}})
        )
        (settings.metadata / "template.json").symlink_to(".data/template.json")
        link = settings.metadata / ".next"
        link.symlink_to(folder.name)
        link.replace(settings.metadata / ".data")
        await _until(lambda: models() == ["default", LUNA, OPUS])
        options = _by_key(fake.options)
        assert options[MODEL]["choices"][0]["label"] == "Default (gpt-6.1-terra)"
        assert options[EFFORT]["choices"][0]["label"] == "Default (medium)"
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    json.dumps(fake.options)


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
            return ModelHTTPError(
                status, "m", {"error": {"message": "too long and private"}}
            )
        return "Hello."

    item = fake.put("message", {"text": "Hi", "options": choice})
    model = await _do(settings, fake, script, item)
    assert len(model.seen) == 1
    (answer,) = fake.posted()
    assert "Cause: the " in answer["text"]
    assert "PRIVATE" not in answer["text"]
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
