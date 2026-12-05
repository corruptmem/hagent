"""The pipeline of an agent: the configuration that the agent owns.

ADR 2026-11-22 splits each agent into a user-owned core (the definition,
``agents/definition.py``) and an agent-owned **pipeline**. The pipeline is
one versioned configuration (table ``pipeline_versions``, migration 1300):

- ``handlers``: the ordered list of handlers. A **handler** is one step that
  can answer an invocation, decline it, or fail. Each rule of the agent is a
  rule handler, with its rule version and state. Later tasks add other
  handler types.
- ``settings``: the models and settings of the handlers. ``decision_model``
  is the decision model of the decision actions of rule handlers. It can
  be any model that the app knows and that ``allowed_models`` allows.

The rule tables stay the working copy of the rule handlers: the rule stage,
backtests and shadow runs read them. Each change of a rule records a new
pipeline version in the same transaction (``pipeline/store.py``).

The models are frozen and use tuples, so that a reader cannot change a
configuration in place.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hagent_app.agents.definition import DecisionModelRef

type HandlerState = Literal["draft", "active", "shadow", "off"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RuleHandler(_Model):
    """A rule handler: one rule, at one version, in one state."""

    type: Literal["rule"] = "rule"
    rule_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    state: HandlerState

    @property
    def id(self) -> str:
        """The handler ID. A rule handler has the ID of its rule."""
        return self.rule_id


class PipelineSettings(_Model):
    """The settings of the handlers of the pipeline."""

    decision_model: DecisionModelRef | None = None


class PipelineConfig(_Model):
    """One version of the pipeline of an agent."""

    handlers: tuple[RuleHandler, ...] = Field(default=(), max_length=500)
    settings: PipelineSettings = PipelineSettings()

    def to_data(self) -> dict[str, Any]:
        """The JSON-compatible data."""
        return self.model_dump(mode="json")

    @classmethod
    def from_data(cls, data: Any) -> PipelineConfig:
        """Parse and validate a configuration from JSON-compatible data."""
        return cls.model_validate(data, strict=False)


EMPTY_PIPELINE = PipelineConfig()


# The core sets no model limits of the pipeline (TASK-157): each handler,
# the decision model and the fallback can use each model that the app knows
# and that the installation setting allowed_models allows. The providers
# component checks each call.
