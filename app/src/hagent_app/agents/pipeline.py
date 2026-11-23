"""The pipeline of an agent: the configuration that the agent owns.

ADR 2026-11-22 splits each agent into a user-owned core (the definition,
``agents/definition.py``) and an agent-owned **pipeline**. The pipeline is
one versioned configuration (table ``pipeline_versions``, migration 1300):

- ``handlers``: the ordered list of handlers. A **handler** is one step that
  can answer an invocation, decline it, or fail. Each rule of the agent is a
  rule handler, with its rule version and state. Later tasks add other
  handler types.
- ``settings``: the models and settings of the handlers. ``decision_model``
  is the decision model of the decision actions of rule handlers. It must
  be in the model allowlist of the core.

The rule tables stay the working copy of the rule handlers: the rule stage,
backtests and shadow runs read them. Each change of a rule records a new
pipeline version in the same transaction (``pipeline/store.py``).

The models are frozen and use tuples, so that a reader cannot change a
configuration in place.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hagent_app.agents.definition import AgentDefinition, DecisionModelRef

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


def settings_errors(
    definition: AgentDefinition, settings: PipelineSettings
) -> list[str]:
    """The guardrail errors of pipeline settings against the core.

    A model of a handler must be in the model allowlist of the core
    (design section 7.1). The fallback and summary models are always
    allowed (``AgentDefinition.allows_model``).
    """
    errors: list[str] = []
    ref = settings.decision_model
    if ref is not None and not definition.allows_model(ref.provider, ref.model):
        errors.append(
            f"decision_model: {ref.provider}/{ref.model} is not in the model "
            "allowlist of the core (guardrails.models)"
        )
    return errors


# The handler states that run on live invocations.
RUNNING_STATES = frozenset({"active", "shadow"})

# The models of each handler, by handler ID: (provider, model) pairs.
type HandlerModels = Mapping[str, Sequence[tuple[str, str]]]


def handler_errors(
    definition: AgentDefinition, config: PipelineConfig, models: HandlerModels
) -> dict[str, list[str]]:
    """The handlers whose own model the core forbids, with the errors.

    Only handlers that run (active or shadow) count: a draft or an off
    handler calls no model on live invocations.
    """
    found: dict[str, list[str]] = {}
    for handler in config.handlers:
        if handler.state not in RUNNING_STATES:
            continue
        for provider, model in models.get(handler.id, ()):
            if not definition.allows_model(provider, model):
                found.setdefault(handler.id, []).append(
                    f"handler {handler.id}: {provider}/{model} is not in the "
                    "model allowlist of the core (guardrails.models)"
                )
    return found


def config_errors(
    definition: AgentDefinition,
    config: PipelineConfig,
    models: HandlerModels | None = None,
) -> list[str]:
    """The guardrail errors of a whole pipeline configuration against the core.

    A rollback checks its target with it, so that a rollback never restores
    a model that the current core forbids (task-51.4): the decision model
    of the settings, and the own model of each running handler (``models``,
    from ``pipeline/store.handler_models``).
    """
    errors = settings_errors(definition, config.settings)
    for texts in handler_errors(definition, config, models or {}).values():
        errors.extend(texts)
    return errors


def allowed_config(
    definition: AgentDefinition, config: PipelineConfig, models: HandlerModels
) -> tuple[PipelineConfig, list[str]]:
    """The configuration without what the core forbids, and the errors.

    The automatic rollback uses it: it restores an older version, but never
    a model that the current core forbids (task-51.4). A forbidden decision
    model of the settings is cleared; a running handler with a forbidden
    model of its own is turned off.
    """
    settings, errors = allowed_settings(definition, config.settings)
    bad = handler_errors(definition, config, models)
    handlers = tuple(
        h.model_copy(update={"state": "off"}) if h.id in bad else h
        for h in config.handlers
    )
    for texts in bad.values():
        errors.extend(f"{text} (turned off)" for text in texts)
    return PipelineConfig(handlers=handlers, settings=settings), errors


def allowed_settings(
    definition: AgentDefinition, settings: PipelineSettings
) -> tuple[PipelineSettings, list[str]]:
    """The settings without each model that the core forbids, and the errors."""
    errors = settings_errors(definition, settings)
    if not errors:
        return settings, []
    return settings.model_copy(update={"decision_model": None}), errors
