"""TASK-281.3: hard cases of the record: a provider that writes the key into its answer,
calls at the same time, broken values, and the limit of the memory."""

# ruff: noqa: ASYNC110 - a test can wait for a thread

from __future__ import annotations

import asyncio
import json
import threading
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
    running,
)

type Json = dict[str, Any]

HALF = len(KEY) // 2


def escaped(text: str) -> str:
    """The first letter as a JSON escape."""
    return f"\\u{ord(text[0]):04x}{text[1:]}"


async def pages(world: World) -> list[str]:
    """All that a person can see, with the strings of JSON decoded."""
    state = await world.state(live=True)
    found = [json.dumps(state, ensure_ascii=False)]
    for agent in state["agents"]:
        for number in range(agent["calls"]):
            status, whole = await world.get(f"/api/calls/{agent['id']}/{number}")
            if status == 200:
                found += [whole, *json.loads(whole).values()]
                for text in json.loads(whole).values():
                    try:  # ``page.js`` shows JSON decoded.
                        found.append(json.dumps(json.loads(text), ensure_ascii=False))
                    except ValueError:
                        continue
    return found


def split_answers() -> dict[str, tuple[OpenAI, str]]:
    """Answers with the key in two parts, for the three APIs."""
    one, two = KEY[:HALF], KEY[HALF:]
    done = {"type": "response.completed", "response": {"output": []}}
    text = {"type": "response.output_text.delta", "output_index": 0}
    tool = {"type": "response.custom_tool_call_input.delta", "output_index": 0}
    arguments = {"type": "input_json_delta"}

    def choice(delta: Json, end: str | None = None, index: int = 0) -> Json:
        return {"choices": [{"index": index, "delta": delta, "finish_reason": end}]}

    def block(delta: Json) -> Json:
        return {"type": "content_block_delta", "index": 0, "delta": delta}

    return {
        "responses": (
            OpenAI(),
            stream(text | {"delta": one}, text | {"delta": two}, done),
        ),
        "responses, a form that the page does not know": (
            OpenAI(),
            stream(tool | {"delta": one}, tool | {"delta": two}, done),
        ),
        "completions": (
            Completions(),
            stream(choice({"content": one}), choice({"content": two}, "stop")),
        ),
        "completions, two choices": (
            Completions(),
            stream(
                choice({"content": one}),
                choice({"content": "x"}, "stop", 1),
                choice({"content": two}, "stop"),
            ),
        ),
        "messages": (
            Anthropic(),
            stream(
                {"type": "message_start", "message": {"role": "assistant"}},
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "tool_use", "name": "a", "input": {}},
                },
                block(arguments | {"partial_json": f'{{"a": "{one}'}),
                block(arguments | {"partial_json": f'{two}"}}'}),
                {"type": "message_stop"},
            ),
        ),
    }


@pytest.mark.parametrize("case", split_answers())
async def test_a_key_in_two_events_shows_nowhere(case: str) -> None:
    api, text = split_answers()[case]
    async with running() as world:
        await world.say(api, api.request(api.user("Hi")), text)
        await world.state()
        for found in await pages(world):
            assert KEY not in found
            # The two halves next to each other are the key too.
            assert not (KEY[:HALF] in found and KEY[HALF:] in found)


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("depth", [1, 2])
async def test_an_escaped_key_shows_nowhere(status: int, depth: int) -> None:
    api = OpenAI()
    text = escaped(KEY)
    for _ in range(depth - 1):  # JSON in a string of JSON, as the input of a tool.
        text = json.dumps(f'{{"a": "{text}"}}')[1:-1]
    body = f'{{"error": {{"message": "wrong {text}"}}}}'
    async with running() as world:
        world.handler = answer_of(body, status)
        request = json.dumps(api.request(api.user("KEY"))).replace("KEY", escaped(KEY))
        async with world.call(api, json.loads(request)) as answer:
            assert await answer.text() == body
        await world.state()
        found = await pages(world)
    for each in found:
        assert KEY not in each
        assert KEY not in each.replace("\\\\", "\\").replace(escaped(KEY), KEY)


@pytest.mark.parametrize("cut", [len(KEY), len(KEY) - 5])
async def test_a_key_shows_nowhere_before_the_end(cut: int) -> None:
    """The provider sends the key in small pieces and then waits."""
    api, go_on = Completions(), asyncio.Event()
    text = stream({"choices": [{"index": 0, "delta": {"content": KEY[:cut]}}]})
    text = text.removesuffix('"}}]}\n\n') if cut < len(KEY) else text

    async def slow(request: web.Request) -> web.StreamResponse:
        out = web.StreamResponse()
        await out.prepare(request)
        for at in range(0, len(text), 7):
            await out.write(text[at : at + 7].encode())
            await asyncio.sleep(0.001)
        await go_on.wait()
        return out

    async with running() as world, asyncio.timeout(10):
        world.handler = slow
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            got = b""
            while len(got) < len(text):
                got += await answer.content.readany()
            while not world.record._queue.empty():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            live = await pages(world)
            raw = bytes(world.record._books["unknown"].calls[0].raw)
            go_on.set()
            await answer.read()
        await world.state()
        for found in [*live, *await pages(world)]:
            assert KEY[: cut - 1] not in found
        assert KEY.encode() not in raw


@pytest.mark.parametrize("stop", [True, False])
async def test_a_line_with_no_end_does_not_show_the_key(stop: bool) -> None:
    """The first half of the key is in an event, and the other half is in a line that
    still arrives."""

    def choice(text: str) -> Json:
        return {"choices": [{"index": 0, "delta": {"content": text}}]}

    api, go_on = Completions(), asyncio.Event()
    text = stream(choice(KEY[:4]), choice(KEY[4:])).removesuffix("}]}\n\n")

    async def slow(request: web.Request) -> web.StreamResponse:
        out = web.StreamResponse()
        await out.prepare(request)
        await out.write(text.encode())
        await go_on.wait()
        return out

    async with running() as world, asyncio.timeout(10):
        world.handler = slow
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            await answer.content.readany()
            while not world.record._books["unknown"].calls[0].raw:
                await asyncio.sleep(0.01)
            if stop:
                go_on.set()
                await answer.read()
                await world.state()
            for found in await pages(world):
                assert KEY[4:] not in found
            go_on.set()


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
    ['{"prompt_tokens": "bad"}', '"bad"', "[1]", '{"prompt_tokens": 1e999}', "NaN"],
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
        state = await world.state()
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
        state = await world.state()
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


async def test_an_invented_agent_is_no_agent() -> None:
    """Else a program could fill the page and the memory with names."""
    api = OpenAI()
    async with running() as world:
        for number in range(3):
            check = f"The agent has the ID {number:032x}. In the data"
            await world.say(api, api.request(api.user(check)), api.answers()[0][1])
        assert [a["id"] for a in (await world.state())["agents"]] == ["unknown"]
