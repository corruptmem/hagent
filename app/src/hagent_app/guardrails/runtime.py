"""The guardrails of each handler model call (ADR 2026-11-22, task-51.4).

The core of an agent sets limits that its pipeline cannot pass (design
section 7.1). This module enforces one of them outside the agent:

- **Model calls per invocation.** The handlers of one invocation make at
  most ``guardrails.max_model_calls`` model calls. Each retry is a call,
  because the provider bills it. When the value is ``None`` (the default,
  task-52), no limit applies for one invocation. The guard still counts
  the calls, and the daily budget still applies.

The core has no model allowlist and no price limits (TASK-157). The
providers component checks each model call of an agent before any
request: the app must know the model, and the installation setting
``allowed_models`` must allow it (``providers/allowed_models.py``).

A **guard** (``InvocationGuard``) holds the core of one invocation and its
call counter. The router starts it for each invocation
(``start_invocation``) and makes it current around the handler stage. The
model tools of the fallback (``self.ask_model`` and ``self.decide``) make
the same guard current around their calls, so they share the counter. The
fallback turn's own chat calls run without it.
Backtests and shadow runs set a guard that does not count calls.
``Meter.call`` (``providers/meter.py``) asks the guard before it reserves
the cost of a chat or decision call. Embedding
calls are not model calls of a handler: knowledge search in a rule context
makes them with the model of the settings.

The meter is the one path to every provider. So a new handler type (for
example the model handlers of task-51.3) is under the same checks with no
code of its own. It only has to run inside the handler stage, or inside
``guarded``.

``GuardrailError`` is a ``ProviderError`` that the retry policy does not
retry (``providers/retry.py``).

**Sub-agents** (task-51.5). The guard of a sub-agent invocation links to a
guard of its parent (``InvocationGuard.parent``), and that one to the guard
of its own parent. A call must pass the call count of each guard of the
chain that counts. The link is the live guard of the parent
invocation when the parent waits for the sub-agent (a sub-agent handler or
a message tool), so the calls count toward the parent invocation too.
Else the router builds guards from the current cores of the ancestors
that check but do not count. The chain depth is carried the same way: a
handler of a sub-agent counts toward the chain depth of each ancestor
invocation (``note_handler``, ``chain_room``).

The router never passes a guard through a context variable to another
task. ``asyncio.create_task`` copies the context, so a task started inside
a guard would keep it after the block ends. The router clears the guard
variables at the start of each invocation task (``clear_context``) and
builds the parent link from the job.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hagent_app.providers.errors import ProviderError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.providers.prices import PriceTable, TokenUsage

_LOG = logging.getLogger(__name__)

# The call types that the guard checks. Embeddings are not handler models.
GUARDED_CALL_TYPES = frozenset({"chat", "decision"})


class GuardrailError(ProviderError):
    """A guardrail of the core refused a call. ``code`` is stable.

    Code: ``model_call_limit``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"guardrail {code}: {message}")
        self.code = code
        self.message = message


@dataclass(slots=True)
class InvocationGuard:
    """The guardrails of one invocation, and its count of model calls.

    ``count_calls`` is false for backtests and shadow runs: they have no
    invocation to count.
    """

    agent_id: str
    definition: AgentDefinition
    count_calls: bool = True
    model_calls: int = 0
    # The guard of the parent agent of a sub-agent (task-51.5), or None.
    parent: InvocationGuard | None = None
    # The handlers that ran in this invocation and in the invocations of
    # its sub-agents (the chain depth, task-51.5).
    handlers_run: int = 0

    def chain(self) -> list[InvocationGuard]:
        """This guard and the guards of its ancestors, nearest first."""
        found: list[InvocationGuard] = []
        guard: InvocationGuard | None = self
        while guard is not None:
            found.append(guard)
            guard = guard.parent
        return found

    def admit(
        self,
        provider: str,
        model: str,
        *,
        price_provider: str,
        estimate: TokenUsage,
        prices: PriceTable,
    ) -> None:
        """Check one model call against every guard of the chain.

        Raise ``GuardrailError``. Count the call only when every guard
        allows it.
        """
        chain = self.chain()
        for distance, guard in enumerate(chain):
            guard.check(
                provider,
                model,
                price_provider=price_provider,
                estimate=estimate,
                prices=prices,
                distance=distance,
            )
        for guard in chain:
            if guard.count_calls:
                guard.model_calls += 1

    def check(  # noqa: PLR0913 - one call, described by its parts
        self,
        provider: str,
        model: str,
        *,
        price_provider: str,
        estimate: TokenUsage,
        prices: PriceTable,
        distance: int = 0,
    ) -> None:
        """Check one model call against this guard only. Count nothing."""
        del provider, model, price_provider, estimate, prices
        whose = "the core" if distance == 0 else "the core of a parent agent"
        if not self.count_calls:
            return
        limit = self.definition.guardrails.max_model_calls
        if limit is not None and self.model_calls >= limit:
            raise GuardrailError(
                "model_call_limit",
                f"the handlers made {self.model_calls} model calls in this "
                f"invocation; {whose} allows {limit} (max_model_calls)",
            )

    def count_message(self) -> None:
        """Count one message of this agent to a sub-agent (task-51.5).

        A message starts model calls in the sub-agent, so it counts toward
        ``max_model_calls`` of each guard of the chain that counts and has a
        limit. Raise ``GuardrailError`` (``model_call_limit``); count only
        when every guard allows it.
        """
        chain = self.chain()
        for distance, guard in enumerate(chain):
            limit = guard.definition.guardrails.max_model_calls
            if guard.count_calls and limit is not None and guard.model_calls >= limit:
                whose = "the core" if distance == 0 else "the core of a parent agent"
                raise GuardrailError(
                    "model_call_limit",
                    f"this invocation made {guard.model_calls} model calls and "
                    f"sub-agent messages; {whose} allows {limit} (max_model_calls)",
                )
        for guard in chain:
            if guard.count_calls:
                guard.model_calls += 1

    def note_handler(self) -> None:
        """Count one handler that runs, in this guard and its ancestors."""
        for guard in self.chain():
            guard.handlers_run += 1

    def chain_room(self) -> tuple[int, int]:
        """How many more handlers may run, and the distance of the guard
        with the least room (0: this guard). Each guard of the chain allows
        ``max_chain_depth`` handlers in its invocation and in the
        invocations of its sub-agents."""
        rooms = [
            (g.definition.guardrails.max_chain_depth - g.handlers_run, distance)
            for distance, g in enumerate(self.chain())
        ]
        return min(rooms)

    def checks_only(self) -> InvocationGuard:
        """A copy of the chain that counts nothing. The fallback turn of a
        sub-agent runs under it."""
        return InvocationGuard(
            self.agent_id,
            self.definition,
            count_calls=False,
            parent=None if self.parent is None else self.parent.checks_only(),
        )


# The guard of the current task, or None outside the handler stage.
current_guard: ContextVar[InvocationGuard | None] = ContextVar(
    "hagent_guard", default=None
)


# The guard of the whole current invocation, or None. The router sets it
# when an invocation starts. It is not active by itself: ``guarded`` makes
# it the current guard around the handler stage and around the model tools
# of the fallback (self.ask_model, self.decide), so that all of them share
# one call counter. The fallback's own chat calls stay unguarded.
invocation_guard: ContextVar[InvocationGuard | None] = ContextVar(
    "hagent_invocation_guard", default=None
)


def clear_context() -> None:
    """Clear the guard variables of the current task.

    A new task copies the context of the task that created it. The router
    calls this at the start of each invocation task, so that an invocation
    never runs under the guard of the task that submitted it (task-51.5).
    """
    current_guard.set(None)
    invocation_guard.set(None)


def start_invocation(
    agent_id: str,
    definition: AgentDefinition,
    *,
    parent: InvocationGuard | None = None,
) -> InvocationGuard:
    """Set the guard of the invocation that the current task runs.

    The router calls it in the task of each invocation; the value ends with
    the task. ``parent`` links the guard of a sub-agent invocation to the
    guard of its parent (task-51.5).
    """
    guard = InvocationGuard(agent_id, definition, parent=parent)
    invocation_guard.set(guard)
    return guard


@contextmanager
def under(guard: InvocationGuard | None) -> Iterator[None]:
    """Make ``guard`` the current guard in the block. ``None`` does nothing."""
    if guard is None:
        yield
        return
    token = current_guard.set(guard)
    try:
        yield
    finally:
        current_guard.reset(token)


@contextmanager
def guarded(
    agent_id: str,
    definition: AgentDefinition,
    *,
    count_calls: bool = True,
    parent: InvocationGuard | None = None,
) -> Iterator[InvocationGuard]:
    """Run the block under the guardrails of the core. Yield the guard.

    Inside an active guard of the same agent, yield that guard: a nested
    block (for example a backtest step in the handler stage) never resets
    the call counter of the invocation. Else the guard of the invocation of
    the same agent becomes the current guard, so the handler stage and the
    model tools count together. Else (a backtest, or a tool call outside an
    invocation) a new guard applies; ``parent`` links it to the guards of
    the ancestors of a sub-agent (a backtest, task-51.5).
    """
    active = current_guard.get()
    if active is not None and active.agent_id == agent_id:
        yield active
        return
    whole = invocation_guard.get()
    if count_calls and whole is not None and whole.agent_id == agent_id:
        guard = whole
    else:
        guard = InvocationGuard(
            agent_id, definition, count_calls=count_calls, parent=parent
        )
    token = current_guard.set(guard)
    try:
        yield guard
    finally:
        current_guard.reset(token)


def ancestor_guards(chain: list[tuple[str, AgentDefinition]]) -> InvocationGuard | None:
    """Check-only guards of the ancestors of a sub-agent.

    ``chain`` lists the ancestors, the parent first. The guards count
    nothing.
    """
    guard: InvocationGuard | None = None
    for agent_id, definition in reversed(chain):
        guard = InvocationGuard(agent_id, definition, count_calls=False, parent=guard)
    return guard


def check_call(  # noqa: PLR0913 - one call, described by its parts
    call_type: str,
    provider: str,
    model: str,
    *,
    price_provider: str,
    estimate: TokenUsage,
    prices: PriceTable,
) -> None:
    """Check one provider call against the current guard, if any.

    ``Meter.call`` calls it before the reservation. Raise ``GuardrailError``.
    The call must pass the current guard and the guards of its ancestors
    (``InvocationGuard.admit``, task-51.5).
    """
    guard = current_guard.get()
    if guard is None or call_type not in GUARDED_CALL_TYPES:
        return
    guard.admit(
        provider,
        model,
        price_provider=price_provider,
        estimate=estimate,
        prices=prices,
    )
