"""The start of each request stays the same, so a provider can read
the history from its prompt cache.

The fake provider has the cache rules of Anthropic (``PromptCache``) and a clock
of its own. So no test waits, and no test depends on the speed of the host.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from fake_provider import CHAT, MESSAGES, RESPONSES, Provider
from folders import main_folder, main_turns
from test_models import ANTHROPIC, OPENAI, OPENROUTER, _models

from agent_cli.prompts import NOBODY_WAITS
from agent_cli.settings import Settings
from agent_cli.trace import trace_context

MINUTE = 60
KINDS = ("message", "message", "trigger", "peer", "wake", "message", "trigger")
# A mention of an agent and of a person, and other new messages.
ROOM_KINDS = ("agent", "person", "news")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    path = tmp_path / "instructions.md"
    path.write_text("Starter text. " * 100)
    return Settings(
        instructions=path,
        state=tmp_path / "state",
        metadata=tmp_path / "hagent",
        skills=tmp_path / "no-skills",
        workspace=tmp_path,
    )


class Chat:
    """A chat with the fake provider. Each turn makes 2 calls."""

    def __init__(self, settings: Settings, key: str = ANTHROPIC) -> None:
        self.settings = settings
        self.provider = Provider()
        self.fake = FakeChannel()
        self.fake.facts["chat_model"]["key"] = key

    async def turn(self, kind: str = "message") -> list[dict[str, Any]]:
        """One turn in a new process. Return the usage of its calls."""
        before = len(self.provider.used)
        channel = self.fake.channel()
        later = (datetime.now(UTC) + timedelta(seconds=600)).isoformat()
        if kind == "news":
            sender = {"kind": "person", "id": "u1"}
            number = self.fake.write("room-1", sender, "It is warm.")["id"]
            self.fake.news(number, number)
        elif kind in ROOM_KINDS:
            self.fake.mention({"kind": kind, "id": "b4d5e6"}, "How warm is it?")
        else:
            self.fake.put(kind, {"text": "How warm is it?"}, deadline=later)
        (item,) = channel.read()
        async with _models(self.settings, self.provider) as make:
            turns = main_turns(self.settings, channel, make)
            with trace_context(item):
                if kind == "invocation":
                    await turns.invocation(item)
                else:
                    await turns.chat(item, reply=kind in ("message", "person"))
        return self.provider.used[before:]


def _read(usage: dict[str, Any]) -> int:
    return int(usage["cache_read_input_tokens"])


def _written(usage: dict[str, Any]) -> int:
    return int(usage["cache_creation_input_tokens"])


def _marks(body: dict[str, Any]) -> list[dict[str, str]]:
    """The marks of an Anthropic request, in the order of the prompt."""
    blocks = [*body["tools"], *body["system"]]
    blocks += [b for m in body["messages"] for b in m["content"]]
    return [b["cache_control"] for b in (*blocks, body) if "cache_control" in b]


async def test_the_second_call_of_a_turn_reads_the_history(settings: Settings) -> None:
    """AC 1: the marks come from Pydantic AI."""
    chat = Chat(settings)
    first, second = await chat.turn()
    for body in chat.provider.bodies(MESSAGES):
        assert _marks(body) == [{"type": "ephemeral", "ttl": "1h"}] * 3
        assert "cache_control" in body["tools"][-1]
        assert "cache_control" in body["system"][-1]
        assert "cache_control" in body
    assert _read(first) == 0
    # The second call reads all that the first one wrote.
    assert _read(second) == _written(first) > 3 * _written(second) > 0
    assert first["input_tokens"] == second["input_tokens"] == 0


def _prompt(body: dict[str, Any]) -> list[str]:
    """The parts of a request in the order of the prompt, with no marks."""
    parts = [*body["tools"], *body.get("system", [])]
    parts += [body[name] for name in ("instructions",) if name in body]
    for message in body.get("messages") or body["input"]:
        if "system" in body:
            parts += [(message["role"], block) for block in message["content"]]
        else:
            parts.append(message)
    text = [json.dumps(p, sort_keys=True) for p in parts]
    for mark in ("1h", "5m"):
        plain = json.dumps({"cache_control": {"ttl": mark, "type": "ephemeral"}})
        text = [p.replace(plain[1:-1] + ", ", "") for p in text]
    return text


@pytest.mark.parametrize(
    ("key", "path"), [(ANTHROPIC, MESSAGES), (OPENAI, RESPONSES), (OPENROUTER, CHAT)]
)
async def test_each_kind_of_turn_continues_the_same_prompt(
    settings: Settings, key: str, path: str
) -> None:
    """AC 2: each request starts with the whole request before it, also from one
    turn to the next and between a chat turn and a background turn."""
    chat = Chat(settings, key)
    kinds = (*KINDS, *ROOM_KINDS, "message")
    for kind in kinds:
        await chat.turn(kind)
    bodies = chat.provider.bodies(path)
    # The mention of the agent gets one reminder: its turn posted nothing.
    assert len(bodies) == 2 * len(kinds) + 1
    quiet = [NOBODY_WAITS in json.dumps(b, ensure_ascii=False) for b in bodies]
    assert quiet.index(True) == 4  # the first background turn
    prompts = [_prompt(body) for body in bodies]
    for older, newer in pairwise(prompts):
        assert newer[: len(older)] == older
        assert len(newer) > len(older)
    assert all(b["tool_choice"] in ("auto", {"type": "auto"}) for b in bodies)
    for before, after in pairwise(chat.provider.used):
        # All of the older prompt.
        assert _read(after) == _read(before) + _written(before)


async def test_a_request_of_an_openai_model_asks_for_no_cache(
    settings: Settings,
) -> None:
    """OpenAI caches with no mark. The cache setting of Pydantic AI would add a
    mark and a lifetime. Only the ID for the diagnostics is there."""
    for key in (OPENAI, OPENROUTER):
        chat = Chat(replace(settings, state=settings.state / key[:5]), key)
        await chat.turn()
        for _, _, body in chat.provider.seen:
            options = body.pop("prompt_cache_options", {})
            assert options.keys() <= {"comparison_response_id"}
            assert "cache" not in json.dumps(body)


@pytest.mark.parametrize(
    ("cache", "minutes", "hit"),
    [("1h", 10, True), ("1h", 61, False), ("5m", 4, True), ("5m", 10, False)],
)
async def test_the_lifetime_decides_if_the_next_wake_reads_the_history(
    settings: Settings, cache: Any, minutes: int, *, hit: bool
) -> None:
    chat = Chat(replace(settings, cache=cache))
    for _ in range(3):
        *_, last = await chat.turn("trigger")
        chat.provider.cache.now += minutes * MINUTE
    first, second = await chat.turn("trigger")
    assert (_read(first) > 0) is hit
    if hit:
        assert _read(first) == _read(last) + _written(last)
    # The calls of one turn always share the cache.
    assert _read(second) == _read(first) + _written(first)


async def test_the_cache_can_be_off(settings: Settings) -> None:
    chat = Chat(replace(settings, cache="off"))
    for kind in ("message", "invocation"):
        for usage in await chat.turn(kind):
            assert _read(usage) == _written(usage) == 0
    assert not any(_marks(body) for body in chat.provider.bodies(MESSAGES))


async def test_an_invocation_writes_only_for_its_own_calls(settings: Settings) -> None:
    """No later run reads its prompt, so it gets the cheaper write."""
    chat = Chat(settings)
    first, second = await chat.turn("invocation")
    for body in chat.provider.bodies(MESSAGES):
        assert {mark["ttl"] for mark in _marks(body)} == {"5m"}
    assert _read(second) == _written(first) > 0


async def test_a_new_brief_keeps_the_start_before_it(settings: Settings) -> None:
    """The brief comes after the starter instructions, as they say. A new brief
    ends the cache of the history, one time."""
    chat = Chat(settings)
    await chat.turn()
    chat.fake.facts["operator_instructions"] = "Be long."
    changed, after = await chat.turn()
    body = chat.provider.bodies(MESSAGES)[-1]
    assert [s["text"][:7] for s in body["system"]] == ["Starter", "# Brief"]
    tools = sum(len(json.dumps(tool)) // 4 for tool in body["tools"])
    assert 0 < _read(changed) <= tools
    assert _read(after) == _read(changed) + _written(changed)


async def test_a_change_of_the_instructions_waits_for_the_next_turn(
    settings: Settings,
) -> None:
    """The agent can change its file in a turn. The calls of this turn still
    read the cache."""
    chat = Chat(settings)
    original = chat.provider.handle

    def handle(request: Any) -> Any:
        assert settings.instructions is not None
        settings.instructions.write_text("New text.")
        return original(request)

    chat.provider.handle = handle  # type: ignore[method-assign]
    first, second = await chat.turn()
    assert _read(second) == _written(first)
    await chat.turn()
    texts = [b["system"][0]["text"][:7] for b in chat.provider.bodies(MESSAGES)]
    assert texts == ["Starter", "Starter", "New tex", "New tex"]


async def test_a_history_of_an_older_image_goes_on(settings: Settings) -> None:
    """Image 5 and older saved a prompt as a plain text."""
    chat = Chat(settings)
    await chat.turn()
    path = main_folder(settings) / "context.json"
    saved = json.loads(path.read_bytes())
    prompt = saved[0]["parts"][0]
    assert isinstance(prompt["content"], list)
    (prompt["content"],) = prompt["content"]
    path.write_text(json.dumps(saved))
    first, _ = await chat.turn()
    assert _read(first) > 0
