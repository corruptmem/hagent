"""The ``self.fork`` tool: work off the main thread (task-58).

A **fork** is an agent turn that starts from a snapshot of the main
history of the agent and runs outside its invocation queue (ADR 2026-11-24
"Run forked turns off the main thread"). The tool returns the fork ID at
once and never waits for the fork. The turns of the fork never go into the
main history: the main history gets one short marker when the fork ends.
``memory.search`` and ``memory.read_turn`` find the fork turn.

Scope: the fork runs as the invocation agent, with its own core (scope,
outputs, approvals, guardrails and budget). The agent ID comes from the
invocation, never from the model arguments. The tool refuses a call from a
fork (``fork_nested``) and a call over the limit of forks of the agent
(``fork_limit``). In a dry run, the executor records the call and starts
no fork (the tool ``writes``).
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import StringConstraints

from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.stores import ForkAccess, StoreError

# The longest task text. It matches ``pipeline.forks.MAX_TASK_CHARS``.
MAX_TASK_CHARS = 8000
FORK_SOURCE = "fork"
# The tool context source of the handler stage (``pipeline/rules/stage.py``).
HANDLER_SOURCE = "handler"

Task = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TASK_CHARS),
]


def _access(env: ToolEnv) -> ForkAccess:
    if env.forks is None:
        msg = "forks are not available yet"
        raise ToolUnavailableError(msg)
    return env.forks


def _refuse_source(ctx: ToolContext) -> None:
    """Refuse a call from a fork or from the handler stage.

    A handler runs under its own tools and limits; a fork would escape them
    (task-58 review M2). ``pipeline/models.handler_tools`` never grants the
    tool either.
    """
    if ctx.source == FORK_SOURCE:
        raise StoreError("fork_nested", "a fork cannot start a fork")
    if ctx.source == HANDLER_SOURCE:
        raise StoreError(
            "fork_not_allowed",
            "a handler cannot start a fork; set fork: true on the handler",
        )


class ForkArgs(Args):
    """Arguments of ``self.fork``."""

    task: Task


class SelfFork(Tool):
    """Start a fork of the agent with a task."""

    name = "self.fork"
    group = "self"
    description = (
        "Start a fork: a separate turn of you that starts from your current "
        "history and does 'task' off your main thread, for long work such "
        "as a review. You get the fork_id at once; nothing waits for the "
        "fork, and your later invocations are not blocked. The fork has your "
        "tools, scopes and budget. Its turns do not go into your "
        "main history: when it ends, your history gets a short marker with "
        "the fork ID, the status, the cost and the start of the result. Use "
        "memory.search or memory.read_turn to read the fork in full. The "
        "fork does not see this turn: the history holds a turn only when it "
        "ends, so put the context that the fork needs into 'task'. A fork "
        "cannot start a fork, a handler cannot call this tool, and the app "
        "limits the forks that run at the same time (fork_limit)."
    )
    args_model = ForkArgs
    writes = True
    audited = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ForkArgs
    ) -> Prepared:
        access = _access(env)
        _refuse_source(ctx)
        running, limit = access.fork_room(ctx.agent.id)
        if running >= limit:
            raise StoreError(
                "fork_limit",
                f"you run {running} forks; the limit is {limit}. Wait for a "
                "fork to end",
            )
        return Prepared({"task_chars": len(args.task)}, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: ForkArgs = prepared.payload
        _refuse_source(ctx)
        try:
            return await _access(env).start_fork(
                ctx.agent.id, args.task, started_by=ctx.invocation_id
            )
        except StoreError:
            raise
        except Exception as err:
            code = getattr(err, "code", None)
            if isinstance(code, str):
                raise StoreError(code, getattr(err, "message", str(err))) from err
            raise


FORK_TOOLS: tuple[Tool, ...] = (SelfFork(),)
