"""TASK-292.24: the most unanswered items of an agent, and what happens to one
more (design section 9.6). The router and the machine harness are the real ones."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.definition import Concurrency
from hagent_app.router import InvocationHandle, InvocationRequest, InvocationResult
from helpers.agents import definition

# These names are fixtures.
from test_machine_chat import Env, _chat
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_inbox_routing import _event, _waits


def _invoke(agent: Agent, text: str = "x") -> InvocationRequest:
    return InvocationRequest(agent.id, "invoke", text=text)


async def _end(handle: InvocationHandle) -> InvocationResult:
    return await asyncio.wait_for(handle.result(), 30)


# -------------------------------------------------- the rule refuse


async def test_the_limit_counts_the_items_with_no_answer(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 2})
    held = [await env.submit(_invoke(agent)) for _ in range(2)]
    refused = await _end(await env.submit(_invoke(agent)))
    assert (refused.status, refused.error_code) == ("error", "queue_full")
    await _waits(env, agent.id, "default", 2)
    # Also when the agent has the item. The answer gives the place back.
    (item, _) = await env.read(agent.id, limit=100)
    refused = await _end(await env.submit(_invoke(agent)))
    assert refused.error_code == "queue_full"
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    assert (await _end(held[0])).status == "ok"
    await env.submit(_invoke(agent))
    await _waits(env, agent.id, "default", 1)


async def test_a_trigger_that_merges_needs_no_place(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 1})
    first = await env.submit(_event(agent.id))
    await first.taken()
    assert (await _end(await env.submit(_event(agent.id)))).status == "ok"
    refused = await _end(await env.submit(_event(agent.id, "t2")))
    assert refused.error_code == "queue_full"
    (item,) = await env.read(agent.id)
    assert item["data"]["count"] == 2
    # The agent has the item now, so one more is an item of its own.
    refused = await _end(await env.submit(_event(agent.id)))
    assert refused.error_code == "queue_full"


async def test_a_burst_of_one_trigger_needs_one_place(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"max_unanswered": 1})
    handles = [await env.submit(_event(agent.id)) for _ in range(5)]
    await _waits(env, agent.id, "default", 1)
    assert not handles[0].done()
    for handle in handles[1:]:
        assert (await _end(handle)).status in {"ok", "coalesced"}


# ---------------------------------------------- the rule replace_oldest


async def test_one_more_item_replaces_the_oldest(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 2, "when_full": "replace_oldest"}
    )
    handles = [await env.submit(_invoke(agent, f"m{n}")) for n in range(4)]
    for handle in handles[:2]:
        assert (await _end(handle)).status == "cancelled"
    await _waits(env, agent.id, "default", 2)
    items = await env.read(agent.id, limit=100)
    assert [i["data"]["text"] for i in items] == ["m2", "m3"]


@pytest.mark.parametrize("source", ["peer", "outside"])
async def test_nothing_replaces_a_message(chat_env: Env, source: str) -> None:
    """A message of an agent or a program has no place among the items that a
    newer one replaces, and it replaces none of them. ``test_rooms.py`` has the
    mention in a room."""
    env = chat_env
    peer = await env.machine_agent(name="Peer")
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"},
        peers={"accept_from": [peer.id]},
    )
    data = {**peer.definition.to_data(), "peers": {"send_to": [agent.id]}}
    await env.h.agents.update(peer.id, AgentDefinition.from_json(json.dumps(data)))
    call = await env.submit(_invoke(agent, "call"))
    caller = {"peer": {"agent_id": peer.id, "agent_name": "Peer"}}
    message = InvocationRequest(
        agent.id, source, text="m", caller=caller if source == "peer" else {}
    )
    messages = [await env.submit(message) for _ in range(2)]
    await _waits(env, agent.id, "default", 3)
    newer = await env.submit(_invoke(agent, "newer"))
    assert (await _end(call)).status == "cancelled"
    await _waits(env, agent.id, "default", 3)
    assert not any(h.done() for h in (*messages, newer))


async def test_the_chat_does_not_follow_the_limit(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"}
    )
    chats = [await env.submit(_chat(agent.id, f"m{n}")) for n in range(3)]
    call = await env.submit(_invoke(agent))
    await _waits(env, agent.id, "default", 4)
    assert not any(h.done() for h in (*chats, call))


@pytest.mark.parametrize("size", [4, 10])
async def test_a_place_that_is_free_replaces_nothing(chat_env: Env, size: int) -> None:
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": size, "when_full": "replace_oldest"}
    )
    handles = []
    for n in range(size):
        handles.append(await env.submit(_invoke(agent, f"m{n}")))
        await _waits(env, agent.id, "default", n + 1)
    assert not any(h.done() for h in handles)
    for n in range(2):
        await env.submit(_invoke(agent, "more"))
        assert (await _end(handles[n])).status == "cancelled"
        await _waits(env, agent.id, "default", size)
    assert not any(h.done() for h in handles[2:])


# ---------------------------------------- a fire that goes into the inbox


class _Gate:
    """Hold each ``Inbox`` call of ``name`` until ``go`` is set."""

    def __init__(self, env: Env, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        self.at, self.go = asyncio.Event(), asyncio.Event()
        real = getattr(env.machine.inbox, name)

        async def held(*args: Any, **kwargs: Any) -> Any:
            self.at.set()
            await self.go.wait()
            return await real(*args, **kwargs)

        monkeypatch.setattr(env.machine.inbox, name, held)


async def test_a_fire_that_merges_later_holds_no_place(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two items fill the inbox, and a second fire of the trigger is on its way
    into the item of the first one. One more call replaces only the oldest."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 2, "when_full": "replace_oldest"}
    )
    call = await env.submit(_invoke(agent, "a"))
    await call.taken()
    fire = await env.submit(_event(agent.id))
    await fire.taken()
    gate = _Gate(env, monkeypatch, "merge")
    again = await env.submit(_event(agent.id))
    await asyncio.wait_for(gate.at.wait(), 30)
    newer = await env.submit(_invoke(agent, "b"))
    gate.go.set()
    assert (await _end(call)).status == "cancelled"
    assert (await _end(again)).status == "ok"
    await newer.taken()
    await _waits(env, agent.id, "default", 2)
    assert not fire.done()
    assert not newer.done()
    items = await env.read(agent.id, limit=100)
    assert [i["data"].get("count") for i in items] == [2, None]


@pytest.mark.parametrize("rule", ["refuse", "replace_oldest"])
async def test_a_fire_whose_target_is_gone_needs_a_place(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch, rule: str
) -> None:
    """The agent gets the first fire while the second one is on its way."""
    env = chat_env
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": rule}
    )
    first = await env.submit(_event(agent.id))
    await first.taken()
    gate = _Gate(env, monkeypatch, "merge")
    second = await env.submit(_event(agent.id))
    await asyncio.wait_for(gate.at.wait(), 30)
    assert len(await env.read(agent.id)) == 1
    gate.go.set()
    if rule == "refuse":
        result = await _end(second)
        assert (result.status, result.error_code) == ("error", "queue_full")
        assert not first.done()
        await _waits(env, agent.id, "default", 0)
    else:
        assert (await _end(first)).status == "cancelled"
        await second.taken()
        await _waits(env, agent.id, "default", 1)
        assert not second.done()


# ------------------------------------------ the end of a replaced item


async def test_a_burst_ends_each_invocation_that_it_replaces(chat_env: Env) -> None:
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    first = await env.submit(_invoke(agent, "m0"))
    await first.taken()
    burst = [await env.submit(_invoke(agent, f"m{n}")) for n in range(1, 4)]
    replaced = [first, *burst[:2]]
    for handle in replaced:
        assert (await _end(handle)).status == "cancelled"
    assert [e.invocation_id for e in ends if e.status == "cancelled"] == [
        h.invocation_id for h in replaced
    ]
    await _waits(env, agent.id, "default", 1)
    assert not burst[2].done()


async def test_a_stop_during_a_cancel_records_the_cancel(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handle = await env.submit(_invoke(agent))
    await handle.taken()
    assert env.machine.inbox is not None
    cancel = env.machine.inbox.cancel
    begun = asyncio.Event()

    async def slow(*args: Any) -> Any:
        begun.set()
        await asyncio.sleep(0.05)
        return await cancel(*args)

    monkeypatch.setattr(env.machine.inbox, "cancel", slow)
    assert await env.router.cancel(handle.invocation_id)
    await begun.wait()
    await env.router.stop()
    assert (await _end(handle)).status == "cancelled"
    rows = await env.db("SELECT status FROM invocations")
    assert [r["status"] for r in rows] == ["cancelled"]


async def test_a_stop_after_a_replacement_ends_the_merged_fires(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merged fire whose head was replaced never runs, also when the app stops
    at once. Each invocation gives its result one time."""
    env = chat_env
    agent = await env.machine_agent(concurrency={"mode": "restart"})
    ends: list[InvocationResult] = []
    env.router.add_result_listener(ends.append)
    gate = _Gate(env, monkeypatch, "put")
    message = await env.submit(InvocationRequest(agent.id, "outside", text="m"))
    await asyncio.wait_for(gate.at.wait(), 30)
    fires = [await env.submit(_event(agent.id)) for _ in range(2)]
    await env.submit(_invoke(agent))
    await env.router.stop()
    del message
    for fire in fires:
        assert (await _end(fire)).status == "cancelled"
    rows = await env.db("SELECT id, status FROM invocations WHERE source = 'event'")
    assert {r["id"]: r["status"] for r in rows} == {
        f.invocation_id: "cancelled" for f in fires
    }
    told = [e.invocation_id for e in ends if e.source == "event"]
    assert sorted(told) == sorted(f.invocation_id for f in fires)
    part = next(e for e in ends if e.invocation_id == fires[1].invocation_id)
    assert part.coalesced_into == fires[0].invocation_id


async def test_a_cancel_of_an_invocation_that_ends_keeps_its_result(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = chat_env
    agent = await env.machine_agent()
    handle = await env.submit(_invoke(agent))
    settling, go = asyncio.Event(), asyncio.Event()
    settle = env.router._settle_parts

    async def slow(*args: Any) -> None:
        settling.set()
        await go.wait()
        await settle(*args)

    monkeypatch.setattr(env.router, "_settle_parts", slow)
    (item,) = await env.read(agent.id, wait=25)
    path = f"/inbox/{item['id']}/result"
    await env.call(agent.id, "POST", path, {"result": "done"})
    await settling.wait()
    assert not await env.router.cancel(handle.invocation_id)
    go.set()
    result = await _end(handle)
    assert (result.status, result.result) == ("ok", "done")


# ------------------------------------------------- the old definitions


@pytest.mark.parametrize(
    ("old", "limit", "rule"),
    [
        ({}, 10, "refuse"),
        ({"mode": "queued", "queue_size": 7}, 7, "refuse"),
        ({"queue_size": 7}, 7, "refuse"),
        ({"mode": "single", "queue_size": 7}, 1, "refuse"),
        ({"mode": "restart", "queue_size": 7}, 1, "replace_oldest"),
        (
            {
                "mode": "queued",
                "queue_size": 3,
                "coalesce": False,
                "coalesce_sources": ["event"],
                "coalesce_max_changes": 10,
            },
            3,
            "refuse",
        ),
    ],
)
def test_the_old_fields_map_to_the_limit(
    old: dict[str, Any], limit: int, rule: str
) -> None:
    data = definition(kind="machine", concurrency=old)
    for found in (
        AgentDefinition.from_json(json.dumps(data)),
        AgentDefinition.model_validate(data, strict=False),
    ):
        assert found.concurrency == Concurrency(max_unanswered=limit, when_full=rule)  # type: ignore[arg-type]
        assert found.to_data()["concurrency"] == {
            "max_unanswered": limit,
            "when_full": rule,
        }
