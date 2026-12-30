"""Records and errors of the agents area."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from hagent_app.agents.definition import AgentDefinition

type Change = Literal["create", "edit", "copy", "restore"]


@dataclass(frozen=True, slots=True)
class Agent:
    """An agent and its current definition version.

    ``version`` is the number of the current definition version. A consumer
    that runs an invocation keeps this snapshot for the whole invocation, so
    that a change takes effect only between invocations (design section 9.6).
    ``definition`` is the user-owned core. ``parent_agent_id`` names the
    parent of a sub-agent (task-51.5), or is ``None``.
    """

    id: str
    name: str
    enabled: bool
    version: int
    definition: AgentDefinition
    created_at: str
    updated_at: str
    parent_agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class StoredAgent:
    """The row of a live agent. ``text`` is its current definition as it is in
    the database: it can be one that does not load."""

    id: str
    name: str
    enabled: bool
    kind: str
    version: int
    text: str
    created_at: str
    updated_at: str
    parent_agent_id: str | None


@dataclass(frozen=True, slots=True)
class UnsupportedAgent:
    """A live agent that the app cannot run, so it does not load it.

    ``reason`` is ``kind`` (no harness takes the kind) or ``definition`` (the
    current definition is not valid for this release). ``problem`` says it in
    words. ``restore_version`` is the newest version that loads, or ``None``.
    """

    id: str
    name: str
    kind: str
    version: int
    reason: Literal["kind", "definition"]
    problem: str
    restore_version: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionRecord:
    """The record of one definition version, without the definition. ``loads``
    is false when the stored definition is not valid for this release."""

    agent_id: str
    version: int
    change: Change
    source_agent_id: str | None
    source_version: int | None
    created_at: str
    # Why the version exists (TASK-210.17): the note and the ID of the
    # approved harness request, or ``None``.
    note: str | None = None
    request_id: str | None = None
    # The person of the session who saved the version (TASK-267.2).
    user_id: str | None = None
    user_name: str | None = None
    loads: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentVersion(VersionRecord):
    """One definition version. A version never changes."""

    definition: AgentDefinition


@dataclass(frozen=True, slots=True)
class Amendment:
    """A definition to save, with the note of its version
    (``AgentService.amend``)."""

    definition: AgentDefinition
    note: str | None = None
    request_id: str | None = None


class AgentError(Exception):
    """An error of the agents area. ``code`` is a stable identifier."""

    code = "agent_error"

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class AgentNotFoundError(AgentError):
    """The agent does not exist, or the user deleted it."""

    code = "agent_not_found"


class VersionNotFoundError(AgentError):
    """The definition version does not exist."""

    code = "version_not_found"


class NameConflictError(AgentError):
    """Another live agent has the same name."""

    code = "name_conflict"


class SubAgentLimitError(AgentError):
    """A parent has the most sub-agents, or its tree the most agents."""

    code = "sub_agent_limit"


class VersionConflictError(AgentError):
    """The base version of an edit is not the current version."""

    code = "version_conflict"


class DefinitionInvalidError(AgentError):
    """The definition is not valid. ``details`` lists the errors."""

    code = "definition_invalid"


@dataclass(frozen=True, slots=True)
class ResetKeep:
    """What a reset to the new-agent defaults keeps.

    ``name``: the agent name.
    """

    name: bool = True


@dataclass(frozen=True, slots=True)
class FieldChange:
    """One changed field between two definition versions."""

    path: str
    old: Any = field(default=None)
    new: Any = field(default=None)
