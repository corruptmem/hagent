"""TASK-292.24: the order of arrival decides who waits and who goes (design section
9.6). Random sequences on the real router and the real machine harness.

The checks read only the database. Each arrival has a number in its data, so the
newest number of an item or an invocation is its position in the order. A merged
trigger has the position of its newest fire. The rules:

1. The newest arrival wins: nothing replaces it, and the agent can get it.
2. An older arrival never replaces a newer one: each invocation that waits is newer
   than each one that was replaced.
3. The items and the invocations that wait never pass the limit.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass, field
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.router import InvocationRequest, RouterNotRunningError

# These names are fixtures.
from helpers.wait import wait_until
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_inbox_routing import _event

STEPS = 40
OPS = {
    "event": 7,
    "call": 5,
    "message": 1,
    "take": 3,
    "finish": 3,
    "cancel": 1,
    "hold": 2,
    "settle": 3,
    "restart": 2,
}


def _newest(data: Any) -> int:
    """The newest number in the data of a request or an item, or 0."""
    if not isinstance(data, dict):
        return 0
    states = [int(c["new_state"]["state"]) for c in data.get("changes") or []]
    return max([int(data.get("n") or 0), *states])


@dataclass
class _Row:
    id: str
    source: str
    status: str
    error: str | None
    into: str | None
    position: int


@dataclass
class Run:
    """One random sequence for one agent."""

    env: Env
    agent: Agent
    limit: int
    replace: bool
    dice: random.Random
    numbers: int = 0
    submits: list[asyncio.Task[Any]] = field(default_factory=list)
    taken: list[dict[str, Any]] = field(default_factory=list)
    # The operator cancelled them, no newer arrival.
    stopped: set[str] = field(default_factory=set)
    door: asyncio.Event = field(default_factory=asyncio.Event)
    log: list[str] = field(default_factory=list)

    async def step(self, name: str) -> None:
        self.log.append(name)
        await getattr(self, f"_{name}")()

    def _submit(self, request: InvocationRequest) -> None:
        # A task, because a fire can wait for an earlier one that is on its way.
        self.submits.append(asyncio.create_task(self.env.router.submit(request)))

    async def _event(self) -> None:
        self.numbers += 1
        request = _event(self.agent.id, self.dice.choice(["t1", "t1", "t2"]))
        change = {"entity_id": "light.a", "new_state": {"state": str(self.numbers)}}
        request.data["changes"][:] = [change]
        self._submit(request)
        await self._breathe()

    async def _call(self) -> None:
        self.numbers += 1
        data = {"n": self.numbers}
        self._submit(InvocationRequest(self.agent.id, "invoke", data=data))
        await self._breathe()

    async def _message(self) -> None:
        self._submit(InvocationRequest(self.agent.id, "outside", text="m"))
        await self._breathe()

    async def _breathe(self) -> None:
        """Let the app go on for a random time, also for none."""
        for _ in range(self.dice.choice([0, 0, 1, 3, 10])):
            await asyncio.sleep(self.dice.choice([0, 0.001]))

    async def _take(self) -> None:
        limit = self.dice.choice([1, 2])
        self.taken += await self.env.read(self.agent.id, limit=limit)

    async def _finish(self) -> None:
        if self.taken:
            item = self.taken.pop(self.dice.randrange(len(self.taken)))
            await self._answer(item)

    async def _answer(self, item: dict[str, Any]) -> None:
        if item["kind"] == "invocation":
            path = f"/inbox/{item['id']}/result"
            await self.env.call(self.agent.id, "POST", path, {"result": "done"})
        else:
            await self.env.ack(self.agent.id, item["id"])

    async def _cancel(self) -> None:
        live = [r.id for r in await self.rows() if r.status in {"queued", "running"}]
        if live:
            one = self.dice.choice(live)
            if await self.env.router.cancel(one):
                self.stopped.add(one)

    async def _hold(self) -> None:
        """Close the way into the inbox until the next ``settle``, or open it."""
        if self.door.is_set():
            self.door.clear()
        else:
            self.door.set()

    async def _restart(self) -> None:
        await self.env.router.stop()
        await self.env.router.start(self.env.ctx)

    async def _settle(self) -> None:
        self.door.set()
        for result in await asyncio.gather(*self.submits, return_exceptions=True):
            if isinstance(result, BaseException):
                assert isinstance(result, RouterNotRunningError), result
        self.submits.clear()

        def quiet() -> bool:
            return all(
                not lane.waiting
                and all(
                    j.released and not j.ended and j.cancel_reason is None
                    for j in lane.running
                )
                for lane in self.env.router._lanes.values()
            )

        await wait_until(quiet)
        await self.check()

    async def items(self) -> list[tuple[str, str, int]]:
        """The invocation, the state and the newest number of each item."""
        rows = await self.env.db(
            "SELECT invocation_id, state, data FROM machine_inbox WHERE agent_id = ?",
            self.agent.id,
        )
        out = []
        for row in rows:
            data = json.loads(row["data"])
            newest = max(_newest(data), _newest(data.get("data")))
            out.append((row["invocation_id"], row["state"], newest))
        return out

    async def rows(self) -> list[_Row]:
        """The invocations that count against the limit."""
        rows = await self.env.db(
            "SELECT id, source, status, error_code, coalesced_into, request"
            " FROM invocations WHERE agent_id = ? AND source != 'outside'",
            self.agent.id,
        )
        found = [
            _Row(
                r["id"],
                r["source"],
                r["status"],
                r["error_code"],
                r["coalesced_into"],
                _newest(json.loads(r["request"])["data"]),
            )
            for r in rows
        ]
        own = {r.id: r for r in found}
        # A part of a job that runs has the status "queued" until the job ends.
        for lane in self.env.router._lanes.values():
            for job in lane.running:
                for part in job.parts:
                    own[part.id].into = job.id
        for row in found:
            if row.into in own:
                own[row.into].position = max(own[row.into].position, row.position)
        for invocation_id, _, newest in await self.items():
            if invocation_id in own:
                own[invocation_id].position = max(own[invocation_id].position, newest)
        return found

    async def check(self) -> None:
        rows, items = await self.rows(), await self.items()
        live = {r.id: r.position for r in rows if r.status == "running"}
        ends = {"running", "ok", "coalesced", "cancelled", "error"}
        assert {r.status for r in rows if r.status != "queued" or not r.into} <= ends
        # Rule 3.
        assert len(live) <= self.limit
        counted = {r.id for r in rows}
        waiting = [i for i, state, _ in items if state == "queued" and i in counted]
        assert len(waiting) <= self.limit
        assert set(waiting) <= set(live)
        replaced = [
            r.position
            for r in rows
            if r.status == "cancelled" and r.into is None and r.id not in self.stopped
        ]
        refused = [r for r in rows if r.status == "error"]
        assert {r.error for r in refused} <= {"queue_full"}
        # Each rule of the limit does only its own thing.
        assert not (refused if self.replace else replaced)
        if replaced:
            # Rule 2.
            assert max(replaced) < min(live.values(), default=self.numbers + 1)
            # Nothing goes while a place is free.
            newer = {r.position for r in rows if r.position > max(replaced)}
            assert newer
        # Rule 1.
        accepted = [r for r in rows if r.status != "error"]
        last = max(accepted, key=lambda r: r.position, default=None)
        if last is not None and not self.stopped & {last.id, last.into}:
            assert last.position not in replaced
            assert last.position == max(newest for _, _, newest in items)

    async def drain(self) -> None:
        """The agent answers everything: then nothing waits or runs."""
        await self.step("settle")
        while found := await self.env.read(self.agent.id, limit=100):
            self.taken += found
        for item in self.taken:
            await self._answer(item)
        await wait_until(lambda: not self.env.router._lanes)
        statuses = {r.status for r in await self.rows()}
        assert not statuses & {"queued", "running"}


@pytest.mark.parametrize("rule", ["refuse", "replace_oldest"])
@pytest.mark.parametrize("limit", [1, 2, 3])
@pytest.mark.parametrize("seed", range(6))
async def test_the_order_of_arrival_decides(
    chat_env: Env, monkeypatch: pytest.MonkeyPatch, rule: str, limit: int, seed: int
) -> None:
    env = chat_env
    inbox = env.machine.inbox
    assert inbox is not None
    put = inbox.put
    agent = await env.machine_agent(
        concurrency={"max_unanswered": limit, "when_full": rule}
    )
    dice = random.Random(f"{rule}/{limit}/{seed}")  # noqa: S311 - a repeatable test
    run = Run(env, agent, limit, rule == "replace_oldest", dice)
    run.door.set()

    async def held(*args: Any, **kwargs: Any) -> Any:
        await run.door.wait()
        return await put(*args, **kwargs)

    monkeypatch.setattr(inbox, "put", held)
    try:
        for name in dice.choices(list(OPS), list(OPS.values()), k=STEPS):
            await run.step(name)
        await run.drain()
    except BaseException as err:
        err.add_note(f"the steps: {' '.join(run.log)}")
        raise
