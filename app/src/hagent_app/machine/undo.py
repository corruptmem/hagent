"""The undo of a grant of a harness request (design-machine section 5.10,
TASK-210.42).

This module is pure: it takes the definition versions and the later grants,
and it does no I/O. It never calls HA.

Terms:

- **Grant version** (V): the definition version that the approval saved.
  The grant added each part that is in V and not in V-1.
- **Part**: an entry of ``tools.ha.read.entities``, ``tools.ha.read.domains``,
  ``tools.ha.control.entities``, ``tools.ha.control.domains``,
  ``inputs.entities`` or ``tools.ha.services.allow``, or the change of
  ``tools.ha.services.any`` (TASK-248).
- **Take back**: remove a part from the current definition, or set
  ``any`` back to the value of V-1.

The undo takes back a part only while the part is still from the grant:

- The part is in each version from V to the current version. A part that
  the operator removed and added again later is not from the grant.
- No later grant of another request names it. Such a grant must not be
  lost.

A later grant is a grant of another request that still holds, with a
higher definition version or with no version. Each entity that a later
grant names keeps its current read and control access: the undo keeps the
entity part, the domain part or the ``any`` value that the entity needs.

Then a check compares the resolved access of the result with the current
access, entity by entity, and for each pair of a service and an entity by
the rules of ``check_service_call`` (the control path, and the read path
with its response-only services and ``READ_ALLOWLIST``):

- The result never gives an access that the current definition does not
  give.
- The result keeps the current access of each entity, and of each pair
  whose entity and service the grant did not change (V-1 and V give the
  same access).
- The result keeps the current access of each entity of a later grant.

When the check fails with ``any`` set back, the undo keeps ``any`` and
says why. When it still fails, the undo is refused with the reason.

A grant of the old model (before TASK-248) could raise the level from
``read`` to ``control``. On load, V-1 holds the scope in ``read`` and V
holds it in ``control``, so V no longer has the read targets of V-1. The
undo refuses such a grant with ``conflict``: the operator takes it back
in /permissions. A grant of the new model never moves a read target, so
it always keeps the read scope of V-1. TASK-248.2 can move such entries
back to ``read``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.definition import (
    INDIRECT_DOMAINS,
    READ_ALLOWLIST,
    AgentDefinition,
)
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.machine.grants import Access, RequestError
from hagent_app.tools.registry import RegistrySnapshot, RegistryUnavailableError
from hagent_app.tools.scope import (
    AgentScope,
    agent_scope,
    read_service_permitted,
    service_permitted,
)

MAX_NOTE = 2000
# The fields with parts, and the form of a part in the text.
_FIELDS = (
    "read.entities",
    "read.domains",
    "control.entities",
    "control.domains",
    "inputs.entities",
    "services",
)
_ANY_TEXT = "any service"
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
        case "read.entities":
            return ha.read.entities
        case "read.domains":
            return ha.read.domains
        case "control.entities":
            return ha.control.entities
        case "control.domains":
            return ha.control.domains
        case "inputs.entities":
            return definition.inputs.entities
        case _:
            return ha.services.allow


def _text(field: str, name: str) -> str:
    """The form of a part in the text: an entity ID, a domain
    (``light.*``), a service name, or an entity with "(read only)" for an
    input."""
    if field.endswith(".domains"):
        text = f"{name}.*"
        return f"{text} (read only)" if field.startswith("read.") else text
    if field in {"inputs.entities", "read.entities"}:
        return f"{name} (read only)"
    return name


def _named_by(later: Sequence[LaterGrant], field: str, name: str) -> str | None:
    """The ID of a later grant that names the part, or ``None``."""
    for grant in later:
        access = grant.granted
        if field == "services":
            names: Iterable[str] = access.services
        elif field.endswith(".domains"):
            names = (*access.read.domains, *access.control.domains)
        else:
            names = (*access.read.entities, *access.control.entities)
        if name in names:
            return grant.request_id
    return None


def _any_needed(later: Sequence[LaterGrant]) -> str | None:
    """The ID of a later grant of control, which can need ``any``, or
    ``None``."""
    for grant in later:
        if grant.granted.level == "control":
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


@dataclass(frozen=True, slots=True)
class _Mode:
    """How a scope treats one service, by the rules of
    ``check_service_call``: the control path (on each controlled entity),
    and the read path (on each read entity of the domain of the
    service)."""

    control: bool
    read: bool


def _mode(scope: AgentScope, snapshot: RegistrySnapshot, name: str) -> _Mode:
    # The read path follows ``check_service_call``. The conditions of the
    # read path (``can_call_services``, ``response_only``, the indirect
    # domains) only prevent false refusals: without them the model reports
    # more pairs, never fewer. The control path is exact, so a widening is
    # never hidden.
    domain, _, service = name.partition(".")
    if not scope.can_call_services:
        return _Mode(control=False, read=False)
    permitted = service_permitted(scope.services, domain, service)
    info = snapshot.info(domain, service)
    read = (
        info is not None
        and info.response_only
        and domain not in INDIRECT_DOMAINS
        and (name in READ_ALLOWLIST or name in scope.services.allow)
        and read_service_permitted(
            scope.services, domain, service, has_control=scope.has_control
        )
    )
    return _Mode(control=scope.has_control and permitted, read=read)


def _service_names(
    versions: Sequence[AgentDefinition], snapshot: RegistrySnapshot
) -> list[str]:
    """Each service that a call can name: the services of HA, the listed
    ones and the data-only services of the read path."""
    names = {f"{d}.{s}" for d, found in snapshot.services.items() for s in found}
    names |= READ_ALLOWLIST
    for definition in versions:
        names |= set(definition.tools.ha.services.allow)
    return sorted(names)


def _names(
    versions: Sequence[AgentDefinition],
    scopes: Iterable[AgentScope],
    known: Iterable[str],
) -> list[str]:
    """The entities that the check compares: the known entities, each
    entity that a scope resolves to, the listed ones, and a probe entity
    for each listed domain."""
    entities = set(known)
    for scope in scopes:
        entities |= scope.read.entities | scope.control.entities
    for definition in versions:
        ha = definition.tools.ha
        entities |= {*ha.read.entities, *ha.control.entities}
        entities |= set(definition.inputs.entities)
        domains = {*ha.read.domains, *ha.control.domains}
        entities |= {f"{d}.{_PROBE}" for d in domains}
    return sorted(entities)


def _shown(entity: str) -> str:
    return entity.replace(f".{_PROBE}", ".*")


def _later_entities(
    later: Sequence[LaterGrant], entities: Iterable[str]
) -> list[tuple[str, str]]:
    """The entities that the later grants name, with the grant ID. A
    granted domain names each compared entity of the domain."""
    found: list[tuple[str, str]] = []
    pool = sorted(entities)
    for grant in later:
        access = grant.granted
        named = {*access.read.entities, *access.control.entities}
        domains = {*access.read.domains, *access.control.domains}
        named |= {f"{d}.{_PROBE}" for d in domains}
        named |= {e for e in pool if e.split(".", 1)[0] in domains}
        found += [(grant.request_id, e) for e in sorted(named)]
    return found


def _lost(current: AgentScope, after: AgentScope, entity: str) -> str | None:
    """The access to ``entity`` that ``after`` takes away, or ``None``."""
    for kind in ("read", "control"):
        if getattr(current, kind).contains(entity) and not getattr(
            after, kind
        ).contains(entity):
            return kind
    return None


def _problem(
    versions: Sequence[AgentDefinition],
    result: AgentDefinition,
    snapshot: RegistrySnapshot,
    known: Iterable[str],
    later: Sequence[LaterGrant],
) -> str | None:
    """The first way in which ``result`` breaks the rules of the module
    text, or ``None``. ``versions`` holds V-1, V and the current version
    last."""
    scopes = _, _, current, after = tuple(
        _scope(d, snapshot) for d in (versions[0], versions[1], versions[-1], result)
    )
    entities = _names([*versions, result], scopes, known)
    # Per entity: read and control.
    sets: dict[str, list[frozenset[str]]] = {}
    for kind in ("read", "control"):
        sets[kind] = [
            frozenset(e for e in entities if getattr(s, kind).contains(e))
            for s in scopes
        ]
        has = sets[kind]
        if wider := sorted(has[3] - has[2]):
            return f"it would give {kind} of {_shown(wider[0])}"
        same = {e for e in entities if (e in has[0]) == (e in has[1])}
        if changed := sorted((has[3] ^ has[2]) & same):
            return (
                f"it would take {kind} of {_shown(changed[0])} away, and the "
                "grant did not give it"
            )
    for request_id, entity in _later_entities(later, entities):
        if (lost := _lost(current, after, entity)) is not None:
            return (
                f"it would take {lost} of {_shown(entity)} away from the grant "
                f"of {request_id}"
            )
    if after.has_control and after.services.any_ and not current.services.any_:
        return "the agent could call each direct service"
    return _service_problem(versions, scopes, snapshot, sets)


def _service_problem(
    versions: Sequence[AgentDefinition],
    scopes: Sequence[AgentScope],
    snapshot: RegistrySnapshot,
    sets: dict[str, list[frozenset[str]]],
) -> str | None:
    """The rules of the module text for each pair of a service and an
    entity, by the control path and the read path."""
    control, read = sets["control"], sets["read"]
    # The entities whose access the grant changed.
    moved_control = control[0] ^ control[1]
    moved_read = read[0] ^ read[1]
    by_domain: dict[str, list[frozenset[str]]] = {}
    for name in _service_names(versions, snapshot):
        domain = name.partition(".")[0]
        modes = [_mode(s, snapshot, name) for s in scopes]
        if domain not in by_domain:
            by_domain[domain] = [
                frozenset(e for e in r if e.split(".", 1)[0] == domain) for r in read
            ]
        reads = by_domain[domain]
        empty: frozenset[str] = frozenset()
        paths = (
            (
                "control",
                [
                    c if m.control else empty
                    for c, m in zip(control, modes, strict=True)
                ],
                moved_control,
            ),
            (
                "read",
                [r if m.read else empty for r, m in zip(reads, modes, strict=True)],
                moved_read,
            ),
        )
        for path, has, moved in paths:
            if wider := sorted(has[3] - has[2]):
                return f"it would permit {name} on {_shown(wider[0])}"
            unchanged = getattr(modes[0], path) == getattr(modes[1], path)
            if unchanged and (changed := sorted((has[3] ^ has[2]) - moved)):
                return (
                    f"it would take {name} on {_shown(changed[0])} away, and "
                    "the grant did not give it"
                )
    return None


def _build(
    current: AgentDefinition, taken: Sequence[tuple[str, str]], any_: bool | None
) -> AgentDefinition:
    data = current.to_data()
    ha = data["tools"]["ha"]
    lists = {
        "read.entities": (ha["read"], "entities"),
        "read.domains": (ha["read"], "domains"),
        "control.entities": (ha["control"], "entities"),
        "control.domains": (ha["control"], "domains"),
        "inputs.entities": (data["inputs"], "entities"),
        "services": (ha["services"], "allow"),
    }
    gone: dict[str, set[str]] = {}
    for field, name in taken:
        gone.setdefault(field, set()).add(name)
    for field, (holder, key) in lists.items():
        holder[key] = [n for n in holder[key] if n not in gone.get(field, ())]
    if any_ is not None:
        ha["services"]["any"] = any_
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


_TARGET_KEYS = ("all", "entities", "devices", "areas", "floors", "labels", "domains")


def _without_empty_scope(data: dict[str, Any]) -> None:
    """The rule of /permissions (section 18.14) when the last target of the
    read and the control scope goes: the inputs become the read scope, so
    the read access stays the same. With no input either, the agent has no
    HA access and no services."""
    ha = data["tools"]["ha"]
    if ha["admin"] or any(ha[k][t] for k in ("read", "control") for t in _TARGET_KEYS):
        return
    if data["inputs"]["entities"]:
        ha["read"]["entities"] = data["inputs"]["entities"]
        data["inputs"]["entities"] = []
    else:
        ha["services"] = {"any": False, "allow": []}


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


def _any_part(
    history: Sequence[Version], later: Sequence[LaterGrant]
) -> tuple[bool | None, str | None]:
    """The ``any`` value to set back, or the reason to keep the value of
    the grant. Both are ``None`` when the grant did not change it."""
    before = history[0].definition.tools.ha.services.any_
    value = history[1].definition.tools.ha.services.any_
    if value == before:
        return None, None
    changed = next(
        (v.number for v in history[2:] if v.definition.tools.ha.services.any_ != value),
        None,
    )
    if changed is not None:
        return None, f"it changed in version {changed}"
    needed = _any_needed(later) if value else None
    if needed is not None:
        return None, f"the grant of {needed} needs it"
    return before, None


def _for_later(  # noqa: PLR0913 - the parts of one undo
    current: AgentDefinition,
    taken: list[tuple[str, str]],
    level: bool | None,
    *,
    later: Sequence[LaterGrant],
    snapshot: RegistrySnapshot,
    known: Sequence[str],
) -> tuple[list[tuple[str, str]], bool | None, list[tuple[str, str]]]:
    """Keep each part that an entity of a later grant needs: an entity
    part, the domain part of its domain, or ``any``. Return the parts to
    take back, the ``any`` value to set back (``level``), and the kept
    parts with the reason.
    """
    kept: list[tuple[str, str]] = []
    if not later:
        return taken, level, kept
    now = _scope(current, snapshot)
    while True:
        try:
            result = _build(current, taken, level)
        except DefinitionInvalidError:
            return taken, level, kept
        after = _scope(result, snapshot)
        entities = _names([current, result], (now, after), known)
        found = None
        for request_id, entity in _later_entities(later, entities):
            if (kind := _lost(now, after, entity)) is not None:
                found = request_id, entity, kind
                break
        if found is None:
            return taken, level, kept
        request_id, entity, kind = found
        reason = f"the grant of {request_id} needs {kind} of {_shown(entity)}"
        domain = entity.split(".", 1)[0]
        culprits = [
            (f, n)
            for f, n in taken
            if (f.endswith(".domains") and n == domain)
            or (f.endswith(".entities") and n == entity)
        ]
        if culprits:
            taken = [p for p in taken if p not in culprits]
            kept += [(_text(f, n), reason) for f, n in culprits]
        elif level is not None and kind == "control":
            level = None
            kept.append(("level", reason))
        else:
            # Another cause; the check of the result says why.
            return taken, level, kept


def _refuse_old_rise(before: AgentDefinition, grant: AgentDefinition) -> None:
    """Refuse the undo of a level rise of the old model (module text)."""
    old, new = before.tools.ha, grant.tools.ha
    if old.admin or new.admin or not old.control.empty or new.control.empty:
        return
    kept = (old.read.all and not new.read.all) or any(
        not set(getattr(old.read, key)) <= set(getattr(new.read, key))
        for key in _TARGET_KEYS[1:]
    )
    if kept:
        msg = (
            "the undo cannot take the grant back: the grant raised the level "
            "from read to control before TASK-248; change the access in "
            "/permissions"
        )
        raise RequestError("conflict", msg)


def plan(
    history: Sequence[Version],
    later: Sequence[LaterGrant],
    snapshot: RegistrySnapshot | None,
    known: Iterable[str] = (),
) -> Plan:
    """The undo of the grant of version ``history[1]``. ``history`` holds
    the versions from V-1 to the current version, in order. ``later`` holds
    the grants of other requests that still hold and that can name a part
    of this grant. ``known`` holds the entity IDs that HA knows.

    Raise ``RequestError`` ``conflict`` when the undo cannot keep to the
    rules, ``ha_unavailable`` when the app has no registry snapshot, and
    ``DefinitionInvalidError`` when the result is not valid."""
    if snapshot is None:
        msg = (
            "the HA registry is not loaded, so the app cannot check what the "
            "undo changes; try again when HA is connected"
        )
        raise RequestError("ha_unavailable", msg)
    _refuse_old_rise(history[0].definition, history[1].definition)
    current = history[-1].definition
    taken, kept = _list_parts(history, later)
    level, held = _any_part(history, later)
    level_text = _ANY_TEXT
    if held is not None:
        kept.append((level_text, held))
    versions = [v.definition for v in history]
    known = tuple(known)
    # The services list changes the meaning of each other entry, so the
    # services go back only together, after the level.
    services = [p for p in taken if p[0] == "services"]
    taken = [p for p in taken if p[0] != "services"]
    taken, level, for_later = _for_later(
        current, taken, level, later=later, snapshot=snapshot, known=known
    )
    kept += [(level_text if p == "level" else p, r) for p, r in for_later]

    def attempt(level: bool | None) -> tuple[AgentDefinition | None, str]:
        try:
            result = _build(current, [*taken, *services], level)
        except DefinitionInvalidError as err:
            detail = err.details[0]["msg"] if err.details else err.message
            return None, f"the definition would not be valid: {detail}"
        problem = _problem(versions, result, snapshot, known, later)
        return (None, problem) if problem is not None else (result, "")

    result, problem = attempt(level)
    if result is None and level is not None:
        level = None
        kept.append((level_text, f"the old value would break a rule: {problem}"))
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
