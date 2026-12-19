"""A fake harness that runs each invocation as one fake turn.

The router tests check the queues, the modes, the follow-ups, the merge of
bursts and the records of the router. Before TASK-255.3 they ran through
the pipeline harness with a fake turns component. ``TurnsHarness`` takes
the place of that harness: it binds to the kind ``machine`` and hands each
run to a ``turns`` object with ``run_turn``. The machine kind keeps the
queue settings in its definition; a code agent reads them from its
runtime settings (TASK-82.2). A turn that is not ``ok`` ends as a
fallback with the reason of its stop, as the pipeline harness did.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from hagent_app.agents import Agent
from hagent_app.code.harness import CodeHarness
from hagent_app.common.attachments import Attachment
from hagent_app.common.reviews import FollowUp
from hagent_app.harness.descriptor import DESCRIPTORS, HarnessDescriptor
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.router import InvocationResult, RouterComponent
from hagent_app.tools import StateView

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
    inputs: Mapping[str, Any] = field(default_factory=dict)
    dry_run: bool = False
    result_schema: Mapping[str, Any] | None = None
    attachments: tuple[Attachment, ...] = ()


@dataclass
class TurnResult:
    """What one fake turn gives back."""

    turn_id: str
    status: Literal["ok", "failed", "budget"] = "ok"
    result: Any = None
    stop_reason: str | None = None
    error: str | None = None
    follow_ups: tuple[FollowUp, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class Turns(Protocol):
    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult: ...


@dataclass
class TurnsHarness(BaseHarness):
    """A harness with fake turns: of the kind ``machine`` by default."""

    turns: Turns
    descriptor: HarnessDescriptor = field(
        default_factory=lambda: DESCRIPTORS.get("machine")
    )

    async def run(self, run: HarnessRun) -> InvocationResult:
        request = run.request
        inputs, _times = await run.inputs()
        try:
            turn = await self.turns.run_turn(
                run.agent,
                TurnInput(
                    source=request.source,
                    data=request.turn_data,
                    invocation_id=run.invocation_id,
                    conversation_id=request.conversation_id,
                    inputs=inputs,
                    dry_run=run.dry_run,
                    result_schema=request.result_schema,
                    attachments=request.attachments,
                ),
                states=run.states,
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            return await run.fallback(
                "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        run.record_turn(turn.turn_id, turn.follow_ups)
        if turn.ok:
            return await run.finish(
                "ok", path="agent_turn", result=turn.result, turn_id=turn.turn_id
            )
        reason = _REASONS.get(turn.stop_reason or "error", "turn_failed")
        return await run.fallback(reason, error=turn.error, turn_id=turn.turn_id)  # type: ignore[arg-type]


def turns_router(
    turns: Turns, *, tools: Any = None, code_turns: bool = True
) -> RouterComponent:
    """A router whose machine agents run the fake ``turns``. Only the code
    kind takes Assist; only the machine kind keeps the queue settings in its
    definition. With ``code_turns``, code agents run the fake turns too;
    else they run the code harness (``router.code``), as in the app.

    An app start in an earlier test of the same process can record the
    machine harness as unavailable (``DESCRIPTORS.check``). The fake turns
    need no machine runtime, so the helper records each harness as
    available."""
    for kind in DESCRIPTORS.kinds():
        DESCRIPTORS.record(kind, None, runs=True)
    router = RouterComponent(tools=tools)
    router.harnesses.bind(TurnsHarness(turns))
    if code_turns:
        router.harnesses.bind(TurnsHarness(turns, DESCRIPTORS.get("code")))
    else:
        router.harnesses.bind(CodeHarness(lambda: router.code))
    return router
