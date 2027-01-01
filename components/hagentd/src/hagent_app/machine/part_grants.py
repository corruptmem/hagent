"""The rules of a harness request for egress hosts, for the radio
permission (design-machine section 5.10, TASK-260) and for the right to
change notes (TASK-291).

This module is pure: it takes definitions and the request, and it does no
I/O. ``grants.py`` holds the rules of the kind ``ha_scope``.

The access of these kinds is a list of **parts**. A part is one entry of
``machine.egress``, the word ``radio`` for ``tools.radio``, or the word
``notes`` for ``tools.notes``. A definition
has a part or does not have it. So one set of rules serves each such kind:

- An approval adds each approved part that the definition does not list, and
  changes nothing else.
- An undo removes only the parts that the approval added (``PartKind.plan``).

A host entry can be a **wildcard** (``*.example.com:443``), which opens each
name below its domain. The card names each wildcard and each address that is
not on the internet (``Egress.lines``). An approval never opens a host that
the operator refused (``Egress.check_refused``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any, ClassVar

from pydantic import ValidationError

from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.common.egress_hosts import (
    Entry,
    HostError,
    host_text,
    is_public,
    parse_entry,
    reachable,
)
from hagent_app.machine.grants import MAX_VERSION_NOTE, RequestError
from hagent_app.machine.undo import Plan, Version

type Parts = tuple[str, ...]

# The hosts of one request. The card shows each one, uncut.
MAX_HOSTS = 20
RADIO = "radio"
NOTES = "notes"
CONFIG_FILES = "config_files"


def _bad(message: str) -> RequestError:
    return RequestError("bad_request", message)


def _validated(data: Mapping[str, Any]) -> AgentDefinition:
    try:
        return AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the changed definition is not valid"
        details = [
            {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
            for e in err.errors(include_url=False, include_context=False)
        ]
        raise DefinitionInvalidError(msg, details) from err


# For the kinds in other modules.
validated = _validated


@dataclass(frozen=True, slots=True)
class PartGrant:
    """The changes of an approval to the current definition. ``add`` holds
    the parts that the definition gets, and ``changes`` the lines of the
    card."""

    base_version: int
    add: Parts
    changes: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "base_version": self.base_version,
            "add": list(self.add),
            "changes": list(self.changes),
        }


class PartKind(ABC):
    """The rules of one kind whose access is a list of parts."""

    @abstractmethod
    def parse(self, value: Any, what: str) -> Parts:
        """Check the field of a body. Raise ``RequestError``."""

    @abstractmethod
    def listed(self, definition: AgentDefinition) -> Parts:
        """The parts that the definition lists."""

    @abstractmethod
    def replaced(self, definition: AgentDefinition, parts: Parts) -> AgentDefinition:
        """The definition with exactly ``parts`` in the place of ``listed``.
        Raise ``DefinitionInvalidError``."""

    @abstractmethod
    def title(self, parts: Parts) -> str:
        """The app text of the pin and the notice."""

    @abstractmethod
    def lines(self, add: Parts) -> list[str]:
        """The lines of the card for the parts that an approval adds."""

    def shown(self, part: str) -> str:
        """The text of a part in a note and in an undo."""
        return part

    def held(self, part: str, by: Collection[str]) -> bool:
        """The parts ``by`` already give ``part``."""
        return part in by

    def without_held(self, parts: Parts, definition: AgentDefinition) -> Parts | None:
        """The parts that the definition does not give, or ``None`` when it
        gives each one."""
        now = self.listed(definition)
        return tuple(p for p in parts if not self.held(p, now)) or None

    def subset(self, value: Any, asked: Parts) -> Parts:
        """The parts that the operator approves. Raise ``RequestError``."""
        found = self.parse(value, "subset")
        for part in found:
            if part not in asked:
                msg = f"subset: {part!r} is not in the request"
                raise _bad(msg)
        return found

    def merge(
        self, asked: Parts, granted: Parts, definition: AgentDefinition, version: int
    ) -> tuple[PartGrant, AgentDefinition]:
        """Add the granted parts to the definition. A part that another entry
        covers is added too: the undo of that entry then does not take it
        away. Raise ``RequestError`` and ``DefinitionInvalidError``."""
        now = self.listed(definition)
        self.check_refused(asked, granted, now)
        add = tuple(p for p in granted if p not in now)
        if not add:
            return PartGrant(version, (), ()), definition
        merged = self.replaced(definition, (*now, *add))
        return PartGrant(version, add, tuple(self.lines(add))), merged

    def check_refused(self, asked: Parts, granted: Parts, now: Parts) -> None:
        """The approval gives no part that the operator refused. Raise
        ``bad_request``."""
        for part in asked:
            if part in granted or self.held(part, now):
                continue
            if self.held(part, granted):
                msg = (
                    f"the approval would open {part}, which it does not allow. "
                    "A wildcard that the approval allows covers it. Allow it "
                    "too, or do not allow the wildcard"
                )
                raise _bad(msg)

    def version_note(self, ident: str, asked: Parts, granted: Parts) -> str:
        """The note of the definition version of an approval, at most
        ``MAX_VERSION_NOTE`` characters."""
        given = [self.shown(p) for p in granted]
        left = [self.shown(p) for p in asked if p not in granted]
        state = "partly approved" if left else "approved"
        for keep in range(max(len(given), len(left)), -1, -1):
            text = f"Harness request {ident}, {state}. Granted: {_cut(given, keep)}."
            if left:
                text += f" Not granted: {_cut(left, keep)}."
            if len(text) <= MAX_VERSION_NOTE:
                return text
        return f"Harness request {ident}, {state}."

    def plan(
        self,
        history: Sequence[Version],
        granted: Parts,
        later: Sequence[tuple[str, Parts]],
        known: Mapping[str, str] = MappingProxyType({}),
    ) -> Plan:
        """The undo of the grant of version ``history[1]``. ``history`` holds
        the versions from the one before the grant to the current one, in
        order. ``later`` holds the grants of other requests of the kind that
        still hold: the request ID and the parts. ``known`` gives the reason to keep a
        part that this version of the rules cannot see.

        The undo removes a part only when the grant version added it, each
        version since then lists it, and no later grant names it. Raise
        ``conflict`` when the undo would remove nothing and the agent still
        has a part of the grant. The request would then open again while the
        access stays."""
        before = self.listed(history[0].definition)
        added = [p for p in self.listed(history[1].definition) if p not in before]
        current = self.listed(history[-1].definition)
        taken: list[str] = []
        kept: list[tuple[str, str]] = []
        for part in dict.fromkeys((*granted, *added)):
            gone = next(
                (
                    v.number
                    for v in history[2:]
                    if part not in self.listed(v.definition)
                ),
                None,
            )
            other = next((ident for ident, parts in later if part in parts), None)
            if part in known:
                reason = known[part]
            elif part not in current:
                reason = "it is no longer in the definition"
            elif part not in added:
                reason = "the agent had it before this approval"
            elif gone is not None:
                reason = f"it was removed in version {gone} and added again later"
            elif other is not None:
                reason = f"the grant of {other} holds it too"
            else:
                taken.append(part)
                continue
            kept.append((part, reason))
        if not taken and (still := [(p, r) for p, r in kept if p in current]):
            part, reason = still[0]
            msg = f"the undo can take nothing back: {self.shown(part)}: {reason}"
            raise RequestError("conflict", msg)
        definition = history[-1].definition
        if taken:
            rest = tuple(p for p in current if p not in taken)
            definition = self.replaced(definition, rest)
        return Plan(
            definition,
            tuple(self.shown(p) for p in taken),
            tuple((self.shown(p), r) for p, r in kept),
        )


def _cut(names: Sequence[str], keep: int) -> str:
    if len(names) <= keep:
        return ", ".join(names)
    return ", ".join([*names[:keep], f"and {len(names) - keep} more"])


# ---------------------------------------------------------------- egress


def _covers(entry: Entry, other: Entry) -> bool:
    """``entry`` opens each target of ``other``."""
    if not other.below:
        return entry.covers(other.host, other.port)
    if not entry.below or entry.port != other.port:
        return False
    return other.host == entry.host or str(other.host).endswith(f".{entry.host}")


def _without(
    definition: AgentDefinition, drop: Callable[[datetime], bool]
) -> AgentDefinition:
    """The definition without each host whose end ``drop`` selects."""
    fields = definition.machine
    gone = {host for host, end in fields.egress_ends.items() if drop(end)}
    if not gone:
        return definition
    return _with_hosts(definition, [h for h in fields.egress if h not in gone], {})


def _with_hosts(
    definition: AgentDefinition,
    hosts: Sequence[str],
    ends: Mapping[str, datetime | None],
) -> AgentDefinition:
    """The definition with exactly ``hosts``. ``ends`` gives a new end to a host, or
    ``None`` for no end."""
    data = definition.to_data()
    merged = {**definition.machine.egress_ends, **ends}
    data["machine"]["egress"] = list(hosts)
    data["machine"]["egress_ends"] = {
        h: e.isoformat() for h, e in merged.items() if e is not None and h in hosts
    }
    return _validated(data)


def live(definition: AgentDefinition, now: datetime) -> AgentDefinition:
    """The definition without the ended hosts. An ended host does not count as listed
    (TASK-293.16): the agent can ask for it again."""
    return _without(definition, lambda end: end <= now)


def undo_hosts(  # noqa: PLR0913 - the parts of one undo
    history: Sequence[Version],
    granted: Parts,
    later: Sequence[tuple[str, Parts]],
    *,
    at: datetime,
    now: datetime,
    standard: Sequence[str] = (),
) -> Plan:
    """``PartKind.plan`` for hosts with an end. ``at`` is the time of the approval. A
    host that ended, or that got a longer time from the approval, counts as added: the
    undo gives it back the end from before. The undo also takes a host that the
    ``standard`` list opens too, so that it does not stay after a switch-off. The text
    of that host then says that the agent still reaches it (TASK-321)."""
    before, after = (v.definition.machine for v in history[:2])
    current = history[-1].definition
    given, fields = after.egress_ends, current.machine
    longer = {h for h, e in before.egress_ends.items() if given.get(h) != e}
    old = live(history[0].definition, at)
    old = _with_hosts(old, [h for h in old.machine.egress if h not in longer], {})
    # A host that ended before the approval is not a part of it.
    new = live(history[1].definition, at)
    seen = [Version(history[0].number, old), Version(history[1].number, new)]
    # With no version after the approval, the current one is the one of the approval.
    rest = history[2:] or history[-1:]
    seen += [Version(v.number, live(v.definition, now)) for v in rest]
    open_now = fields.open_egress(now)
    known = {h: "its time ended" for h in fields.egress if h not in open_now}
    for host in open_now:
        if fields.egress_ends.get(host) != given.get(host):
            known[host] = "its end changed after this approval"
    plan = EGRESS_RULES.plan(seen, granted, later, known)
    taken = {*open_now} - {*plan.definition.machine.egress}
    if not taken:
        return replace(plan, definition=current)
    back = {h: e for h, e in before.egress_ends.items() if h in taken}
    hosts = [h for h in fields.egress if h not in taken or h in back]
    there = _standard_of(current, standard)
    shown = tuple(
        f"{h} (still reachable through the standard list)"
        if EGRESS_RULES.held(h, there)
        else h
        for h in plan.taken
    )
    return replace(plan, definition=_with_hosts(current, hosts, back), taken=shown)


def _standard_of(definition: AgentDefinition, standard: Sequence[str]) -> Parts:
    """The part of the standard list that the agent reaches: all or nothing."""
    switch = definition.machine.egress_standard
    return reachable((), use_standard=switch, standard=standard)


def hosts_to_ask(
    asked: Parts, definition: AgentDefinition, standard: Sequence[str]
) -> Parts | None:
    """``PartKind.without_held`` for hosts, with the ``standard`` list (TASK-321)."""
    there = _standard_of(definition, standard)
    left = tuple(p for p in asked if not EGRESS_RULES.held(p, there))
    return EGRESS_RULES.without_held(left, definition)


def merge_hosts(
    asked: Parts,
    granted: Parts,
    definition: AgentDefinition,
    version: int,
    until: datetime | None,
) -> tuple[PartGrant, AgentDefinition]:
    """The merge of a request for hosts with the end ``until``. ``None``: the hosts stay
    open. A host that would end before ``until`` gets the new end. An approval never
    makes the time of a host shorter."""
    now = _without(definition, lambda end: until is None or end < until)
    grant, merged = EGRESS_RULES.merge(asked, granted, now, version)
    if not grant.add:
        return grant, definition
    hosts = dict.fromkeys((*definition.machine.egress, *merged.machine.egress))
    ends = dict.fromkeys(grant.add, until)
    return grant, _with_hosts(definition, list(hosts), ends)


class Egress(PartKind):
    """The kind ``egress``: entries of ``machine.egress``."""

    def parse(self, value: Any, what: str) -> Parts:
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_HOSTS:
            msg = f"{what} must be a list of 1 to {MAX_HOSTS} hosts"
            raise _bad(msg)
        found = set()
        for number, text in enumerate(value, start=1):
            if not isinstance(text, str):
                msg = f"{what}: host {number} must be text, for example example.com:443"
                raise _bad(msg)
            try:
                found.add(str(parse_entry(text)))
            except HostError as err:
                msg = f"{what}: host {number}: {err}"
                raise _bad(msg) from None
        return tuple(sorted(found))

    def listed(self, definition: AgentDefinition) -> Parts:
        return definition.machine.egress

    def replaced(self, definition: AgentDefinition, parts: Parts) -> AgentDefinition:
        data = definition.to_data()
        data["machine"]["egress"] = list(parts)
        return _validated(data)

    def held(self, part: str, by: Collection[str]) -> bool:
        entry = parse_entry(part)
        return any(_covers(parse_entry(b), entry) for b in by)

    def title(self, parts: Parts) -> str:
        count = f"{len(parts)} {'host' if len(parts) == 1 else 'hosts'}"
        wild = sum(parse_entry(p).below for p in parts)
        if wild:
            count += f", {wild} with a wildcard"
        return f"Network access request: {count}"

    def lines(self, add: Parts) -> list[str]:
        count = f"{len(add)} {'host' if len(add) == 1 else 'hosts'}"
        found = [f"Network: adds {count}: {', '.join(add)}"]
        for part in add:
            entry = parse_entry(part)
            if entry.below:
                found.append(
                    f"Wildcard {part}: opens each name below {host_text(entry.host)}, "
                    "at each depth"
                )
            elif not isinstance(entry.host, str) and not is_public(entry.host):
                found.append(
                    f"Local address {part}: not on the internet. The allowlist "
                    "then has this address of the local network or of the host. "
                    "The ports of hagent itself stay closed"
                )
        return found


# ------------------------------------------------------ radio and notes


class Switch(PartKind):
    """A kind with one part: a switch of ``tools``."""

    name: ClassVar[str]

    def parse(self, value: Any, what: str) -> Parts:
        if value is not True:
            msg = f"{what} must be true"
            raise _bad(msg)
        return (self.name,)

    def listed(self, definition: AgentDefinition) -> Parts:
        return (self.name,) if getattr(definition.tools, self.name) else ()

    def replaced(self, definition: AgentDefinition, parts: Parts) -> AgentDefinition:
        data = definition.to_data()
        data["tools"][self.name] = bool(parts)
        return _validated(data)


class Radio(Switch):
    """The kind ``radio``: the switch ``tools.radio``."""

    name = RADIO

    def shown(self, part: str) -> str:
        return "radio access"

    def title(self, parts: Parts) -> str:
        return "Radio access request: read the Bluetooth scanners"

    def lines(self, add: Parts) -> list[str]:
        return [
            "Radio: on (the agent can read each Bluetooth device that the "
            "scanners hear, with its history, and start on radio events)"
        ]


class NotesRight(Switch):
    """The kind ``notes``: the switch ``tools.notes`` (TASK-291)."""

    name = NOTES

    def shown(self, part: str) -> str:
        return "the right to change notes"

    def title(self, parts: Parts) -> str:
        return "Notes access request: change the notes of entities and devices"

    def lines(self, add: Parts) -> list[str]:
        return [
            "Notes: on (the agent can write, change and delete the note of each "
            "entity and each device in Home Assistant)"
        ]


class ConfigFilesRight(Switch):
    """The kind ``config_files``: the switch ``tools.config_files`` (TASK-300)."""

    name = CONFIG_FILES

    def shown(self, part: str) -> str:
        return "the right to read the config files and to propose changes"

    def title(self, parts: Parts) -> str:
        return "Config files access request: read the files and propose changes"

    def lines(self, add: Parts) -> list[str]:
        return [
            "Config files: on (the agent can read the YAML files of Home Assistant, "
            "also a password that is typed in one of them. It can propose changes; a "
            "person approves each one)"
        ]


EGRESS_RULES = Egress()
RADIO_RULES = Radio()
NOTES_RULES = NotesRight()
CONFIG_FILES_RULES = ConfigFilesRight()
