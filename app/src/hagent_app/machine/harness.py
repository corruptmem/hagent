"""The machine harness as the router sees it (TASK-210.3, TASK-210.5).

The app binds ``MachineHarness`` only when the availability check passed
(design-machine section 14). Without it, the router refuses each
invocation of a machine agent with ``harness_unavailable``.

The outer shell provisions a machine when the operator creates the agent,
starts it while the agent is on, stops it when the agent is turned off,
and removes it with the agent (``changed``). Each change converges the
machine to the agent as it is at that time.

Delivery goes over AG-UI on the ``agui`` port of the agent (section 7.1).
Each invocation is one run:

- a chat message runs in the operator thread of the agent;
- each other invocation gets a thread of its own, and the invocation data
  goes in as one user message in a data frame;
- the result is the ``CUSTOM`` event ``hagent.result``, else the text of
  the last assistant message. With ``result_schema``, a result that fails
  the schema ends the invocation with ``invalid_result``;
- ``RUN_ERROR`` ends the invocation with the error of the event;
- a port that does not answer in 60 s ends the invocation with the
  fallback result and the code ``machine_busy``.

The invocation ends with the path ``machine``.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app import json_text
from hagent_app.harness.interface import AgentChange, BaseHarness, HarnessRun
from hagent_app.harness.kinds import MACHINE
from hagent_app.json_schema import SchemaRefusedError, safe_validator, schema_errors
from hagent_app.machine import agui
from hagent_app.machine.endpoint import EndpointBusyError

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.router.models import InvocationRequest, InvocationResult

_LOG = logging.getLogger(__name__)

# The code of an invocation that the machine cannot take yet
# (design-machine section 4.2).
MACHINE_BUSY = "machine_busy"
# The machine harness does not take Assist requests yet: Assist is not
# designed for machines (no thread for each conversation).
MACHINE_ASSIST_UNSUPPORTED = "machine_assist_unsupported"
PATH = "machine"
# The router sources and the AG-UI source of section 7.1.
_SOURCES = {
    "chat": "chat",
    "schedule": "trigger",
    "event": "trigger",
    "review": "trigger",
    "input": "trigger",
    "peer": "peer",
    "system": "wake",
}
# The caller keys that go to the agent with a trigger or a peer message.
_TRIGGER_KEYS = ("trigger", "schedule", "subscription", "review", "input")


class MachineRuntime(Protocol):
    """The outer shell as the harness uses it (``MachineComponent``)."""

    async def ensure(self, agent_id: str) -> None:
        """Provision the machine if needed, open its channel and start it."""
        ...

    async def halt(self, agent_id: str) -> None:
        """Stop the machine. Keep the machine and its channel."""
        ...

    async def converge(self, agent_id: str, *, updated: bool = False) -> None:
        """Make the machine match the agent as it is now. ``updated`` is
        true for a saved change of the agent: a new definition version
        gets a machine version first (TASK-210.7)."""
        ...

    async def deliver(  # noqa: PLR0913
        self,
        agent_id: str,
        *,
        thread: str,
        text: str,
        hagent: dict[str, Any],
        invocation_id: str,
        source: str,
    ) -> agui.RunState:
        """Run one AG-UI run on the ``agui`` port. Raise
        ``EndpointBusyError`` when the port does not answer."""
        ...


def agui_source(request: InvocationRequest) -> str:
    """The AG-UI source of section 7.1 for a router source."""
    return _SOURCES.get(request.source, "invoke")


def run_text(request: InvocationRequest) -> str:
    """The user message of the run. A chat message is the operator text.
    Each other invocation sends its text and data as one data frame: a
    JSON object, so the agent code can read it."""
    if request.source == "chat":
        return request.text or ""
    frame: dict[str, Any] = {"source": request.source}
    if request.text is not None:
        frame["text"] = request.text
    if request.data:
        frame["data"] = dict(request.data)
    return json_text.dumps(frame, ensure_ascii=False, default=str)


def hagent_props(
    request: InvocationRequest, invocation_id: str, source: str
) -> dict[str, Any]:
    """``forwardedProps.hagent`` of section 7.1."""
    caller = dict(request.caller)
    trigger = {k: caller[k] for k in _TRIGGER_KEYS if k in caller} or None
    peer = caller.get("peer") if source == "peer" else None
    return {
        "source": source,
        "invocation_id": invocation_id,
        "result_schema": (
            None if request.result_schema is None else dict(request.result_schema)
        ),
        "trigger": trigger if source == "trigger" else None,
        "peer": peer if isinstance(peer, dict) else None,
    }


def result_problem(schema: Any, result: Any) -> str | None:
    """Why ``result`` fails ``schema``, or ``None``."""
    try:
        errors = schema_errors(safe_validator(schema), result)
    except SchemaRefusedError as err:
        return f"the result schema cannot be applied: {err}"
    if not errors:
        return None
    first = errors[0]
    where = "/".join(str(p) for p in first.absolute_path) or "the result"
    return f"{where}: {first.message}"


class MachineHarness(BaseHarness):
    """The machine harness."""

    def __init__(self, runtime: MachineRuntime) -> None:
        self._runtime = runtime

    @property
    # ty: the base has a writable attribute; this harness has a fixed descriptor.
    def descriptor(self) -> HarnessDescriptor:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        return MACHINE

    def refusal(
        self, agent: Agent, request: InvocationRequest, *, dry_run: bool
    ) -> tuple[str, str] | None:
        del agent
        if dry_run:
            return "not_supported", "A machine agent has no test invocation."
        if request.source == "assist":
            return (
                MACHINE_ASSIST_UNSUPPORTED,
                "A machine agent does not take Assist requests yet.",
            )
        return None

    async def run(self, run: HarnessRun) -> InvocationResult:
        agent_id = run.agent.id
        request = run.request
        try:
            await self._runtime.ensure(agent_id)
        except Exception as err:
            _LOG.exception("machine of agent %s did not start", agent_id)
            return await run.fallback(
                "runtime_unavailable", error=f"the machine did not start: {err}"
            )
        source = agui_source(request)
        thread = (
            agui.thread_id(agent_id)
            if source == "chat"
            else f"hagent-invocation-{run.invocation_id}"
        )
        try:
            state = await self._runtime.deliver(
                agent_id,
                thread=thread,
                text=run_text(request),
                hagent=hagent_props(request, run.invocation_id, source),
                invocation_id=run.invocation_id,
                source=source,
            )
        except EndpointBusyError as err:
            return await run.fallback(
                "runtime_unavailable", error=f"{MACHINE_BUSY}: {err}"
            )
        if state.status == "error":
            return await run.finish(
                "error",
                path=PATH,
                error_code=state.error_code or "run_error",
                error=state.error or "the run failed",
            )
        if state.status == "interrupted":
            # The answer of the operator goes in ``resume`` of a later run.
            # Pins for interrupts are not built yet (TASK-210.5 notes).
            return await run.finish(
                "error",
                path=PATH,
                error_code="interrupted",
                error="the run waits for the operator: "
                + json.dumps([i.get("reason") for i in state.interrupts]),
            )
        result = state.outcome()
        if request.result_schema is not None:
            problem = result_problem(request.result_schema, result)
            if problem is not None:
                return await run.finish(
                    "error",
                    path=PATH,
                    error_code="invalid_result",
                    error=f"the result does not match the schema: {problem}",
                )
        return await run.finish("ok", path=PATH, result=result)

    async def changed(self, change: AgentChange) -> None:
        # The runtime reads the agent again under the lock of the agent, so
        # the end state follows the last change, not the order of the tasks.
        agent = change.agent
        if change.action != "deleted" and (
            agent is None or not MACHINE.owns(agent.definition)
        ):
            return
        await self._runtime.converge(
            change.agent_id, updated=change.action == "updated"
        )
