"""The calls of the client library (design-code-first 10.2 and 10.3).

The code of a code agent calls tools through the client library ``hagent``.
Each call is a ``call`` frame on the channel of the worker. ``CodeCalls``
handles the calls of one invocation:

- **Identity.** The agent snapshot, the invocation ID and the source come
  from the runtime, which took them from the router. The frame holds only a
  sequence number, the tool name and the arguments.
- **Path.** Each call goes through the tool executor of ``for_code``: the
  scope check of the tool, the approval check and the audit log. The
  executor knows only the tools of ``CODE_TOOL_NAMES``. The context has the
  origin ``code``: a call that needs approval fails with
  ``approval_required`` and never reaches the approval queue, and the audit
  log records each call with the invocation ID.
- **Limits.** One invocation makes at most ``worker.tool_calls`` calls
  (``tool_call_limit``), and at most ``worker.model_calls`` of them are
  ``llm.ask`` or ``llm.decide`` (``model_call_limit``). The audit log
  records the first refused call of each limit in one invocation. The
  next refused calls of that limit get the same error with no audit row,
  so a loop past a limit cannot fill the database. The guard of the
  invocation applies to each model call as well: the model allowlist, the
  price limits, the ``max_model_calls`` guardrail and the daily budget
  (``guardrails/`` and the meter).
- **Mode.** In shadow mode (design-code-first 16, TASK-66.7) the context
  has ``shadow``. The executor runs the scope and approval checks, and then
  records each write as a would-be write and does not carry it out. Reads,
  LLM calls and writes to the agent's own private stores run for real. A
  test invocation (TASK-66.8) sets ``dry_run``. The mode fails closed: a
  call is a shadow call if the definition at the start of the invocation
  or the current definition says ``shadow`` (``shadow_now``). A switch to
  shadow thus takes effect at the next call, and a switch to live at the
  next invocation.

The handler runs in the task of the invocation (``Worker.invoke``), so the
guard and ``current_invocation`` of the router apply to each call.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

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
OUTPUT_SET = "output.set"


@dataclass(slots=True)
class CodeCalls:
    """The call handler of one invocation (``Worker.invoke``).

    ``executor`` is the executor of ``ToolExecutor.for_code``, or ``None``
    when the tools component does not run: each call then fails with
    ``unavailable``. ``shadow_now`` tells if the current definition of the
    agent says ``shadow``, or if the app cannot tell (fail closed). After
    the first such answer, each later call of the invocation is a shadow
    call too.
    """

    executor: ToolExecutor | None
    agent: Agent
    invocation_id: str
    source: str | None
    dry_run: bool = False
    shadow: bool = False
    shadow_now: Callable[[], Awaitable[bool]] | None = None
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
    # The output keys of each ``output.set`` call that went through: live,
    # shadow or dry run (TASK-108, required outputs).
    written: set[str] = field(default_factory=set)

    @property
    def context(self) -> ToolContext:
        """The tool context of each call: never from the frame."""
        from hagent_app.tools.base import ToolContext  # noqa: PLC0415 - cycle

        return ToolContext(
            self.agent,
            invocation_id=self.invocation_id,
            dry_run=self.dry_run,
            source=self.source,
            origin=CODE_ORIGIN,
            force_shadow=self.shadow or self.record_own,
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
        if not self.shadow and self.shadow_now is not None:
            self.shadow = await self._shadow_now(self.shadow_now)
        ctx = self.context
        worker = self.agent.definition.worker
        if self.tool_calls >= worker.tool_calls:
            message = (
                f"this invocation made {self.tool_calls} calls; the core allows "
                f"{worker.tool_calls} (worker.tool_calls)"
            )
            return await self._refuse(executor, tool, args, TOOL_CALL_LIMIT, message)
        self.tool_calls += 1
        if tool in MODEL_TOOLS:
            if self.model_calls >= worker.model_calls:
                message = (
                    f"this invocation made {self.model_calls} LLM and decision "
                    f"calls; the core allows {worker.model_calls} "
                    "(worker.model_calls)"
                )
                return await self._refuse(
                    executor, tool, args, MODEL_CALL_LIMIT, message
                )
            self.model_calls += 1
        result = await executor.execute(ctx, tool, args)
        if tool == OUTPUT_SET and result.ok:
            values = args.get("values")
            if isinstance(values, dict):
                self.written.update(str(k) for k in values)
        return result

    @staticmethod
    async def _shadow_now(check: Callable[[], Awaitable[bool]]) -> bool:
        try:
            return await check()
        except Exception:
            # Fail closed: a call whose mode the app cannot tell is a shadow
            # call.
            _LOG.exception("cannot read the current mode of the agent")
            return True

    async def _refuse(
        self,
        executor: ToolExecutor,
        tool: str,
        args: dict[str, Any],
        limit: str,
        message: str,
    ) -> ToolResult:
        """Refuse a call at ``limit``. Only the first refusal of each limit
        in the invocation writes an audit row."""
        from hagent_app.tools.base import ToolResult  # noqa: PLC0415 - cycle

        if limit in self.audited_limits:
            return ToolResult(False, error_code=limit, error=message)
        self.audited_limits.add(limit)
        return await executor.refuse(self.context, tool, args, limit, message)
