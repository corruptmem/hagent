"""The runtime protocol between the surface and a harness (TASK-208.1).

The router is the part of the surface that runs invocations. It admits an
invocation, holds the lane, the budget guard, the trace and the result.
It hands the work to the harness of the agent through ``Harness``, and
the harness answers through ``HarnessRun``: the harness never writes the
invocation row, the result or the trace itself.

The safety model stays in the surface. A harness gets no path around the
scope check, the budget, the meter, the tool audit or the own-write
tracking: each tool call and model call of a harness goes through the
same surface services as before.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.common.reviews import FollowUp
    from hagent_app.guardrails.runtime import InvocationGuard
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.router.models import (
        FallbackReason,
        InvocationRequest,
        InvocationResult,
    )
    from hagent_app.tools.base import StateView


@dataclass(frozen=True, slots=True)
class AgentChange:
    """One change of an agent, for ``Harness.changed``.

    ``action`` is ``created``, ``updated`` or ``deleted``. ``agent`` is the
    agent after the change, or ``None`` for a delete.
    """

    action: str
    agent_id: str
    agent: Agent | None


class HarnessRun(Protocol):
    """One invocation as the surface hands it to a harness.

    ``agent`` is the admitted agent. ``dry_run`` is true for a test
    invocation. ``fork`` is true for a fork turn. ``fork_body`` is the
    object that the harness gave with the fork when it started it
    (``RouterComponent.submit_fork``), or ``None``; the surface does not read
    it. ``states`` is the state view of a test invocation, or ``None``.
    ``parent_guard`` is the guard of the ancestors of a sub-agent
    (task-51.5), or ``None``.
    """

    @property
    def invocation_id(self) -> str: ...

    @property
    def agent(self) -> Agent: ...

    @property
    def request(self) -> InvocationRequest: ...

    @property
    def dry_run(self) -> bool: ...

    @property
    def fork(self) -> bool: ...

    @property
    def fork_body(self) -> Any: ...

    @property
    def states(self) -> StateView | None: ...

    @property
    def parent_guard(self) -> InvocationGuard | None: ...

    async def inputs(self) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        """The current values of the input entities of the agent, and the
        ``last_changed`` and ``last_reported`` of each known one (design
        section 9.4). A test invocation reads its sample states first."""
        ...

    def record_chain(
        self, chain: tuple[dict[str, Any], ...], pipeline_version: int | None
    ) -> None:
        """Keep the handler chain and the pipeline version for each result
        of the invocation, also for a stop or a cancel."""
        ...

    def record_turn(self, turn_id: str, follow_ups: tuple[FollowUp, ...]) -> None:
        """Keep the turn of the invocation: a cancel keeps its ID in the
        result, and the router submits the follow-ups when the invocation
        ends."""
        ...

    async def finish(self, status: str, **fields: Any) -> InvocationResult:
        """End the invocation with ``status`` and the result fields."""
        ...

    async def fallback(
        self, reason: FallbackReason, *, error: str | None = None, **fields: Any
    ) -> InvocationResult:
        """End the invocation with the ``on_failure`` result of the agent.
        ``fields`` are more result fields, for example ``turn_id``."""
        ...

    async def refuse(self, code: str, message: str) -> InvocationResult:
        """End the invocation as refused."""
        ...

    async def wait_for_ha(self) -> bool:
        """Wait for the end of an HA outage (TASK-136). False if HA is
        still not current after the wait."""
        ...

    def release(self) -> None:
        """Free the lane while the harness holds the invocation (TASK-151)."""
        ...

    def take_lane(self) -> None:
        """Hold the lane again (TASK-151)."""
        ...

    def keep_test(self, **parts: Any) -> None:
        """Keep the parts of a test invocation for the test API
        (``TestOutcome``): ``turn`` and ``record`` of an agent turn, or
        ``code`` of a code run."""
        ...


class Harness(Protocol):
    """The runtime side of one harness: what the router calls.

    The operations of ADR 2026-12-08 map to the code as follows:

    - describe: ``descriptor`` (``hagent_app.harness.descriptor``);
    - validate a definition: the features of the descriptor, which the
      agent definition and the agents service read;
    - deliver a wake or a chat message: ``run``;
    - stop: ``cancelled`` (the operator stops one invocation) and
      ``keeps_on_stop`` (the app stops);
    - status after a restart: ``resumes``;
    - provision, start, stop and remove of the runtime of an agent:
      ``changed``, after each create, change and delete of an agent
      (TASK-210.3).

    The surface also reads harness data through it:

    - the required outputs of an agent for the output overview:
      ``required_outputs`` (TASK-220).

    Agent status, list versions and revert have no surface caller yet.
    """

    @property
    def descriptor(self) -> HarnessDescriptor: ...

    def refusal(
        self, agent: Agent, request: InvocationRequest, *, dry_run: bool
    ) -> tuple[str, str] | None:
        """The refusal (code, message) of an invocation before it runs, or
        ``None``."""
        ...

    async def run(self, run: HarnessRun) -> InvocationResult:
        """Run the invocation and end it through ``run``."""
        ...

    def keeps_on_stop(self, run: HarnessRun) -> bool:
        """True if the invocation stays running when the app stops: the
        next app start resumes it (see ``resumes``)."""
        ...

    async def cancelled(self, run: HarnessRun) -> None:
        """The operator cancelled the running invocation: drop the work."""
        ...

    def resumes(self, request: InvocationRequest) -> bool:
        """True if a running invocation of the last app run runs again on
        the start, instead of a fallback result."""
        ...

    async def changed(self, change: AgentChange) -> None:
        """An agent of the harness was created or changed, or an agent was
        deleted. The router calls it after the change, outside any
        invocation. A delete reaches each bound harness, because the kind
        of a deleted agent is not known."""
        ...

    async def fork_ended(
        self, request: InvocationRequest, result: InvocationResult
    ) -> None:
        """A fork of an agent of the harness ended with ``result``, also a
        fork that the last app run lost. Never raises."""
        ...

    def required_outputs(
        self, conn: sqlite3.Connection, agent: Agent
    ) -> Mapping[str, int]:
        """The required outputs of ``agent``: output key to staleness
        duration in seconds (TASK-126). The output overview calls it in its
        database transaction (``conn``), on the database thread."""
        ...


class BaseHarness:
    """Defaults for a harness: no refusal, nothing kept over a stop, nothing
    to drop, no resume, no required outputs."""

    descriptor: HarnessDescriptor

    def refusal(
        self, agent: Agent, request: InvocationRequest, *, dry_run: bool
    ) -> tuple[str, str] | None:
        del agent, request, dry_run
        return None

    def keeps_on_stop(self, run: HarnessRun) -> bool:
        del run
        return False

    async def cancelled(self, run: HarnessRun) -> None:
        del run

    def resumes(self, request: InvocationRequest) -> bool:
        del request
        return False

    async def changed(self, change: AgentChange) -> None:
        del change

    async def fork_ended(
        self, request: InvocationRequest, result: InvocationResult
    ) -> None:
        del request, result

    def required_outputs(
        self, conn: sqlite3.Connection, agent: Agent
    ) -> Mapping[str, int]:
        del conn, agent
        return {}


class UnknownHarnessError(LookupError):
    """No harness runtime is bound for the kind of the agent."""


class HarnessRuntimes:
    """The harness runtimes of one router, by kind."""

    def __init__(self) -> None:
        self._by_kind: dict[str, Harness] = {}

    def bind(self, harness: Harness) -> None:
        """Bind ``harness`` to its kind. It replaces an earlier binding."""
        self._by_kind[harness.descriptor.kind] = harness

    def unbind(self, kind: str) -> None:
        """Remove the binding of ``kind``, if there is one."""
        self._by_kind.pop(kind, None)

    def get(self, kind: str) -> Harness:
        """The harness of ``kind``. Raise ``UnknownHarnessError``."""
        found = self._by_kind.get(kind)
        if found is None:
            msg = f"no harness runs agents of the kind {kind!r}"
            raise UnknownHarnessError(msg)
        return found

    def of(self, agent: Agent) -> Harness:
        """The harness of ``agent``."""
        return self.get(agent.definition.kind)

    def find(self, agent: Agent) -> Harness | None:
        """The harness of ``agent``, or ``None`` if no runtime is bound
        for its kind on this install."""
        return self._by_kind.get(agent.definition.kind)

    def kinds(self) -> Mapping[str, Harness]:
        """The bound harnesses, by kind."""
        return dict(self._by_kind)
