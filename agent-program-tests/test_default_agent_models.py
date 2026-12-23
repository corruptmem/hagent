"""The model calls of the default agent against the real relay and meter
(TASK-210.36, TASK-210.37, TASK-238)."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage, to_pusd
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_default_agent import (  # noqa: F401
    CHAT_MODEL,
    _agent,
    _until,
    python,
)
from test_machine_models import ANTHROPIC_MODEL, _chat_reply, _json, make_env  # noqa: F401
from test_machine_responses import (  # noqa: F401
    MODEL,
    TOKENS,
    Calls,
    _cached_anthropic,
    _provider,
    calls,
)
from test_machine_traces import Env as TraceEnv
from test_machine_traces import env  # noqa: F401


async def test_the_real_agent_works_with_the_responses_api(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
) -> None:
    env.upstream.reply = _provider
    item = await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, MODEL):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    assert json.loads(raw)["messages"][-1]["text"] == "It is 4 degrees."
    assert {r.url.path for r in env.upstream.seen} == {"/v1/responses"}
    first, second = (env.upstream.body(n) for n in (0, 1))
    for body in (first, second):
        assert (body["model"], body["store"]) == ("gpt-5.2", False)
        assert body["include"] == ["reasoning.encrypted_content"]
    kept = [i for i in second["input"] if i.get("type") == "reasoning"]
    assert [i["encrypted_content"] for i in kept] == ["encrypted-1"]

    cost = to_pusd(
        env.providers.component.meter.prices.cost("openai", "gpt-5.2", TOKENS).usd
    )
    rows = await env.providers.calls()
    assert len(rows) == 2
    for row in rows:
        assert (row["status"], row["cost_source"]) == ("ok", "price_table")
        assert row["cost_pusd"] == cost
        assert (row["input_tokens"], row["cache_read_tokens"]) == (1000, 600)
        assert (row["output_tokens"], row["reasoning_tokens"]) == (50, 30)
    turn = (await env.trace(item.trace_id))["turn"]
    assert turn["model_calls"] == 2
    assert turn["cost_usd"] == pytest.approx(cost * 2 / 10**12)


async def test_the_records_show_the_prompt_cache_of_an_anthropic_agent(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
) -> None:
    """TASK-210.37: the real agent sets the marks, the channel passes them on,
    and the records have the cache tokens at their own prices."""
    env.upstream.reply = _cached_anthropic
    item = await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, f"anthropic/{ANTHROPIC_MODEL}"):
        await _until(ended)
    mark = {"type": "ephemeral", "ttl": "1h"}
    for index in (0, 1):
        body = env.upstream.body(index)
        places = (body, body["tools"][-1], body["system"][-1])
        assert [place["cache_control"] for place in places] == [mark] * 3
        assert json.dumps(body).count('"cache_control"') == 3
    rates = env.providers.component.meter.prices.cost(
        "anthropic", ANTHROPIC_MODEL, TokenUsage()
    ).rates
    assert rates is not None
    rows = await env.providers.calls()
    tokens = [(0, 4000), (4000, 100)]
    assert [(r["cache_read_tokens"], r["cache_write_tokens"]) for r in rows] == tokens
    for row, (read, write) in zip(rows, tokens, strict=True):
        usd = 3 * rates.input + read * rates.cache_read_rate + 20 * rates.output
        assert row["cost_pusd"] == to_pusd((usd + write * 2 * rates.input) / 10**6)
        assert row["cost_pusd"] < row["reserved_pusd"]
        assert (row["cache_lifetime"], row["status"]) == ("1h", "ok")
    trace = await env.trace(item.trace_id)
    assert trace["turn"]["model_calls"] == 2
    seen = json.dumps(trace)
    assert '"cache_write_tokens": 4000' in seen
    assert '"cache_read_tokens": 4000' in seen


@pytest.mark.parametrize("app", ["old", "small budget"])
async def test_the_marks_of_the_agent_work_with_each_app(
    env: TraceEnv,
    python: Path,
    tmp_path: Path,
    app: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-210.37. An old app passes the marks on, but its meter does not know
    them. With a small budget, the new app makes the lifetime shorter. In both
    cases the turn ends with no more requests than before."""
    component = env.providers.component
    if app == "old":
        monkeypatch.setattr(component.cache_table, "of_request", lambda *_, **__: None)
    else:
        real = component.meter.fits

        async def fits(spec: CallSpec, estimate: TokenUsage) -> bool:
            named = spec.cache.lifetime if spec.cache else None
            return named != "1h" and await real(spec, estimate)

        monkeypatch.setattr(component.meter, "fits", fits)
    env.upstream.reply = _cached_anthropic
    await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path, f"anthropic/{ANTHROPIC_MODEL}"):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    assert json.loads(raw)["messages"][-1]["text"] == "It is 4 degrees."
    marks = [env.upstream.body(n)["cache_control"] for n in (0, 1)]
    mark = {"type": "ephemeral"}
    assert marks == [{**mark, "ttl": "1h"} if app == "old" else mark] * 2
    rows = await env.providers.calls()
    assert len(rows) == len(env.upstream.seen) == 2
    assert [r["cache_write_tokens"] for r in rows] == [4000, 100]
    lifetime = None if app == "old" else "5m"
    assert {(r["status"], r["cache_lifetime"]) for r in rows} == {("ok", lifetime)}


async def test_paid_work_stops_after_two_free_budgets(
    calls: Calls,
    python: Path,
    tmp_path: Path,
) -> None:
    """TASK-238 with the real agent, channel, relay and meter: a raise of the
    budget of all machine agents lets the work go on. Work that paid and met the
    spent budget again starts only two more times."""
    chat, upstream, providers = calls
    agent = await chat.machine_agent()
    meter, inbox = providers.meter, chat.machine.inbox
    assert inbox is not None
    budget, runs, done = 50.0, 0, False
    meter.harness_budget = lambda _kind: budget

    def provider(request: httpx2.Request) -> httpx2.Response:
        nonlocal budget, runs
        if done:
            arguments: dict[str, Any] = {}
            name = "end_silently"
        else:
            runs += 1
            # The second call of the run does not fit.
            budget = 0.0000001
            arguments = {"command": "true", "summary": "Work"}
            name = "shell"
        function = {"name": name, "arguments": json.dumps(arguments)}
        call = {"id": f"c{runs}", "type": "function", "function": function}
        reply = _chat_reply()
        reply["choices"][0] = {
            "index": 0,
            "message": {"role": "assistant", "content": None, "tool_calls": [call]},
            "finish_reason": "tool_calls",
        }
        return _json(200, reply)

    upstream.reply = provider
    await inbox.put(agent.id, "peer", "peer", "Peer", {"text": "Work"})

    async def spent() -> bool:
        _, facts = await chat.call(agent.id, "GET", "/self")
        return bool(facts["budget"]["spent"])

    async def refused() -> bool:
        return bool(chat.machine._refusals)

    async def told() -> bool:
        _, found = await chat.call(agent.id, "GET", "/messages")
        return any("waits for budget" in m["text"] for m in found["messages"])

    async def acked() -> bool:
        sql = "SELECT state FROM machine_inbox WHERE kind = 'peer'"
        row = await chat.ctx.db.run(lambda c: c.execute(sql).fetchone())
        return bool(row[0] == "acked")

    async with _agent(
        python,
        tmp_path,
        tmp_path,
        CHAT_MODEL,
        sock=chat.sock(agent.id),
        setup="from hagent_agent import worker\nworker.RENEW_SECONDS = 0.05",
    ):
        for number in (1, 2, 3):
            await _until(refused)
            assert runs == number
            assert await spent()
            # The message comes after the third run.
            assert number == 3 or not await told()
            chat.machine._refusals.clear()
            budget = 50.0
        await _until(told)
        # The budget of all machine agents is free, and the item still waits.
        assert not await spent()
        assert (runs, await acked()) == (3, False)

        # The operator changes the budget of the agent.
        done = True
        definition = agent.definition
        changed = definition.model_copy(
            update={"budget": definition.budget.model_copy(update={"daily_usd": 9.0})}
        )
        await chat.h.agents.update(agent.id, changed)
        await _until(acked)
    assert runs == 3
