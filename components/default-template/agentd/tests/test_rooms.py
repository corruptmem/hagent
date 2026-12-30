"""The agent follows its rooms: the news, the quick check and the reactions."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_channel import ME, PEER, FakeChannel
from fake_provider import CHAT, MESSAGES, RESPONSES, Provider
from folders import main_folder, main_turns
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    ANN,
    BOILER,
    SILENT,
    FakeModel,
    Reply,
    Script,
    _do,
    _fast,  # noqa: F401 - a fixture for each test
    _frame,
    _own,
    _prompts,
    _returned,
    _rounds,  # noqa: F401
    _running,
    _until,
    settings,  # noqa: F401
)
from test_models import _models
from test_prompt_cache import Chat, _prompt

from agent_cli import check
from agent_cli.channel import Item
from agent_cli.history import HOLD_SECONDS, History, RoomReads
from agent_cli.models import BlockedError, small_model
from agent_cli.prompts import room_post
from agent_cli.settings import Settings

LUNA = "openai/gpt-6-luna"
MINE = {"kind": "agent", "id": ME, "name": "Me"}
HEARS = {"can_hear": True, "hears": "all"}
MEMBERS = [
    {"agent_id": ME, "name": "Me", **HEARS},
    {"agent_id": PEER, "name": "Boiler", **HEARS},
]


def _fake(**facts: Any) -> FakeChannel:
    fake = FakeChannel(members=[dict(m) for m in MEMBERS])
    fake.facts |= {"models": ["openai/gpt-4o-mini", LUNA], "name": "Me"} | facts
    return fake


def _is_check(info: AgentInfo) -> bool:
    return not info.function_tools and not info.output_tools


def _script(answer: Reply, main: Script) -> Script:
    """``answer`` is the one of the quick check."""

    def script(messages: list[ModelMessage], info: AgentInfo) -> Reply:
        return answer if _is_check(info) else main(messages, info)

    return script


def _main_calls(model: FakeModel) -> list[list[ModelMessage]]:
    return [m for m, i in zip(model.seen, model.info, strict=True) if not _is_check(i)]


def _acts(fake: FakeChannel, act: Callable[[], object]) -> Script:
    """A main model that runs a command in the room, and then ends. ``act`` takes
    the place of hagent-cli."""

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": "# Write in the room\ntrue"}}
        act()
        return SILENT

    del fake
    return script


# ------------------------------------------------------------------- hearing


async def test_the_agent_says_that_it_hears(settings: Settings) -> None:  # noqa: F811
    """At the start, and after the channel was away."""
    fake = _fake()
    async with _running(settings, fake, FakeModel(lambda *_: SILENT)):
        await _until(lambda: fake.hears == [True])
        fake.down = 1
        await _until(lambda: fake.hears == [True, True])
        item = fake.put("trigger", {"text": "Hi"})
        await _until(lambda: fake.state(item) == "acked")
    assert fake.hears == [True, True]


async def test_a_failure_of_the_new_route_never_stops_the_inbox(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    fake.refuse["PUT /rooms/hearing"] = (503, "unavailable")
    item = fake.put("trigger", {"text": "Hi"})
    async with _running(settings, fake, FakeModel(lambda *_: SILENT)):
        await _until(lambda: fake.state(item) == "acked")
        fake.refuse.clear()
        await _until(lambda: fake.hears == [True])


# --------------------------------------------------------------- quick check


async def test_a_no_leaves_no_trace(settings: Settings) -> None:  # noqa: F811
    fake = _fake()
    first = fake.put("message", {"text": "Hi"})
    await _do(settings, fake, lambda *_: "Hello.", first)
    path = main_folder(settings) / "context.json"
    before = path.read_bytes()
    fake.write("room-1", ANN, "Good morning!")
    item = fake.news(1, 1)
    model = await _do(settings, fake, _script("No.", lambda *_: "never"), item)
    assert model.keys == [LUNA]
    assert _main_calls(model) == []
    assert path.read_bytes() == before
    assert _own(fake) == []
    assert len(fake.posted()) == 1
    # The check has the job and the new messages, and no history of the chat.
    (text,) = _prompts(model.seen[0])
    assert "Be brief." in text
    (shown,) = _frame(text)["messages"]
    assert (shown["text"], shown["new"]) == ("Good morning!", True)
    # The messages are read now, also for a second item.
    model = await _do(
        settings, fake, _script("yes", lambda *_: "never"), fake.news(1, 1)
    )
    assert model.seen == []


@pytest.mark.parametrize(
    "answer", ["yes", "Yes, it fits.", "", "maybe", "no or yes", RuntimeError("down")]
)
async def test_each_other_answer_wakes_the_agent(
    settings: Settings,  # noqa: F811
    answer: Reply,
) -> None:
    fake = _fake()
    fake.write("room-1", ANN, "Who knows the boiler?")
    item = fake.news(1, 1)
    model = await _do(settings, fake, _script(answer, lambda *_: SILENT), item)
    assert len(_main_calls(model)) == 1
    assert _own(fake) == []
    assert fake.posted() == []


async def test_a_slow_check_wakes_the_agent(
    settings: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(check, "CHECK_SECONDS", 0)
    fake = _fake()
    fake.write("room-1", ANN, "Who knows the boiler?")
    model = await _do(settings, fake, _script("no", lambda *_: SILENT), fake.news(1, 1))
    assert len(_main_calls(model)) == 1


@pytest.mark.parametrize("small", ["off", ""])
async def test_no_small_model_wakes_the_agent(
    settings: Settings,  # noqa: F811
    small: str,
) -> None:
    fake = _fake(models=["openai/gpt-4o-mini"])
    fake.write("room-1", ANN, "Hello all.")
    chosen = replace(settings, small_model=small)
    model = await _do(chosen, fake, lambda *_: SILENT, fake.news(1, 1))
    assert len(model.seen) == len(_main_calls(model)) == 1


@pytest.mark.usefixtures("_rounds")
async def test_a_spent_budget_parks_the_news(settings: Settings) -> None:  # noqa: F811
    """A blocked check is no yes. The items of one room become one."""
    budget = {"daily_usd": 0.5, "day_ends": "2026-12-27", "spent": True}
    fake = _fake(budget=budget)
    refusal = {"error": {"message": "daily budget of 0.50 USD is spent"}}
    spent = True

    def script(_messages: list[ModelMessage], info: AgentInfo) -> Reply:
        if spent:
            return ModelHTTPError(402, "m", refusal)
        return "yes" if _is_check(info) else SILENT

    model = FakeModel(script)
    fake.write("room-1", ANN, "One")
    first = fake.news(1, 1)
    async with _running(settings, fake, model):
        await _until(lambda: len(model.seen) == 1)
        assert _is_check(model.info[0])
        fake.write("room-1", ANN, "Two")
        second = fake.news(2, 2)
        await _until(lambda: fake.state(first) == "acked")
        assert fake.state(second) == "leased"
        assert len(model.seen) == 1
        spent = False
        fake.facts["budget"] = {**budget, "spent": False}
        await _until(lambda: fake.state(second) == "acked")
    (call,) = _main_calls(model)
    shown = _frame(_prompts(call)[-1])["messages"]
    assert [(m["text"], m["new"]) for m in shown] == [("One", True), ("Two", True)]


async def test_a_refused_small_model_does_not_stop_the_agent(
    settings: Settings,  # noqa: F811
) -> None:
    """The fault is in this model only, so the chat model reads the news."""
    fake = _fake()
    fake.write("room-1", ANN, "Hello all.")
    refused = ModelHTTPError(404, "m", {"error": {"message": "no such model"}})
    model = await _do(
        settings, fake, _script(refused, lambda *_: SILENT), fake.news(1, 1)
    )
    assert len(_main_calls(model)) == 1


async def test_a_refused_key_blocks_the_check(settings: Settings) -> None:  # noqa: F811
    fake = _fake()
    fake.write("room-1", ANN, "Hello all.")
    fake.news(1, 1)
    channel = fake.channel()
    (item,) = channel.read()
    model = FakeModel(lambda *_: ModelHTTPError(401, "m", None))
    with pytest.raises(BlockedError) as caught:
        await main_turns(settings, channel, model.make).chat(item, reply=False)
    assert caught.value.refused
    assert len(model.seen) == 1


@pytest.mark.parametrize(
    ("chat", "offered", "expected"),
    [
        ("openai/gpt-6-sol", ["openai/gpt-5.6-luna", LUNA, "openai/gpt-6-sol"], LUNA),
        ("openai/gpt-7", ["openai/gpt-6-luna", "openai/gpt-6.10-luna"], None),
        (
            "anthropic/claude-opus-5-5",
            [LUNA, "anthropic/claude-haiku-4-5", "anthropic/claude-haiku-5-5"],
            "anthropic/claude-haiku-5-5",
        ),
        (
            "openrouter/deepseek/deepseek-v4",
            [LUNA, "openrouter/anthropic/claude-haiku-5.5"],
            "openrouter/anthropic/claude-haiku-5.5",
        ),
        ("openai/gpt-6-sol", ["anthropic/claude-haiku-5-5", "openai/x-luna"], None),
        ("openai/gpt-6-sol", None, None),
    ],
)
def test_the_small_model_has_the_provider_of_the_chat_model(
    chat: str, offered: Any, expected: str | None
) -> None:
    facts = {"chat_model": {"key": chat, "problem": None}, "models": offered}
    if chat == "openai/gpt-7":
        expected = "openai/gpt-6.10-luna"  # The version is a number, not a text.
    assert small_model(Settings(), facts) == expected
    assert small_model(Settings(small_model="a/b"), facts) == "a/b"
    assert small_model(Settings(small_model="off"), facts) is None


def _no(path: str) -> httpx2.Response:
    """The answer "no" in the form of the API ``path``."""
    usage: dict[str, Any] = {"input_tokens": 9, "output_tokens": 1, "total_tokens": 10}
    if path == CHAT:
        message = {"role": "assistant", "content": "no"}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        base: dict[str, Any] = {
            "id": "c",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
        }
        return httpx2.Response(200, json={**base, "choices": [choice]})
    base = {"id": "m", "model": "m", "role": "assistant", "usage": usage}
    if path == MESSAGES:
        content = [{"type": "text", "text": "no"}]
        extra: dict[str, Any] = {
            "type": "message",
            "stop_reason": "end_turn",
            "content": content,
        }
        return httpx2.Response(200, json=base | extra)
    text = {"type": "output_text", "text": "no", "annotations": []}
    said = {"id": "msg_1", "type": "message", "role": "assistant"}
    output = [{**said, "status": "completed", "content": [text]}]
    details = {
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }
    extra = {"object": "response", "created_at": 1, "status": "completed"}
    extra |= {"output": output, "usage": usage | details, "tools": []}
    extra |= {"parallel_tool_calls": True, "tool_choice": "auto"}
    return httpx2.Response(200, json=base | extra)


@pytest.mark.parametrize(
    ("key", "path"),
    [
        ("openai/gpt-6-luna", RESPONSES),
        ("openrouter/openai/gpt-6-luna", CHAT),
        ("anthropic/claude-haiku-5-5", MESSAGES),
    ],
)
async def test_a_check_does_not_break_the_prompt_cache(
    settings: Settings,  # noqa: F811
    key: str,
    path: str,
) -> None:
    """The next call of the chat model starts with the whole call before it."""
    chat = Chat(settings, "openai/gpt-5.6-sol")
    await chat.turn()
    fake = chat.fake
    fake.write("room-1", ANN, "Good morning!")
    fake.news(1, 1)
    channel = fake.channel()
    (item,) = channel.read()
    seen: list[dict[str, Any]] = []
    own = chat.provider.handle

    def handle(request: Any) -> Any:
        body = json.loads(request.content)
        if body.get("tools"):
            return own(request)
        assert request.url.path == path
        seen.append(body)
        return _no(path)

    chosen = replace(settings, small_model=key)
    provider = Provider()
    provider.handle = handle  # type: ignore[method-assign]
    async with _models(chosen, provider) as make:
        await main_turns(chosen, channel, make).chat(item, reply=False)
    (body,) = seen
    assert "cache_control" not in json.dumps(body)
    assert "Starter text" not in json.dumps(body)
    await chat.turn()
    older, newer = (_prompt(b) for b in chat.provider.bodies(RESPONSES)[1:3])
    assert newer[: len(older)] == older


@pytest.mark.parametrize(("cap", "effort"), [(None, None), ("low", {"effort": "low"})])
async def test_only_a_cap_adds_an_effort_to_a_check(
    settings: Settings,  # noqa: F811
    cap: str | None,
    effort: dict[str, str] | None,
) -> None:
    """TASK-247: with no cap, a check with Claude Opus 4.5 has a budget only."""
    key = "anthropic/claude-opus-4-5"
    row = {"key": key, "callable": True, "problem": None, "effort_cap": cap}
    seen: list[dict[str, Any]] = []

    def handle(request: Any) -> Any:
        seen.append(json.loads(request.content))
        return _no(MESSAGES)

    fake = _fake(allowed_models=[row])
    fake.write("room-1", ANN, "Good morning!")
    fake.news(1, 1)
    channel = fake.channel()
    (item,) = channel.read()
    chosen = replace(settings, small_model=key)
    provider = Provider()
    provider.handle = handle  # type: ignore[method-assign]
    async with _models(chosen, provider) as make:
        await main_turns(chosen, channel, make).chat(item, reply=False)
    (body,) = seen
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert body.get("output_config") == effort


# --------------------------------------------------------------- the cursor


async def test_waiting_news_become_one_turn(settings: Settings) -> None:  # noqa: F811
    """The worker leases ahead. The first item shows all up to the newest message."""
    fake = _fake()
    for number in range(1, 4):
        fake.write("room-1", ANN, f"Message {number}")
    items = [fake.news(1, 1), fake.news(2, 2), fake.news(3, 3)]
    model = await _do(settings, fake, _script("yes", lambda *_: SILENT), *items)
    (call,) = _main_calls(model)
    assert len(model.seen) == 2
    assert len(_frame(_prompts(call)[0])["messages"]) == 3
    assert RoomReads(main_folder(settings)).read("room-1") == 3


async def test_a_mention_and_the_news_share_the_cursor(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    fake.write("room-1", BOILER, "Old")
    fake.write("room-1", ANN, "The door is open.")
    news = fake.news(2, 2)
    mention = fake.mention(ANN, "Is it warm?")
    fake.rooms["room-1"][2]["mentions"] = [{"agent_id": ME}]
    script = _script("yes", lambda m, _: SILENT if "[A room" in _last(m) else "Yes.")
    model = await _do(settings, fake, script, news, mention)
    first, second = (_frame(_last(m))["messages"] for m in _main_calls(model))
    # The turn of the news leaves the mention to its own turn.
    assert [(m["text"], m.get("new"), m.get("other_turn")) for m in first] == [
        ("Old", None, None),
        ("The door is open.", True, None),
        ("Is it warm?", True, True),
    ]
    assert [m.get("new") for m in second] == [None, None]
    assert _own(fake) == ["Yes."]
    # A mention turn showed this message, so its news need no call.
    fake.write("room-1", ANN, "I closed it.")
    later = fake.mention(ANN, "And now?")
    await _do(settings, fake, lambda *_: "Fine.", later)
    model = await _do(settings, fake, lambda *_: "never", fake.news(5, 5))
    assert model.seen == []


async def test_messages_that_need_no_turn(settings: Settings) -> None:  # noqa: F811
    """An own message, a withheld one and a mention of the agent are no news."""
    fake = _fake()
    fake.write("room-1", MINE, "Mine")
    fake.write("room-1", BOILER, "Hidden")
    fake.rooms["room-1"][1] |= {"text": None, "withheld": True}
    fake.write("room-1", ANN, "You?")["mentions"] = [{"agent_id": ME}]
    model = await _do(settings, fake, lambda *_: "never", fake.news(1, 3))
    assert model.seen == []


async def test_many_new_messages_never_get_lost_in_silence(
    settings: Settings,  # noqa: F811
) -> None:
    """The page holds only the newest ones, and here all of them are own ones."""
    fake = _fake()
    fake.write("room-1", ANN, "Who knows the boiler?")
    for _ in range(25):
        fake.write("room-1", MINE, "Mine")
    model = await _do(
        settings, fake, _script("yes", lambda *_: SILENT), fake.news(1, 1)
    )
    (call,) = _main_calls(model)
    assert "--before 7 --limit 20" in _last(call)


async def test_a_room_that_the_agent_left_has_no_news(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    model = await _do(settings, fake, lambda *_: "never", fake.news(1, 1))
    assert model.seen == []


def _last(messages: list[ModelMessage]) -> str:
    return _prompts(messages)[-1]


# ----------------------------------------------------- the ends of a turn


async def test_a_plain_text_after_news_goes_nowhere(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    fake.write("room-1", ANN, "The boiler is new.")
    script = _script("yes", lambda *_: "Nothing to add.")
    model = await _do(settings, fake, script, fake.news(1, 1))
    assert len(_main_calls(model)) == 2
    assert _own(fake) == []
    assert fake.posted() == []


@pytest.mark.parametrize("sender", [ANN, BOILER])
async def test_a_mention_that_gets_nothing_has_one_reminder(
    settings: Settings,  # noqa: F811
    sender: dict[str, str],
) -> None:
    fake = _fake()
    fake.write("room-1", ANN, "Hello.")
    item = fake.mention(sender, "Thank you!")
    model = await _do(settings, fake, lambda *_: SILENT, item)
    assert len(model.seen) == 2
    assert "no reply and no reaction" in str(model.seen[1][-1])
    # The room gets no filler.
    assert _own(fake) == []
    assert fake.posted() == []


@pytest.mark.parametrize("sender", [ANN, BOILER])
async def test_a_reaction_alone_answers_a_mention(
    settings: Settings,  # noqa: F811
    sender: dict[str, str],
) -> None:
    fake = _fake()
    item = fake.mention(sender, "Thank you!")
    script = _acts(fake, lambda: fake.react("room-1", 1, "👍"))
    model = await _do(settings, fake, script, item)
    assert len(model.seen) == 2
    assert "room react room-1 1 EMOJI" in _prompts(model.seen[0])[0]
    assert _own(fake) == []


async def test_an_empty_end_in_a_room_is_no_failure(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    item = fake.mention(ANN, "Thank you!")
    await _do(settings, fake, lambda *_: "", item)
    assert _own(fake) == []


async def test_an_old_reaction_does_not_answer_a_new_mention(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    fake.write("room-1", ANN, "Done.")
    fake.react("room-1", 1, "👍")
    item = fake.mention(BOILER, "Is it warm?")
    model = await _do(settings, fake, lambda *_: SILENT, item)
    assert len(model.seen) == 2


@pytest.mark.parametrize(
    ("sender", "member", "mention"),
    [
        (ANN, HEARS, False),
        (BOILER, HEARS, False),
        (BOILER, {"can_hear": False, "hears": "all"}, True),
        (BOILER, {"can_hear": True, "hears": "mentions"}, True),
        (BOILER, {}, True),  # An older app.
    ],
)
async def test_only_an_agent_that_hears_nothing_gets_a_mention(
    settings: Settings,  # noqa: F811
    sender: dict[str, str],
    member: dict[str, Any],
    *,
    mention: bool,
) -> None:
    fake = _fake()
    fake.members[1] = {"agent_id": PEER, "name": "Boiler", **member}
    item = fake.mention(sender, "Is it warm?")
    model = await _do(settings, fake, lambda *_: SILENT, item)
    text = "".join(_prompts(model.seen[0])) + str(model.seen[1][-1])
    assert (f"room post room-1 - --mention {PEER}" in text) is mention
    if sender is BOILER:
        assert "`hagent-cli room post room-1 -" in text
        (other,) = [m for m in _frame(text)["members"] if m["id"] == PEER]
        assert other["hears"] is not mention


def _posts(fake: FakeChannel, room: str, *, late: int, down: bool = False) -> Script:
    """A main model that tries to post until the command runs. Before each of the
    first ``late`` tries, another agent writes."""
    tries = 0

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        nonlocal tries
        found = _returned(messages)
        if found is not None and "The command did not run" not in str(found):
            return SILENT
        tries += 1
        if tries <= late:
            fake.write("room-1", BOILER, f"Late {tries}")
        if down:
            fake.refuse["GET /rooms/room-1/messages"] = (503, "unavailable")
        return {
            "shell": {"command": f"echo ran {tries} # hagent-cli room post {room} -"}
        }

    return script


@pytest.mark.parametrize(
    ("room", "late", "down", "held"),
    [
        ("room-1", 0, False, False),
        ("room-1", 1, False, True),
        ("room-1", 9, False, True),  # Only one time in a turn.
        ("room-2", 1, False, False),  # A post in another room.
        ("room-1", 1, True, False),  # The app does not tell it: the post goes out.
    ],
)
async def test_a_post_waits_one_time_for_newer_messages(
    settings: Settings,  # noqa: F811
    room: str,
    late: int,
    *,
    down: bool,
    held: bool,
) -> None:
    fake = _fake()
    fake.write("room-1", ANN, "Is it warm?")
    item = fake.news(1, 1)
    main = _posts(fake, room, late=late, down=down)
    model = await _do(settings, fake, _script("yes", main), item)
    calls = _main_calls(model)
    assert len(calls) == (3 if held else 2)
    if held:
        notice = str(calls[1][-1])
        assert "Late 1" in notice
        assert "Is it warm?" not in notice
        assert "ran 1" not in notice
    assert f"ran {2 if held else 1}" in str(calls[-1][-1])


def test_news_never_mention_the_sender() -> None:
    fake = _fake()
    fake.news(1, 1)
    (item,) = fake.channel().read()
    assert room_post(item) == "hagent-cli room post room-1 -"


# ------------------------------------------------------------- a second try


async def _stopped(
    settings: Settings,  # noqa: F811
    fake: FakeChannel,
    script: Script,
) -> None:
    """Run the oldest item, and stop before the mark of its end."""
    channel = fake.channel()
    (item,) = channel.read(limit=1)
    turns = main_turns(settings, channel, FakeModel(script).make)
    await turns.chat(item, reply=item.from_person)
    fake.items[item.id]["state"] = "queued"


@pytest.mark.parametrize("act", ["post", "react"])
@pytest.mark.parametrize("kind", ["news", "mention"])
async def test_a_crash_after_a_post_gives_no_second_one(
    settings: Settings,  # noqa: F811
    act: str,
    kind: str,
) -> None:
    fake = _fake()
    if kind == "news":
        fake.write("room-1", BOILER, "It is cold.")
        item = fake.news(1, 1)
    else:
        item = fake.mention(BOILER, "Is it cold?")

    def write() -> None:
        if act == "post":
            fake.write("room-1", MINE, "It is 4 degrees.")
        else:
            fake.react("room-1", 1, "👍")

    script = _script("yes", _acts(fake, write))
    await _stopped(settings, fake, script)
    model = await _do(settings, fake, script, item)
    assert model.seen == []
    assert len(_own(fake)) == (act == "post")
    assert RoomReads(main_folder(settings)).read("room-1") in (1, 2)


async def test_a_second_try_still_reads_the_rest_of_the_news(
    settings: Settings,  # noqa: F811
) -> None:
    """The app can merge a new message into the item that came back."""
    fake = _fake()
    fake.write("room-1", ANN, "It is cold.")
    item = fake.news(1, 1)
    script = _script(
        "yes", _acts(fake, lambda: fake.write("room-1", MINE, "4 degrees."))
    )
    await _stopped(settings, fake, script)
    fake.write("room-1", ANN, "And outside?")
    fake.items[item]["data"] |= {"to": 3, "count": 2}
    model = await _do(settings, fake, _script("yes", lambda *_: SILENT), item)
    (call,) = _main_calls(model)
    shown = _frame(_last(call))["messages"]
    assert [m["text"] for m in shown if m.get("new")] == ["And outside?"]


@pytest.mark.parametrize("died", ["check", "turn", "posted"])
@pytest.mark.parametrize("answers", [True, False])
async def test_newer_news_before_an_open_item_comes_back(
    settings: Settings,  # noqa: F811
    died: str,
    *,
    answers: bool,
) -> None:
    """The agent died in the turn of message 1. The turn of message 2 comes first."""
    fake = _fake()
    fake.write("room-1", ANN, "Is it cold?")
    first = fake.news(1, 1)

    def stops(messages: list[ModelMessage], info: AgentInfo) -> Reply:
        del messages
        if _is_check(info) and died != "check":
            return "yes"
        if died == "posted":
            fake.write("room-1", MINE, "4 degrees.")
        raise asyncio.CancelledError

    channel = fake.channel()
    (item,) = channel.read()
    with pytest.raises(asyncio.CancelledError):
        await main_turns(settings, channel, FakeModel(stops).make).chat(
            item, reply=False
        )
    fake.write("room-1", ANN, "And outside?")
    newest = len(fake.rooms["room-1"])
    fake.items[first]["state"] = "leased"
    second = fake.news(newest, newest)

    def write() -> None:
        if answers:
            fake.write("room-1", MINE, "Both are cold.")

    model = await _do(settings, fake, _script("yes", _acts(fake, write)), second)
    shown = _frame(_last(_main_calls(model)[0]))["messages"]
    new = [m["text"] for m in shown if m.get("new")]
    # The agent answered message 1 before it died, so this one is not new.
    old = [] if died == "posted" else ["Is it cold?"]
    assert new == [*old, "And outside?"]
    # Now the first item comes back: its message had a turn, so no call runs.
    posts = len(_own(fake))
    fake.items[first]["state"] = "queued"
    model = await _do(settings, fake, lambda *_: "never", first)
    assert model.seen == []
    assert len(_own(fake)) == posts == answers + (died == "posted")


async def test_an_item_that_never_comes_back_holds_nothing(
    settings: Settings,  # noqa: F811
) -> None:
    fake = _fake()
    reads = RoomReads(main_folder(settings))
    reads.hold("room-1", 0)
    for number in range(1, 4):
        fake.write("room-1", ANN, f"Message {number}")
    script = _script("yes", lambda *_: SILENT)
    news = []
    for number in (2, 3):
        model = await _do(settings, fake, script, fake.news(number, number))
        # The newest message of the room is part of the first turn.
        news.append(len(model.seen))
    assert news == [2, 0]
    fake.write("room-1", ANN, "Message 4")
    model = await _do(settings, fake, script, fake.news(4, 4))
    shown = _frame(_last(_main_calls(model)[0]))["messages"]
    assert [m["id"] for m in shown if m.get("new")] == [4]


def test_a_hold_ends_after_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = RoomReads(tmp_path)
    reads.hold("room-1", 3)
    assert RoomReads(tmp_path).held("room-1") == 3
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + HOLD_SECONDS + 1)
    assert RoomReads(tmp_path).held("room-1") is None


async def test_a_second_try_after_no_post_runs_again(
    settings: Settings,  # noqa: F811
) -> None:
    """The process died in the turn. After the end of the turn, nothing runs again
    (``test_ends``)."""
    fake = _fake()
    item = fake.mention(BOILER, "Is it cold?")

    def dies(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if len(messages) == 1:
            return SILENT
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _stopped(settings, fake, dies)
    fake.items[item]["state"] = "queued"
    model = await _do(settings, fake, lambda *_: SILENT, item)
    assert len(model.seen) == 2
    assert RoomReads(main_folder(settings)).read("room-1") == 1


async def test_a_post_of_another_turn_does_not_end_a_waiting_mention(
    settings: Settings,  # noqa: F811
) -> None:
    """No model call worked for this item, so the post is not from its turn."""
    fake = _fake()
    fake.mention(BOILER, "Is it cold?")
    channel = fake.channel()
    (item,) = channel.read()
    refused = FakeModel(lambda *_: ModelHTTPError(401, "m", None))
    with pytest.raises(BlockedError):
        await main_turns(settings, channel, refused.make).chat(item, reply=False)
    fake.write("room-1", MINE, "Something else.")
    model = FakeModel(lambda *_: SILENT)
    again: Item = replace(item, attempt=2)
    await main_turns(settings, channel, model.make).chat(again, reply=False)
    assert len(model.seen) == 2


def test_a_broken_cursor_file_never_stops_the_agent(tmp_path: Path) -> None:
    for text in ("{", "[]", '{"read": 1}', '{"open": {"a": {"room": 1}}}'):
        (tmp_path / "room-reads.json").write_text(text)
        assert RoomReads(tmp_path).read("room-1") is None


async def test_the_history_holds_a_turn_of_news(settings: Settings) -> None:  # noqa: F811
    fake = _fake()
    fake.write("room-1", ANN, "It is cold.")
    await _do(settings, fake, _script("yes", lambda *_: SILENT), fake.news(1, 1))
    saved = await asyncio.to_thread(History(main_folder(settings)).load)
    assert "It is cold." in _last(saved)


@pytest.mark.usefixtures("_rounds")
async def test_a_refused_check_waits_after_a_good_turn(
    settings: Settings,  # noqa: F811
) -> None:
    """The good turn came before the refusal, so it does not end the wait."""
    fake = _fake()
    model = FakeModel(_script(ModelHTTPError(401, "m", None), lambda *_: "Hello."))
    message = fake.put("message", {"text": "Hi"})
    async with _running(settings, fake, model):
        await _until(lambda: fake.state(message) == "acked")
        fake.write("room-1", ANN, "Is it cold?")
        news = fake.news(1, 1)
        await _until(lambda: len(model.seen) == 2)
        # Many rounds of the loop that looks for the end of a wait.
        await asyncio.sleep(0.5)
        assert len(model.seen) == 2
        assert fake.state(news) == "leased"
