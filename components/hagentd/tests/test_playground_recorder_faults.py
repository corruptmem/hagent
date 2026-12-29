"""TASK-281.3: hard cases of the record: a provider that writes the key into its answer,
calls at the same time, broken values, and the limit of the memory."""

# ruff: noqa: ASYNC110 - a test can wait for a thread

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from aiohttp import web
from test_playground_conversation import (
    Anthropic,
    Completions,
    OpenAI,
    conversation,
    each_api,
    items_of,
    key_of,
    stream,
)
from test_playground_recorder import (
    HALL,
    HEADERS,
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
@pytest.mark.parametrize("size", [1, 5, 40])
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


async def test_an_answer_that_nobody_can_check_is_withheld() -> None:
    api = OpenAI()
    async with running() as world:
        for text in ('data: {"half": \n\ndata: {}\n\n', '{"a": ', "[" * 100_000):
            await world.say(api, api.request(api.user("Hi")), text)
        rows = calls_of((await world.state())["chat"])
        assert len(rows) == 3
        for row in rows:
            assert row["error"].startswith("withheld: the answer has a form")


async def test_a_stopped_stream_shows_its_whole_lines() -> None:
    api = Completions()
    first = stream(chunk({"content": "Hel"}))
    async with running() as world:
        text = first + 'data: {"choices": [{"index": 0, "delta": {"content": "lo'
        await world.say(api, api.request(api.user("Hi")), text)
        (row,) = calls_of((await world.state())["chat"])
        assert row["output"][0]["content"] == "Hel"
        _, whole = await world.get("/api/calls/unknown/0")
        assert json.loads(whole)["response"] == first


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


async def test_the_app_does_not_get_the_reason_of_the_provider() -> None:
    """The app logs the reason of each answer."""
    api = OpenAI()

    async def reason(_request: web.Request) -> web.StreamResponse:
        return web.Response(status=400, reason=KEY, text="{}")

    async with running() as world:
        world.handler = reason
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            assert answer.reason == "Bad Request"


# ------------------------------------------------------- calls at the same time


@each_api
@pytest.mark.parametrize("first", ["A", "B"])
async def test_calls_at_the_same_time_keep_their_history(
    api: OpenAI, first: str
) -> None:
    (_, two), (_, said) = api.answers()
    request = api.request(api.user("Hi"))
    ends = {"A": asyncio.Event(), "B": asyncio.Event()}

    async def wait(request: web.Request) -> web.StreamResponse:
        await ends[request.headers["X-Name"]].wait()
        return web.Response(text=two, content_type="text/event-stream")

    async def call(world: World, name: str) -> None:
        async with world.call(api, request, **{"X-Name": name}) as answer:
            await answer.read()

    async with running() as world, asyncio.timeout(10):
        world.handler = wait
        tasks = {}
        for name in ("A", "B"):
            tasks[name] = asyncio.create_task(call(world, name))
            while len(world.got) < len(tasks):
                await asyncio.sleep(0.01)
        for name in (first, "B" if first == "A" else "A"):
            ends[name].set()
            await tasks[name]
        world.handler = answer_of(two)
        more = api.request(api.user("Hi"), *said, api.user("Go on"))
        await world.say(api, more, two)
        state = await world.state()
        sent = [request, request, more]
        seen = {}
        for fork in state["forks"]:
            chat = (await world.state(f"fork={fork['number']}"))["chat"]
            for row in calls_of(chat):
                number = row["number"]
                seen[number] = conversation.history_at(chat["rows"], number)
            if fork["number"] == 1:
                assert chat["parent"] == 0
                assert chat["why"] == ["another call ran at the same time"]
        for number, each in enumerate(sent):
            want = [key_of(i) for i in items_of(each)]
            assert [key_of(i) for i in seen[number]] == want


# --------------------------------------------------------- the form of an answer


@each_api
@pytest.mark.parametrize("line", ["\n", "\r\n", "\r"])
async def test_each_valid_stream_has_its_text(api: OpenAI, line: str) -> None:
    """No space after ``data:``, each end of a line, and a character that Python takes
    for the end of a line."""
    (_, two), _ = api.answers()
    text = two.replace("Hi", "H\u2028i").replace("H\\u2028i", "H\u2028i")
    text = text.replace("data: ", "data:").replace("\n", line)
    if isinstance(api, Completions):  # The two letters are in two events.
        text = text.replace('"i"', '"\u2028i"')
    async with running() as world:
        await world.say(api, api.request(api.user("Hello")), text)
        (row,) = calls_of((await world.state())["chat"])
    assert row["complete"]
    (item,) = row["output"]
    assert "H\u2028i" in json.dumps(item, ensure_ascii=False)


def test_two_answers_of_one_call_stay_apart() -> None:
    def event(index: int, text: str, end: str | None = None) -> Json:
        delta = {"role": "assistant", "content": text}
        return {"choices": [{"index": index, "delta": delta, "finish_reason": end}]}

    text = stream(
        event(0, "fir"),
        event(1, "sec"),
        event(1, "ond", "length"),
        event(0, "st", "stop"),
    )
    found = conversation.read_answer(text)
    assert found.items == [
        {"role": "assistant", "content": "first"},
        {"role": "assistant", "content": "second"},
    ]
    ends = [c["finish_reason"] for c in found.response["choices"]]
    assert ends == ["stop", "length"]
    assert found.complete
    assert not conversation.read_answer(
        stream(event(0, "a", "stop"), event(1, "b"))
    ).complete


async def test_a_failed_status_is_never_an_answer() -> None:
    api, body = OpenAI(), '{"detail": "The server is busy"}'
    async with running() as world:
        for status, text in ((503, body), (200, api.answers()[0][1])):
            world.handler = answer_of(text, status)
            async with world.call(api, api.request(api.user("Hi"))) as answer:
                await answer.read()
        state = await world.state()
        assert len(state["forks"]) == 1
        bad, good = calls_of(state["chat"])
        assert (bad["complete"], bad["output"]) == (False, [])
        assert bad["error"] == {"detail": "The server is busy"}
        assert good["complete"]
        _, whole = await world.get(f"/api/calls/{state['agent']}/0")
        assert json.loads(whole)["response"] == body


@pytest.mark.parametrize(
    "usage",
    [
        '{"prompt_tokens": "bad"}',
        '"bad"',
        "[1]",
        '{"prompt_tokens": 1e999}',
        f'{{"prompt_tokens": {"9" * 351}}}',
        '{"prompt_tokens": -5}',
        "NaN",
    ],
)
async def test_a_broken_value_does_not_break_the_page(usage: str) -> None:
    api = Completions()
    async with running() as world:
        world.items = {1: KITCHEN, 2: HALL}
        good = api.request(api.user(prompt(1, "Hi")))
        await world.say(api, good, api.answers()[0][1])
        message = '{"role": "assistant", "content": "Hi"}'
        text = f'{{"choices": [{{"message": {message}}}], "usage": {usage}}}'
        odd = {"role": "user", "content": [prompt(2, "A string"), 5, None]}
        await world.say(api, api.request(odd), text)
        await world.say(api, {"model": 5, "messages": ["odd", odd, None]}, text)
        for query in ("", f"agent={KITCHEN}", f"agent={HALL}"):
            status, page = await world.get(f"/api/state?{query}")
            assert status == 200
            # The browser reads only this JSON.
            json.loads(page, parse_constant=pytest.fail)
        await world.state()
        state = await world.state(f"agent={HALL}")
        assert state["forks"][0]["text"] == "A string"
        assert not any(a["live"] for a in state["agents"])
        _, whole = await world.get(f"/api/calls/{HALL}/0")
        assert json.loads(whole)["response"] == text


# ------------------------------------------------------- the limit of the memory


async def test_the_queue_has_a_limit() -> None:
    """The record waits for the app, and the provider sends more than the limit."""
    api, go_on, limit = OpenAI(), threading.Event(), 50_000
    big = json.dumps({"output": [], "x": "x" * 200_000})
    async with running(limit) as world:
        find = world.record._find
        world.record._find = lambda request: go_on.wait(20) and find(request)
        async with asyncio.timeout(10):
            for number in range(5):
                await world.say(api, api.request(api.user(str(number))), big)
        assert world.record._waiting <= limit
        go_on.set()
        state = await world.state()
        assert world.record._waiting == 0
        assert state["faults"] >= 5
        assert not any(a["live"] for a in state["agents"])
        # It works again.
        await world.say(api, api.request(api.user("Again")), api.answers()[0][1])
        state = await world.state()
        assert calls_of(state["chat"])[-1]["complete"]


@each_api
async def test_a_gone_call_leaves_nothing(api: OpenAI) -> None:
    """Many failed calls with the same history: one fork holds them all."""
    async with running(4_000) as world:
        world.handler = answer_of('{"error": {"message": "slow down"}}', 429)
        for number in range(30):
            request = api.request(api.user("Hi")) | {"metadata": {"n": f"n{number}"}}
            async with world.call(api, request) as answer:
                await answer.read()
            # The queue has the same small limit: with more calls in it, it loses one.
            state = await world.state()
        assert (state["faults"], state["agents"][0]["calls"]) == (0, 30)
        held = world.record._books["unknown"].calls
        assert len(held) < 20
        rows = calls_of(state["chat"])
        assert [r["number"] for r in rows] == list(held)
        assert len(json.dumps(state)) < 12_000


async def test_a_gone_call_keeps_the_history_of_the_later_ones() -> None:
    api = OpenAI()
    (_, two), (_, said) = api.answers()
    items: list[Json] = []
    async with running(9_000) as world:
        for number in range(12):
            items = [*items, api.user(f"{number}" * 100)]
            await world.say(api, api.request(*items), two)
            items = [*items, *said]
            # The queue has the same small limit: with more calls in it, it loses one.
            state = await world.state()
        assert state["faults"] == 0
        talk = world.record._books["unknown"].talk
        held = list(world.record._books["unknown"].calls)
        assert held[0] > 3
        rows = state["chat"]["rows"]
        want = [key_of(i) for i in items[:-1]]
        shown = conversation.history_at(rows, held[-1])
        assert [key_of(i) for i in shown] == want
        gone = [r for r in calls_of(state["chat"]) if r.get("gone")]
        assert gone
        assert all("settings" not in r and "error" not in r for r in gone)
        assert talk._made <= {k for f in talk.forks.values() for k in f.known}


async def test_a_gone_call_of_one_agent_keeps_the_files_of_another() -> None:
    api = OpenAI()
    image = {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="}
    text = api.answers()[0][1]
    async with running(12_000) as world:
        world.items = {1: KITCHEN, 2: HALL}
        await world.say(api, api.request(api.user(prompt(1, "k" * 5000))), text)
        await world.state()
        hall = api.request(
            {"role": "user", "content": [image]}, api.user(prompt(2, ""))
        )
        await world.say(api, hall, text)
        state = await world.state(f"agent={HALL}")
        address = state["chat"]["rows"][0]["item"]["content"][0]["image_url"]
        await world.say(api, api.request(api.user(prompt(1, "l" * 6000))), text)
        state = await world.state(f"agent={HALL}&seen={state['version']}")
        assert {a["name"]: a["gone"] for a in state["agents"]} == {
            "Kitchen": 1,
            "Hall": 0,
        }
        async with world.http.get(world.page + address, headers=HEADERS) as found:
            assert found.status == 200


async def test_a_chat_has_only_the_files_of_its_calls() -> None:
    """The settings of each failed call have another image."""
    api = OpenAI()
    async with running(4_000) as world:
        world.handler = answer_of('{"error": {"message": "slow down"}}', 429)
        book: Any = None
        for number in range(31):
            data = base64.b64encode(b"image %d" % number).decode()
            more = {"metadata": {"image": f"data:image/png;base64,{data}"}}
            request = api.request(api.user("Hi")) | more
            async with world.call(api, request) as answer:
                await answer.read()
            if number == 30:  # The page did not read the state again.
                while book.count == 30 or book.calls[30].seconds is None:
                    await asyncio.sleep(0.01)
                break
            state = await world.state()
            book = world.record._books["unknown"]
            if not number:
                first = calls_of(state["chat"])[0]["settings"]["metadata"]["image"]
                assert (await world.get(first))[0] == 200
        assert 2 < len(book.calls) < 30
        # The page never read the file of the last call.
        (files,) = book.files.values()
        held = [json.loads(call.request) for call in book.calls.values()]
        images = {request["metadata"]["image"] for request in held}
        assert files
        assert set(files.values()) <= images
        assert (await world.get(first))[0] == 404
        last = calls_of(state["chat"])[-1]["settings"]["metadata"]["image"]
        assert (await world.get(last))[0] == 200


async def test_an_invented_agent_is_no_agent() -> None:
    """Else a program could fill the page and the memory with names."""
    api = OpenAI()
    async with running() as world:
        for number in range(3):
            check = f"The agent has the ID {number:032x}. In the data"
            await world.say(api, api.request(api.user(check)), api.answers()[0][1])
        assert [a["id"] for a in (await world.state())["agents"]] == ["unknown"]
