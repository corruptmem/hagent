"""TASK-281.3: hard cases of the record: a provider that writes the key into its answer,
calls at the same time, broken values, and the limit of the memory."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from test_playground_conversation import (
    Anthropic,
    Completions,
    OpenAI,
    stream,
)
from test_playground_recorder import (
    KEY,
    KITCHEN,
    World,
    answer_of,
    calls_of,
    prompt,
    recorder,
    running,
)
from yarl import URL

type Json = dict[str, Any]

HALF = len(KEY) // 2


def escaped(text: str) -> str:
    """The first letter as a JSON escape."""
    return f"\\u{ord(text[0]):04x}{text[1:]}"


async def pages(world: World) -> list[str]:
    """All that a person can see, and all that the record has."""
    state = await world.state(live=True)
    found = [json.dumps(state, ensure_ascii=False), repr(world.record._books)]
    for agent in state["agents"]:
        for number in range(agent["calls"]):
            status, whole = await world.get(f"/api/calls/{agent['id']}/{number}")
            if status == 200:
                found += json.loads(whole).values()
    return found


def clean(texts: list[str]) -> None:
    """No text has a half of the key, also not behind escapes."""
    for text in texts:
        plain = text
        for _ in range(4):
            plain = re.sub(
                r"\\+u00([2-7][0-9a-f])", lambda m: chr(int(m[1], 16)), plain
            )
        for half in (KEY[:HALF], KEY[HALF:], KEY[5:17]):
            assert half not in text
            assert half not in plain


def chunk(delta: Json, end: str | None = None, index: int = 0) -> Json:
    return {"choices": [{"index": index, "delta": delta, "finish_reason": end}]}


def echoes() -> dict[str, tuple[OpenAI, str]]:
    """Answers with the key, for the three APIs."""
    one, two = KEY[:HALF], KEY[HALF:]
    done = {"type": "response.completed", "response": {"output": []}}
    text = {"type": "response.output_text.delta", "output_index": 0}
    tool = {"type": "response.custom_tool_call_input.delta", "output_index": 0}
    arguments = {"type": "input_json_delta"}
    deep = json.dumps(f'{{"a": "{escaped(KEY)}"}}')

    def called(part: str, **more: str) -> Json:
        return {"tool_calls": [{"index": 0, "function": {"arguments": part}} | more]}

    def block(delta: Json) -> Json:
        return {"type": "content_block_delta", "index": 0, "delta": delta}

    return {
        "one text": (OpenAI(), json.dumps({"output": [], "x": f"a {KEY} b"})),
        "a piece": (OpenAI(), json.dumps({"output": [], "x": KEY[9:21]})),
        "a name of a field": (OpenAI(), json.dumps({"output": [], KEY: 1})),
        "escapes": (OpenAI(), f'{{"output": [], "x": "{escaped(KEY)}"}}'),
        "escapes in a string of JSON": (OpenAI(), f'{{"output": [], "x": {deep}}}'),
        "an escaped backslash": (
            OpenAI(),
            f'{{"output": [], "x": "\\u005cu0073{KEY[1:12]}"}}',
        ),
        "the parts of a list": (
            Anthropic(),
            json.dumps({"content": [{"text": one[:11]}, {"text": KEY[11:22]}]}),
        ),
        "a comment of a stream": (OpenAI(), f": {KEY}\n\n" + stream(done)),
        "responses": (
            OpenAI(),
            stream(text | {"delta": one}, text | {"delta": two}, done),
        ),
        "responses, a form that the page does not know": (
            OpenAI(),
            stream(tool | {"delta": one}, tool | {"delta": two}, done),
        ),
        "one character in each event": (
            OpenAI(),
            stream(*[text | {"delta": c} for c in KEY], done),
        ),
        "completions": (
            Completions(),
            stream(chunk({"content": one}), chunk({"content": two}, "stop")),
        ),
        "completions, two choices": (
            Completions(),
            stream(
                *[
                    event
                    for at in range(0, len(KEY), 7)
                    for event in (
                        chunk({"content": KEY[at : at + 7]}),
                        chunk({"content": "x"}, None, 1),
                    )
                ]
            ),
        ),
        "arguments, and only the first event has a type": (
            Completions(),
            stream(
                chunk(called(f'{{"a": "{KEY[:8]}', type="function", id="c1")),
                chunk(called(f'{KEY[8:16]}"}}'), "tool_calls"),
            ),
        ),
        "messages": (
            Anthropic(),
            stream(
                {"type": "message_start", "message": {"role": "assistant"}},
                block(arguments | {"partial_json": f'{{"a": "{KEY[:8]}'}),
                block(arguments | {"partial_json": f'{KEY[8:16]}"}}'}),
                {"type": "message_stop"},
            ),
        ),
    }


@pytest.mark.parametrize("status", [200, 400, 401])
@pytest.mark.parametrize("case", echoes())
async def test_an_answer_with_the_key_is_withheld(case: str, status: int) -> None:
    api, text = echoes()[case]
    async with running() as world:
        world.handler = answer_of(text, status)
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            assert await answer.text() == text  # The app gets it as it was.
        state = await world.state()
        clean(await pages(world))
        (row,) = calls_of(state["chat"])
        assert (row["output"], row["complete"]) == ([], False)
        assert row["error"] == "withheld: the provider sent the key back"
        _, whole = await world.get("/api/calls/unknown/0")
        assert json.loads(whole)["response"] == row["error"]
        assert not world.record._books["unknown"].calls[0].raw


@pytest.mark.parametrize("case", echoes())
@pytest.mark.parametrize("size", [5])
async def test_nobody_sees_the_key_before_the_end(case: str, size: int) -> None:
    """The answer comes in small parts. After each one, the page shows no key."""
    _, text = echoes()[case]
    record = recorder.Record(lambda _: "a", {}, 10**6)
    now = datetime.now(UTC)
    place = record.start("p", b'{"input": []}', frozenset({KEY}), now, 0.0)
    data = text.encode()
    for at in range(0, len(data), size):
        record.part(place, data[at : at + size])
        seen = record.state("a", None, "").decode() + repr(record._books["a"].calls)
        seen += record.whole("a", 0)["response"]
        joined = "".join(re.findall(r'"(?:delta|content|arguments)": "([^"]*)"', seen))
        # ``_buffer`` waits for the end, and nobody sees it.
        clean([seen, joined])


async def test_a_request_with_the_key_is_withheld() -> None:
    api = OpenAI()
    (_, two), _ = api.answers()
    async with running() as world:
        world.items = {1: KITCHEN}
        await world.say(api, api.request(api.user(prompt(1, f"It is {KEY}"))), two)
        state = await world.state()
        assert state["agent"] == KITCHEN
        clean(await pages(world))
        assert "withheld: the agent sent the key" in json.dumps(state["chat"]["rows"])


async def test_a_broken_connection_shows_only_its_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The first line of the answer is no HTTP, and it has the key."""
    api = OpenAI()

    async def bad(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(f"HTTP/1.1 {KEY}\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    caplog.set_level("DEBUG")
    async with running() as world, await asyncio.start_server(bad, "127.0.0.1") as at:
        port = at.sockets[0].getsockname()[1]
        targets = world.targets
        targets["openai"] = URL(f"http://127.0.0.1:{port}")
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            assert answer.status == 502
            text = await answer.text()
        await world.state()
        ours = [r.getMessage() for r in caplog.records if "playground" in r.name]
        assert ours
        clean([text, *ours, *await pages(world)])


# ------------------------------------------------------- calls at the same time


# --------------------------------------------------------- the form of an answer


# ------------------------------------------------------- the limit of the memory
