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

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Feature(StrEnum):
    """One feature that a harness can have. The surface asks for a feature,
    not for a kind. Each name says what the surface may do for an agent of a
    harness with the feature."""

    # The surface makes no agent of the harness while the setting
    # ``code_agents`` is off.
    OPT_IN = "opt_in"
    # The agent has a git repository in the app (``repos/``) and the
    # repository tools.
    REPOSITORY = "repository"
    # The agent code runs on a worker in a built Python environment
    # (``envs/``).
    WORKER = "worker"
    # The agent has one persistent conversation: a chat message goes into
    # it, a trigger can wake it, and a held chat message survives an app
    # restart. The conversation tools, the per-message model choice and the
    # conversation turn durations follow from it.
    CONVERSATION = "conversation"
    # The agent code calls the ``llm.*`` tools through the client library.
    CLIENT_LIBRARY = "client_library"
    # The agent declares its outputs, inputs and triggers in its own files,
    # not through the store tools.
    DECLARATIONS = "declarations"
    # The agent can pin facts (``pins/``).
    PINS = "pins"
    # A new agent gets a private knowledge store.
    PRIVATE_STORE = "private_store"
    # The agent can be a sub-agent (task-51.5).
    SUB_AGENT = "sub_agent"
    # The agent has an analysis workspace with output files.
    ANALYSIS_WORKSPACE = "analysis_workspace"
    # The definition takes ``operator_instructions``.
    OPERATOR_INSTRUCTIONS = "operator_instructions"
    # The definition takes the mode ``shadow``.
    SHADOW_MODE = "shadow_mode"
    # The definition takes the concurrency mode ``parallel``.
    PARALLEL = "parallel"
    # The definition takes ``library_skills``.
    LIBRARY_SKILLS = "library_skills"
    # The definition sets a model for each job (``models.jobs``), not one
    # summary model (``models.summary``).
    JOB_MODELS = "job_models"


@dataclass(frozen=True, slots=True)
class HarnessDescriptor:
    """The static data of one harness.

    ``kind`` is the value of the field ``kind`` of an agent definition.
    ``title`` is a short name for people. ``features`` holds the features
    of the kind.
    """

    kind: str
    title: str
    features: frozenset[Feature] = frozenset()

    def has(self, feature: Feature) -> bool:
        """True if the harness has ``feature``."""
        return feature in self.features

    def owns(self, item: HasKind) -> bool:
        """True if ``item`` is of the kind of this harness. Only the
        components of the harness itself ask this; the surface asks for a
        feature."""
        return item.kind == self.kind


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

    def register(self, descriptor: HarnessDescriptor) -> None:
        """Add ``descriptor``. Raise ``ValueError`` if its kind is taken."""
        if descriptor.kind in self._by_kind:
            msg = f"a harness of the kind {descriptor.kind!r} exists"
            raise ValueError(msg)
        self._by_kind[descriptor.kind] = descriptor

    def unregister(self, kind: str) -> None:
        """Remove the descriptor of ``kind``, if there is one."""
        self._by_kind.pop(kind, None)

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


# The descriptor registry of the app. The built-in harnesses register in
# ``hagent_app.harness.kinds``.
DESCRIPTORS = DescriptorRegistry()


def has(item: HasKind, feature: Feature) -> bool:
    """True if the harness of ``item`` has ``feature``."""
    return DESCRIPTORS.has(item, feature)
