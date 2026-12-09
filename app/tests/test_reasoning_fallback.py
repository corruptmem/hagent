"""Tests of the fallback and the records of the carried reasoning (task-60).

A provider can refuse a request with replays. The turn then runs again
without them. When that retry succeeds, the epoch sends none from then
on. Each turn with replays records them in a compaction row. The models are Pydantic AI
``FunctionModel`` scripts. No test calls a provider.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.pipeline.turns import TurnHistory, TurnInput
from hagent_app.pipeline.turns.history import NewEntry
from hagent_app.pipeline.turns.reasoning import Replay, capture, refused_replay
from hagent_app.providers.errors import ProviderHTTPError
from helpers.tools import Harness, harness
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart, ThinkingPart
from pydantic_ai.models.function import FunctionModel
from test_reasoning_carry import (
    PROFILE,
    REF,
    Models,
    make_agent,
    reasoned,
    replayed,
    runner,
    stored,
    three_turns,
)
from test_turns import NOW, Call, Script, tool

REFUSAL = {"error": {"message": "the reasoning item cannot be verified"}}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


def refuse_replays(status: int = 400) -> Any:
    """A reply that refuses each request with replays, as a provider could."""

    def reply(call: Call) -> ModelResponse:
        if replayed(call):
            raise ModelHTTPError(status, "chat-model", REFUSAL)
        return reasoned("text form", 99)(call)

    return reply


async def compactions(h: Harness, turn_id: str) -> list[dict[str, Any]]:
    """The ``in_turn`` compaction details of one turn."""

    def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return [
            json.loads(r[0])
            for r in conn.execute(
                "SELECT detail FROM turn_compactions WHERE turn_id = ?"
                " AND kind = 'in_turn' ORDER BY id",
                (turn_id,),
            )
        ]

    return await h.db.run(run)


async def replays_off(h: Harness, agent_id: str) -> list[int]:
    """The ``replays_off`` flag of each epoch of the agent."""
    rows = await h.db.run(
        lambda c: c.execute(
            "SELECT replays_off FROM history_epochs WHERE agent_id = ? ORDER BY epoch",
            (agent_id,),
        ).fetchall()
    )
    return [int(r[0]) for r in rows]


# ------------------------------------------------- M1: refused replay


async def test_refused_replay_runs_again_and_turns_the_epoch_off(
    h: Harness,
) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    models.chat.default = refuse_replays()
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "ok"
    refused, retry = models.chat.calls[3:]
    assert len(replayed(refused)) == 3
    assert replayed(retry) == []
    # One record of the refusal, with the error.
    [row] = await compactions(h, result.turn_id)
    assert row["strategy"] == "replay_off"
    assert row["replays"] == 3
    assert row["retry_ok"] is True
    assert row["epoch_marked"] is True
    assert "ModelHTTPError" in row["error"]
    assert await replays_off(h, agent.id) == [1]
    # The turn stores no reasoning, because the epoch is off.
    assert (await stored(h, agent))[-1][2] is None
    # The next turn sends the text form at once: one request, no refusal.
    before = len(models.chat.calls)
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "ok"
    [only] = models.chat.calls[before:]
    assert replayed(only) == []
    assert await compactions(h, result.turn_id) == []


async def test_new_epoch_sends_replays_again(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    models.chat.default = refuse_replays()
    await run.run_turn(agent, TurnInput("invoke", now=NOW))
    await run.start_epoch(agent)
    models.chat.default = None
    for n in (5, 6):
        models.chat.replies.append(reasoned(f"answer {n}", n))
        await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert await replays_off(h, agent.id) == [1, 0]
    assert len(replayed(models.chat.calls[-1])) == 1


async def test_failed_retry_fails_the_turn_and_keeps_the_replays(
    h: Harness,
) -> None:
    """L6 and N8: the same 400 without replays shows that they did not cause it."""
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)

    def refuse(_call: Call) -> ModelResponse:
        raise ModelHTTPError(400, "chat-model", REFUSAL)

    models.chat.default = refuse
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "failed"
    assert result.stop_reason == "provider_error"
    # One request with replays and exactly one retry without them.
    refused, retry = models.chat.calls[3:]
    assert len(replayed(refused)) == 3
    assert replayed(retry) == []
    [row] = await compactions(h, result.turn_id)
    assert row["strategy"] == "replay_off"
    assert row["retry_ok"] is False
    assert row["epoch_marked"] is False
    assert await replays_off(h, agent.id) == [0]
    # The next turn sends the replays again.
    models.chat.default = None
    models.chat.replies.append(reasoned("answer 4", 4))
    before = len(models.chat.calls)
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "ok"
    [only] = models.chat.calls[before:]
    assert len(replayed(only)) == 3


async def test_fork_refusal_runs_again_and_marks_the_epoch(h: Harness) -> None:
    """L7: a fork marks the epoch too, so later forks send no refused request."""
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    before = await stored(h, agent)
    models.chat.default = refuse_replays()
    fork = TurnInput("fork", data={"text": "check"}, fork=True, now=NOW)
    result = await run.run_turn(agent, fork)
    assert result.status == "ok"
    refused, retry = models.chat.calls[3:]
    assert len(replayed(refused)) == 3
    assert replayed(retry) == []
    [row] = await compactions(h, result.turn_id)
    assert row["retry_ok"] is True
    assert row["epoch_marked"] is True
    assert await replays_off(h, agent.id) == [1]
    assert await stored(h, agent) == before
    # The next fork sends the text form at once.
    calls = len(models.chat.calls)
    result = await run.run_turn(agent, fork)
    assert result.status == "ok"
    [only] = models.chat.calls[calls:]
    assert replayed(only) == []


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_other_client_errors_do_not_run_again(h: Harness, status: int) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    models.chat.default = refuse_replays(status)
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "failed"
    assert result.stop_reason == "provider_error"
    assert len(models.chat.calls) == 4
    assert await replays_off(h, agent.id) == [0]


async def test_refusal_after_a_tool_call_does_not_run_again(h: Harness) -> None:
    """A tool can change HA, so the turn never runs again after one."""
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)

    def refuse(_call: Call) -> ModelResponse:
        raise ModelHTTPError(400, "chat-model", REFUSAL)

    models.chat.replies += [tool("memory.search", {"query": "x"}), refuse]
    result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert result.status == "failed"
    assert len(models.chat.calls) == 5
    assert await replays_off(h, agent.id) == [0]
    record = await TurnHistory(h.db).get(result.turn_id)
    assert record is not None
    assert len(record.tool_call_records) == 1


async def test_dry_run_runs_again_but_does_not_mark_the_epoch(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    before = await stored(h, agent)
    models.chat.default = refuse_replays()
    result = await run.run_turn(agent, TurnInput("invoke", dry_run=True, now=NOW))
    assert result.status == "ok"
    [row] = await compactions(h, result.turn_id)
    assert row["retry_ok"] is True
    assert row["epoch_marked"] is False
    assert await replays_off(h, agent.id) == [0]
    assert await stored(h, agent) == before


def test_refused_replay_classifies_the_errors() -> None:
    assert refused_replay(ModelHTTPError(400, "m", REFUSAL))
    assert refused_replay(ModelHTTPError(404, "m", REFUSAL))
    assert refused_replay(ModelHTTPError(413, "m", REFUSAL))
    assert refused_replay(ProviderHTTPError("bad request", 400))
    for status in (401, 403, 408, 429, 500, 503):
        assert not refused_replay(ModelHTTPError(status, "m", REFUSAL))
    assert not refused_replay(ProviderHTTPError("no connection"))
    assert not refused_replay(RuntimeError("other"))


# ------------------------------------------------- M2 and L2: the record


async def test_each_turn_with_replays_records_them(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = runner(h, models)
    ids = []
    for n in range(3):
        models.chat.replies.append(reasoned(f"answer {n}", n))
        result = await run.run_turn(agent, TurnInput("invoke", now=NOW))
        ids.append(result.turn_id)
    assert await compactions(h, ids[0]) == []
    [second] = await compactions(h, ids[1])
    [third] = await compactions(h, ids[2])
    assert second["strategy"] == "replay"
    assert (second["replays"], third["replays"]) == (1, 2)
    reasoning = [r for _k, _e, r in await stored(h, agent) if r is not None]
    lengths = [
        len(json.dumps(json.loads(r)["messages"], separators=(",", ":")))
        for r in reasoning
    ]
    assert second["replay_chars"] == lengths[0]
    assert third["replay_chars"] == sum(lengths[:2])
    # The entries in the message history, and the entries after the last
    # replay, which open the user message of the turn.
    assert third["history_entries"] + third["tail_entries"] == 2
    assert third["tail_entries"] == 0


def test_stored_replay_drops_the_response_provider_details() -> None:
    model = FunctionModel(lambda *_: ModelResponse(parts=[]), profile=PROFILE)
    response = ModelResponse(
        parts=[
            ThinkingPart("", id="rs_1", signature="sig", provider_name="openai"),
            TextPart("é", id="msg_1"),
        ],
        provider_details={"finish_reason": "completed", "input_transformations": []},
    )
    replay = capture([response], REF, model)
    assert replay is not None
    [loaded] = replay.load()
    assert isinstance(loaded, ModelResponse)
    assert loaded.provider_details is None
    # The column text and the read value have the same size (N7).
    again = Replay.from_json(replay.to_json())
    assert again is not None
    assert again.messages == replay.messages


# ------------------------------------------------- L1: epoch at write time


async def test_entry_of_an_older_epoch_keeps_no_reasoning(h: Harness) -> None:
    agent = await make_agent(h)
    models = Models(Script())
    run = await three_turns(h, models, agent)
    history = TurnHistory(h.db)
    old = await history.current_epoch(agent.id)
    assert old is not None
    await run.start_epoch(agent)

    async def append(turn_epoch: int) -> str | None:
        written = await history.append_entry(
            agent.id,
            NewEntry("turn", "entry", reasoning='{"x":1}'),
            reasoning_epoch_max_chars=10_000,
            turn_epoch=turn_epoch,
        )
        assert written is not None
        return written.reasoning

    # A turn that started in the old epoch writes into the new one, but
    # without its reasoning.
    assert await append(old.epoch) is None
    assert await append(old.epoch + 1) == '{"x":1}'
    await history.turn_replays_off(agent.id, old.epoch + 1)
    assert await append(old.epoch + 1) is None
