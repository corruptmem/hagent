"""Tests of the carried reasoning of earlier turns (task-60).

The chat model is a Pydantic AI ``FunctionModel`` with a profile that
supports encrypted reasoning and the reasoning context, as the OpenAI
GPT-5.6 and later profiles do. ``test_reasoning_wire.py`` checks the
OpenAI request bodies. No test calls a provider.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition, ModelRef
from hagent_app.pipeline.turns import TurnHistory, TurnInput, TurnRunner, TurnsConfig
from hagent_app.pipeline.turns.reasoning import Replay, capture, history_messages
from helpers.tools import Harness, harness
from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.usage import RequestUsage
from test_turns import NOW, STRUCTURED, Call, Reply, Script, final, text

PROFILE = cast(
    ModelProfile,
    {
        "openai_supports_encrypted_reasoning_content": True,
        "openai_responses_supports_reasoning_context": True,
    },
)
REF = ModelRef(provider="openai", model="chat-model")


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


def reasoned(value: str, n: int, size: int = 40) -> Reply:
    """A final answer with signed reasoning, as the Responses API gives."""
    return lambda _call: ModelResponse(
        parts=[
            ThinkingPart("", id=f"rs_{n}", signature="e" * size, provider_name="x"),
            TextPart(value, id=f"msg_{n}"),
        ],
        usage=RequestUsage(input_tokens=100, output_tokens=10),
        model_name="chat-model",
    )


def unsigned(value: str) -> Reply:
    return lambda _call: ModelResponse(
        parts=[ThinkingPart("thought", id="rs_x"), TextPart(value)]
    )


class Models:
    """A model factory: the chat script with a reasoning profile."""

    def __init__(self, chat: Script, *, profile: ModelProfile | None = PROFILE) -> None:
        self.chat = chat
        self.summary = Script(default=text("SUMMARY"))
        self.profile = profile

    def __call__(
        self, ref: ModelRef, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        if ref.model == "summary-model":
            return self.summary.model("summary")
        script = self.chat

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            call = Call(list(messages), info)
            script.calls.append(call)
            if script.replies:
                return script.replies.pop(0)(call)
            assert script.default is not None
            return script.default(call)

        return FunctionModel(respond, model_name=ref.model, profile=self.profile)


def runner(h: Harness, models: Models, **config: Any) -> TurnRunner:
    return TurnRunner(
        lambda: h.executor, TurnHistory(h.db), models, TurnsConfig(**config)
    )


async def make_agent(h: Harness, **changes: Any) -> Agent:
    changes.setdefault(
        "models",
        {
            "chat": {"provider": "openai", "model": "chat-model"},
            "summary": {"provider": "openai", "model": "summary-model"},
        },
    )
    return await h.agent(**changes)


async def change(h: Harness, agent: Agent, **fields: Any) -> Agent:
    """Store a new definition version with ``fields`` merged in."""
    data = agent.definition.to_data()
    for key, value in fields.items():
        section, _, name = key.partition("__")
        if name:
            data[section] = {**data[section], name: value}
        else:
            data[section] = value
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def stored(h: Harness, agent: Agent) -> list[tuple[str, int, str | None]]:
    """The kind, epoch and reasoning of each history entry."""

    def run(conn: sqlite3.Connection) -> list[tuple[str, int, str | None]]:
        return [
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT kind, epoch, reasoning FROM history_entries"
                " WHERE agent_id = ? ORDER BY seq",
                (agent.id,),
            )
        ]

    return await h.db.run(run)


def wire(call: Call) -> list[Any]:
    """The messages of a request in a comparable form (no timestamps)."""
    out: list[Any] = []
    for message in call.messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    content = part.content
                    items = [content] if isinstance(content, str) else content
                    out.append(
                        (
                            "user",
                            [
                                "<cache>" if isinstance(c, CachePoint) else c
                                for c in items
                            ],
                        )
                    )
        else:
            out.append(
                (
                    "response",
                    [
                        (
                            type(p).__name__,
                            getattr(p, "id", None),
                            str(getattr(p, "content", "")),
                        )
                        for p in message.parts
                    ],
                )
            )
    return out


def replay_ids(call: Call) -> list[str | None]:
    """The reasoning item IDs of the replayed responses."""
    return [
        p.id for r in replayed(call) for p in r.parts if isinstance(p, ThinkingPart)
    ]


def replayed(call: Call) -> list[ModelResponse]:
    """The replayed responses before the request of the turn."""
    return [m for m in call.messages if isinstance(m, ModelResponse)]


async def three_turns(h: Harness, models: Models, agent: Agent) -> TurnRunner:
    run = runner(h, models)
    for n in range(3):
        models.chat.replies.append(reasoned(f"answer {n}", n))
        await run.run_turn(agent, TurnInput("invoke", data={"n": n}, now=NOW))
    return run


# ------------------------------------------------- AC1: replay


async def test_later_turns_get_the_reasoning_after_the_entry(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    await three_turns(h, models, agent)
    first, second, third = models.chat.calls
    assert replayed(first) == []
    # Turn 2: the entry of turn 1, then its final response with reasoning.
    [response] = replayed(second)
    thinking = response.parts[0]
    assert isinstance(thinking, ThinkingPart)
    assert thinking.signature == "e" * 40
    assert thinking.id == "rs_0"
    assert isinstance(response.parts[1], TextPart)
    assert response.parts[1].content == "answer 0"
    history_request = second.messages[0]
    assert isinstance(history_request, ModelRequest)
    entry = cast(UserPromptPart, history_request.parts[0]).content
    assert isinstance(entry, list)
    assert "answer 0" in str(entry[-1])
    # Turn 3: both earlier turns, in order.
    assert replay_ids(third) == ["rs_0", "rs_1"]


async def test_replay_keeps_the_prompt_prefix(h: Harness) -> None:
    """AC2: each request repeats the history messages of the request before."""
    agent = await make_agent(h)
    models = Models(Script())
    await three_turns(h, models, agent)
    first, second, third = (wire(c) for c in models.chat.calls)
    # The history part of turn 2 (all but its own user message) starts
    # turn 3, and turn 3 adds only at the end.
    assert third[: len(second) - 1] == second[:-1]
    # The entry of turn 1 starts the user message of turn 2 and turn 3.
    assert second[0][1][0] == third[0][1][0]
    # Turn 1 had no history: one user message, as before task-60.
    assert len(first) == 1


async def test_model_change_falls_back_to_text_entries(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    other = await change(
        h, agent, models__chat={"provider": "openai", "model": "other-model"}
    )
    models.chat.replies.append(text("plain"))
    await run.run_turn(other, TurnInput("invoke", now=NOW))
    call = models.chat.calls[-1]
    assert replayed(call) == []
    # The old shape: one user message, the entries, a cache point, the
    # invocation.
    [message] = call.messages
    assert isinstance(message, ModelRequest)
    content = cast(UserPromptPart, message.parts[-1]).content
    assert isinstance(content, list)
    assert sum(isinstance(c, CachePoint) for c in content) == 1


async def test_unsupported_profile_stores_and_replays_nothing(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script(), profile=None)
    await three_turns(h, models, agent)
    assert all(r is None for _k, _e, r in await stored(h, agent))
    assert all(replayed(c) == [] for c in models.chat.calls)


async def test_missing_signature_keeps_no_reasoning(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script(replies=[unsigned("one"), text("two")]))
    run = runner(h, models)
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert all(r is None for _k, _e, r in await stored(h, agent))
    assert replayed(models.chat.calls[1]) == []


async def test_structured_result_keeps_no_reasoning(h: Harness) -> None:
    """A final tool call (the output tool) needs its tool return: no replay."""
    agent = await make_agent(h, result={"type": "structured", "schema": STRUCTURED})
    models = Models(Script(replies=[final({"target": 20})]))
    await runner(h, models).run_turn(agent, TurnInput("invoke", now=NOW))
    assert all(r is None for _k, _e, r in await stored(h, agent))


async def test_failed_turn_keeps_no_reasoning(h: Harness) -> None:
    agent = await make_agent(h)

    def broken(_call: Call) -> ModelResponse:
        msg = "model down"
        raise RuntimeError(msg)

    models = Models(Script(replies=[broken]))
    await runner(h, models).run_turn(agent, TurnInput("invoke", now=NOW))
    assert all(r is None for _k, _e, r in await stored(h, agent))


async def test_turn_records_exclude_the_replayed_history(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = runner(h, models)
    models.chat.replies.append(reasoned("one", 0))
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    models.chat.replies.append(reasoned("two", 1))
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    # One request of this turn, with its own usage only.
    assert result.usage.requests == 1
    assert result.usage.input_tokens == 100
    record = await TurnHistory(h.db).get(result.turn_id)
    assert record is not None
    text_json = json.dumps(record.messages)
    assert "rs_0" not in text_json
    assert "rs_1" in text_json


# ------------------------------------------------- AC3: bounds, epochs


async def test_turn_bound_skips_a_large_response(h: Harness) -> None:
    agent = await make_agent(h, history={"reasoning_turn_max_chars": 3_000})
    models = Models(
        Script(replies=[reasoned("big", 0, size=5_000), reasoned("s", 1, size=100)])
    )
    run = runner(h, models)
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    reasoning = [r for _k, _e, r in await stored(h, agent)]
    assert reasoning[-2] is None
    assert reasoning[-1] is not None
    assert len(reasoning[-1]) <= 3_000


async def test_epoch_bound_stops_new_reasoning_but_keeps_old(h: Harness) -> None:
    """The cap applies at write time, so a stored replay is never dropped."""
    agent = await make_agent(h)
    models = Models(Script(replies=[reasoned("answer 0", 0)]))
    run = runner(h, models)
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    [one] = [r for _k, _e, r in await stored(h, agent) if r is not None]
    # Room for two stored responses of this size, not for three.
    agent = await change(
        h, agent, history__reasoning_epoch_max_chars=len(one) * 2 + len(one) // 2
    )
    for n in (1, 2):
        models.chat.replies.append(reasoned(f"answer {n}", n))
        await run.run_turn(agent, TurnInput("invoke", now=NOW))
    reasoning = [r for k, _e, r in await stored(h, agent) if k == "turn"]
    assert [r is not None for r in reasoning] == [True, True, False]
    models.chat.replies.append(reasoned("answer 3", 3))
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    # Turn 4 still replays the first two turns.
    assert replay_ids(models.chat.calls[-1]) == ["rs_0", "rs_1"]


async def test_zero_bound_turns_the_replay_off(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    off = await change(h, agent, history__reasoning_epoch_max_chars=0)
    models.chat.replies.append(text("plain"))
    await run.run_turn(off, TurnInput("invoke", now=NOW))
    assert replayed(models.chat.calls[-1]) == []
    assert [r for _k, _e, r in await stored(h, agent)][-1] is None


async def test_new_epoch_drops_the_reasoning(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    change_ = await run.start_epoch(agent)
    assert change_.summary == "SUMMARY"
    models.chat.replies.append(reasoned("after", 9))
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    call = models.chat.calls[-1]
    assert replayed(call) == []
    assert "SUMMARY" in json.dumps(wire(call))
    entries = await stored(h, agent)
    epoch = max(e for _k, e, _r in entries)
    new = [(k, r) for k, e, r in entries if e == epoch]
    # The summary and the carried messages keep no reasoning. The first
    # turn of the new epoch stores its own.
    assert new[0][0] == "summary"
    assert all(r is None for _k, r in new[:-1])
    assert new[-1][0] == "turn"
    assert new[-1][1] is not None


# ------------------------------------------------- forks and dry runs


async def test_fork_gets_the_reasoning_and_writes_none(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    before = await stored(h, agent)
    models.chat.replies.append(reasoned("fork result", 7))
    await run.run_turn(
        agent, TurnInput("fork", data={"text": "check"}, fork=True, now=NOW)
    )
    call = models.chat.calls[-1]
    assert replay_ids(call) == ["rs_0", "rs_1", "rs_2"]
    assert await stored(h, agent) == before


async def test_dry_run_reads_the_reasoning_and_writes_none(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    before = await stored(h, agent)
    models.chat.replies.append(reasoned("dry", 8))
    await run.run_turn(agent, TurnInput("invoke", dry_run=True, now=NOW))
    assert len(replayed(models.chat.calls[-1])) == 3
    assert await stored(h, agent) == before


# ------------------------------------------------- helpers


def test_history_messages_without_replays_is_the_old_shape() -> None:
    model = FunctionModel(lambda *_: ModelResponse(parts=[]), profile=PROFILE)
    built = history_messages(["a", "b"], [None, None], REF, model)
    assert built.messages == ()
    assert built.tail == ("a", "b")


def test_bad_column_value_is_ignored() -> None:
    assert Replay.from_json("not json") is None
    assert Replay.from_json('{"provider": "openai"}') is None
    assert Replay.from_json(None) is None


def test_capture_needs_a_text_answer() -> None:
    model = FunctionModel(lambda *_: ModelResponse(parts=[]), profile=PROFILE)
    call = ModelResponse(
        parts=[
            ThinkingPart("", id="rs_1", signature="sig"),
            ToolCallPart("look", {}, tool_call_id="c1"),
        ]
    )
    assert capture([call], REF, model) is None
    only = ModelResponse(parts=[ThinkingPart("", id="rs_1", signature="sig")])
    assert capture([only], REF, model) is None


# The size query of the ADR (measurement plan, step 1). It reads the turn
# traces, so it shows the size that turns would store before the release.
SIZE_QUERY = """
SELECT t.agent_id, t.epoch, COUNT(*) AS ok_turns,
  SUM(json_extract(t.messages, '$[#-1].kind') = 'response') AS text_answers,
  SUM(LENGTH(json_extract(t.messages, '$[#-1]'))) AS last_chars,
  MAX(LENGTH(json_extract(t.messages, '$[#-1]'))) AS max_last_chars,
  SUM((SELECT SUM(LENGTH(json_extract(p.value, '$.signature')))
       FROM json_each(t.messages, '$[#-1].parts') AS p
       WHERE json_extract(p.value, '$.part_kind') = 'thinking')) AS signature_chars
FROM turns AS t
WHERE t.status = 'ok' AND t.dry_run = 0 AND t.messages IS NOT NULL
GROUP BY t.agent_id, t.epoch
"""


async def test_adr_size_query_reads_the_traces(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    await three_turns(h, models, agent)
    rows = await h.db.run(lambda c: c.execute(SIZE_QUERY).fetchall())
    [row] = rows
    assert row["ok_turns"] == 3
    assert row["text_answers"] == 3
    assert row["signature_chars"] == 3 * 40
    assert row["max_last_chars"] > 40
