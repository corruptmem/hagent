"""TASK-307: the chat knows if the agent works, waits or does not respond."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

from datetime import timedelta

from hagent_app.machine.hold import SHOWN_AFTER, START_GRACE

# These names are fixtures.
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_responses import (
    OTHER,
    Calls,
    _error,
    _model_call,
    _problems,
    _works,
    calls,  # noqa: F401
)

SECOND = timedelta(seconds=1)


async def test_the_hold_says_what_the_agent_does(calls: Calls) -> None:
    env, upstream, providers = calls
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None

    async def state() -> str | None:
        found: str | None = (await _problems(env, agent.id))["hold"]
        return found

    await inbox.put(agent.id, "peer", "peer", "Peer", {"text": "Hi"})
    assert await state() is None
    (item,) = await env.read(agent.id, lease=30)
    # The lease ended. After a start of the app, the agent has some time to renew it.
    env.clock.shift += timedelta(seconds=31)
    assert await state() == "working"
    env.clock.shift += START_GRACE
    assert await state() == "lost"
    lease = {"seconds": 3600}
    assert (await env.call(agent.id, "POST", f"/inbox/{item['id']}/lease", lease))[
        0
    ] == 200
    assert await state() == "working"

    # A failure that can pass counts too, but one quick new try does not show.
    env.clock.shift = timedelta()
    upstream.reply = _error(503, "Busy")
    await _model_call(env, agent.id, OTHER)
    assert await state() == "working"
    env.clock.shift = SHOWN_AFTER + SECOND
    assert await state() == "model"
    upstream.reply = _works
    assert await _model_call(env, agent.id, OTHER) == 200
    env.clock.shift += SHOWN_AFTER
    assert await state() == "working"

    providers.meter.set_agent_budgets({agent.id: 0.0000001})
    assert await _model_call(env, agent.id, OTHER) == 402
    assert await state() == "budget"
    env.clock.shift = timedelta()
    assert await state() == "working"
    env.clock.shift = SHOWN_AFTER + SECOND
    # An open call is work.
    await env.ctx.db.run(
        lambda c: c.execute(
            "INSERT INTO budget_reservations (created_at, budget_day, agent_id,"
            " amount_pusd) VALUES ('', '', ?, 0)",
            (agent.id,),
        )
    )
    assert await state() == "working"
    await env.ack(agent.id, item["id"])
    assert await state() is None
