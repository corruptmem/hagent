"""The test seam of the fixed capabilities and worker limits (TASK-82.1).

A code agent definition no longer holds ``capabilities`` or ``worker``:
``hagent_app.code.fixed`` holds fixed values. A test still turns a
capability off, or sets a low worker limit, for one agent: it passes
``capabilities``, ``worker``, ``capabilities__<flag>`` or
``worker__<limit>`` to an agent helper. The helper takes them out of the
definition changes (``pop_fixed``) and sets them for the new agent
(``apply_fixed``). A missing key takes the fixed value.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from hagent_app.code.fixed import Capabilities, WorkerLimits, set_for_tests


@dataclass(slots=True)
class Fixed:
    """The test values that ``pop_fixed`` took out of the changes."""

    capabilities: dict[str, Any] = field(default_factory=dict[str, Any])
    worker: dict[str, Any] = field(default_factory=dict[str, Any])
    has_capabilities: bool = False
    has_worker: bool = False


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, Capabilities | WorkerLimits):
        return value.model_dump()
    assert isinstance(value, Mapping), value
    return dict(value)


def pop_fixed(changes: MutableMapping[str, Any]) -> Fixed:
    """Take the capability and worker keys out of ``changes``."""
    found = Fixed()
    for key in list(changes):
        head, _, rest = key.partition("__")
        if head not in ("capabilities", "worker"):
            continue
        value = changes.pop(key)
        target = found.capabilities if head == "capabilities" else found.worker
        if rest:
            target[rest] = value
        else:
            target.update(_as_dict(value))
        if head == "capabilities":
            found.has_capabilities = True
        else:
            found.has_worker = True
    return found


def apply_fixed(agent_id: str, found: Fixed) -> None:
    """Set the values of ``found`` for the agent ``agent_id``."""
    set_for_tests(
        agent_id,
        capabilities=Capabilities(**found.capabilities)
        if found.has_capabilities
        else None,
        worker=WorkerLimits(**found.worker) if found.has_worker else None,
    )
