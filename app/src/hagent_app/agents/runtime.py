"""The agent-owned runtime settings of a code agent (TASK-82.2).

A **runtime setting** is a setting that says how the agent does its work
inside the limits of the operator: the chat model, the prompt cache
lifetime, the concurrency, the on-failure result, the scheduling limits and
the tool-result threshold. A code agent sets them in the ``[runtime]`` table
of its ``agent.toml``. The app checks each field apart at each reload point
(``code/agent_toml.py``, ``code/declarations.py``) and keeps the last valid
value of each field in the last valid version (table ``code_declarations``).

The operator keeps the cost bounds: the daily budget and the installation
list of allowed models. The app adds fixed ceilings (below).

Terms:

- **Field**: one key of ``FIELDS``, a dotted path such as
  ``concurrency.queue_size``. ``on_failure`` is one field: its mode and its
  value depend on each other.
- **Values**: the JSON value of each field that the agent sets. A field that
  the agent does not set takes the value of the definition, which is the
  default of the app for a code agent.
- **Effective definition**: the definition with the values of the agent in
  place (``AgentRuntime.apply``). The readers of the moved settings read it
  (``Agent.effective``).

This module is a leaf of the agents area: it imports only the definition.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter, ValidationError

from hagent_app.agents.definition import (
    AgentDefinition,
    Concurrency,
    ModelRef,
    OnFailure,
    Scheduling,
    ToolResults,
)
from hagent_app.providers.cache import CacheLifetime

# The table of agent.toml that holds the runtime settings.
RUNTIME_KEY = "runtime"

# The fixed ceilings of the runtime settings that a code agent
# sets in the ``[runtime]`` table of its ``agent.toml``. They only catch a
# runaway value: the daily budget of the operator is the real guardrail.
# The fields of the definition bound each value too.
MIN_INTERVAL_FLOOR_SECONDS = 10
MAX_SCHEDULES_CEILING = 500
TOOL_RESULT_CHARS_CEILING = 200_000

# The sections of ``[runtime]`` that hold one field for each key, and the
# model that checks each field of the section.
_SECTIONS: Mapping[str, type[Concurrency | Scheduling | ToolResults]] = {
    "concurrency": Concurrency,
    "scheduling": Scheduling,
    "tool_results": ToolResults,
}

# Each field of ``[runtime]``, in the order of the file.
FIELDS: tuple[str, ...] = (
    "models.chat",
    "models.cache_lifetime",
    "concurrency.mode",
    "concurrency.queue_size",
    "concurrency.coalesce",
    "concurrency.coalesce_sources",
    "concurrency.coalesce_max_changes",
    "on_failure",
    "scheduling.min_interval_seconds",
    "scheduling.max_schedules",
    "scheduling.debounce_seconds",
    "tool_results.threshold_chars",
)
# The tables of ``[runtime]`` and the keys of each. ``on_failure`` is one
# field: the table is the value.
TABLES: Mapping[str, tuple[str, ...]] = {
    "models": ("chat", "cache_lifetime"),
    "concurrency": tuple(
        f.split(".", 1)[1] for f in FIELDS if f.startswith("concurrency.")
    ),
    "on_failure": (),
    "scheduling": tuple(
        f.split(".", 1)[1] for f in FIELDS if f.startswith("scheduling.")
    ),
    "tool_results": ("threshold_chars",),
}

_LIFETIME: TypeAdapter[CacheLifetime] = TypeAdapter(CacheLifetime)


def check_field(path: str, value: Any) -> Any:
    """The JSON value of the field ``path`` with ``value``. Raise
    ``ValidationError``: its locations are relative to the field."""
    if path == "models.chat":
        return ModelRef.model_validate(value).model_dump(mode="json", exclude_none=True)
    if path == "models.cache_lifetime":
        return _LIFETIME.validate_python(value, strict=True)
    if path == "on_failure":
        return OnFailure.model_validate(value).model_dump(mode="json")
    section, key = path.split(".", 1)
    model = _SECTIONS[section]
    checked = model.model_validate({key: value})
    return checked.model_dump(mode="json")[key]


def field_error(err: ValidationError) -> str:
    """The first message of a field error, without the input value."""
    items = err.errors(include_url=False, include_input=False, include_context=False)
    return str(items[0]["msg"]) if items else "not a valid value"


@dataclass(frozen=True, slots=True)
class AgentRuntime:
    """The runtime settings that a code agent set in its last valid
    ``agent.toml``: the JSON value of each field it sets."""

    values: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_data(cls, data: Any) -> AgentRuntime:
        """The stored form back. A field that the app no longer knows, or a
        value that no longer passes the check, is left out: the definition
        value applies to it."""
        if not isinstance(data, Mapping):
            return cls()
        values: dict[str, Any] = {}
        for path in FIELDS:
            if path not in data:
                continue
            try:
                values[path] = check_field(path, data[path])
            except ValidationError:
                continue
        return cls(values)

    def to_json(self, definition: AgentDefinition) -> dict[str, Any]:
        """The JSON form of the management API: ``values`` holds the fields
        that the agent set, ``effective`` the value of each field that the
        app uses (the value of the agent, else the definition value, else
        the default of the app). ``null`` in ``effective`` is the
        installation default."""
        effective = self.apply(definition)
        return {
            "values": self.to_data(),
            "effective": {p: value_of(effective, p) for p in FIELDS},
        }

    def without(self, *paths: str) -> AgentRuntime:
        """A copy with no value for each field of ``paths``."""
        return AgentRuntime({p: v for p, v in self.values.items() if p not in paths})

    def to_data(self) -> dict[str, Any]:
        """The JSON form, in field order."""
        return {p: self.values[p] for p in FIELDS if p in self.values}

    def apply(self, definition: AgentDefinition) -> AgentDefinition:
        """``definition`` with the values of the agent in place."""
        values = self.values
        if not values:
            return definition
        update: dict[str, Any] = {}
        models: dict[str, Any] = {}
        if "models.chat" in values:
            models["chat"] = ModelRef.model_validate(values["models.chat"])
        if "models.cache_lifetime" in values:
            models["cache_lifetime"] = values["models.cache_lifetime"]
        if models:
            update["models"] = definition.models.model_copy(update=models)
        for section, model in _SECTIONS.items():
            own = {
                path.split(".", 1)[1]: value
                for path, value in values.items()
                if path.startswith(f"{section}.")
            }
            if own:
                current = getattr(definition, section).model_dump(mode="json")
                update[section] = model.model_validate({**current, **own})
        if "on_failure" in values:
            update["on_failure"] = OnFailure.model_validate(values["on_failure"])
        return definition.model_copy(update=update)


def value_of(definition: AgentDefinition, path: str) -> Any:
    """The JSON value of the runtime field ``path`` in ``definition``."""
    if path == "models.chat":
        return definition.models.chat.model_dump(mode="json", exclude_none=True)
    if path == "models.cache_lifetime":
        return definition.models.cache_lifetime
    if path == "on_failure":
        return definition.on_failure.model_dump(mode="json")
    section, key = path.split(".", 1)
    return getattr(definition, section).model_dump(mode="json")[key]
