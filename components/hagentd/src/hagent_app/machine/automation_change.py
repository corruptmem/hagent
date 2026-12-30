"""One new or changed automation (TASK-290): the access of the request kind
``automation_change``. This module is pure.

Terms:

- **Base**: the content of the automation when the agent sent the change, or
  ``None`` for a new automation. It is also what an undo puts back.
- **Direct**: the agent has the right ``change``. The app wrote the automation
  with no question.
- **Started**: the pending operation. The app began to write or to undo the
  change in HA, and has not recorded the result. It holds who decided, and
  ``undo`` for the direction. One automation has at most one pending operation
  (the index ``machine_requests_operation``). ``automations.py`` (``settle``)
  ends it when HA shows the result.
- **Expansion**: what the filled blueprint named when HA checked it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from hagent_app.ha.config_items import digest


def title_of(facts: Mapping[str, Any]) -> str:
    """The app text of the card, from ``Change.facts``."""
    adds = facts["action"] == "add"
    what = "a new automation" if adds else str(facts["entity_id"])
    if facts["direct"]:
        return f"Automation {'added' if adds else 'changed'}: {what}"
    return f"Automation request: {'add' if adds else 'change'} {what}"


@dataclass(frozen=True, slots=True)
class Change:
    """One change. A change of the row is a new object."""

    automation_id: str
    entity_id: str | None
    base: Mapping[str, Any] | None = field(repr=False)
    new: Mapping[str, Any] = field(repr=False)
    direct: bool = False
    started: Mapping[str, Any] | None = None
    expansion: Mapping[str, Any] | None = None

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Change:
        return cls(
            automation_id=data["automation_id"],
            entity_id=data["entity_id"],
            base=data["base"],
            new=data["new"],
            direct=data["direct"],
            started=data.get("started"),
            expansion=data.get("expansion"),
        )

    def to_json(self) -> dict[str, Any]:
        """The stored form. It holds the content."""
        return {
            "automation_id": self.automation_id,
            "entity_id": self.entity_id,
            "base": self.base,
            "new": self.new,
            "direct": self.direct,
            "started": self.started,
            "expansion": self.expansion,
        }

    @property
    def adds(self) -> bool:
        """True for a new automation."""
        return self.base is None

    @property
    def operation(self) -> str | None:
        """The ID of the pending operation."""
        return None if self.started is None else self.started["id"]

    @property
    def undoing(self) -> bool:
        """True if the pending operation is an undo."""
        return self.started is not None and bool(self.started.get("undo"))

    @property
    def result(self) -> Mapping[str, Any] | None:
        """What HA has when the pending operation ended well."""
        return self.base if self.undoing else self.new

    @property
    def name(self) -> str | None:
        """The name in the new content: text of the agent."""
        alias = self.new.get("alias")
        return alias if isinstance(alias, str) else None

    @property
    def title(self) -> str:
        """The app text of the card."""
        return title_of(self.facts())

    def facts(self) -> dict[str, Any]:
        """The change without its content."""
        return {
            "action": "add" if self.adds else "edit",
            "automation_id": self.automation_id,
            "entity_id": self.entity_id,
            "name": self.name,
            "base": digest(self.base),
            "digest": digest(self.new),
            "direct": self.direct,
            "writing": self.started is not None,
            "operation": self.operation,
            "undoing": self.undoing,
        }

    def same(self, other: Change) -> bool:
        """True if both write the same content over the same base into the same
        automation. Two new automations have different IDs."""
        return (
            self.entity_id == other.entity_id
            and (self.adds or self.automation_id == other.automation_id)
            and self.direct == other.direct
            and digest(self.base) == digest(other.base)
            and digest(self.new) == digest(other.new)
        )

    def with_started(self, started: Mapping[str, Any] | None) -> Change:
        return replace(self, started=started)

    def with_entity(self, entity_id: str | None) -> Change:
        return self if entity_id is None else replace(self, entity_id=entity_id)
