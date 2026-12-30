"""The rules of a harness request for rights on the automations of HA (TASK-290,
design-machine section 5.10). This module is pure.

A part is ``view``, ``run`` (each automation), ``run:<entity_id>`` or
``propose``. The part ``run`` covers each ``run:<entity_id>``.

An agent cannot ask for the right ``change``: only the operator gives it, in
the permissions panel.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Any

from hagent_app.agents.definition import AgentDefinition, Automations
from hagent_app.machine.grants import RequestError
from hagent_app.machine.part_grants import PartKind, Parts, validated

VIEW, RUN, PROPOSE, CHANGE = "view", "run", "propose", "change"
_ONE = f"{RUN}:"
# The automations of one request. The card shows each one.
MAX_NAMED = 50
_ENTITY = re.compile(r"automation\.[a-z0-9_]{1,240}")
FULL_RIGHTS = "Home Assistant runs an automation with full rights"


def _bad(message: str) -> RequestError:
    return RequestError("bad_request", message)


def entities(parts: Parts) -> list[str]:
    """The automations that the parts name."""
    return sorted(p.removeprefix(_ONE) for p in parts if p.startswith(_ONE))


def load(stored: Mapping[str, Any]) -> Parts:
    """The parts of the stored object."""
    run = stored.get(RUN)
    named = [RUN] if run is True else [f"{_ONE}{name}" for name in run or ()]
    return tuple(sorted([*named, *(p for p in (VIEW, PROPOSE) if stored.get(p))]))


def dump(parts: Parts) -> dict[str, Any]:
    """The object of the request body."""
    found: dict[str, Any] = {name: True for name in (VIEW, PROPOSE) if name in parts}
    if RUN in parts or entities(parts):
        found[RUN] = True if RUN in parts else entities(parts)
    return found


def _run_parts(value: Any, what: str) -> list[str]:
    if value is True:
        return [RUN]
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_NAMED:
        msg = f"{what}.run must be true or a list of 1 to {MAX_NAMED} automations"
        raise _bad(msg)
    for name in value:
        if not isinstance(name, str) or not _ENTITY.fullmatch(name):
            msg = f"{what}.run: not an automation: {str(name)[:80]!r}"
            raise _bad(msg)
    return [f"{_ONE}{name}" for name in value]


class AutomationRights(PartKind):
    """The kind ``automations``: ``tools.ha.automations``."""

    def parse(self, value: Any, what: str) -> Parts:
        """``{"view": true, "run": true or [...], "propose": true}``."""
        if not isinstance(value, Mapping) or not value:
            msg = f"{what} must be an object with view, run or propose"
            raise _bad(msg)
        if CHANGE in value:
            msg = (
                "an agent cannot ask for the right to change automations with no "
                "question; ask for propose, or ask the operator in the chat"
            )
            raise RequestError("request_not_allowed", msg)
        if unknown := sorted(set(value) - {VIEW, RUN, PROPOSE}):
            msg = f"{what} has the unknown field {str(unknown[0])[:80]!r}"
            raise _bad(msg)
        found: set[str] = set()
        for name in (VIEW, PROPOSE):
            if name in value:
                if value[name] is not True:
                    msg = f"{what}.{name} must be true"
                    raise _bad(msg)
                found.add(name)
        if RUN in value:
            found.update(_run_parts(value[RUN], what))
        return tuple(sorted(found))

    def listed(self, definition: AgentDefinition) -> Parts:
        rights: Automations = definition.tools.ha.automation_rights
        return (
            *((VIEW,) if rights.view else ()),
            *((RUN,) if rights.run.all else ()),
            *(f"{_ONE}{name}" for name in rights.run.entities),
            *((PROPOSE,) if rights.propose else ()),
        )

    def replaced(self, definition: AgentDefinition, parts: Parts) -> AgentDefinition:
        if definition.tools.ha.admin:
            msg = "the agent is admin now, which includes each right on automations"
            raise RequestError("conflict", msg)
        data = definition.to_data()
        data["tools"]["ha"]["automations"] = {
            "view": VIEW in parts,
            "run": {
                "all": RUN in parts,
                "entities": [p.removeprefix(_ONE) for p in parts if p.startswith(_ONE)],
            },
            "propose": PROPOSE in parts,
            "change": definition.tools.ha.automations.change,
        }
        return validated(data)

    def held(self, part: str, by: Collection[str]) -> bool:
        return part in by or (part.startswith(_ONE) and RUN in by)

    def shown(self, part: str) -> str:
        return {
            VIEW: "view each automation",
            RUN: "run each automation",
            PROPOSE: "propose automations",
        }.get(part, f"run {part.removeprefix(_ONE)}")

    def title(self, parts: Parts) -> str:
        named = entities(parts)
        found = [w for w in (VIEW, PROPOSE) if w in parts]
        if RUN in parts:
            found.insert(1 if VIEW in parts else 0, "run each automation")
        elif named:
            text = f"run {len(named)} automation{'' if len(named) == 1 else 's'}"
            found.insert(1 if VIEW in parts else 0, text)
        return f"Automations access request: {', '.join(found)}"

    def lines(self, add: Parts) -> list[str]:
        found = []
        if VIEW in add:
            found.append(
                "View: each automation with its content, which can hold private "
                "data, and its last runs"
            )
        named = entities(add)
        if RUN in add or named:
            which = "each automation" if RUN in add else ", ".join(named)
            found.append(
                f"Run: start and switch on or off {which}. {FULL_RIGHTS}, so this "
                "can have an effect outside the scope of the agent"
            )
        if PROPOSE in add:
            found.append(
                "Propose: the agent can send a new or changed automation. A person "
                "approves each one"
            )
        return found


AUTOMATION_RULES = AutomationRights()
