"""TASK-281.3: the chat of the page with the model calls (``conversation.py`` of the
playground) is the same content as the calls."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playground_programs import load

conversation = load("conversation")
Conversation = conversation.Conversation
key_of, items_of = conversation.key_of, conversation.items_of
read_answer = conversation.read_answer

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


def play(*calls: tuple[Json, str]) -> Any:
    """The conversation of ``calls``. It also proves the promise of the page:
    each request and each answer comes back from the rows."""
    found = Conversation()
    for number, (request, text) in enumerate(calls):
        found.start(number, request)
        found.end(number, read_answer(text))
    for number, (request, text) in enumerate(calls):
        fork, row = next(
            (f, r)
            for f in found.forks.values()
            for r in f.rows
            if r["type"] == "call" and r["number"] == number
        )
        assert [key_of(i) for i in conversation.history_at(fork.rows, number)] == [
            key_of(i) for i in items_of(request)
        ]
        assert fork.head == conversation.head_of(request)
        assert row["settings"] == conversation.settings_of(request)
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

    old, new = found.forks.values()
    assert (new.parent, new.first_call) == (old.number, 2)
    assert new.why == ["1 earlier part is gone or changed"]
    marked = [r["item"] for r in new.rows if r.get("rewritten")]
    assert len(marked) == 1
    assert "[cleared]" in json.dumps(marked)
    # The parts that the model wrote keep their author.
    assert "program" not in {r.get("by") for r in new.rows}
    assert "Wednesday" in json.dumps(old.rows)
