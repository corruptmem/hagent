"""The chat of the playground is the same content as its model calls."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conversation import (
    Conversation,
    head_of,
    history_at,
    items_of,
    key_of,
    read_answer,
    settings_of,
)

type Json = dict[str, Any]


def stream(*events: Json) -> str:
    return "".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events)


class OpenAI:
    """The responses API."""

    def user(self, text: str) -> Json:
        return {"role": "user", "content": [{"type": "input_text", "text": text}]}

    def request(self, *items: Json, instructions: str = "Be kind.") -> Json:
        return {
            "model": "m",
            "instructions": instructions,
            "tools": [{"name": "shell"}],
            "input": list(items),
            "stream": True,
        }

    def result(self, text: str) -> Json:
        return {"type": "function_call_output", "call_id": "c1", "output": text}

    def answers(self) -> tuple[list[str], list[list[Json]]]:
        """Two answers as streams, and what the agent sends back of each."""
        reasoning = {"type": "reasoning", "id": "r", "encrypted_content": "x"}
        call = {
            "type": "function_call",
            "id": "f",
            "call_id": "c1",
            "name": "shell",
            "arguments": '{"command": "date"}',
            "status": "completed",
        }
        text = {"type": "output_text", "text": "Hi", "annotations": [], "logprobs": []}
        said = {"type": "message", "role": "assistant", "content": [text], "id": "m"}

        def done(*output: Json) -> str:
            response = {"id": "resp", "output": output, "usage": {"input_tokens": 1}}
            return stream(
                {"type": "response.created"},
                {"type": "response.completed", "response": response},
            )

        back = {k: v for k, v in call.items() if k != "status"}
        back["arguments"] = '{"command":"date"}'
        plain = {"type": "output_text", "text": "Hi", "annotations": []}
        return [done(reasoning | {"content": [], "summary": []}, call), done(said)], [
            [reasoning | {"summary": []}, back],
            [{"role": "assistant", "content": [plain], "type": "message"}],
        ]


class Completions(OpenAI):
    """Chat completions, as OpenRouter gives them."""

    def user(self, text: str) -> Json:
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    def request(self, *items: Json, instructions: str = "Be kind.") -> Json:
        system = {"role": "system", "content": instructions}
        return {"model": "m", "messages": [system, *items], "tools": [{"a": 1}]}

    def result(self, text: str) -> Json:
        return {"role": "tool", "tool_call_id": "c1", "content": text}

    def answers(self) -> tuple[list[str], list[list[Json]]]:
        def delta(end: str | None = None, **parts: Any) -> Json:
            return {"id": "g", "choices": [{"delta": parts, "finish_reason": end}]}

        def tool(**parts: Any) -> list[Json]:
            return [{"index": 0, **parts}]

        function = {"name": "shell", "arguments": '{"comm'}
        first = stream(
            delta(role="assistant", content="", reasoning="Let me "),
            delta(
                reasoning="look",
                reasoning_details=[{"index": 0, "type": "x", "data": "s"}],
            ),
            delta(tool_calls=tool(id="c1", type="function", function=function)),
            delta(tool_calls=tool(function={"arguments": 'and": "date"}'})),
            delta("tool_calls"),
            {"choices": [], "usage": {"prompt_tokens": 1}},
        )
        second = stream(
            delta(role="assistant", content="H"), delta("stop", content="i")
        )
        back = {"name": "shell", "arguments": '{"command":"date"}'}
        call = {"id": "c1", "type": "function", "function": back}
        return [first, second], [
            [{"role": "assistant", "reasoning": "Let me look", "tool_calls": [call]}],
            [{"role": "assistant", "content": "Hi"}],
        ]


class Anthropic(OpenAI):
    """The messages API. The cache mark moves to the last block of each call."""

    def user(self, text: str) -> Json:
        return {"role": "user", "content": [{"type": "text", "text": text}]}

    def request(self, *items: Json, instructions: str = "Be kind.") -> Json:
        copy = json.loads(json.dumps(items))
        copy[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        return {
            "model": "m",
            "max_tokens": 9,
            "system": instructions,
            "messages": copy,
            "tools": [{"name": "shell"}],
        }

    def result(self, text: str) -> Json:
        block = {"type": "tool_result", "tool_use_id": "c1", "content": text}
        return {"role": "user", "content": [block]}

    def answers(self) -> tuple[list[str], list[list[Json]]]:
        def block(index: int, start: Json, *deltas: Json) -> list[Json]:
            return [
                {"type": "content_block_start", "index": index, "content_block": start},
                *(
                    {"type": "content_block_delta", "index": index, "delta": d}
                    for d in deltas
                ),
            ]

        def done(*blocks: Json) -> str:
            message = {"role": "assistant", "content": [], "usage": {"input_tokens": 1}}
            return stream(
                {"type": "message_start", "message": message},
                *blocks,
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                {"type": "message_stop"},
            )

        thinking = {"type": "thinking", "thinking": "Look", "signature": "s"}
        call = {"type": "tool_use", "id": "c1", "name": "shell"}
        first = done(
            *block(
                0,
                {"type": "thinking", "thinking": "", "signature": ""},
                {"type": "thinking_delta", "thinking": "Look"},
                {"type": "signature_delta", "signature": "s"},
            ),
            *block(
                1,
                call | {"input": {}},
                {"type": "input_json_delta", "partial_json": '{"command": '},
                {"type": "input_json_delta", "partial_json": '"date"}'},
            ),
        )
        second = done(
            *block(
                0, {"type": "text", "text": ""}, {"type": "text_delta", "text": "Hi"}
            )
        )
        use = call | {"input": {"command": "date"}}
        return [first, second], [
            [{"role": "assistant", "content": [thinking, use]}],
            [{"role": "assistant", "content": [{"type": "text", "text": "Hi"}]}],
        ]


APIS = [OpenAI(), Completions(), Anthropic()]
each_api = pytest.mark.parametrize("api", APIS, ids=lambda a: type(a).__name__)


def play(*calls: tuple[Json, str]) -> Conversation:
    """The conversation of ``calls``. It also proves the promise of the page:
    each request and each answer comes back from the rows."""
    found = Conversation()
    for number, (request, text) in enumerate(calls):
        found.start(number, request)
        found.end(number, read_answer(text))
    for number, (request, text) in enumerate(calls):
        fork, row = next(
            (f, r)
            for f in found.forks
            for r in f.rows
            if r["type"] == "call" and r["number"] == number
        )
        assert [key_of(i) for i in history_at(fork, number)] == [
            key_of(i) for i in items_of(request)
        ]
        assert fork.head == head_of(request)
        assert row["settings"] == settings_of(request)
        assert row["output"] == read_answer(text).items
    return found


@each_api
def test_a_chat_with_a_tool_stays_one_fork(api: OpenAI) -> None:
    (one, two), (back, said) = api.answers()
    first = [api.user("What day is it?")]
    second = [*first, *back, api.result("Wednesday")]
    third = [*second, *said, api.user("Thanks")]

    found = play(
        (api.request(*first), one),
        (api.request(*second), two),
        (api.request(*third), two),
    )

    assert len(found.forks) == 1
    items = [r for r in found.forks[0].rows if r["type"] == "item"]
    assert {r["by"] for r in items} == {"agent"}
    # No part of the history shows twice.
    assert len(items) == len(items_of(api.request(*first))) + 2


@each_api
def test_a_cleared_tool_result_starts_a_fork(api: OpenAI) -> None:
    (one, two), (back, said) = api.answers()
    first = [api.user("What day is it?")]
    second = [*first, *back, api.result("Wednesday")]
    third = [*first, *back, api.result("[cleared]"), *said, api.user("Thanks")]

    found = play(
        (api.request(*first), one),
        (api.request(*second), two),
        (api.request(*third), two),
    )

    old, new = found.forks
    assert (new.parent, new.first_call) == (old.number, 2)
    assert new.why == ["1 earlier part is gone or changed"]
    marked = [r["item"] for r in new.rows if r.get("rewritten")]
    assert len(marked) == 1
    assert "[cleared]" in json.dumps(marked)
    # The parts that the model wrote keep their author.
    assert "program" not in {r.get("by") for r in new.rows}
    assert "Wednesday" in json.dumps(old.rows)


@each_api
def test_new_instructions_start_a_fork(api: OpenAI) -> None:
    (_, two), (_, said) = api.answers()
    first = [api.user("Hello")]
    second = api.request(*first, *said, api.user("Again"), instructions="Be short.")

    found = play((api.request(*first), two), (second, two))

    assert len(found.forks) == 2
    assert found.forks[1].parent == 0
    assert found.forks[1].why


@each_api
def test_the_old_instructions_continue_the_old_fork(api: OpenAI) -> None:
    (_, two), (_, said) = api.answers()
    one = [api.user("Hello")]
    more = [*one, *said, api.user("Again")]
    last = [*more, *said, api.user("Once more")]

    found = play(
        (api.request(*one), two),
        (api.request(*more, instructions="Be short."), two),
        (api.request(*last), two),
    )

    assert len(found.forks) == 2
    # The page follows the newest call, not the newest fork.
    assert found.current is found.forks[0]


@each_api
def test_a_failed_call_is_no_part_of_the_history(api: OpenAI) -> None:
    (_, two), _ = api.answers()
    request = api.request(api.user("Hello"))
    refused = json.dumps({"error": {"message": "Too many calls"}})

    found = play((request, refused), (request, two))

    (fork,) = found.forks
    calls = [r for r in fork.rows if r["type"] == "call"]
    assert [c["complete"] for c in calls] == [False, True]
    assert calls[0]["error"] == {"message": "Too many calls"}


@each_api
def test_a_stopped_answer_keeps_its_text(api: OpenAI) -> None:
    """The operator stops a turn: the stream has no end, and the agent forgets
    the turn."""
    (one, two), (_, said) = api.answers()
    first = [api.user("Hello")]
    second = [*first, *said, api.user("Work long")]
    half = one[: len(one) * 2 // 3]
    third = [*first, *said, api.user("What now?")]

    found = play(
        (api.request(*first), two),
        (api.request(*second), half),
        (api.request(*third), two),
    )

    old, new = found.forks
    assert new.parent == old.number
    assert not next(r for r in old.rows if r.get("number") == 1)["complete"]


def test_a_text_of_the_program_has_its_label() -> None:
    api = OpenAI()
    (_, two), _ = api.answers()
    note = {"role": "assistant", "content": "The turn failed."}
    refused = json.dumps({"error": {"message": "no"}})
    first = [api.user("Hello")]

    found = play(
        (api.request(*first), refused), (api.request(*first, note, api.user("Go")), two)
    )

    (fork,) = found.forks
    assert [r["by"] for r in fork.rows if r["type"] == "item"] == [
        "agent",
        "program",
        "agent",
    ]


def test_the_page_tells_of_reasoning_that_the_agent_drops() -> None:
    api = Completions()
    (one, two), (back, _) = api.answers()
    first = [api.user("What day is it?")]
    second = [*first, *back, api.result("Wednesday")]

    found = play((api.request(*first), one), (api.request(*second), two))

    calls = [r for r in found.forks[0].rows if r["type"] == "call"]
    assert [c.get("dropped") for c in calls] == [["reasoning_details"], None]


def test_an_answer_shows_while_it_arrives() -> None:
    item = {"type": "message", "role": "assistant", "content": []}
    text = stream(
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.output_text.delta", "output_index": 0, "delta": "Hel"},
        {"type": "response.output_text.delta", "output_index": 0, "delta": "lo"},
    )

    found = read_answer(text + 'data: {"type": "resp')

    assert found.items[0]["content"][0]["text"] == "Hello"
    assert not found.complete
