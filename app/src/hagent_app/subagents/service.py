"""Sub-agents: agents that a parent agent creates and controls (task-51.5).

ADR 2026-11-22. A **sub-agent** is an agent with a parent
(``agents.parent_agent_id``). It has its own core, pipeline, history and
private store. It shares the guardrails of its ancestors:

- its core stays inside the core of each ancestor (``agents/bounds.py``);
  the agents store checks it at every write, and the router at the start
  of every invocation;
- its spend counts toward the budget of each ancestor (``Meter.reserve``);
- its model calls pass the guards of its ancestors, and its handlers count
  toward their chain depth (``guardrails/runtime.py``);
- it sees the agent-written skills of its ancestors (``lineage``).

This service is the one path of the sub-agent tools (``self.*_sub_agent``)
and of the sub-agent handler of the rule stage. Each method takes the
parent from the invocation, never from model arguments, and acts only on
the live sub-agents of that parent. A parent never reaches the sub-agents
of another agent, its own parent, or itself.

A message to a sub-agent is an invocation with the source ``parent``. Its
caller data names the parent agent and the parent invocation, and the
invocation row links to the parent invocation (``parent_invocation_id``),
so that the parent can read the result and the trace.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents.models import Agent, AgentError
from hagent_app.guardrails.runtime import (
    GuardrailError,
    InvocationGuard,
    invocation_guard,
)
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.scheduler.redact import redact
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.service import AgentService
    from hagent_app.pipeline.turns.models import TurnRecord
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

SOURCE = "parent"
# The most tool calls of one turn that a trace lists.
MAX_TRACE_CALLS = 100


class SubAgentError(StoreError):
    """A sub-agent request failed. ``code`` is stable.

    It is a ``StoreError``, so the tool executor returns the code to the
    model. ``invocation_id`` names the sub-agent invocation, when one
    started (for example at a timeout).
    """

    def __init__(
        self, code: str, message: str, *, invocation_id: str | None = None
    ) -> None:
        super().__init__(code, message)
        self.invocation_id = invocation_id


def _count(guard: InvocationGuard | None) -> None:
    """Count one message toward the guard chain of the sender."""
    if guard is None:
        return
    try:
        guard.count_message()
    except GuardrailError as err:
        raise SubAgentError("guardrail", f"{err.code}: {err.message}") from err


class Handle(Protocol):
    """A submitted invocation (``router.InvocationHandle``)."""

    invocation_id: str

    def done(self) -> bool: ...

    async def result(self) -> InvocationResult: ...


class RouterLike(Protocol):
    """What the service needs from the router."""

    async def submit(
        self,
        request: InvocationRequest,
        *,
        parent_guard: InvocationGuard | None = None,
    ) -> Handle: ...

    async def cancel(self, invocation_id: str) -> bool: ...

    async def get(self, invocation_id: str) -> dict[str, Any] | None: ...


class HistoryLike(Protocol):
    """What the trace needs from the turn history."""

    async def get(
        self, turn_id: str, *, agent_id: str | None = None
    ) -> TurnRecord | None: ...

    async def list_turns(
        self,
        agent_id: str | None = None,
        *,
        invocation_id: str | None = None,
        limit: int = 50,
    ) -> list[TurnRecord]: ...


def lineage_ids(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """The IDs of the ancestors of an agent, the parent first.

    It reads deleted ancestors too, so that a skill of a deleted parent
    stays visible to its history readers. It stops at a loop.
    """
    found: list[str] = []
    current: str | None = agent_id
    while current is not None:
        row = conn.execute(
            "SELECT parent_agent_id FROM agents WHERE id = ?", (current,)
        ).fetchone()
        current = None if row is None else row[0]
        if current is None or current == agent_id or current in found:
            break
        found.append(current)
    return found


def result_data(result: InvocationResult | Mapping[str, Any]) -> dict[str, Any]:
    """The result of a sub-agent invocation for its parent, redacted."""
    if isinstance(result, InvocationResult):
        data: dict[str, Any] = {
            "invocation_id": result.invocation_id,
            "status": result.status,
            "path": result.path,
            "result": result.result,
            "fallback_reason": result.fallback_reason,
            "error": (
                None
                if result.error_code is None
                else {"code": result.error_code, "message": result.error}
            ),
            "cost_usd": float(result.cost_usd),
        }
    else:
        data = {
            "invocation_id": result["id"],
            "status": result["status"],
            "path": result.get("path"),
            "result": result.get("result"),
            "fallback_reason": result.get("fallback_reason"),
            "error": (
                None
                if result.get("error_code") is None
                else {"code": result["error_code"], "message": result.get("error")}
            ),
            "cost_usd": int(result.get("cost_pusd") or 0) / 10**12,
        }
    return redact(data)  # type: ignore[no-any-return]


class SubAgentService:
    """Create, change, delete and message the sub-agents of a parent."""

    def __init__(self) -> None:
        self._db: Database | None = None
        self._agents: AgentService | None = None
        self.router: RouterLike | None = None
        self.history: HistoryLike | None = None

    def bind(self, db: Database, agents: AgentService) -> None:
        """Bind the database and the agents service (at start)."""
        self._db = db
        self._agents = agents

    def unbind(self) -> None:
        """Drop the bindings (at stop)."""
        self._db = None
        self._agents = None

    def _service(self) -> AgentService:
        if self._agents is None:
            msg = "the sub-agents are not available yet"
            raise SubAgentError("unavailable", msg)
        return self._agents

    def _database(self) -> Database:
        if self._db is None:
            msg = "the sub-agents are not available yet"
            raise SubAgentError("unavailable", msg)
        return self._db

    def _router(self) -> RouterLike:
        if self.router is None:
            msg = "the router is not running"
            raise SubAgentError("unavailable", msg)
        return self.router

    # ------------------------------------------------------------ lineage

    async def lineage(self, agent_id: str) -> list[str]:
        """The IDs of the ancestors of an agent, the parent first.

        ``SkillsComponent.lineage`` uses it: a sub-agent sees the skills
        that its ancestors wrote (task-51.2).
        """
        if self._db is None:
            return []
        return await self._db.run(lambda c: lineage_ids(c, agent_id))

    # ------------------------------------------------------------ reads

    async def children(self, parent_id: str) -> list[Agent]:
        """The live sub-agents of the parent, sorted by name."""
        return await self._service().reader.sub_agents(parent_id)

    async def child(self, parent_id: str, ref: str) -> Agent:
        """The live sub-agent of the parent with this ID or name.

        Raise ``SubAgentError`` (``not_a_sub_agent``) for any other agent.
        """
        for agent in await self.children(parent_id):
            if ref in {agent.id, agent.name}:
                return agent
        raise SubAgentError(
            "not_a_sub_agent", f"{ref!r} is not a live sub-agent of this agent"
        )

    async def invocation_agent(self, invocation_id: str) -> str | None:
        """The agent ID of an invocation, or ``None``."""
        row = await self._router().get(invocation_id)
        return None if row is None else str(row["agent_id"])

    # ------------------------------------------------------------ writes

    async def create(self, parent: Agent, definition: AgentDefinition) -> Agent:
        """Create a sub-agent of the parent. The store checks the bounds."""
        try:
            return await self._service().create(definition, parent_agent_id=parent.id)
        except AgentError as err:
            raise agent_error(err) from err

    async def update(
        self,
        parent: Agent,
        child: Agent,
        definition: AgentDefinition | None,
        enabled: bool | None,
    ) -> Agent:
        """Change the core of a sub-agent, or turn it on or off.

        ``child`` is the snapshot that the tool checked; a change since then
        is a version conflict.
        """
        service = self._service()
        current = await self.child(parent.id, child.id)
        try:
            if definition is not None:
                current = await service.update(
                    child.id, definition, base_version=child.version
                )
            if enabled is not None and enabled != current.enabled:
                current = await service.set_enabled(
                    child.id, enabled, base_version=current.version
                )
        except AgentError as err:
            raise agent_error(err) from err
        return current

    async def delete(
        self, parent: Agent, child: Agent, private_store: str
    ) -> list[str]:
        """Delete a sub-agent and its own sub-agents."""
        await self.child(parent.id, child.id)
        try:
            return await self._service().delete(
                child.id,
                "delete" if private_store == "delete" else "keep",
                base_version=child.version,
            )
        except AgentError as err:
            raise agent_error(err) from err

    # ------------------------------------------------------------ messages

    def _request(
        self,
        parent: Agent,
        child: Agent,
        text: str | None,
        data: Mapping[str, Any],
        parent_invocation: str | None,
    ) -> InvocationRequest:
        caller: dict[str, Any] = {"parent_agent_id": parent.id}
        if parent_invocation is not None:
            caller["parent_invocation_id"] = parent_invocation
        return InvocationRequest(
            child.id, SOURCE, text=text, data=dict(data), caller=caller
        )

    @staticmethod
    def _live_guard(parent: Agent) -> InvocationGuard | None:
        """The guard of the parent invocation in the current task, if any."""
        guard = invocation_guard.get()
        return guard if guard is not None and guard.agent_id == parent.id else None

    async def message(  # noqa: PLR0913 - one message, described by its parts
        self,
        parent: Agent,
        child: Agent,
        *,
        text: str | None,
        data: Mapping[str, Any],
        parent_invocation: str | None,
        wait_seconds: float | None,
        guard: InvocationGuard | None = None,
    ) -> dict[str, Any]:
        """Send one message (an invocation) to a sub-agent.

        With ``wait_seconds``, wait for the result up to that time. A
        message that is still running returns its invocation ID and the
        status ``running``; read it later with ``result``.
        """
        await self.child(parent.id, child.id)
        request = self._request(parent, child, text, data, parent_invocation)
        live = guard or self._live_guard(parent)
        _count(live)
        router = self._router()
        handle = await router.submit(request, parent_guard=live)
        if wait_seconds is None:
            return {"invocation_id": handle.invocation_id, "status": "queued"}
        try:
            async with asyncio.timeout(wait_seconds):
                result = await handle.result()
        except TimeoutError:
            return {"invocation_id": handle.invocation_id, "status": "running"}
        except BaseException:
            # The parent turn stopped (for example a cancel): the sub-agent
            # invocation that it waited for stops too.
            await _cancel(router, handle.invocation_id)
            raise
        return result_data(result)

    async def call(  # noqa: PLR0913 - one call, described by its parts
        self,
        parent: Agent,
        ref: str,
        *,
        text: str | None,
        data: Mapping[str, Any],
        parent_invocation: str | None,
        timeout_seconds: float,
        guard: InvocationGuard | None,
    ) -> InvocationResult:
        """Run one invocation of a sub-agent for a sub-agent handler.

        Wait for the result. At the time limit, cancel the invocation and
        raise ``SubAgentError`` (``timeout``), so that a late answer never
        writes after the parent passed the invocation on.
        """
        child = await self.child(parent.id, ref)
        request = self._request(parent, child, text, data, parent_invocation)
        _count(guard)
        router = self._router()
        handle = await router.submit(request, parent_guard=guard)
        try:
            async with asyncio.timeout(timeout_seconds):
                return await handle.result()
        except TimeoutError:
            await _cancel(router, handle.invocation_id)
            raise SubAgentError(
                "timeout",
                f"the sub-agent {child.name!r} gave no result in "
                f"{timeout_seconds:g} seconds; the app cancelled it",
                invocation_id=handle.invocation_id,
            ) from None
        except BaseException:
            await _cancel(router, handle.invocation_id)
            raise

    async def ha_writes(self, invocation_id: str) -> list[str]:
        """The HA write tools that an invocation and its sub-agent
        invocations called (allowed calls in the audit log).

        The sub-agent handler uses it: a sub-agent that wrote and then
        failed stops the handler chain of its parent.
        """
        return await self._database().run(
            lambda c: [
                r[0]
                for r in c.execute(
                    "WITH RECURSIVE tree(id) AS (SELECT ?"
                    " UNION SELECT i.id FROM invocations i"
                    " JOIN tree t ON i.parent_invocation_id = t.id)"
                    " SELECT DISTINCT tool FROM tool_audit"
                    " WHERE invocation_id IN (SELECT id FROM tree)"
                    " AND decision = 'allowed' AND tool != 'sandbox.run'"
                    " ORDER BY tool",
                    (invocation_id,),
                )
            ]
        )

    async def _own_row(self, parent: Agent, invocation_id: str) -> dict[str, Any]:
        """The invocation row, if it is an invocation of a live sub-agent."""
        row = await self._router().get(invocation_id)
        children = {a.id for a in await self.children(parent.id)}
        if row is None or row["agent_id"] not in children:
            raise SubAgentError(
                "not_a_sub_agent",
                f"{invocation_id!r} is not an invocation of a sub-agent of this agent",
            )
        return row

    async def result(self, parent: Agent, invocation_id: str) -> dict[str, Any]:
        """The status and result of an invocation of a sub-agent."""
        row = await self._own_row(parent, invocation_id)
        return result_data(row)

    async def trace(self, parent: Agent, invocation_id: str) -> dict[str, Any]:
        """The trace of an invocation of a sub-agent: the handler chain,
        the turns with their tool calls, and the invocations that it sent
        to its own sub-agents. Redacted."""
        row = await self._own_row(parent, invocation_id)
        data = result_data(row)
        data["agent_id"] = row["agent_id"]
        data["source"] = row["source"]
        data["request"] = {
            "text": row["request"].get("text"),
            "data": row["request"].get("data"),
        }
        data["created_at"] = row["created_at"]
        data["finished_at"] = row["finished_at"]
        data["pipeline_version"] = row.get("pipeline_version")
        data["handler_chain"] = row["handler_chain"]
        data["turns"] = await self._turns(row["agent_id"], invocation_id)
        data["sub_invocations"] = await self._database().run(
            lambda c: [
                {"invocation_id": r[0], "agent_id": r[1], "status": r[2]}
                for r in c.execute(
                    "SELECT id, agent_id, status FROM invocations"
                    " WHERE parent_invocation_id = ? ORDER BY created_at",
                    (invocation_id,),
                )
            ]
        )
        return redact(data)  # type: ignore[no-any-return]

    async def _turns(self, agent_id: str, invocation_id: str) -> list[dict[str, Any]]:
        if self.history is None:
            return []
        found: list[dict[str, Any]] = []
        for turn in await self.history.list_turns(
            agent_id, invocation_id=invocation_id, limit=20
        ):
            full = await self.history.get(turn.id, agent_id=agent_id)
            calls = [] if full is None else list(full.tool_call_records)
            found.append(
                {
                    "turn_id": turn.id,
                    "status": turn.status,
                    "stop_reason": turn.stop_reason,
                    "error": turn.error,
                    "result": turn.result,
                    "tool_calls": [
                        {
                            "tool": c.tool,
                            "arguments": c.arguments,
                            "ok": c.ok,
                            "error_code": c.error_code,
                        }
                        for c in calls[:MAX_TRACE_CALLS]
                    ],
                    "tool_calls_cut": len(calls) > MAX_TRACE_CALLS,
                }
            )
        return found


async def _cancel(router: RouterLike, invocation_id: str) -> None:
    """Cancel a sub-agent invocation. Never raises."""
    with contextlib.suppress(Exception):
        await asyncio.shield(router.cancel(invocation_id))


def agent_error(err: AgentError) -> SubAgentError:
    """A ``SubAgentError`` with the code and message of an agents error.

    A bounds error lists the parts of the core that pass the parent's.
    """
    details = err.details if isinstance(err.details, list) else []
    parts = [
        f"{'.'.join(str(p) for p in d.get('loc', []))}: {d.get('msg')}"
        for d in details[:10]
        if isinstance(d, dict)
    ]
    message = err.message if not parts else f"{err.message}: {'; '.join(parts)}"
    return SubAgentError(err.code, message)
