"""The channel contract with an agent program (TASK-261.2): the inbox, the
messages, the model relay and the traces work together.

The agent is ``helpers/stand_in_agent.py``. It knows only the channel API.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage, to_pusd
from helpers.stand_in_agent import StandIn, Turn, Work
from test_machine_models import ANTHROPIC_MODEL, _chat_reply, _json

# ``env`` is a fixture.
from test_machine_responses import MODEL as RESPONSES_MODEL
from test_machine_responses import PATH as RESPONSES
from test_machine_responses import TOKENS, _cached_anthropic
from test_machine_responses import _provider as _responses_provider
from test_machine_traces import MODEL, A, Env, env, span  # noqa: F401

CHAT = "/llm/openai/v1/chat/completions"
ANTHROPIC = "/llm/anthropic/v1/messages"
ACKED = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"


def _agent(env: Env, **work: Work) -> StandIn:  # noqa: F811
    async def call(
        method: str, path: str, body: Any, headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        status, raw, _ = await env.call(method, path, body, headers=headers)
        try:
            found = json.loads(raw) if raw else {}
        except ValueError:
            found = {"text": raw.decode()}  # A stream.
        return status, found

    async def export(
        trace: str, own: str, parent: str, name: str, attributes: dict[str, Any]
    ) -> None:
        await env.send(
            span(int(own, 16), trace=trace, parent=parent, name=name, **attributes)
        )

    return StandIn(call, export, work)


async def _messages(env: Env) -> list[dict[str, Any]]:  # noqa: F811
    status, raw, _ = await env.call("GET", "/messages")
    assert status == 200
    found: list[dict[str, Any]] = json.loads(raw)["messages"]
    return found


def _walk(spans: list[Any]) -> list[Any]:
    return [s for one in spans for s in (one, *_walk(one["children"]))]


async def test_a_message_gets_an_answer_and_its_trace_links(
    env: Env,  # noqa: F811
) -> None:
    env.upstream.reply = lambda _r: _json(200, _chat_reply())
    item = await env.item()
    steps: list[str] = []

    async def work(turn: Turn) -> None:
        body = {"model": MODEL, "messages": [{"role": "user", "content": "Hi"}]}
        assert (await turn.model(CHAT, body))[0] == 200
        steps.append(await turn.step("Check the machine"))
        assert (await turn.model(CHAT, body))[0] == 200
        await turn.answer("The machine", " runs.")

    await _agent(env, message=work).run()
    assert await env.one(ACKED) == 1
    asked, step, answer = await _messages(env)
    assert (asked["role"], asked["text"]) == ("operator", "Hi")
    assert (step["kind"], step["text"]) == ("step", "Check the machine")
    assert (answer["text"], answer["state"]) == ("The machine runs.", "final")
    assert answer["in_reply_to"] == item.id
    # An agent looks for an earlier answer with this read.
    _, raw, _ = await env.call("GET", f"/messages?after={item.id}&limit=200")
    assert [m["id"] for m in json.loads(raw)["messages"]] == [step["id"], answer["id"]]

    trace = await env.trace(item.trace_id)
    (root,) = trace["spans"]
    assert root["name"] == f"hagent.inbox_item {item.id}"
    (run,) = root["children"]
    assert run["name"] == "invoke_agent"
    chats = [s["span_id"] for s in _walk(run["children"]) if s["name"] == "chat"]
    assert len(chats) == 2
    # The step belongs to its tool call, each cost to its model span.
    records = {(r["type"], r["span_id"]) for r in trace["records"]}
    assert ("message", steps[0]) in records
    assert {("model_call", s) for s in chats} <= records
    assert trace["turn"]["model_calls"] == 2
    assert trace["turn"]["cost_usd"] > 0


async def test_an_answer_gets_a_reply_and_an_invocation_a_result(
    env: Env,  # noqa: F811
) -> None:
    question = {
        "text": "Is the tank full?",
        "title": "Tank",
        "choices": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
    }
    status, raw, _ = await env.call("POST", "/messages", question)
    assert status == 201
    asked_id = json.loads(raw)["id"]
    choice = {"message_id": asked_id, "choice": {"id": "a", "label": "Yes"}}
    put = await env.inbox.put(A, "answer", "operator", "Answer", choice)
    assert put.item is not None
    asked = await env.inbox.put(
        A,
        "invocation",
        "invocation",
        "Invocation",
        {"source": "invoke", "text": "Say thank you."},
        deadline=datetime.now(UTC) + timedelta(seconds=60),
    )
    assert asked.item is not None

    async def answer(turn: Turn) -> None:
        # The item names the question, and the channel has its text.
        path = f"/messages/{turn.item['data']['message_id']}"
        assert (await turn.agent.need("GET", path))["text"] == "Is the tank full?"
        await turn.answer("Thank you.")

    async def invoke(turn: Turn) -> str:
        assert turn.item["deadline"] is not None
        return "Thank you."

    await _agent(env, answer=answer, invocation=invoke).run()
    # ``acked`` of an invocation means that the channel took its result.
    assert await env.one(ACKED) == 2
    replies = [m for m in await _messages(env) if m["role"] == "agent"]
    assert [(m["text"], m["in_reply_to"]) for m in replies if m["in_reply_to"]] == [
        ("Thank you.", put.item.id)
    ]


async def test_a_decision_gets_an_answer_and_a_quiet_item_a_notice(
    env: Env,  # noqa: F811
) -> None:
    """TASK-210.34: the channel takes the answer to a decision, and a message
    with a title, a pin and a notice from an item that nobody waits for."""
    event = {"event": "definition_changed", "version": 2, "fields": ["skills"]}
    decision = {"request_id": "req-1", "decision": "approved"}
    items = [
        await env.inbox.put(A, kind, cause, kind, data)
        for kind, cause, data in (
            ("wake", "app", event),
            ("peer", "peer", {"text": "It is cold."}),
            ("request_decision", "request", decision),
        )
    ]

    async def quiet(turn: Turn) -> None:
        assert turn.item["data"]["fields"] == ["skills"]

    async def tell(turn: Turn) -> None:
        told = {"text": "It is 4 degrees.", "title": "Outdoor", "pin": True}
        body = {**told, "notify": "normal", **turn.reply()}
        await turn.agent.need("POST", "/messages", body)

    async def decided(turn: Turn) -> None:
        await turn.answer("The garden has 4 degrees.")

    await _agent(env, wake=quiet, peer=tell, request_decision=decided).run()
    assert await env.one(ACKED) == 3
    message, answer = await _messages(env)
    assert items[1].item is not None
    assert items[2].item is not None
    assert (answer["text"], answer["in_reply_to"]) == (
        "The garden has 4 degrees.",
        items[2].item.id,
    )
    assert message["in_reply_to"] == message["started_by"] == items[1].item.id
    assert (message["title"], message["pin"]["open"]) == ("Outdoor", True)


# -------------------------------------------------------- the model calls


async def test_a_turn_with_the_responses_api_has_its_cost(
    env: Env,  # noqa: F811
) -> None:
    """TASK-210.36."""
    env.upstream.reply = _responses_provider
    item = await env.item()
    model = RESPONSES_MODEL.removeprefix("openai/")

    async def work(turn: Turn) -> None:
        body: dict[str, Any] = {"model": model, "stream": True, "store": False}
        for part in ({"role": "user", "content": "Hi"}, _tool_output()):
            status, _ = await turn.model(RESPONSES, {**body, "input": [part]})
            assert status == 200
        await turn.answer("It is 4 degrees.")

    await _agent(env, message=work).run()
    assert {r.url.path for r in env.upstream.seen} == {"/v1/responses"}
    prices = env.providers.component.meter.prices
    cost = to_pusd(prices.cost("openai", model, TOKENS).usd)
    rows = await env.providers.calls()
    assert len(rows) == 2
    for row in rows:
        assert (row["status"], row["cost_pusd"]) == ("ok", cost)
        assert (row["input_tokens"], row["cache_read_tokens"]) == (1000, 600)
        assert (row["output_tokens"], row["reasoning_tokens"]) == (50, 30)
    turn = (await env.trace(item.trace_id))["turn"]
    assert turn["model_calls"] == 2
    assert turn["cost_usd"] == pytest.approx(cost * 2 / 10**12)


def _tool_output() -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": "call_1", "output": "4"}


async def _marked_turn(env: Env) -> str:  # noqa: F811
    """Two Anthropic calls with a cache mark of one hour. Return the trace."""
    env.upstream.reply = _cached_anthropic
    item = await env.item()

    async def work(turn: Turn) -> None:
        messages: list[dict[str, Any]] = [{"role": "user", "content": "Hi"}]
        for more in ([], [{"role": "assistant", "content": "4"}, messages[0]]):
            body = {
                "model": ANTHROPIC_MODEL,
                "max_tokens": 100,
                "stream": True,
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
                "messages": messages + more,
            }
            assert (await turn.model(ANTHROPIC, body))[0] == 200

    await _agent(env, message=work).run()
    assert item.trace_id is not None
    return item.trace_id


async def test_the_records_show_the_prompt_cache(env: Env) -> None:  # noqa: F811
    """TASK-210.37: the channel passes the marks on, and the records have the
    cache tokens at their own prices."""
    trace = await env.trace(await _marked_turn(env))
    mark = {"type": "ephemeral", "ttl": "1h"}
    assert [env.upstream.body(n)["cache_control"] for n in (0, 1)] == [mark] * 2
    prices = env.providers.component.meter.prices
    rates = prices.cost("anthropic", ANTHROPIC_MODEL, TokenUsage()).rates
    assert rates is not None
    rows = await env.providers.calls()
    tokens = [(0, 4000), (4000, 100)]
    assert [(r["cache_read_tokens"], r["cache_write_tokens"]) for r in rows] == tokens
    for row, (read, write) in zip(rows, tokens, strict=True):
        usd = 3 * rates.input + read * rates.cache_read_rate + 20 * rates.output
        assert row["cost_pusd"] == to_pusd((usd + write * 2 * rates.input) / 10**6)
        assert (row["cache_lifetime"], row["status"]) == ("1h", "ok")
    assert trace["turn"]["model_calls"] == 2


async def test_a_small_budget_makes_the_lifetime_of_a_mark_shorter(
    env: Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-210.37: the turn ends with no more requests than before."""
    meter = env.providers.component.meter
    real = meter.fits

    async def fits(spec: CallSpec, estimate: TokenUsage) -> bool:
        named = spec.cache.lifetime if spec.cache else None
        return named != "1h" and await real(spec, estimate)

    monkeypatch.setattr(meter, "fits", fits)
    await _marked_turn(env)
    marks = [env.upstream.body(n)["cache_control"] for n in (0, 1)]
    assert marks == [{"type": "ephemeral"}] * 2
    rows = await env.providers.calls()
    assert len(rows) == len(env.upstream.seen) == 2
    assert {(r["status"], r["cache_lifetime"]) for r in rows} == {("ok", "5m")}
