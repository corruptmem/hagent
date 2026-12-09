"""The types of the handler stage (design sections 9.4 and 10).

The pipeline harness asks a ``RuleStage`` before it starts an agent turn
(TASK-208.5 moved these types from the router). The stage
runs the handler chain of the agent's pipeline (ADR 2026-11-22): the
handlers in order, until one answers. A handler that does not match,
declines or fails passes the invocation on. ``RuleOutcome.chain`` records
each step, so that the fallback and the trace see why each handler did not
answer.
``RulesComponent`` (task-13, ``hagent_app.pipeline.rules``) is the real stage.
``NoRules`` answers "no rule matched" for every invocation. The pipeline
harness uses it when no stage is set, for example in tests.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from hagent_app.agents.models import Agent
from hagent_app.router.models import InvocationRequest


@dataclass(frozen=True, slots=True)
class RuleRequest:
    """What the rule stage sees of one invocation.

    ``agent`` is the snapshot that the invocation keeps. ``inputs`` are the
    collected input values.
    """

    invocation_id: str
    agent: Agent
    request: InvocationRequest
    inputs: Mapping[str, Any] = field(default_factory=dict)


# ``skipped``: the handler did not run, because the chain reached the
# max_chain_depth guardrail of the core (task-51.4).
type StepOutcome = Literal["answered", "declined", "failed", "no_match", "skipped"]


@dataclass(frozen=True, slots=True)
class HandlerStep:
    """One handler in the chain of one invocation.

    ``handler_id`` is the ID of the handler record (the rule ID).
    ``type`` is the handler type: ``rule``, ``decision``, ``model`` or
    ``sub_agent``. ``reason`` is the decline reason or the error.
    ``turn_id`` names the turn row of a model-call handler run, and
    ``invocation_id`` the invocation of a sub-agent handler run, for the
    trace.
    """

    handler_id: str
    version: int | None
    outcome: StepOutcome
    reason: str | None = None
    type: str = "rule"
    turn_id: str | None = None
    invocation_id: str | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON-compatible data."""
        data: dict[str, Any] = {
            "handler_id": self.handler_id,
            "type": self.type,
            "version": self.version,
            "outcome": self.outcome,
        }
        if self.reason is not None:
            data["reason"] = self.reason[:2000]
        if self.turn_id is not None:
            data["turn_id"] = self.turn_id
        if self.invocation_id is not None:
            data["invocation_id"] = self.invocation_id
        return data


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """The answer of the rule stage.

    - ``answered``: true if a rule answered the invocation.
    - ``rule_id`` and ``rule_version``: the rule that answered, or the rule
      that declined or failed.
    - ``rules_version``: the version of the rule set that the stage used.
      The stage reads it once, at the start of the invocation, so that a
      rule change takes effect only between invocations (design 9.6).
    - ``reason``: why no rule answered, for example ``no_rule_matched``,
      ``declined`` or ``rule_error``.
    - ``detail``: the text of the decline reason or the error, for the
      invocation record.
    - ``chain``: each handler that the invocation passed, in order.
    - ``handler_type`` and ``turn_id``: the handler type of ``rule_id``, and
      the turn row of its model call, if it has one.
    - ``stop``: true when the chain ended before the last handler because
      a rule failed after it made writes. The fallback gets the invocation.
    - ``final``: true when the invocation ends with the handler, with no
      fallback: a managed output write passed the write-rate bound
      (``reason`` ``rate_limited``, review R1). ``stop`` is also true.
    """

    answered: bool
    result: Any = None
    rule_id: str | None = None
    rule_version: int | None = None
    rules_version: int | None = None
    reason: str | None = None
    detail: str | None = None
    chain: tuple[HandlerStep, ...] = ()
    handler_type: str = "rule"
    turn_id: str | None = None
    stop: bool = False
    final: bool = False
    # The invocation of a sub-agent handler run (task-51.5).
    invocation_id: str | None = None
    # A fork handler answered (task-58): the fork still runs (task-59 L1).
    forked: bool = False


NO_RULE_MATCHED = RuleOutcome(answered=False, reason="no_rule_matched")


class RuleStage(Protocol):
    """Try the active rules of an agent, in order (task-13)."""

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        """Return the outcome. A rule that fails returns ``answered=False``."""
        ...


class NoRules:
    """A rule stage with no rules: no rule ever matches."""

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        """Return "no rule matched"."""
        return NO_RULE_MATCHED
