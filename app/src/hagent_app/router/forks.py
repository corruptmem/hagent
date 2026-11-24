"""Forked turns: work of an agent off its main thread (task-58).

ADR 2026-11-24 "Run forked turns off the main thread" records the decision.

Terms:

- **Main thread**: the invocation queue of an agent (its lanes, design
  section 9.6) and the one history of the agent (section 13.1).
- **Fork**: an invocation with the source ``fork``. It runs outside the
  lanes of the agent, so it never waits for, blocks or cancels a main
  invocation, and no main invocation waits for it. Its fork ID is its
  invocation ID.
- **Origin**: what started the fork. ``tool``: the ``self.fork`` tool. The
  fork is an agent turn that starts from a snapshot of the main history.
  ``handler``: a model-call handler with ``fork: true``. The fork runs the
  handler, which has no history, as it runs in the handler stage.
- **Marker**: the one short history entry that a fork adds to the main
  history when it ends. The turns of the fork never go into the main
  history.

The router owns the forks (``RouterComponent.fork``). This module holds
the parts that do not need the router: the slots per agent, the request
and the marker text.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.router.models import (
    FORK_KEY,
    FORK_SOURCE,
    InvocationRequest,
    InvocationResult,
)

if TYPE_CHECKING:
    from hagent_app.agents import Agent

type ForkOrigin = Literal["tool", "handler"]

# The most characters of the task and of the result in the marker. The
# marker stays short: the fork turn holds the full text.
MARKER_TASK_CHARS = 200
MARKER_RESULT_CHARS = 300
MAX_TASK_CHARS = 8000


class ForkError(Exception):
    """A fork that cannot start. ``code`` is stable.

    ``fork_limit``: the agent runs ``router.max_forks_per_agent`` forks.
    ``fork_nested``: a fork tried to start a fork. ``agent_not_found``,
    ``agent_off``: the agent cannot run. ``not_running``: the router stops.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ForkOutcome:
    """The outcome of the body of a handler fork."""

    answered: bool
    result: Any = None
    reason: str | None = None
    turn_id: str | None = None


# The body of a handler fork: it gets the agent snapshot of the fork and the
# fork ID, and runs the handler.
type ForkBody = Callable[[Agent, str], Awaitable[ForkOutcome]]


def fork_request(  # noqa: PLR0913 - one request, described by its parts
    agent_id: str,
    task: str,
    *,
    origin: ForkOrigin,
    started_by: str | None,
    handler: Mapping[str, Any] | None = None,
    source: str | None = None,
) -> InvocationRequest:
    """The invocation request of a fork.

    ``started_by`` is the invocation that started the fork. It is no
    parent invocation: a cancel of that invocation does not reach the fork,
    and the cost of the fork never counts toward it. ``source`` is the
    source of the invocation that a handler fork answers.
    """
    block: dict[str, Any] = {
        "task": task[:MAX_TASK_CHARS],
        "origin": origin,
        "started_by": started_by,
    }
    if handler is not None:
        block["handler"] = dict(handler)
    if source is not None:
        block["source"] = source
    return InvocationRequest(
        agent_id, FORK_SOURCE, text=task[:MAX_TASK_CHARS], caller={FORK_KEY: block}
    )


def fork_block(request: InvocationRequest) -> dict[str, Any]:
    """The fork block of a fork request."""
    block = request.caller.get(FORK_KEY)
    return dict(block) if isinstance(block, Mapping) else {}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _one_line(value: Any) -> str:
    """A JSON form on one line, so that no text can start a new entry."""
    return json.dumps(value, ensure_ascii=False, default=str)


def marker_text(
    fork_id: str, block: Mapping[str, Any], result: InvocationResult
) -> str:
    """The text of the marker of one ended fork in the main history.

    It holds the fork ID, the origin, the task, the outcome, the cost and
    the turn ID, so that ``memory.read_turn`` can open the fork turn. The
    task and the result are clipped.
    """
    head = [f"### Fork {fork_id}", f"origin {block.get('origin', 'tool')}"]
    if block.get("started_by"):
        head.append(f"started by {block['started_by']}")
    lines = [" | ".join(head)]
    task = str(block.get("task") or "")
    lines.append("Task: " + _one_line(_clip(task, MARKER_TASK_CHARS)))
    status = f"Status: {result.status}"
    reason = result.fallback_reason or result.error_code
    if reason:
        status += f" ({reason})"
    status += f" | cost {result.cost_usd:.4f} USD"
    lines.append(status)
    if result.turn_id:
        lines.append(f"Fork turn: {result.turn_id} (memory.read_turn reads it)")
    if result.result is not None:
        text = (
            result.result
            if isinstance(result.result, str)
            else _one_line(result.result)
        )
        lines.append("Result: " + _one_line(_clip(text, MARKER_RESULT_CHARS)))
    return "\n".join(lines)


class ForkSlots[T]:
    """The running forks of each agent, with the limit per agent."""

    def __init__(self, limit: int = 2) -> None:
        self.limit = limit
        self._jobs: dict[str, set[T]] = {}

    def count(self, agent_id: str) -> int:
        """The number of forks of the agent that run now."""
        return len(self._jobs.get(agent_id, ()))

    def take(self, agent_id: str, job: T) -> bool:
        """Add the job if the agent has a free slot. Return false if not."""
        jobs = self._jobs.setdefault(agent_id, set())
        if len(jobs) >= self.limit:
            if not jobs:
                del self._jobs[agent_id]
            return False
        jobs.add(job)
        return True

    def release(self, agent_id: str, job: T) -> None:
        """Remove the job. Never raises."""
        jobs = self._jobs.get(agent_id)
        if jobs is None:
            return
        jobs.discard(job)
        if not jobs:
            del self._jobs[agent_id]

    def __iter__(self) -> Iterator[T]:
        return iter([job for jobs in self._jobs.values() for job in jobs])

    def clear(self) -> None:
        """Forget every job."""
        self._jobs.clear()


__all__ = [
    "MAX_TASK_CHARS",
    "ForkBody",
    "ForkError",
    "ForkOrigin",
    "ForkOutcome",
    "ForkSlots",
    "fork_block",
    "fork_request",
    "marker_text",
]
