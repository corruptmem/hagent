"""The calls of the client library (design-code-first 10.2 and 10.3).

The code of a code agent calls tools through the client library ``hagent``.
Each call is a ``call`` frame on the channel of the worker. ``CodeCalls``
handles the calls of one invocation:

- **Identity.** The agent snapshot, the invocation ID and the source come
  from the runtime, which took them from the router. The frame holds only a
  sequence number, the tool name and the arguments.
- **Path.** Each call goes through the tool executor of ``for_code``: the
  scope check of the tool and the audit log. The executor knows only the
  tools of ``CODE_TOOL_NAMES``. The context has the origin ``code``: the
  audit log records each call with the invocation ID.
- **Limits.** One invocation makes at most ``worker.tool_calls`` calls
  (``tool_call_limit``), and at most ``worker.model_calls`` of them are
  ``llm.ask`` or ``llm.decide`` (``model_call_limit``). The audit log
  records the first refused call of each limit in one invocation. The
  next refused calls of that limit get the same error with no audit row,
  so a loop past a limit cannot fill the database. The guard of the
  invocation applies to each model call as well: the ``max_model_calls``
  guardrail and the daily budget (``guardrails/`` and the meter). The
  providers component refuses a model that the app does not know or that
  ``allowed_models`` does not allow (TASK-157).
- **Mode.** In shadow mode (design-code-first 16, TASK-66.7) the context
  has ``shadow``. The executor runs the scope check, and then
  records each write as a would-be write and does not carry it out. Reads,
  LLM calls and writes to the agent's own private stores run for real. A
  test invocation (TASK-66.8) sets ``dry_run``. The mode fails closed: a
  call is a shadow call if the definition at the start of the invocation
  or the current definition says ``shadow`` (``current_now``). A switch to
  shadow thus takes effect at the next call, and a switch to live at the
  next invocation.
- **Current definition** (TASK-203). Each call reads the current agent
  (``current_now``). ``call_agent`` compares its reach with the reach of
  the start definition (``guard.wider_reach``):

  - not wider: the call runs under the current definition (its tool
    groups, its HA scope and its knowledge attachments). A narrower
    definition thus takes effect at the next call;
  - wider only: the call runs under the start definition. A wider
    definition takes effect at the next invocation, also when the agent
    widens its own core;
  - wider in one part and narrower in another: the call fails with
    ``definition_changed`` (fail closed). The next invocation gets the new
    definition.

  A call fails with ``agent_off`` when the agent is deleted or turned off,
  or when the app cannot read it (fail closed).

The handler runs in the task of the invocation (``Worker.invoke``), so the
guard and ``current_invocation`` of the router apply to each call.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hagent_app.code.fixed import worker_limits_of
from hagent_app.code.guard import wider_reach
from hagent_app.repos.render import core_data

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hagent_app.agents.models import Agent
    from hagent_app.code.channel import CallFrame
    from hagent_app.tools.base import ToolContext, ToolResult
    from hagent_app.tools.executor import ToolExecutor

# The origin of each call from code (``ToolContext.origin``), the same value
# as ``tools.executor.CODE_ORIGIN``. The tools package imports the code
# runtime, so this module imports the tools in its functions only.
CODE_ORIGIN = "code"
_LOG = logging.getLogger(__name__)

# The tools that count toward ``worker.model_calls``.
MODEL_TOOLS = frozenset({"llm.ask", "llm.decide"})
TOOL_CALL_LIMIT = "tool_call_limit"
MODEL_CALL_LIMIT = "model_call_limit"
UNAVAILABLE = "unavailable"
# The refusal of a call whose agent is deleted or turned off, or whose
# current definition the app cannot read (TASK-203, fail closed).
AGENT_OFF = "agent_off"
AGENT_OFF_TEXT = "the agent is turned off, or the app cannot read its definition"
# The refusal of a call whose current definition is wider than the start
# definition in one part and narrower in another (TASK-203, fail closed).
DEFINITION_CHANGED = "definition_changed"
DEFINITION_CHANGED_TEXT = (
    "the definition of the agent changed during this run; "
    "the next run gets the new definition"
)
# The text of each refusal of ``call_agent``.
REFUSAL_TEXT = {
    AGENT_OFF: AGENT_OFF_TEXT,
    DEFINITION_CHANGED: DEFINITION_CHANGED_TEXT,
}


async def read_current(read: Callable[[], Awaitable[Agent | None]]) -> Agent | None:
    """The current agent from ``read``, or ``None`` when the agent is
    deleted or turned off, or when the read fails (fail closed)."""
    try:
        current = await read()
    except Exception:
        _LOG.exception("cannot read the current definition of the agent")
        return None
    if current is None or not current.enabled:
        return None
    return current


async def call_agent(
    start: Agent, read: Callable[[], Awaitable[Agent | None]]
) -> Agent | str:
    """The agent that a call of a run runs under (TASK-203), or the error
    code of the refusal (``REFUSAL_TEXT``). ``start`` is the agent at the
    start of the run, ``read`` reads the current agent.

    - A deleted, turned-off or unreadable agent: ``agent_off``.
    - Current not wider than start: the current agent. A narrower
      definition applies at the next call.
    - Current wider only: the start agent. A wider definition applies at
      the next run, also when the agent widens its own core.
    - Current wider in one part and narrower in another:
      ``definition_changed`` (fail closed).
    """
    current = await read_current(read)
    if current is None:
        return AGENT_OFF
    old = core_data(start.definition)
    new = core_data(current.definition)
    if not wider_reach(old, new):
        return current
    if not wider_reach(new, old):
        return start
    return DEFINITION_CHANGED


@dataclass(slots=True)
class CodeCalls:
    """The call handler of one invocation (``Worker.invoke``).

    ``executor`` is the executor of ``ToolExecutor.for_code``, or ``None``
    when the tools component does not run: each call then fails with
    ``unavailable``. ``current_now`` reads the current agent (TASK-203):
    ``call_agent`` picks the definition of each call. When the current
    agent says ``shadow``, each later call of the invocation is a shadow
    call too.
    """

    executor: ToolExecutor | None
    agent: Agent
    invocation_id: str
    source: str | None
    dry_run: bool = False
    shadow: bool = False
    current_now: Callable[[], Awaitable[Agent | None]] | None = None
    # Record the writes to the agent's own private stores too
    # (``ToolContext.record_own``). It applies to shadow calls only.
    record_own: bool = False
    # The ``live`` choice of a call from a command (``ToolContext.live``):
    # the channel of the command sets it for each call.
    live: bool | None = None
    tool_calls: int = 0
    model_calls: int = 0
    # The limits that have their audit row in this invocation.
    audited_limits: set[str] = field(default_factory=set)

    @property
    def context(self) -> ToolContext:
        """The tool context of a call under the definition at the start of
        the invocation: never from the frame."""
        return self._context(self.agent)

    def _context(self, agent: Agent) -> ToolContext:
        """The tool context of a call under the definition of ``agent``.
        The mode of the start definition still applies (fail closed)."""
        from hagent_app.tools.base import ToolContext  # noqa: PLC0415 - cycle

        return ToolContext(
            agent,
            invocation_id=self.invocation_id,
            dry_run=self.dry_run,
            source=self.source,
            origin=CODE_ORIGIN,
            force_shadow=self.shadow
            or self.record_own
            or self.agent.definition.mode == "shadow",
            record_own=self.record_own,
            live=self.live,
        )

    async def __call__(self, frame: CallFrame) -> dict[str, Any]:
        """Run one call. Return the JSON form of the tool result."""
        result = await self.run(frame.tool, frame.args)
        return result.to_data()

    async def run(self, tool: str, args: dict[str, Any]) -> ToolResult:
        """Run one call of ``tool`` with ``args``."""
        from hagent_app.tools.base import ToolResult  # noqa: PLC0415 - cycle

        executor = self.executor
        if executor is None:
            return ToolResult(
                False, error_code=UNAVAILABLE, error="the tools do not run yet"
            )
        agent = self.agent
        if self.current_now is not None:
            found = await call_agent(self.agent, self.current_now)
            if isinstance(found, str):
                return await self._refuse(
                    executor, tool, args, found, REFUSAL_TEXT[found]
                )
            agent = found
            self.shadow = self.shadow or found.definition.mode == "shadow"
        ctx = self._context(agent)
        worker = worker_limits_of(self.agent.id)
        if self.tool_calls >= worker.tool_calls:
            message = (
                f"this invocation made {self.tool_calls} calls; the app allows "
                f"{worker.tool_calls} (the fixed worker limit)"
            )
            return await self._refuse(executor, tool, args, TOOL_CALL_LIMIT, message)
        self.tool_calls += 1
        if tool in MODEL_TOOLS:
            if self.model_calls >= worker.model_calls:
                message = (
                    f"this invocation made {self.model_calls} LLM and decision "
                    f"calls; the app allows {worker.model_calls} "
                    "(the fixed worker limit)"
                )
                return await self._refuse(
                    executor, tool, args, MODEL_CALL_LIMIT, message
                )
            self.model_calls += 1
        return await executor.execute(ctx, tool, args)

    async def _refuse(
        self,
        executor: ToolExecutor,
        tool: str,
        args: dict[str, Any],
        limit: str,
        message: str,
    ) -> ToolResult:
        """Refuse a call at ``limit`` (a limit, or a refusal of
        ``call_agent``). Only the first refusal of each code in the
        invocation writes an audit row."""
        from hagent_app.tools.base import ToolResult  # noqa: PLC0415 - cycle

        if limit in self.audited_limits:
            return ToolResult(False, error_code=limit, error=message)
        self.audited_limits.add(limit)
        return await executor.refuse(self.context, tool, args, limit, message)
