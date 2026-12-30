"""A fake harness that runs each invocation as one fake turn.

The router tests check the queues, the modes, the merge of bursts and the
records of the router. ``TurnsHarness`` binds to the kind ``machine`` and
hands each run to a ``turns`` object with ``run_turn``. A turn that is not
``ok`` ends as a fallback with the reason of its stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from hagent_app.agents import Agent
from hagent_app.common.attachments import Attachment
from hagent_app.harness.descriptor import DESCRIPTORS, HarnessDescriptor
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.router import (
    InvocationRequest,
    InvocationResult,
    RouterComponent,
    coalesce,
)

_REASONS = {
    "budget": "budget",
    "provider_error": "provider_unreachable",
    "tool_call_limit": "tool_call_limit",
    "token_limit": "token_limit",
    "request_limit": "request_limit",
    "invalid_result": "invalid_result",
    "error": "turn_failed",
}


@dataclass
class TurnInput:
    """What one fake turn gets from the router."""

    source: str
    data: dict[str, Any]
    invocation_id: str
    conversation_id: str | None = None
    result_schema: Mapping[str, Any] | None = None
    attachments: tuple[Attachment, ...] = ()


@dataclass
class TurnResult:
    """What one fake turn gives back."""

    status: Literal["ok", "failed", "budget"] = "ok"
    result: Any = None
    stop_reason: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class Turns(Protocol):
    async def run_turn(self, agent: Agent, turn: TurnInput) -> TurnResult: ...


@dataclass
class TurnsHarness(BaseHarness):
    """A harness with fake turns: of the kind ``machine`` by default."""

    turns: Turns
    descriptor: HarnessDescriptor = field(
        default_factory=lambda: DESCRIPTORS.get("machine")
    )

    def merge_key(self, agent: Agent, request: InvocationRequest) -> str | None:
        del agent
        key = coalesce.merge_key(request)
        return None if key is None else ":".join(key)

    async def run(self, run: HarnessRun) -> InvocationResult:
        refusal = await run.take_place()
        if refusal is not None:
            return await run.refuse(*refusal)
        request = run.request
        text = {} if request.text is None else {"text": request.text}
        try:
            turn = await self.turns.run_turn(
                run.agent,
                TurnInput(
                    source=request.source,
                    data={**request.data, **text},
                    invocation_id=run.invocation_id,
                    conversation_id=request.conversation_id,
                    result_schema=request.result_schema,
                    attachments=request.attachments,
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            return await run.fallback(
                "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        if turn.ok:
            return await run.finish("ok", path="agent_turn", result=turn.result)
        reason = _REASONS.get(turn.stop_reason or "error", "turn_failed")
        return await run.fallback(reason, error=turn.error)  # type: ignore[arg-type]


def turns_router(turns: Turns, *, models: Any = None) -> RouterComponent:
    """A router whose machine agents run the fake ``turns``.

    An app start in an earlier test of the same process can record the
    machine harness as unavailable (``DESCRIPTORS.check``). The fake turns
    need no machine runtime, so the helper records each harness as
    available."""
    for kind in DESCRIPTORS.kinds():
        DESCRIPTORS.record(kind, None, runs=True)
    router = RouterComponent(models=models)
    router.harnesses.bind(TurnsHarness(turns))
    return router
