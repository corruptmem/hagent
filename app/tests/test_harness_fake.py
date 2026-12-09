"""TASK-208.1 AC #3: a fake third harness runs through the surface.

The test registers a harness of the kind ``fake`` and binds its runtime to
the router. It changes no surface code: the agents service makes the agent,
and the router wakes it, sends it a chat message and stops it. No test
calls a provider or a live HA instance.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS, Feature, HarnessDescriptor
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.pipeline.turns import TurnInput, TurnResult
from hagent_app.pipeline.turns.models import TurnRecord
from hagent_app.router import InvocationRequest, InvocationResult, RouterComponent
from hagent_app.router.models import CHAT_SOURCE, HARNESS_UNAVAILABLE
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import wait_until
from pydantic import ValidationError

FAKE = HarnessDescriptor(kind="fake", title="Fake", features=frozenset())


@dataclass
class FakeHarness(BaseHarness):
    """A harness that records each run. A run waits for ``gate`` while
    ``gated`` is set."""

    descriptor: HarnessDescriptor = FAKE
    runs: list[tuple[str, str]] = field(default_factory=list)
    cancelled_ids: list[str] = field(default_factory=list)
    gated: bool = False
    gate: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self, run: HarnessRun) -> InvocationResult:
        self.runs.append((run.request.source, run.request.text or ""))
        if self.gated:
            await self.gate.wait()
        if run.request.source == CHAT_SOURCE:
            return await run.finish(
                "ok", path="conversation", result=f"reply: {run.request.text}"
            )
        return await run.finish("ok", path="agent_turn", result={"woken": True})

    async def cancelled(self, run: HarnessRun) -> None:
        self.cancelled_ids.append(run.invocation_id)


class NoTurns:
    """The turn component of the router: no fake agent may use it."""

    class _History:
        async def get(self, turn_id: str) -> TurnRecord | None:
            return None

    @property
    def history(self) -> NoTurns._History:
        return self._History()

    async def run_turn(self, agent: Agent, turn: TurnInput, **_: object) -> TurnResult:
        msg = "a fake agent never runs a pipeline turn"
        raise AssertionError(msg)


@dataclass
class Env:
    h: Harness
    router: RouterComponent
    fake: FakeHarness


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    DESCRIPTORS.register(FAKE)
    try:
        async with harness(tmp_path) as h:
            config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
            ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
            router = make_router(NoTurns())
            fake = FakeHarness()
            router.harnesses.bind(fake)
            await router.start(ctx)
            try:
                yield Env(h, router, fake)
            finally:
                await router.stop()
    finally:
        DESCRIPTORS.unregister(FAKE.kind)


async def test_the_agents_service_makes_an_agent_of_the_fake_kind(env: Env) -> None:
    agent = await env.h.agent(kind="fake")
    assert agent.definition.kind == "fake"
    # The fake harness has no private store and no shadow mode: the
    # surface asks the features, not the kind.
    assert agent.private_store is None
    assert not DESCRIPTORS.has(agent.definition, Feature.SHADOW_MODE)
    with pytest.raises(ValidationError, match="mode 'shadow'"):
        await env.h.agent(kind="fake", mode="shadow")


async def test_a_wake_reaches_the_fake_harness(env: Env) -> None:
    agent = await env.h.agent(kind="fake")
    result = await env.router.invoke(
        InvocationRequest(agent.id, "schedule", data={"due": "now"})
    )
    assert result.status == "ok"
    assert result.path == "agent_turn"
    assert result.result == {"woken": True}
    assert env.fake.runs == [("schedule", "")]


async def test_a_chat_message_reaches_the_fake_harness(env: Env) -> None:
    agent = await env.h.agent(kind="fake")
    request = InvocationRequest(
        agent.id, CHAT_SOURCE, text="hello", conversation_id="chat", operator=True
    )
    result = await env.router.invoke(request)
    assert result.status == "ok"
    assert result.path == "conversation"
    assert result.result == "reply: hello"
    assert env.fake.runs == [(CHAT_SOURCE, "hello")]


async def test_a_stop_reaches_the_fake_harness(env: Env) -> None:
    agent = await env.h.agent(kind="fake")
    env.fake.gated = True
    handle = await env.router.submit(InvocationRequest(agent.id, "schedule"))
    await wait_until(lambda: len(env.fake.runs) == 1)
    assert await env.router.cancel(handle.invocation_id)
    result = await handle.result()
    assert result.status == "cancelled"
    assert env.fake.cancelled_ids == [handle.invocation_id]


async def test_an_app_stop_ends_a_fake_run_with_the_fallback(env: Env) -> None:
    """The fake harness keeps nothing over a stop (``keeps_on_stop``): the
    invocation ends with the ``on_failure`` result of the agent."""
    agent = await env.h.agent(kind="fake")
    env.fake.gated = True
    handle = await env.router.submit(InvocationRequest(agent.id, "schedule"))
    await wait_until(lambda: len(env.fake.runs) == 1)
    await env.router.stop()
    result = await handle.result()
    assert result.path == "fallback"
    assert result.fallback_reason == "app_stopped"


async def test_an_unbound_harness_kind_refuses_the_invocation(env: Env) -> None:
    # The descriptor is registered, but this install binds no runtime for
    # it (review TASK-208.1 S1): the router refuses and does not raise.
    agent = await env.h.agent(kind="fake")
    env.router.harnesses.unbind(FAKE.kind)
    result = await env.router.invoke(InvocationRequest(agent.id, "schedule"))
    assert result.status == "error"
    assert result.error_code == HARNESS_UNAVAILABLE
    assert env.fake.runs == []


async def test_a_harness_with_a_failed_prerequisite_refuses(env: Env) -> None:
    # TASK-208.3: the prerequisite check at start marks the harness
    # unavailable. The runtime stays bound, but the router refuses with the
    # reason of the check, so the agent never reaches the harness.
    agent = await env.h.agent(kind="fake")
    reason = "Needs a standalone install with a machine runtime"
    DESCRIPTORS.unregister(FAKE.kind)
    DESCRIPTORS.register(replace(FAKE, prerequisite=lambda _config: reason))
    DESCRIPTORS.check(None)
    assert DESCRIPTORS.unavailable_reason(FAKE.kind) == reason
    assert DESCRIPTORS.unavailable_reason("code") is None
    result = await env.router.invoke(InvocationRequest(agent.id, "schedule"))
    assert result.status == "error"
    assert result.error_code == HARNESS_UNAVAILABLE
    assert result.error == reason
    assert env.fake.runs == []
