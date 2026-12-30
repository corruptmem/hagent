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
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from hagent_app.agents import Agent
    from hagent_app.guardrails.runtime import InvocationGuard
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.router.models import (
        FallbackReason,
        InvocationRequest,
        InvocationResult,
        Path,
    )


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

    ``agent`` is the admitted agent.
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
    def parent_guard(self) -> InvocationGuard | None: ...

    @property
    def deadline(self) -> datetime | None:
        """``Harness.deadline`` at the time of the arrival. A restart of the app
        does not change it."""
        ...

    async def finish(self, status: str, **fields: Any) -> InvocationResult:
        """End the invocation with ``status`` and the result fields."""
        ...

    async def fallback(
        self, reason: FallbackReason, *, error: str | None = None, **fields: Any
    ) -> InvocationResult:
        """End the invocation with the ``on_failure`` result of the agent.
        ``fields`` are more result fields, for example ``cost_usd``."""
        ...

    async def refuse(self, code: str, message: str) -> InvocationResult:
        """End the invocation as refused."""
        ...

    def release(self) -> None:
        """Free the lane while the harness holds the invocation (TASK-151)."""
        ...


@dataclass(frozen=True, slots=True)
class Merged:
    """The work that an invocation merged into (``Harness.merge``)."""

    # The invocation of the work, or ``None``.
    invocation_id: str | None
    path: Path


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
        self, agent: Agent, request: InvocationRequest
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

    def deadline(self, agent: Agent, request: InvocationRequest) -> datetime | None:
        """The end of the time that ``agent`` has for ``request`` when it arrives
        now, or ``None``."""
        ...

    async def expire(self, agent_id: str, invocation_id: str) -> None:
        """The invocation ended with the app run: no agent must get its work any
        more, also when an agent has it already."""
        ...

    async def cancelled(self, run: HarnessRun) -> None:
        """The operator cancelled the running invocation: drop the work."""
        ...

    async def resumes(self, request: InvocationRequest, invocation_id: str) -> bool:
        """True if a running invocation of the last app run runs again on
        the start, instead of a fallback result."""
        ...

    async def changed(self, change: AgentChange) -> None:
        """An agent of the harness was created or changed, or an agent was
        deleted. The router calls it after the change, outside any
        invocation. A delete reaches each bound harness, because the kind
        of a deleted agent is not known."""
        ...

    def merge_key(self, agent: Agent, request: InvocationRequest) -> str | None:
        """The key of the work that ``request`` can join, or ``None``. Two
        requests with the same key join."""
        ...

    async def merge(
        self, agent: Agent, request: InvocationRequest, gone: Collection[str]
    ) -> Merged | None:
        """Merge ``request`` into the work with its key that waits for ``agent``.
        ``None`` when no such work waits: nothing changed then. The work of the
        invocations ``gone`` ends now, so it takes no merge."""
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
        self, agent: Agent, request: InvocationRequest
    ) -> tuple[str, str] | None:
        del agent, request
        return None

    def keeps_on_stop(self, run: HarnessRun) -> bool:
        del run
        return False

    def deadline(self, agent: Agent, request: InvocationRequest) -> datetime | None:
        del agent, request
        return None

    async def expire(self, agent_id: str, invocation_id: str) -> None:
        del agent_id, invocation_id

    async def cancelled(self, run: HarnessRun) -> None:
        del run

    async def resumes(self, request: InvocationRequest, invocation_id: str) -> bool:
        del request, invocation_id
        return False

    async def changed(self, change: AgentChange) -> None:
        del change

    def merge_key(self, agent: Agent, request: InvocationRequest) -> str | None:
        del agent, request
        return None

    async def merge(
        self, agent: Agent, request: InvocationRequest, gone: Collection[str]
    ) -> Merged | None:
        del agent, request, gone
        return None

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
