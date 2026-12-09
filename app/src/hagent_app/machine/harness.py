"""The machine harness as the router sees it (TASK-210.3).

The app binds ``MachineHarness`` only when the availability check passed
(design-machine section 14). Without it, the router refuses each
invocation of a machine agent with ``harness_unavailable``.

The outer shell provisions a machine when the operator creates the agent,
starts it while the agent is on, stops it when the agent is turned off,
and removes it with the agent (``changed``). Each change converges the
machine to the agent as it is at that time. Delivery of chat, wakes and
invocations goes over AG-UI on the ``agui`` port of the agent
(TASK-210.5). Until then, an invocation starts the machine and ends with
the fallback result.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from hagent_app.harness.interface import AgentChange, BaseHarness, HarnessRun
from hagent_app.harness.kinds import MACHINE

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.router.models import InvocationRequest, InvocationResult

_LOG = logging.getLogger(__name__)

# The code of an invocation that the machine cannot take yet
# (design-machine section 4.2).
MACHINE_BUSY = "machine_busy"


class MachineRuntime(Protocol):
    """The outer shell as the harness uses it (``MachineComponent``)."""

    async def ensure(self, agent_id: str) -> None:
        """Provision the machine if needed, open its channel and start it."""
        ...

    async def halt(self, agent_id: str) -> None:
        """Stop the machine. Keep the machine and its channel."""
        ...

    async def converge(self, agent_id: str) -> None:
        """Make the machine match the agent as it is now."""
        ...


class MachineHarness(BaseHarness):
    """The machine harness."""

    def __init__(self, runtime: MachineRuntime) -> None:
        self._runtime = runtime

    @property
    def descriptor(self) -> HarnessDescriptor:  # type: ignore[override]
        return MACHINE

    def refusal(
        self, agent: Agent, request: InvocationRequest, *, dry_run: bool
    ) -> tuple[str, str] | None:
        del agent, request
        if dry_run:
            return "not_supported", "A machine agent has no test invocation."
        return None

    async def run(self, run: HarnessRun) -> InvocationResult:
        agent_id = run.agent.id
        try:
            await self._runtime.ensure(agent_id)
        except Exception as err:
            _LOG.exception("machine of agent %s did not start", agent_id)
            return await run.fallback(
                "runtime_unavailable", error=f"the machine did not start: {err}"
            )
        # The agui port comes with TASK-210.5.
        return await run.fallback(
            "runtime_unavailable",
            error=f"{MACHINE_BUSY}: the machine runs, but it has no agent endpoint",
        )

    async def changed(self, change: AgentChange) -> None:
        # The runtime reads the agent again under the lock of the agent, so
        # the end state follows the last change, not the order of the tasks.
        agent = change.agent
        if change.action != "deleted" and (
            agent is None or not MACHINE.owns(agent.definition)
        ):
            return
        await self._runtime.converge(change.agent_id)
