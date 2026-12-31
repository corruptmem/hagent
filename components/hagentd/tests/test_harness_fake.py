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
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS, HarnessDescriptor
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.router import InvocationRequest, InvocationResult, RouterComponent
from hagent_app.router.models import CHAT_SOURCE, HARNESS_UNAVAILABLE
from helpers.router import make_router
from helpers.tools import Harness, harness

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
            router = make_router()
            fake = FakeHarness()
            router.harnesses.bind(fake)
            await router.start(ctx)
            try:
                yield Env(h, router, fake)
            finally:
                await router.stop()
    finally:
        DESCRIPTORS.unregister(FAKE.kind)


async def test_a_wake_reaches_the_fake_harness(env: Env) -> None:
    agent = await env.h.agent(kind="fake")
    result = await env.router.invoke(
        InvocationRequest(agent.id, "schedule", data={"due": "now"})
    )
    assert result.status == "ok"
    assert result.path == "agent_turn"
    assert result.result == {"woken": True}
    assert env.fake.runs == [("schedule", "")]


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
    result = await env.router.invoke(InvocationRequest(agent.id, "schedule"))
    assert result.status == "error"
    assert result.error_code == HARNESS_UNAVAILABLE
    assert result.error == reason
    assert env.fake.runs == []
