"""Harness descriptors and the descriptor registry (TASK-208.1).

A harness is the code that runs one agent kind (ADR 2026-12-08 "Host
several agent harnesses behind one surface"). Its descriptor is the static
data that the surface reads about it: the kind name and the features of
the kind. The surface asks for a feature. It never compares the kind of an
agent with a kind name.

This module is a leaf: it imports nothing of the app, so that the agent
definition can validate its ``kind`` field against the registry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

_LOG = logging.getLogger(__name__)

# The reason of a harness whose prerequisite check raised an exception.
CHECK_FAILED = "The prerequisite check failed. See the app log."
# The reason of a harness whose check passes again after the app started
# without its runtime (TASK-210.10). Only a start binds a runtime.
RESTART_NEEDED = (
    "restart_needed: The check passes now. Restart the app to start the harness."
)


class Feature(StrEnum):
    """One feature that a harness can have. The surface asks for a feature,
    not for a kind. Each name says what the surface may do for an agent of a
    harness with the feature."""

    # The agent can pin facts (``pins/``).
    PINS = "pins"
    # A chat message goes into the inbox of the agent as one item, and the
    # agent reads it when it wants (TASK-210.16). The message takes message
    # options, not a model choice.
    INBOX = "inbox"
    # The agent can be a sub-agent (task-51.5).
    SUB_AGENT = "sub_agent"


@dataclass(frozen=True, slots=True)
class HarnessDescriptor:
    """The static data of one harness.

    ``kind`` is the value of the field ``kind`` of an agent definition.
    ``title`` is a short name for people. ``features`` holds the features
    of the kind.

    ``definition_fields`` holds the paths of the harness fields that the
    kind takes, for example ``machine.egress``. A **harness field** is a
    definition field that only some harnesses take: the path of a field
    in ``HARNESS_FIELDS``. A definition of the kind cannot set a harness
    field that the kind does not take.

    The UI reads the other data. ``hidden_fields`` holds the paths (or
    path prefixes) of common fields that the harness does not read: the
    definition view hides them. ``shown_fields`` is a whitelist
    (TASK-210.13): when it is not ``None``, the definition view shows only
    the rows whose path is in it. Each entry is one exact row path, not a
    prefix, so a new row stays hidden until the harness reads it. A harness
    with a whitelist needs no ``hidden_fields``.

    ``tabs`` names the screens of the harness below the Code tab, the first
    one first. ``commands`` names the chat commands that only this harness
    has. ``new_agent_order`` sets the order of the harnesses for the New
    agent button: the available harness with the lowest number is the
    default (``DescriptorRegistry.default_kind``).

    ``settings`` names the harness settings of the kind, in display order
    (TASK-208.4): names of ``HARNESS_SETTINGS``. The surface adds the
    budget settings (``BUDGET_SETTINGS``) to each harness, so that no
    harness can leave them out. The settings area stores each one as
    ``<kind>.<name>``, and the Settings screen shows them on the pages of the
    harness. ``setting_defaults`` gives a default of this harness that differs
    from the default of the settings area.

    ``new_agent_egress`` holds the egress hosts of a new agent (TASK-261.2,
    ``agents.definition.fill_new_agent``). A stored definition never gets them.

    ``prerequisite`` is the check of an install for the harness. The app
    calls it at start with its configuration (``DescriptorRegistry.check``).
    The operator can run it again ("check again", ``recheck``, TASK-210.10).
    That call runs in a thread, so the check must not use the event loop.
    It returns ``None`` when the install can run the harness, else one
    short sentence for the operator. With no check, the harness is always
    available. The check is the only way for a
    harness to say "this install cannot run it": the app binds a runtime
    for each registered harness.
    """

    kind: str
    title: str
    features: frozenset[Feature] = frozenset()
    definition_fields: frozenset[str] = frozenset()
    hidden_fields: tuple[str, ...] = ()
    shown_fields: tuple[str, ...] | None = None
    tabs: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    new_agent_order: int = 100
    settings: tuple[str, ...] = ()
    # The defaults of harness settings that differ for this harness, by
    # unscoped name (TASK-210.30). Each other setting takes the default of
    # the settings area.
    setting_defaults: Mapping[str, Any] = field(default_factory=dict)
    new_agent_egress: tuple[str, ...] = ()
    prerequisite: Callable[[Any], str | None] | None = field(
        default=None, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        unknown = self.definition_fields - HARNESS_FIELDS
        if unknown:
            msg = f"not a harness field: {', '.join(sorted(unknown))}"
            raise ValueError(msg)
        listed = set(self.settings)
        if (
            listed - HARNESS_SETTINGS
            or listed & set(BUDGET_SETTINGS)
            or len(listed) != len(self.settings)
        ):
            msg = f"not a harness setting list: {', '.join(self.settings)}"
            raise ValueError(msg)

    def setting_names(self) -> tuple[str, ...]:
        """Every harness setting of the kind: the budget settings first."""
        return (*BUDGET_SETTINGS, *self.settings)

    def has(self, feature: Feature) -> bool:
        """True if the harness has ``feature``."""
        return feature in self.features

    def takes(self, path: str) -> bool:
        """True if the kind takes the harness field ``path``."""
        return path in self.definition_fields

    def owns(self, item: HasKind) -> bool:
        """True if ``item`` is of the kind of this harness. Only the
        components of the harness itself ask this; the surface asks for a
        feature."""
        return item.kind == self.kind


# The harness fields: the definition fields that only some harnesses take.
# ``HarnessDescriptor.definition_fields`` names the ones of a harness.
HARNESS_FIELDS = frozenset(
    {
        "operator_instructions",
        # TASK-210.16: the critical notices of a machine agent.
        "machine.notify_critical",
        # TASK-210.39: the egress allowlist of a machine agent.
        "machine.egress",
        # TASK-293.16: the entries of the allowlist that end by themselves.
        "machine.egress_ends",
        # TASK-210.30: the limits of the machine of a machine agent.
        "machine.limits",
        "machine.effort_caps",
        # TASK-293.5: the tools of the model provider that a machine agent can use.
        "machine.provider_tools",
        # TASK-241.7: the remotes of the repositories of a machine agent.
        "machine.repos",
        # TASK-297.1: the skills and the settings of the template.
        "machine.template",
    }
)


# The settings that each harness has (TASK-208.4): the daily budget of all
# agents of the harness, and the default daily budget of one agent. The
# surface enforces both.
BUDGET_SETTINGS = ("daily_budget_usd", "agent_daily_budget_usd")

# The harness settings that a descriptor can name in ``settings``. The
# settings area (``settings/model.py``) holds their types and defaults.
HARNESS_SETTINGS = frozenset(
    {
        "allowed_models",
        "library_skills_default",
        # TASK-66.16: the retention of the audit rows and the chat rows.
        "record_retention",
        # TASK-210.18: the limits of the spans of machine agents.
        "trace_limits",
        # TASK-210.40: the networks that the egress proxy also refuses.
        "egress_refused_networks",
        # TASK-264.2: the image of a new machine agent.
        "default_image",
    }
)


class HasKind(Protocol):
    """An object with the kind of an agent, such as ``AgentDefinition``."""

    @property
    def kind(self) -> str: ...


class UnknownKindError(LookupError):
    """No harness has this kind."""


class DescriptorRegistry:
    """The descriptors of the harnesses of the app, by kind.

    The order of registration is the order of ``kinds``.
    """

    def __init__(self) -> None:
        self._by_kind: dict[str, HarnessDescriptor] = {}
        # The reason of each unavailable harness, from the last ``check``.
        self._unavailable: dict[str, str] = {}

    def register(self, descriptor: HarnessDescriptor) -> None:
        """Add ``descriptor``. Raise ``ValueError`` if its kind is taken."""
        if descriptor.kind in self._by_kind:
            msg = f"a harness of the kind {descriptor.kind!r} exists"
            raise ValueError(msg)
        self._by_kind[descriptor.kind] = descriptor

    def unregister(self, kind: str) -> None:
        """Remove the descriptor of ``kind``, if there is one."""
        self._by_kind.pop(kind, None)
        self._unavailable.pop(kind, None)

    def check(self, config: Any) -> None:
        """Run the prerequisite check of each harness with the app
        configuration, and keep the result. The app calls it at start."""
        self._unavailable = {}
        for descriptor in self._by_kind.values():
            if descriptor.prerequisite is None:
                continue
            try:
                reason = descriptor.prerequisite(config)
            except Exception:
                _LOG.exception(
                    "the prerequisite check of the harness %r failed", descriptor.kind
                )
                reason = CHECK_FAILED
            if reason is not None:
                self._unavailable[descriptor.kind] = reason

    def recheck(self, kind: str, config: Any) -> str | None:
        """Run the prerequisite check of ``kind`` again and return its
        reason, or ``None`` when it passes. It records nothing: the caller
        runs it in a thread and records the result with ``record``. Raise
        ``UnknownKindError``, and ``ValueError`` for a harness with no
        check."""
        descriptor = self.get(kind)
        if descriptor.prerequisite is None:
            msg = f"the harness {kind!r} has no prerequisite check"
            raise ValueError(msg)
        try:
            return descriptor.prerequisite(config)
        except Exception:
            _LOG.exception("the prerequisite check of the harness %r failed", kind)
            return CHECK_FAILED

    def record(self, kind: str, reason: str | None, *, runs: bool) -> str | None:
        """Keep the result of ``recheck`` and return the reason that the
        registry now holds. ``runs`` tells whether a runtime of ``kind`` is
        bound. A check that passes for a harness with no runtime keeps it
        unavailable with ``RESTART_NEEDED``: the router has nothing to run
        its agents on until the next start."""
        if reason is None and not runs:
            reason = RESTART_NEEDED
        if reason is None:
            self._unavailable.pop(kind, None)
        else:
            self._unavailable[kind] = reason
        return reason

    def mark_unavailable(self, kind: str, reason: str) -> None:
        """Record that the harness of ``kind`` cannot run, after the check:
        a component that fails to start its harness reports it here, until
        the next ``check``."""
        self._unavailable[kind] = reason

    def unavailable_reason(self, kind: str) -> str | None:
        """Why this install cannot run the harness of ``kind``, or ``None``
        when it can. A harness is available until a check says no."""
        return self._unavailable.get(kind)

    def get(self, kind: str) -> HarnessDescriptor:
        """The descriptor of ``kind``. Raise ``UnknownKindError``."""
        found = self._by_kind.get(kind)
        if found is None:
            msg = f"no harness has the kind {kind!r}"
            raise UnknownKindError(msg)
        return found

    def kinds(self) -> tuple[str, ...]:
        """The registered kinds."""
        return tuple(self._by_kind)

    def __contains__(self, kind: object) -> bool:
        return kind in self._by_kind

    def __iter__(self) -> Iterator[HarnessDescriptor]:
        return iter(tuple(self._by_kind.values()))

    def of(self, item: HasKind) -> HarnessDescriptor:
        """The descriptor of the kind of ``item``."""
        return self.get(item.kind)

    def has(self, item: HasKind, feature: Feature) -> bool:
        """True if the harness of ``item`` has ``feature``. An unknown kind
        has no feature."""
        found = self._by_kind.get(item.kind)
        return found is not None and feature in found.features

    def takes(self, item: HasKind, path: str) -> bool:
        """True if the harness of ``item`` takes the harness field
        ``path``. An unknown kind takes no harness field."""
        found = self._by_kind.get(item.kind)
        return found is not None and found.takes(path)

    def default_kind(self) -> str | None:
        """The kind of the default harness: the harness with the lowest
        ``new_agent_order``. A tie goes to the first registered. The UI falls
        back to the next available harness in the same order when this one
        is unavailable."""
        if not self._by_kind:
            return None
        return min(self._by_kind.values(), key=lambda d: d.new_agent_order).kind


# The descriptor registry of the app. The built-in harnesses register in
# ``hagent_app.harness.kinds``.
DESCRIPTORS = DescriptorRegistry()


def has(item: HasKind, feature: Feature) -> bool:
    """True if the harness of ``item`` has ``feature``."""
    return DESCRIPTORS.has(item, feature)


def takes(item: HasKind, path: str) -> bool:
    """True if the harness of ``item`` takes the harness field ``path``."""
    return DESCRIPTORS.takes(item, path)
