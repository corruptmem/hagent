"""Tests of the model choice of one chat message (TASK-161).

The operator can choose the model and the reasoning effort of one chat
message (``chat/model_choice.py``, ``code/message_model.py``). The tests
prove:

- the route checks the form (400) and the choice (422): the app must know
  the model, the installation list must allow it, and the model profile
  must list the effort. A refused choice never reaches the router, so it
  never reaches a provider (the scope rule of ``AGENTS.md``);
- only a code agent takes a choice;
- the message keeps the choice, and the turn uses it as its chat model;
- a turn checks the choice again, so a model that the installation no
  longer allows falls back to the definition;
- a message joins a running turn only with the same choice; another
  message waits for the next turn.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.chat import component as chat_component
from hagent_app.chat.model_choice import Choice, ModelChoiceCheck, parse
from hagent_app.code.message_model import (
    first_model,
    hold_other_models,
    message_model,
    wake_model,
    with_chat_model,
)
from hagent_app.code.waker import (
    OPERATOR_STOPPED,
    STOP_COMPACTING,
    STOP_ENDING,
    STOP_IDLE,
    TurnOutcome,
)
from hagent_app.code.wakes import Wake
from hagent_app.http.errors import ApiError
from hagent_app.storage import Database
from helpers.wait import WAIT_SECONDS, wait_until
from test_chat import Env as ChatEnv
from test_chat import chat_env
from test_code_conversation import Rig, rig
from test_code_wakes import Env, InboxStarter, _inbox, _make_env

__all__ = ["rig"]

KNOWN = {("openai", "chat-model"), ("openai", "big-model"), ("openai", "banned")}
EFFORTS = {("openai", "big-model"): ("low", "medium", "high")}
CHOICE = {"provider": "openai", "model": "big-model", "reasoning_effort": "high"}


def _check() -> ModelChoiceCheck:
    return ModelChoiceCheck(
        known=lambda p, m: (p, m) in KNOWN,
        allowed=lambda _p, m, _kind: m != "banned",
        efforts=lambda p, m: EFFORTS.get((p, m), ()),
    )


# ------------------------------------------------------------- the form


def test_parse_takes_a_model_and_an_effort() -> None:
    body = {"text": "x", "model": {"provider": "openai", "model": "m"}}
    assert parse(body) == Choice("openai", "m", None)
    assert parse({"reasoning_effort": "low"}) == Choice(None, None, "low")
    assert parse({"model": None, "reasoning_effort": None}).empty


@pytest.mark.parametrize(
    "body",
    [
        {"model": "openai/m"},
        {"model": {"provider": "other", "model": "m"}},
        {"model": {"provider": "openai", "model": ""}},
        {"model": {"provider": "openai", "model": "m" * 201}},
        {"reasoning_effort": "max"},
        {"reasoning_effort": 3},
    ],
)
def test_parse_refuses_a_bad_form(body: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as err:
        parse(body)
    assert (err.value.status, err.value.code) == (400, "invalid_body")


# ------------------------------------------------------------ the check


def test_the_check_gives_the_stored_form() -> None:
    check = _check()
    stored = check(
        Choice("openai", "big-model", "high"),
        ("openai", "chat-model"),
        code=True,
        kind="code",
    )
    assert stored == CHOICE
    assert check(Choice(), ("openai", "chat-model"), code=True, kind="code") is None


def test_an_effort_alone_applies_to_the_chat_model_of_the_definition() -> None:
    stored = _check()(
        Choice(None, None, "low"), ("openai", "chat-model"), code=True, kind="code"
    )
    assert stored == {
        "provider": "openai",
        "model": "chat-model",
        "reasoning_effort": "low",
    }


@pytest.mark.parametrize(
    ("choice", "code"),
    [
        (Choice("openai", "nobody-knows-it", None), "model_unknown"),
        (Choice("openai", "banned", None), "model_not_allowed"),
        (Choice("openai", "big-model", "minimal"), "effort_unsupported"),
    ],
)
def test_the_check_refuses_a_choice_of_the_app(choice: Choice, code: str) -> None:
    with pytest.raises(ApiError) as err:
        _check()(choice, ("openai", "chat-model"), code=True, kind="code")
    assert (err.value.status, err.value.code) == (422, code)


def test_only_a_code_agent_takes_a_choice() -> None:
    with pytest.raises(ApiError) as err:
        _check()(
            Choice("openai", "big-model", None),
            ("openai", "chat-model"),
            code=False,
            kind="pipeline",
        )
    assert (err.value.status, err.value.code) == (422, "model_choice_unsupported")


# ------------------------------------------------------------ the route


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ChatEnv]:
    monkeypatch.setattr(chat_component, "ModelChoiceCheck", _check)
    async with chat_env(tmp_path) as value:
        yield value


CODE_MODELS = {"chat": {"provider": "openai", "model": "chat-model"}}


async def _invocations(env: ChatEnv) -> list[Any]:
    return await env.a.h.db.run(
        lambda c: c.execute("SELECT id, request FROM invocations").fetchall()
    )


async def test_the_route_refuses_a_bad_form(env: ChatEnv) -> None:
    agent = await env.agent()
    status, body = await env.post(
        env.url(agent.id, "/messages"), {"text": "hi", "reasoning_effort": "max"}
    )
    assert status == 400, body
    assert await _invocations(env) == []


async def test_a_pipeline_agent_refuses_a_choice(env: ChatEnv) -> None:
    agent = await env.agent()
    status, body = await env.post(
        env.url(agent.id, "/messages"),
        {"text": "hi", "model": {"provider": "openai", "model": "big-model"}},
    )
    assert status == 422, body
    assert body["error"]["code"] == "model_choice_unsupported"
    assert await _invocations(env) == []


@pytest.mark.parametrize(
    ("model", "code"),
    [("nobody-knows-it", "model_unknown"), ("banned", "model_not_allowed")],
)
async def test_an_unknown_or_banned_model_never_reaches_the_router(
    env: ChatEnv, model: str, code: str
) -> None:
    """Scope: the route refuses the choice before the router, so no turn and
    no provider call can use it."""
    agent = await env.agent(kind="code", models=CODE_MODELS)
    status, body = await env.post(
        env.url(agent.id, "/messages"),
        {"text": "hi", "model": {"provider": "openai", "model": model}},
    )
    assert status == 422, body
    assert body["error"]["code"] == code
    assert await _invocations(env) == []
    assert env.models.agents == []


async def test_a_code_agent_keeps_the_choice_in_the_caller_data(env: ChatEnv) -> None:
    agent = await env.agent(kind="code", models=CODE_MODELS)
    status, body = await env.post(
        env.url(agent.id, "/messages"),
        {
            "text": "hi",
            "model": {"provider": "openai", "model": "big-model"},
            "reasoning_effort": "high",
        },
    )
    assert status == 202, body
    row = await env.router.get(body["invocation_id"])
    assert row is not None
    assert row["request"]["caller"] == {"chat": True, "model": CHOICE}


# ------------------------------------------------------------- the wake


def _message(
    ident: str, at: str, model: dict[str, Any] | None = None
) -> dict[str, Any]:
    message: dict[str, Any] = {"invocation_id": ident, "text": ident, "at": at}
    if model is not None:
        message["model"] = model
    return message


def test_the_helpers_read_and_split_the_choices() -> None:
    wake = Wake()
    wake.add_chat(_message("b", "2026-12-05T10:01:00", CHOICE))
    wake.add_chat(_message("a", "2026-12-05T10:00:00"))
    assert first_model(wake) is None
    assert wake_model(wake) == CHOICE
    assert message_model({"model": "x"}) is None
    held = hold_other_models(wake, None)
    assert [m["invocation_id"] for m in held] == ["b"]
    assert [m["invocation_id"] for m in wake.chat] == ["a"]


@pytest.fixture
async def wenv(tmp_path: Path) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    built = _make_env(db, tmp_path)
    await built.waker.load()
    yield built
    await built.waker.close()
    await db.close()


async def test_a_message_with_the_same_choice_joins_the_running_turn(
    wenv: Env,
) -> None:
    starter = _inbox(wenv)
    agent = await wenv.agent()
    first = await wenv.waker.send_chat(agent.id, "inv-1", "one", model=CHOICE)
    await asyncio.sleep(0)
    assert wenv.waker.running(agent.id)
    await wenv.waker.send_chat(agent.id, "inv-2", "two", model=CHOICE)
    starter.ready.set()
    await asyncio.wait_for(first, WAIT_SECONDS)
    await wenv.waker.idle()
    [(_, wake, _)] = starter.turns
    assert [m["invocation_id"] for m in wake.chat] == ["inv-1", "inv-2"]
    assert wake_model(wake) == CHOICE


async def test_a_message_with_another_choice_waits_for_the_next_turn(
    wenv: Env,
) -> None:
    starter = _inbox(wenv)
    starter.outcome = TurnOutcome(reply="ok")
    agent = await wenv.agent()
    first = await wenv.waker.send_chat(agent.id, "inv-1", "one")
    await asyncio.sleep(0)
    assert wenv.waker.running(agent.id)
    second = await wenv.waker.send_chat(agent.id, "inv-2", "two", model=CHOICE)
    starter.ready.set()
    await asyncio.wait_for(first, WAIT_SECONDS)
    await asyncio.wait_for(second, WAIT_SECONDS)
    await wenv.waker.idle()
    # The first turn did not take the message with another model.
    assert starter.joined[0] is None
    assert [[m["invocation_id"] for m in t[1].chat] for t in starter.turns] == [
        ["inv-1"],
        ["inv-2"],
    ]
    assert wake_model(starter.turns[1][1]) == CHOICE
    assert (await wenv.pending(agent)).empty()


async def test_a_new_turn_takes_the_choice_of_the_oldest_message(wenv: Env) -> None:
    wenv.starter.gate = asyncio.Event()
    agent = await wenv.agent()
    await wenv.waker.trigger(agent.id, {"id": "r1"})
    await wenv.waker.tick()
    await asyncio.sleep(0)
    # Both messages wait while the first turn runs.
    a = await wenv.waker.send_chat(agent.id, "inv-a", "a", model=CHOICE)
    wenv.clock.advance(seconds=1)
    b = await wenv.waker.send_chat(agent.id, "inv-b", "b")
    wenv.starter.gate.set()
    await asyncio.wait_for(a, WAIT_SECONDS)
    await asyncio.wait_for(b, WAIT_SECONDS)
    await wenv.waker.idle()
    chats = [[m["invocation_id"] for m in t[1].chat] for t in wenv.starter.turns]
    assert chats == [[], ["inv-a"], ["inv-b"]]


# ------------------------------------------------------------- the turn


async def test_the_turn_uses_the_choice_as_its_chat_model(rig: Rig) -> None:
    agent = await rig.agent()
    wake = Wake()
    wake.add_chat(_message("inv-1", "2026-12-05T10:00:00", CHOICE))
    outcome = await rig.turn(agent, wake)
    assert outcome.ok, outcome.error
    models = {model for model, _ in rig.script.refs}
    assert "big-model" in models
    assert agent.definition.models.chat.model not in models
    changed = with_chat_model(agent, CHOICE)
    assert changed.definition.models.chat.reasoning_effort == "high"
    assert changed.definition.models.summary == agent.definition.models.summary


async def test_a_choice_that_is_no_longer_allowed_falls_back(rig: Rig) -> None:
    rig.runner.parts.model_usable = lambda _p, m: m != "big-model"
    agent = await rig.agent()
    wake = Wake()
    wake.add_chat(_message("inv-1", "2026-12-05T10:00:00", CHOICE))
    outcome = await rig.turn(agent, wake)
    assert outcome.ok, outcome.error
    models = {model for model, _ in rig.script.refs}
    assert "big-model" not in models
    assert agent.definition.models.chat.model in models


# ---------------------------------------------------- the operator stop


async def test_the_operator_stop_ends_the_turn_and_puts_nothing_back(
    wenv: Env,
) -> None:
    """The Stop button of the chat (TASK-161): the turn ends, its chat
    message ends with an error, and no reason waits for a new turn."""
    wenv.starter.gate = asyncio.Event()
    agent = await wenv.agent()
    await wenv.waker.trigger(agent.id, {"id": "r1"})
    future = await wenv.waker.send_chat(agent.id, "inv-1", "one")
    await asyncio.sleep(0)
    assert wenv.waker.running(agent.id)
    assert await wenv.waker.stop_by_operator(agent.id) is None
    reply = await asyncio.wait_for(future, WAIT_SECONDS)
    assert (reply.ok, reply.error) == (False, OPERATOR_STOPPED)
    assert (await wenv.pending(agent)).empty()
    assert not wenv.waker.running(agent.id)
    assert await wenv.waker.stop_by_operator(agent.id) == STOP_IDLE


@dataclass
class _JoinThenWait(InboxStarter):
    """The first turn takes the new reasons once (``deliver``), then waits
    for ``hold``. The later turns end at once."""

    hold: asyncio.Event = field(default_factory=asyncio.Event)

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        outcome = await super().__call__(agent, wake, turn_id)
        if len(self.turns) == 1:
            await self.hold.wait()
        return outcome


async def test_the_operator_stop_puts_back_a_message_that_joined(wenv: Env) -> None:
    """Review nit 4: a message that joined the running turn after its start
    (a pin reply, for example) goes back and starts the next turn. The
    message that started the stopped turn ends with the stop error."""
    starter = _JoinThenWait(outcome=TurnOutcome(reply="the answer"), waker=wenv.waker)
    wenv.waker.starter = starter
    agent = await wenv.agent()
    first = await wenv.waker.send_chat(agent.id, "inv-1", "one")
    await asyncio.sleep(0)
    assert wenv.waker.running(agent.id)
    second = await wenv.waker.send_chat(agent.id, "inv-2", "two")
    starter.ready.set()
    await wait_until(lambda: bool(starter.joined))
    [joined] = starter.joined
    assert joined is not None
    assert [m["invocation_id"] for m in joined.chat] == ["inv-2"]
    assert await wenv.waker.stop_by_operator(agent.id) is None
    reply = await asyncio.wait_for(first, WAIT_SECONDS)
    assert (reply.ok, reply.error) == (False, OPERATOR_STOPPED)
    reply = await asyncio.wait_for(second, WAIT_SECONDS)
    assert (reply.ok, reply.text) == (True, "the answer")
    await wenv.waker.idle()
    assert [[m["invocation_id"] for m in t[1].chat] for t in starter.turns] == [
        ["inv-1", "inv-2"],
        ["inv-2"],
    ]
    assert (await wenv.pending(agent)).empty()


async def test_the_operator_stop_does_not_stop_an_ending_turn(wenv: Env) -> None:
    """Review S3: a turn that returned and stores its result ends normally.
    The stop says ``ending`` and cancels nothing."""
    wenv.starter.gate = asyncio.Event()
    agent = await wenv.agent()
    future = await wenv.waker.send_chat(agent.id, "inv-1", "one")
    await asyncio.sleep(0)
    state = wenv.waker._state(agent.id)
    state.ending = True
    assert await wenv.waker.stop_by_operator(agent.id) == STOP_ENDING
    assert state.stop is None
    state.ending = False
    wenv.starter.gate.set()
    reply = await asyncio.wait_for(future, WAIT_SECONDS)
    assert reply.ok


async def test_the_operator_stop_does_not_cancel_a_compaction(wenv: Env) -> None:
    """Review S3: only a cache expiry compaction runs. The stop says
    ``compacting`` and does not cancel it."""
    wenv.starter.gate = asyncio.Event()
    agent = await wenv.agent()
    future = await wenv.waker.send_chat(agent.id, "inv-1", "one")
    await asyncio.sleep(0)
    state = wenv.waker._state(agent.id)
    state.compacting = True
    assert await wenv.waker.stop_by_operator(agent.id) == STOP_COMPACTING
    assert state.task is not None
    assert not state.task.cancelled()
    state.compacting = False
    wenv.starter.gate.set()
    assert (await asyncio.wait_for(future, WAIT_SECONDS)).ok


async def test_the_stop_route(wenv: Env) -> None:
    """Review S3: 404 for an unknown agent, 409 for a pipeline agent,
    ``stopped: false`` with the reason ``idle`` when no turn runs, and
    ``stopped: true`` for a running turn."""
    from aiohttp.test_utils import TestClient, TestServer  # noqa: PLC0415
    from hagent_app.code.api import CodeApi  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    agent = await wenv.agent()
    pipeline = await wenv.agent(kind="pipeline", name="Pipeline")
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(CodeApi(lambda: wenv.db, lambda: wenv.waker).routes())
    path = f"/api/agents/{agent.id}/conversation/stop"
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.post(f"/api/agents/{'0' * 32}/conversation/stop")
        assert resp.status == 404
        resp = await client.post(f"/api/agents/{pipeline.id}/conversation/stop")
        assert resp.status == 409
        assert (await resp.json())["error"]["code"] == "not_code_agent"
        resp = await client.post(path)
        assert resp.status == 200
        assert await resp.json() == {
            "agent_id": agent.id,
            "stopped": False,
            "reason": "idle",
        }
        wenv.starter.gate = asyncio.Event()
        future = await wenv.waker.send_chat(agent.id, "inv-1", "one")
        await asyncio.sleep(0)
        state = wenv.waker._state(agent.id)
        state.ending = True
        resp = await client.post(path)
        assert await resp.json() == {
            "agent_id": agent.id,
            "stopped": False,
            "reason": "ending",
        }
        state.ending = False
        resp = await client.post(path)
        assert await resp.json() == {"agent_id": agent.id, "stopped": True}
        reply = await asyncio.wait_for(future, WAIT_SECONDS)
        assert reply.error == OPERATOR_STOPPED


# ------------------------------------------------------- the effort


async def test_a_choice_of_the_default_model_keeps_the_definition_effort(
    rig: Rig,
) -> None:
    """Review nit 1: the operator picks the agent's own model and no effort.
    The turn keeps the effort of the definition, which the chip shows."""
    agent = await rig.agent(
        models={
            "chat": {
                "provider": "openai",
                "model": "gpt-5-mini",
                "reasoning_effort": "low",
            }
        }
    )
    same = {"provider": "openai", "model": "gpt-5-mini", "reasoning_effort": None}
    assert with_chat_model(agent, same).definition.models.chat.reasoning_effort == (
        "low"
    )
    # Another model with no effort sends no effort.
    other = {"provider": "openai", "model": "big-model", "reasoning_effort": None}
    assert with_chat_model(agent, other).definition.models.chat.reasoning_effort is (
        None
    )


async def test_an_effort_that_the_model_dropped_falls_back(rig: Rig) -> None:
    """Review nit 3: the turn checks the effort again at its start. An
    effort that the catalogue no longer lists falls back to the default
    effort."""
    rig.runner.parts.model_efforts = lambda _p, _m: ("low", "medium")
    agent = await rig.agent()
    wake = Wake()
    wake.add_chat(_message("inv-1", "2026-12-05T10:00:00", CHOICE))
    changed = rig.runner._message_model(agent, wake)
    assert changed.definition.models.chat.model == "big-model"
    assert changed.definition.models.chat.reasoning_effort is None
    # A listed effort stays.
    rig.runner.parts.model_efforts = lambda _p, _m: ("low", "high")
    changed = rig.runner._message_model(agent, wake)
    assert changed.definition.models.chat.reasoning_effort == "high"
