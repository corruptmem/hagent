"""Records and errors of the agents area."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.pipeline import EMPTY_PIPELINE, PipelineConfig
from hagent_app.agents.runtime import AgentRuntime

type Change = Literal["create", "edit", "copy", "restore"]
type StoreChoice = Literal["keep", "delete"]


@dataclass(frozen=True, slots=True)
class StoreRef:
    """A short reference to a knowledge store."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class Agent:
    """An agent and its current definition version.

    ``version`` is the number of the current definition version. A consumer
    that runs an invocation keeps this snapshot for the whole invocation, so
    that a change takes effect only between invocations (design section 9.6).
    Exception (TASK-203): a narrower definition of a code agent takes
    effect at the next tool call. A wider one takes effect at the next
    invocation (``code/calls.py``, ``call_agent``).

    ``definition`` is the user-owned core. ``pipeline`` is the current
    version of the agent-owned pipeline, and ``pipeline_version`` its number
    (0: the agent has no pipeline version yet). ``parent_agent_id`` names
    the parent of a sub-agent (task-51.5), or is ``None``.

    ``code_commit_at`` and ``code_commit_sha`` give the time and the SHA of
    the last commit by a code agent to its repository (TASK-85), or are
    ``None``. Commits of the app and of the operator do not set them.

    ``runtime`` holds the runtime settings that the agent set in its last
    valid ``agent.toml`` (TASK-82.2), or is ``None`` for an agent with no
    declarations. Read the moved settings (the chat model, the cache
    lifetime, the concurrency, the on-failure result, the scheduling limits
    and the tool-result threshold) from ``effective``, not from
    ``definition``.
    """

    id: str
    name: str
    enabled: bool
    version: int
    definition: AgentDefinition
    private_store: StoreRef | None
    created_at: str
    updated_at: str
    pipeline_version: int = 0
    pipeline: PipelineConfig = EMPTY_PIPELINE
    parent_agent_id: str | None = None
    code_commit_at: str | None = None
    code_commit_sha: str | None = None
    runtime: AgentRuntime | None = None

    @property
    def effective(self) -> AgentDefinition:
        """The definition with the runtime settings of the agent in place
        (TASK-82.2). Without them, the definition."""
        if self.runtime is None:
            return self.definition
        return self.runtime.apply(self.definition)

    @property
    def changed_at(self) -> str:
        """The later of ``updated_at`` and ``code_commit_at``."""
        if self.code_commit_at is None:
            return self.updated_at
        return max(
            self.updated_at,
            self.code_commit_at,
            key=datetime.fromisoformat,
        )


@dataclass(frozen=True, slots=True)
class AgentVersion:
    """One definition version. A version never changes."""

    agent_id: str
    version: int
    definition: AgentDefinition
    change: Change
    source_agent_id: str | None
    source_version: int | None
    created_at: str
    # Why the version exists (TASK-210.17): the note and the ID of the
    # approved harness request, or ``None``.
    note: str | None = None
    request_id: str | None = None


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


class StoreChoiceRequiredError(AgentError):
    """A delete must say whether to keep or delete the private store."""

    code = "private_store_choice_required"


class StoreInUseError(AgentError):
    """Other agents attach the private store, so it cannot be deleted."""

    code = "private_store_in_use"


@dataclass(frozen=True, slots=True)
class ResetKeep:
    """What a reset to the new-agent defaults keeps.

    ``name``: the agent name. ``knowledge``: the shared knowledge
    attachments and the settings of the private store attachment. The
    private store always stays attached. A reset to a built-in definition
    ignores these choices.
    """

    name: bool = True
    knowledge: bool = True


@dataclass(frozen=True, slots=True)
class FieldChange:
    """One changed field between two definition versions."""

    path: str
    old: Any = field(default=None)
    new: Any = field(default=None)
