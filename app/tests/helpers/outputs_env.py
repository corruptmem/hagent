"""The env of the tests of the managed outputs (task-64).

The tests of the outputs used the env of the backtest tests until TASK-255.3
removed the pipeline harness. This env has the tool rig, the tools component
with the outputs, and a router. It has no rules and no backtests.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.outputs import OutputsComponent
from hagent_app.router import RouterComponent
from hagent_app.tools import ToolContext, ToolsComponent

from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import wait_until

TEMP = "sensor.lounge_temp"
FLOW = "input_number.flow"


@dataclass
class Env:
    h: Harness
    tools: ToolsComponent
    router: RouterComponent
    outputs: OutputsComponent

    async def agent(self, **changes: Any) -> Agent:
        # output.set is in the group self.
        changes.setdefault("tools__self", True)
        changes.setdefault("inputs__entities", [TEMP])
        changes.setdefault("outputs", [FLOW])
        return await self.h.agent(**changes)

    async def call(self, agent: Agent, tool: str, args: Mapping[str, Any]) -> Any:
        ctx = ToolContext(agent, invocation_id="inv-setup")
        result = await self.tools.executor().execute(ctx, tool, args)
        assert result.ok, (result.error_code, result.error)
        return result.data


@asynccontextmanager
async def outputs_env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        h.ha.time_zone = "Europe/London"
        config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        tools = ToolsComponent()
        outputs = OutputsComponent()
        outputs.bind(h.db)
        tools.outputs = outputs
        router = make_router(tools=tools)
        await tools.start(ctx)
        await router.start(ctx)
        await wait_until(
            lambda: tools.registry is not None and not tools.registry.stale
        )
        try:
            yield Env(h, tools, router, outputs)
        finally:
            await router.stop()
            await tools.stop()
