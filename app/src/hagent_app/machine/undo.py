"""The undo of a grant of a harness request (design-machine section 5.10,
TASK-210.42).

This module is pure: it takes the definition versions and the later grants,
and it does no I/O. It never calls HA.

Terms:

- **Grant version** (V): the definition version that the approval saved.
  The grant added each part that is in V and not in V-1.
- **Part**: an entry of ``tools.ha.scope.entities``,
  ``tools.ha.scope.domains``, ``inputs.entities`` or ``tools.ha.services``,
  or the level change of ``tools.ha.level``.
- **Take back**: remove a part from the current definition, or set the
  level back to the level of V-1.

The undo takes back a part only while the part is still from the grant:

- The part is in each version from V to the current version. A part that
  the operator removed and added again later is not from the grant.
- No later grant of another request names it. Such a grant must not be
  lost.

Then a check compares the resolved access of the result with the current
access, entity by entity and service by service:

- The result never gives an access that the current definition does not
  give.
- The result keeps the current access of each entity and service whose
  access the grant did not change (V-1 and V give the same access).

When the check fails with the level set back, the undo keeps the level and
says why. When it still fails, the undo is refused with the reason.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.machine.grants import Access, RequestError, higher
from hagent_app.tools.registry import RegistrySnapshot, RegistryUnavailableError
from hagent_app.tools.scope import AgentScope, agent_scope, service_permitted

MAX_NOTE = 2000
# The fields with parts, and the form of a part in the text.
_FIELDS = ("scope.entities", "scope.domains", "inputs.entities", "services")
# A probe entity for each domain in a scope: the check covers a domain also
# when HA knows none of its entities.
_PROBE = "hagent_undo_probe"


@dataclass(frozen=True, slots=True)
class Version:
    """One definition version: its number and its definition."""

    number: int
    definition: AgentDefinition


@dataclass(frozen=True, slots=True)
class LaterGrant:
    """A later grant of another request: its ID and the granted access."""

    request_id: str
    granted: Access


@dataclass(frozen=True, slots=True)
class Plan:
    """The result of an undo: the definition to save (equal to the current
    one when nothing is left to take back), the parts that the undo takes
    back, and the parts that it keeps with the reason."""

    definition: AgentDefinition
    taken: tuple[str, ...]
    kept: tuple[tuple[str, str], ...]

    def to_json(self) -> dict[str, object]:
        return {
            "taken_back": list(self.taken),
            "kept": [{"part": p, "reason": r} for p, r in self.kept],
        }


def _values(definition: AgentDefinition, field: str) -> tuple[str, ...]:
    ha = definition.tools.ha
    match field:
        case "scope.entities":
            return ha.scope.entities
        case "scope.domains":
            return ha.scope.domains
        case "inputs.entities":
            return definition.inputs.entities
        case _:
            return ha.services


def _text(field: str, name: str) -> str:
    """The form of a part in the text: an entity ID, a domain
    (``light.*``), a service name, or an entity with "(read only)" for an
    input."""
    if field == "scope.domains":
        return f"{name}.*"
    if field == "inputs.entities":
        return f"{name} (read only)"
    return name


def _named_by(later: Sequence[LaterGrant], field: str, name: str) -> str | None:
    """The ID of a later grant that names the part, or ``None``."""
    for grant in later:
        access = grant.granted
        if field == "services":
            names: Iterable[str] = access.services
        elif field == "scope.domains":
            names = (*access.read.domains, *access.control.domains)
        else:
            names = (*access.read.entities, *access.control.entities)
        if name in names:
            return grant.request_id
    return None


def _level_needed(later: Sequence[LaterGrant], level: str) -> str | None:
    """The ID of a later grant that needs ``level``, or ``None``."""
    for grant in later:
        granted = grant.granted.level or "read"
        if higher(granted, level) == granted:
            return grant.request_id
    return None


def _scope(
    definition: AgentDefinition, snapshot: RegistrySnapshot | None
) -> AgentScope:
    try:
        return agent_scope(definition, snapshot)
    except RegistryUnavailableError:
        msg = (
            "the HA registry is not loaded, so the app cannot check what the "
            "undo changes; try again when HA is connected"
        )
        raise RequestError("ha_unavailable", msg) from None


def _permits(scope: AgentScope, name: str) -> bool:
    domain, _, service = name.partition(".")
    if scope.level == "control":
        return service_permitted(scope.services, domain, service)
    return scope.level == "read" and name in scope.services


def _names(
    versions: Sequence[AgentDefinition],
    scopes: Iterable[AgentScope],
    known: Iterable[str],
) -> tuple[list[str], list[str]]:
    """The entities and the services that the check compares: the known
    entities, each entity that a scope resolves to, and the listed ones."""
    entities = set(known)
    for scope in scopes:
        entities |= scope.read.entities | scope.control.entities
    services: set[str] = set()
    for definition in versions:
        ha = definition.tools.ha
        entities |= {*ha.scope.entities, *definition.inputs.entities}
        entities |= set(definition.outputs)
        entities |= {f"{d}.{_PROBE}" for d in ha.scope.domains}
        services |= set(ha.services)
    return sorted(entities), sorted(services)


def _problem(
    versions: Sequence[AgentDefinition],
    result: AgentDefinition,
    snapshot: RegistrySnapshot | None,
    known: Iterable[str],
) -> str | None:
    """The first way in which ``result`` breaks the rules of the module
    text, or ``None``. ``versions`` holds V-1, V and the current version
    last."""
    before, grant, current = (
        _scope(d, snapshot) for d in (versions[0], versions[1], versions[-1])
    )
    after = _scope(result, snapshot)
    entities, services = _names(
        [*versions, result], (before, grant, current, after), known
    )
    for entity in entities:
        shown = entity.replace(f".{_PROBE}", ".*")
        for kind in ("read", "control"):
            has = [
                getattr(s, kind).contains(entity)
                for s in (before, grant, current, after)
            ]
            if has[3] and not has[2]:
                return f"it would give {kind} of {shown}"
            if has[0] == has[1] and has[3] != has[2]:
                return (
                    f"it would take {kind} of {shown} away, and the grant did "
                    "not give it"
                )
    if (
        after.level == "control"
        and not after.services
        and not (current.level == "control" and not current.services)
    ):
        return (
            "the services list would be empty, so the agent could call each "
            "direct service"
        )
    for name in services:
        has = [_permits(s, name) for s in (before, grant, current, after)]
        if has[3] and not has[2]:
            return f"it would permit the service {name}"
        if has[0] == has[1] and has[3] != has[2]:
            return (
                f"it would take the service {name} away, and the grant did not give it"
            )
    return None


def _build(
    current: AgentDefinition, taken: Sequence[tuple[str, str]], level: str | None
) -> AgentDefinition:
    data = current.to_data()
    ha = data["tools"]["ha"]
    lists = {
        "scope.entities": ha["scope"]["entities"],
        "scope.domains": ha["scope"]["domains"],
        "inputs.entities": data["inputs"]["entities"],
        "services": ha["services"],
    }
    gone: dict[str, set[str]] = {}
    for field, name in taken:
        gone.setdefault(field, set()).add(name)
    ha["scope"]["entities"] = [
        n for n in lists["scope.entities"] if n not in gone.get("scope.entities", ())
    ]
    ha["scope"]["domains"] = [
        n for n in lists["scope.domains"] if n not in gone.get("scope.domains", ())
    ]
    data["inputs"]["entities"] = [
        n for n in lists["inputs.entities"] if n not in gone.get("inputs.entities", ())
    ]
    ha["services"] = [n for n in lists["services"] if n not in gone.get("services", ())]
    if level is not None:
        ha["level"] = level
    _without_empty_scope(data)
    try:
        return AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the definition without the grant is not valid"
        details = [
            {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
            for e in err.errors(include_url=False, include_context=False)
        ]
        raise DefinitionInvalidError(msg, details) from err


def _without_empty_scope(data: dict[str, Any]) -> None:
    """The rule of /permissions (section 18.14) when the last target of the
    scope goes: the inputs become the scope at the level ``read``. With no
    input either, the level is ``none``. The read access stays the same,
    and an empty scope controls nothing."""
    ha = data["tools"]["ha"]
    scope = ha["scope"]
    if ha["level"] not in {"read", "control"} or scope["all"]:
        return
    if any(
        scope[k]
        for k in ("entities", "devices", "areas", "floors", "labels", "domains")
    ):
        return
    if data["inputs"]["entities"]:
        scope["entities"] = data["inputs"]["entities"]
        data["inputs"]["entities"] = []
        ha["level"] = "read"
    else:
        ha["level"] = "none"


def _missing_in(history: Sequence[Version], field: str, name: str) -> int | None:
    """The first version after V without the part, or ``None``."""
    for version in history:
        if name not in _values(version.definition, field):
            return version.number
    return None


def _list_parts(
    history: Sequence[Version], later: Sequence[LaterGrant]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The list parts of the grant: the ones to take back (field, name), and
    the ones to keep (text, reason)."""
    before, grant = history[0].definition, history[1].definition
    current = history[-1].definition
    taken: list[tuple[str, str]] = []
    kept: list[tuple[str, str]] = []
    for field in _FIELDS:
        old = set(_values(before, field))
        for name in _values(grant, field):
            if name in old:
                continue
            text = _text(field, name)
            missing = _missing_in(history[2:], field, name)
            again = _named_by(later, field, name)
            if name not in _values(current, field):
                kept.append((text, "it is no longer in the definition"))
            elif missing is not None:
                reason = f"it was removed in version {missing} and added again later"
                kept.append((text, reason))
            elif again is not None:
                kept.append((text, f"the grant of {again} holds it too"))
            else:
                taken.append((field, name))
    return taken, kept


def _level_part(
    history: Sequence[Version], later: Sequence[LaterGrant]
) -> tuple[str | None, str | None]:
    """The level to set back, or the reason to keep the level of the grant.
    Both are ``None`` when the grant did not change the level."""
    before = history[0].definition.tools.ha.level
    level = history[1].definition.tools.ha.level
    if level == before:
        return None, None
    changed = next(
        (v.number for v in history[2:] if v.definition.tools.ha.level != level), None
    )
    if changed is not None:
        return None, f"the level changed in version {changed}"
    needed = _level_needed(later, level)
    if needed is not None:
        return None, f"the grant of {needed} needs it"
    return before, None


def plan(
    history: Sequence[Version],
    later: Sequence[LaterGrant],
    snapshot: RegistrySnapshot | None,
    known: Iterable[str] = (),
) -> Plan:
    """The undo of the grant of version ``history[1]``. ``history`` holds
    the versions from V-1 to the current version, in order. ``later`` holds
    the grants of other requests after this one. ``known`` holds the entity
    IDs that HA knows.

    Raise ``RequestError`` ``conflict`` when the undo cannot keep to the
    rules, ``ha_unavailable`` when the app cannot resolve a scope, and
    ``DefinitionInvalidError`` when the result is not valid."""
    current = history[-1].definition
    taken, kept = _list_parts(history, later)
    level, held = _level_part(history, later)
    level_text = f"{history[1].definition.tools.ha.level} level"
    if held is not None:
        kept.append((level_text, held))
    versions = [v.definition for v in history]
    known = tuple(known)

    def attempt(level: str | None) -> tuple[AgentDefinition | None, str]:
        try:
            result = _build(current, [*taken, *services], level)
        except DefinitionInvalidError as err:
            detail = err.details[0]["msg"] if err.details else err.message
            return None, f"the definition would not be valid: {detail}"
        problem = _problem(versions, result, snapshot, known)
        return (None, problem) if problem is not None else (result, "")

    # The services list changes the meaning of each other entry, so the
    # services go back only together, after the level.
    services = [p for p in taken if p[0] == "services"]
    taken = [p for p in taken if p[0] != "services"]
    result, problem = attempt(level)
    if result is None and level is not None:
        level = None
        kept.append((level_text, f"the old level would break a rule: {problem}"))
        result, problem = attempt(level)
    if result is None and services:
        reason = f"the list without them would break a rule: {problem}"
        kept += [(_text(f, n), reason) for f, n in services]
        services = []
        result, problem = attempt(level)
    taken += services
    if result is None:
        raise RequestError(
            "conflict", f"the undo cannot take the grant back: {problem}"
        )
    shown = [_text(f, n) for f, n in taken]
    if level is not None:
        shown.insert(0, level_text)
    return Plan(result, tuple(shown), tuple(kept))


def version_note(request_id: str, found: Plan) -> str:
    """The note of the version of an undo, at most ``MAX_NOTE``
    characters."""
    kept = [f"{p} ({r})" for p, r in found.kept]
    for keep in range(max(len(found.taken), len(kept)), -1, -1):
        text = f"Undo of the grant of harness request {request_id}."
        text += f" Took back: {_cut(list(found.taken), keep)}."
        if kept:
            text += f" Kept: {_cut(kept, keep)}."
        if len(text) <= MAX_NOTE:
            return text
    return f"Undo of the grant of harness request {request_id}."


def _cut(names: list[str], keep: int) -> str:
    if len(names) <= keep:
        return ", ".join(names)
    return ", ".join([*names[:keep], f"and {len(names) - keep} more"])
