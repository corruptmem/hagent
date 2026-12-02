"""The test invocation of a code agent (``POST api/agents/{id}/test``,
TASK-68).

A test invocation of a code agent runs its entry function once on a
one-off worker (``code/oneoff.py``), as ``code.test_invoke`` does for the
conversation. It never uses the warm worker of the agent:

- **Dry run.** Each call of the code goes through ``CodeCalls`` with
  ``dry_run``: the executor runs the scope check and the approval check,
  and then returns the request that it would send. No call reaches HA, no
  output is set, and LLM calls do not run. The executor is the copy of
  ``ToolExecutor.for_code`` with a shadow recorder that keeps nothing
  (``MemoryShadow``), so a test adds no row to ``code_shadow_writes``.
- **Sample states.** With sample states, the executor reads them in place
  of the state cache (``ToolExecutor.with_states``).
- **Capture.** ``PlannedCapture`` keeps each would-be write (the planned
  call) and each refused call, in the form of the test of a pipeline agent
  (``router/api.py``).
- **Kind.** The invocation has the kind ``call`` and the mode ``test``.
- **Runs.** The run counts toward ``runs_per_turn`` under the key of the
  test invocation, so each test has its own count.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Any

from hagent_app.code.calls import CodeCalls
from hagent_app.code.contract import invocation_data

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.code.channel import CallFrame
    from hagent_app.code.oneoff import OneOffRunner
    from hagent_app.router.models import InvocationRequest
    from hagent_app.tools.base import StateView
    from hagent_app.tools.executor import ToolExecutor

# The most planned, refused and other calls that a test shows.
MAX_CALLS = 100
TEST_SOURCE = "test"


@dataclass(slots=True)
class PlannedCapture:
    """A call handler that keeps the planned and the refused calls of one
    test run."""

    inner: Callable[[CallFrame], Awaitable[dict[str, Any]]]
    planned: list[dict[str, Any]] = field(default_factory=list)
    denied: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, frame: CallFrame) -> dict[str, Any]:
        reply = await self.inner(frame)
        ok = bool(reply.get("ok"))
        data = reply.get("data") if ok else None
        raw_error = reply.get("error") if not ok else None
        error: Mapping[str, Any] = raw_error if isinstance(raw_error, Mapping) else {}
        if len(self.calls) < MAX_CALLS:
            self.calls.append(
                {"tool": frame.tool, "ok": ok, "error": error.get("code")}
            )
        if isinstance(data, Mapping) and data.get("dry_run"):
            if len(self.planned) < MAX_CALLS:
                planned = dict(data.get("request") or {})
                if frame.tool != "ha.call_service":
                    planned["tool"] = frame.tool
                planned["needs_approval"] = bool(data.get("needs_approval"))
                self.planned.append(planned)
        elif not ok and len(self.denied) < MAX_CALLS:
            denied = dict(frame.args) if isinstance(frame.args, Mapping) else {}
            denied["tool"] = frame.tool
            denied["code"] = error.get("code")
            denied["reason"] = error.get("message") or error.get("code")
            self.denied.append(denied)
        return reply

    @property
    def written(self) -> set[str]:
        """The output keys of the ``output.set`` calls that went through."""
        return self.inner.written if isinstance(self.inner, CodeCalls) else set()


@dataclass(frozen=True, slots=True)
class CodeTestRun:
    """The outcome of one test run: the outcome of the one-off runner
    (``outcome``) and the calls of the code."""

    outcome: dict[str, Any]
    planned: list[dict[str, Any]]
    denied: list[dict[str, Any]]
    calls: list[dict[str, Any]]

    @property
    def ok(self) -> bool:
        """True when the code returned a valid result."""
        return self.outcome.get("status") == "ok"

    @property
    def response(self) -> Any:
        """The ``response`` of the result, as a live invocation returns it."""
        result = self.outcome.get("result")
        return result.get("response") if isinstance(result, Mapping) else None

    def error(self) -> str:
        """A short text of a run that did not end ok."""
        out = self.outcome
        status = str(out.get("status"))
        detail = out.get("exception") or out.get("error") or out.get("limit")
        if status == "invalid":
            detail = "the result is not valid"
        return f"{status}: {detail}" if detail else status


async def run_test(  # noqa: PLR0913 - one argument for each part of the run
    runner: OneOffRunner,
    executor: ToolExecutor | None,
    agent: Agent,
    invocation_id: str,
    request: InvocationRequest,
    *,
    states: StateView | None = None,
    time_zone: tzinfo,
) -> CodeTestRun:
    """Run ``request`` once on a one-off worker as a dry run. Raise
    ``OneOffError`` when the run cannot start."""
    # Imported here: the conversation tools import the tools package, which
    # imports packages that import this package (import cycle).
    from hagent_app.tools.conversation_tools import MemoryShadow  # noqa: PLC0415

    code_executor = None
    if executor is not None:
        code_executor = executor.for_code().with_shadow(MemoryShadow())
        if states is not None:
            code_executor = code_executor.with_states(states)
    calls = CodeCalls(
        code_executor,
        agent,
        invocation_id,
        TEST_SOURCE,
        dry_run=True,
        shadow=agent.definition.mode == "shadow",
    )
    capture = PlannedCapture(calls)
    invocation = invocation_data(
        invocation_id=invocation_id,
        agent_id=agent.id,
        kind="call",
        now=datetime.now(time_zone),
        mode="test",
        commit=None,
        dirty=False,
        text=request.text,
        data=request.turn_data,
        caller=request.caller,
        result_schema=None,
    )
    outcome = await runner.run(
        agent,
        turn_id=invocation_id,
        invocation_id=invocation_id,
        invocation=invocation,
        calls=capture,  # type: ignore[arg-type]
        kind="call",
    )
    return CodeTestRun(outcome, capture.planned, capture.denied, capture.calls)
