"""The kinds of a harness request (design-machine section 5.10, TASK-260).

A **kind** names the permission that the agent asks for. Each kind has one
typed field in the body, in the stored row and in a decision:

- ``ha_scope``: ``ha``, more HA scope (``grants.py``).
- ``egress``: ``egress``, hosts of the egress allowlist (``part_grants.py``).
- ``radio``: ``radio``, the radio permission (``part_grants.py``).
- ``automations``: ``automations``, rights on the automations of HA
  (``automation_grants.py``, TASK-290).
- ``config_files``: ``config_files``, the right to the config files of HA
  (``part_grants.py``, TASK-300).
- ``file_change``: one change of config files (TASK-300, ``config_files.py``). It
  asks for no permission.
- ``limits``: ``limits``, more memory, disk, CPU or processes for the machine
  (``limit_grants.py``, TASK-301).
- ``automation_change``: one new or changed automation (TASK-290). It asks for
  no permission. ``POST /requests`` does not make it: ``automations.py`` does.

``CardKind`` is what the row and the card need from a kind. ``RequestKind``
adds what an approval needs when it changes the definition. So the limits, the
card, the decision, the expiry and the undo are one path for each kind. A new
kind needs an entry in ``KINDS``, and a migration for the check of the column
``kind``.

This module is pure. It reaches no writer of definitions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine import (
    automation_grants,
    file_change,
    grants,
    limit_grants,
    part_grants,
    undo,
)
from hagent_app.machine.automation_change import Change, title_of
from hagent_app.machine.automation_grants import AUTOMATION_RULES
from hagent_app.machine.file_change import FileChange
from hagent_app.machine.grants import Access, HAView, RequestError
from hagent_app.machine.limit_grants import Wanted
from hagent_app.machine.part_grants import PartKind, Parts


class GrantJson(Protocol):
    """The changes of an approval. The JSON always has ``base_version`` and
    ``changes`` (the lines of the card)."""

    def to_json(self) -> dict[str, Any]: ...


class CardKind[A](ABC):
    """One kind of a stored request. ``A`` is its access: what the agent asks
    for. An empty access is false."""

    # ``name`` is the value of ``kind``, and ``field`` the field of the body.
    name: str
    field: str
    # ``label`` starts the app texts, for example "HA access request".
    label: str
    card_text: str
    # A text of the app for the agent when nobody decided in time.
    expired_note: str | None = None
    # True when the kind needs ``HAView.machine``.
    about_machine = False
    # True if an approval writes something into HA (``ChangeKind``).
    writes = False

    @abstractmethod
    def load(self, stored: Any) -> A:
        """The access of a stored field, also of an older form."""

    @abstractmethod
    def dump(self, access: A) -> Any:
        """The field in the current form."""

    @abstractmethod
    def title(self, access: A) -> str:
        """The app text of the card and the pin. It holds no text of the
        agent."""

    def notice_title(self, access: A) -> str:
        """``title`` for the phone notice, which cuts a title after 120
        characters (``pins/notify.py``). A kind with a longer title gives a
        short one here."""
        return self.title(access)

    def entities(self, access: A) -> list[str]:
        """The HA entities that the card names."""
        return []

    def normal(self, stored: Any) -> Any:
        """A stored field in the current form, for the request object."""
        return None if stored is None else self.dump(self.load(stored))

    def same(self, one: A, two: A) -> bool:
        """True if both ask for the same."""
        return one == two


class RequestKind[A](CardKind[A]):
    """A kind whose approval changes the definition."""

    held_text: str
    # True when ``field`` can be absent from a request body.
    optional_field = False

    @abstractmethod
    def parse(self, value: Any) -> A:
        """Check the field of a request body. Raise ``RequestError``."""

    @abstractmethod
    def to_ask(self, access: A, definition: AgentDefinition, view: HAView) -> A | None:
        """The access without the parts that the agent has, or ``None`` when
        nothing is left. Raise ``RequestError`` when no approval of the rest
        can work."""

    def live(self, definition: AgentDefinition, now: datetime) -> AgentDefinition:
        """The definition without the access whose time ended."""
        return definition

    def remarks(self, access: A, view: HAView) -> dict[str, Any]:
        """More fields for the answer to the agent."""
        return {}

    def for_card(self, access: A, view: HAView) -> dict[str, Any]:
        """More fields for the card of an open request."""
        return {}

    def facts(
        self, granted: A, definition: AgentDefinition, version: int, view: HAView
    ) -> dict[str, Any] | None:
        """More facts for the decision, for example what an undo needs."""
        return None

    def undo_plan_at(  # noqa: PLR0913 - the parts of one undo
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
        *,
        at: datetime,
        now: datetime,
    ) -> undo.Plan:
        """``undo_plan`` at the time ``now`` of an approval at the time ``at``."""
        return self.undo_plan(history, granted, later, view)

    @abstractmethod
    def subset(self, value: Any, asked: A) -> A:
        """The part of ``asked`` that the operator approves. Raise
        ``RequestError``."""

    @abstractmethod
    def rest(self, asked: A, granted: A) -> A:
        """The part of ``asked`` that the operator did not approve."""

    @abstractmethod
    def merge(
        self,
        asked: A,
        granted: A,
        definition: AgentDefinition,
        version: int,
        view: HAView,
    ) -> tuple[GrantJson, AgentDefinition]:
        """The grant and the new definition. Raise ``RequestError`` and
        ``DefinitionInvalidError``."""

    def merge_until(  # noqa: PLR0913 - the parts of one grant
        self,
        asked: A,
        granted: A,
        definition: AgentDefinition,
        version: int,
        view: HAView,
        *,
        until: datetime | None,
    ) -> tuple[GrantJson, AgentDefinition]:
        """``merge`` with the end of the access (TASK-293.16)."""
        if until is not None:
            msg = "only a request for hosts can have a duration"
            raise RequestError("bad_request", msg)
        return self.merge(asked, granted, definition, version, view)

    @abstractmethod
    def version_note(self, ident: str, asked: A, granted: A) -> str:
        """The note of the definition version of an approval."""

    @abstractmethod
    def undo_plan(
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
    ) -> undo.Plan:
        """The undo of the grant of ``history[1]``. ``granted`` is the stored
        ``decision.granted``. ``later`` holds the stored grants of the other
        requests of the kind that still hold, with the request ID."""


class HAScope(RequestKind[Access]):
    """The kind ``ha_scope``. ``grants.py`` and ``undo.py`` hold the rules."""

    name = grants.KIND
    field = "ha"
    label = "HA access request"
    card_text = grants.CARD_TEXT
    held_text = "the scope already holds it"

    def parse(self, value: Any) -> Access:
        return grants.parse_access(value)

    def load(self, stored: Any) -> Access:
        return Access.from_json(stored)

    def dump(self, access: Access) -> Any:
        return access.to_json()

    def to_ask(
        self, access: Access, definition: AgentDefinition, view: HAView
    ) -> Access | None:
        left = grants.without_held(access, definition, view.snapshot)
        if left is not None:
            grants.check_needs_scope(left, definition)
        return left

    def title(self, access: Access) -> str:
        return grants.title(access)

    def notice_title(self, access: Access) -> str:
        return grants.notice_title(access)

    def subset(self, value: Any, asked: Access) -> Access:
        return grants.parse_subset(value, asked)

    def rest(self, asked: Access, granted: Access) -> Access:
        return grants.not_granted(asked, granted)

    def merge(
        self,
        asked: Access,
        granted: Access,
        definition: AgentDefinition,
        version: int,
        view: HAView,
    ) -> tuple[GrantJson, AgentDefinition]:
        return grants.merge(asked, granted, definition, version, view)

    def version_note(self, ident: str, asked: Access, granted: Access) -> str:
        return grants.version_note(ident, asked, granted)

    def undo_plan(
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
    ) -> undo.Plan:
        found = [undo.LaterGrant.from_json(ident, given) for ident, given in later]
        return undo.plan(
            history,
            found,
            view.snapshot,
            view.known or (),
            changing=view.changing,
        )

    def entities(self, access: Access) -> list[str]:
        return sorted({*access.read.entities, *access.control.entities})


class PartRequest(RequestKind[Parts]):
    """A kind whose access is a list of parts (``part_grants.py``)."""

    rules: PartKind

    def parse(self, value: Any) -> Parts:
        return self.rules.parse(value, self.field)

    def to_ask(
        self,
        access: Parts,
        definition: AgentDefinition,
        view: HAView,
    ) -> Parts | None:
        return self.rules.without_held(access, definition)

    def title(self, access: Parts) -> str:
        return self.rules.title(access)

    def subset(self, value: Any, asked: Parts) -> Parts:
        return self.rules.subset(value, asked)

    def rest(self, asked: Parts, granted: Parts) -> Parts:
        return tuple(p for p in asked if p not in granted)

    def merge(
        self,
        asked: Parts,
        granted: Parts,
        definition: AgentDefinition,
        version: int,
        view: HAView,
    ) -> tuple[GrantJson, AgentDefinition]:
        return self.rules.merge(asked, granted, definition, version)

    def version_note(self, ident: str, asked: Parts, granted: Parts) -> str:
        return self.rules.version_note(ident, asked, granted)

    def undo_plan(
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
    ) -> undo.Plan:
        others = [(ident, self.load(given)) for ident, given in later]
        return self.rules.plan(history, self.load(granted), others)


class ChangeKind[A](CardKind[A]):
    """A kind whose approval writes a change into HA. Its access has the pending
    operation ``started`` (``operations.py``)."""

    writes = True

    @abstractmethod
    def title_of(self, facts: Mapping[str, Any]) -> str:
        """``title``, from the facts of the request object."""


class AutomationChangeKind(ChangeKind[Change]):
    """The kind ``automation_change`` (``automation_change.py``). Its approval
    writes the automation into HA and changes no definition."""

    name = "automation_change"
    field = "change"
    label = "Automation change"
    card_text = (
        "The agent asks to write an automation into Home Assistant. "
        "Approve or deny the change in the chat of the agent."
    )
    direct_text = "The agent wrote an automation into Home Assistant."

    def load(self, stored: Any) -> Change:
        return Change.from_json(stored)

    def dump(self, access: Change) -> Any:
        return access.to_json()

    def title(self, access: Change) -> str:
        return access.title

    def title_of(self, facts: Mapping[str, Any]) -> str:
        return title_of(facts)

    def entities(self, access: Change) -> list[str]:
        return [] if access.entity_id is None else [access.entity_id]

    def normal(self, stored: Any) -> Any:
        """The facts of the change, with no content: the request object goes to
        the agent, which can have lost the right to view."""
        return None if stored is None else self.load(stored).facts()

    def same(self, one: Change, two: Change) -> bool:
        return one.same(two)


class FileChangeKind(ChangeKind[FileChange]):
    """The kind ``file_change`` (``file_change.py``). Its approval writes config
    files of HA and changes no definition."""

    name = "file_change"
    field = "change"
    label = "Config file change"
    card_text = (
        "The agent asks to change config files of Home Assistant. "
        "Approve or deny the change in the chat of the agent."
    )

    def load(self, stored: Any) -> FileChange:
        return FileChange.from_json(stored)

    def dump(self, access: FileChange) -> Any:
        return access.to_json()

    def title(self, access: FileChange) -> str:
        return file_change.title_of(access.facts())

    def title_of(self, facts: Mapping[str, Any]) -> str:
        return file_change.title_of(facts)

    def normal(self, stored: Any) -> Any:
        """The facts of the change, with no content."""
        return None if stored is None else self.load(stored).facts()

    def same(self, one: FileChange, two: FileChange) -> bool:
        return one.same(two)


class EgressRequest(PartRequest):
    """The kind ``egress``: ``["api.example.com:443"]``. The access can end by itself
    (TASK-293.16)."""

    name = field = "egress"
    label = "Network access request"
    card_text = (
        "The agent asks to reach more hosts on the network. "
        "Approve or deny the request in the chat of the agent."
    )
    held_text = "the egress allowlist already covers each host"
    rules = part_grants.EGRESS_RULES

    def live(self, definition: AgentDefinition, now: datetime) -> AgentDefinition:
        return part_grants.live(definition, now)

    def to_ask(
        self, access: Parts, definition: AgentDefinition, view: HAView
    ) -> Parts | None:
        return part_grants.hosts_to_ask(access, definition, view.standard_hosts)

    def undo_plan_at(  # noqa: PLR0913 - the parts of one undo
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
        *,
        at: datetime,
        now: datetime,
    ) -> undo.Plan:
        return part_grants.undo_hosts(
            history, granted, later, at=at, now=now, standard=view.standard_hosts
        )

    def merge_until(  # noqa: PLR0913 - the parts of one grant
        self,
        asked: Parts,
        granted: Parts,
        definition: AgentDefinition,
        version: int,
        view: HAView,
        *,
        until: datetime | None,
    ) -> tuple[GrantJson, AgentDefinition]:
        return part_grants.merge_hosts(asked, granted, definition, version, until)

    def load(self, stored: Any) -> Parts:
        return tuple(stored)

    def dump(self, access: Parts) -> Any:
        return list(access)


class RadioRequest(PartRequest):
    """The kind ``radio``: ``true``. It has one part, so the body can leave
    the field out."""

    name = field = "radio"
    label = "Radio access request"
    card_text = (
        "The agent asks to read the Bluetooth radio data. "
        "Approve or deny the request in the chat of the agent."
    )
    held_text = "the agent already has the radio permission"
    optional_field = True
    rules = part_grants.RADIO_RULES

    def load(self, stored: Any) -> Parts:
        return (part_grants.RADIO,) if stored else ()

    def dump(self, access: Parts) -> Any:
        return bool(access)


class NotesRequest(PartRequest):
    """The kind ``notes``: ``true`` (TASK-291). It has one part, so the body can
    leave the field out."""

    name = field = "notes"
    label = "Notes access request"
    card_text = (
        "The agent asks to change the notes of entities and devices. "
        "Approve or deny the request in the chat of the agent."
    )
    held_text = "the agent already has the right to change notes"
    optional_field = True
    rules = part_grants.NOTES_RULES

    def load(self, stored: Any) -> Parts:
        return (part_grants.NOTES,) if stored else ()

    def dump(self, access: Parts) -> Any:
        return bool(access)


class AutomationsRequest(PartRequest):
    """The kind ``automations``: rights on the automations of HA, for example
    ``{"view": true, "run": ["automation.night"], "propose": true}``."""

    name = field = "automations"
    label = "Automations access request"
    card_text = (
        "The agent asks for rights on the automations of Home Assistant. "
        "Approve or deny the request in the chat of the agent."
    )
    held_text = "the agent already has each of these rights"
    rules = AUTOMATION_RULES

    def load(self, stored: Any) -> Parts:
        return automation_grants.load(stored)

    def dump(self, access: Parts) -> Any:
        return automation_grants.dump(access)

    def entities(self, access: Parts) -> list[str]:
        return automation_grants.entities(access)


class LimitsRequest(RequestKind[Wanted]):
    """The kind ``limits``: ``{"memory_mib": 2048}`` (TASK-301). A decision first
    writes to Incus (``limit_decisions.py``)."""

    name = field = "limits"
    label = "Machine limits request"
    card_text = (
        "The agent asks for a larger machine. "
        "Approve or deny the request in the chat of the agent."
    )
    held_text = "the machine already has at least these limits"
    expired_note = (
        "Nobody decided in time. Do not ask again at once: use less, or tell the "
        "operator in the chat what you cannot do."
    )
    about_machine = True

    def load(self, stored: Any) -> Wanted:
        return limit_grants.load(stored)

    def dump(self, access: Wanted) -> Any:
        return limit_grants.dump(access)

    def parse(self, value: Any) -> Wanted:
        return limit_grants.parse(value)

    def to_ask(
        self, access: Wanted, definition: AgentDefinition, view: HAView
    ) -> Wanted | None:
        return limit_grants.to_ask(access, view.machine)

    def title(self, access: Wanted) -> str:
        return limit_grants.title(access)

    def remarks(self, access: Wanted, view: HAView) -> dict[str, Any]:
        return {"needs_setting": limit_grants.needs_setting(access, view.machine)}

    def for_card(self, access: Wanted, view: HAView) -> dict[str, Any]:
        return {"machine": limit_grants.for_card(access, view.machine)}

    def subset(self, value: Any, asked: Wanted) -> Wanted:
        return limit_grants.subset(value, asked)

    def rest(self, asked: Wanted, granted: Wanted) -> Wanted:
        return limit_grants.rest(asked, granted)

    def merge(
        self,
        asked: Wanted,
        granted: Wanted,
        definition: AgentDefinition,
        version: int,
        view: HAView,
    ) -> tuple[GrantJson, AgentDefinition]:
        return limit_grants.merge(granted, definition, version, view.machine)

    def facts(
        self, granted: Wanted, definition: AgentDefinition, version: int, view: HAView
    ) -> dict[str, Any] | None:
        grant, _ = limit_grants.merge(granted, definition, version, view.machine)
        data = grant.to_json()
        return {
            "changes": data["changes"],
            "written": data["limits"],
            "before": limit_grants.before(grant, definition),
        }

    def version_note(self, ident: str, asked: Wanted, granted: Wanted) -> str:
        return limit_grants.version_note(ident, asked, granted)

    def undo_plan(
        self,
        history: Sequence[undo.Version],
        granted: Any,
        later: Sequence[tuple[str, Any]],
        view: HAView,
    ) -> undo.Plan:
        # ``limit_decisions.undo_limits`` also needs the old limits of Incus.
        raise RequestError("conflict", limit_grants.UNKNOWN_TEXT)


class ConfigFilesRequest(PartRequest):
    """The kind ``config_files``: ``true`` (TASK-300). It has one part, so the body
    can leave the field out."""

    name = field = "config_files"
    label = "Config files access request"
    card_text = (
        "The agent asks to read the config files of Home Assistant and to propose "
        "changes. Approve or deny the request in the chat of the agent."
    )
    held_text = "the agent already has the right to the config files"
    optional_field = True
    rules = part_grants.CONFIG_FILES_RULES

    def load(self, stored: Any) -> Parts:
        return (part_grants.CONFIG_FILES,) if stored else ()

    def dump(self, access: Parts) -> Any:
        return bool(access)


# The kinds of ``POST /requests``.
KINDS: Mapping[str, RequestKind[Any]] = {
    kind.name: kind
    for kind in (
        HAScope(),
        EgressRequest(),
        RadioRequest(),
        NotesRequest(),
        AutomationsRequest(),
        ConfigFilesRequest(),
        LimitsRequest(),
    )
}
CHANGE_KIND = AutomationChangeKind()
FILE_KIND = FileChangeKind()
CHANGE_KINDS: Mapping[str, ChangeKind[Any]] = {
    kind.name: kind for kind in (CHANGE_KIND, FILE_KIND)
}
# Each kind of a stored request.
CARD_KINDS: Mapping[str, CardKind[Any]] = {**KINDS, **CHANGE_KINDS}
_NO_KIND = {
    CHANGE_KIND.name: "send an automation with POST /automations or PUT "
    "/automations/<entity_id>, not as a request",
    FILE_KIND.name: "send a change of the config files with POST "
    "/config-files/changes, not as a request",
}
_COMMON_FIELDS = frozenset({"kind", "reason", "inbox"})


def parse_request(body: Any) -> tuple[RequestKind[Any], str, Any]:
    """The kind, the reason and the access of a ``POST /requests`` body. The
    kind comes first: an unknown kind is ``request_not_allowed``."""
    if not isinstance(body, Mapping):
        raise RequestError("bad_request", "the body must be a JSON object")
    name = body.get("kind")
    names = ", ".join(repr(n) for n in KINDS)
    if not isinstance(name, str):
        raise RequestError("bad_request", f"kind must be one of {names}")
    kind = KINDS.get(name)
    if kind is None:
        msg = _NO_KIND.get(
            name, f"the kind of a request is one of {names}, not {name[:80]!r}"
        )
        raise RequestError("request_not_allowed", msg)
    unknown = sorted(set(body) - _COMMON_FIELDS - {kind.field})
    if unknown:
        msg = f"the request has the unknown field {unknown[0]!r}"
        raise RequestError("bad_request", msg)
    reason = grants.parse_reason(body.get("reason"))
    value = body.get(kind.field)
    if kind.optional_field and kind.field not in body:
        value = True
    return kind, reason, kind.parse(value)
