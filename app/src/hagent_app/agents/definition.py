"""The agent definition: the fields of design section 7.1, with validation.

An agent definition is the **core** of an agent: the configuration that the
user owns and the agent cannot change (ADR 2026-11-22). The agent owns its
pipeline of handlers apart from it (``agents/pipeline.py``). Each change
creates a new version (``agents/store.py``). The models are frozen, and every
collection is a tuple, so that a reader cannot change a definition in place.

Validation checks formats and the rules between fields. It does not check
that HA entities exist, because HA can be down and entities come and go.
The service layer checks the knowledge-store IDs against the database.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import re
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    StringConstraints,
    ValidationError,
    WithJsonSchema,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from hagent_app.agents.prompts import MAX_PROMPT_CHARS
from hagent_app.common.egress_hosts import MAX_ENTRIES, HostError, parse_entry
from hagent_app.harness.descriptor import DESCRIPTORS, RUNTIME_FIELDS, Feature
from hagent_app.harness.kinds import LEGACY_KIND, MACHINE
from hagent_app.providers.cache import CacheLifetime
from hagent_app.providers.reasoning import ReasoningEffort

_LOG = logging.getLogger(__name__)

# Patterns. HA object IDs use lower-case letters, digits and underscores.
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_SLUG = re.compile(r"^[a-z0-9_]+$")
_SERVICE = re.compile(r"^(?P<domain>[a-z0-9_]+)\.(?P<service>[a-z0-9_]+|\*)$")
_REGISTRY_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_STORE_ID = re.compile(r"^[a-f0-9]{32}$")
_CRON_FIELD = re.compile(r"^[0-9*/,-]+$")
_SKILL_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_AGENT_ID = re.compile(r"^[a-f0-9]{32}$")

TOOL_GROUPS = (
    "self",
    "knowledge",
    "memory",
    "ha",
    "manage",
    "workspace",
    "sandbox",
    "skill",
    "peer",
    "radio",
)

# Services that run other actions. A ``read`` or ``control`` scope permits
# one only when it names the service (design section 8). A wildcard such as
# ``script.*`` does not permit them.
INDIRECT_DOMAINS = frozenset(
    {
        "script",
        "automation",
        "scene",
        "homeassistant",
        "shell_command",
        "rest_command",
        "python_script",
        "pyscript",
        "hassio",
        "notify",
        # Services that select other things through their data (domains,
        # globs, broadcast flags, node IDs, topics) or that change the
        # system. A backstop to the declared-field check in the scope check.
        "recorder",
        "zwave_js",
        "zha",
        "matter",
        "knx",
        "mqtt",
        "group",
        "logger",
        "system_log",
        "backup",
        "hagent",
    }
)
# The response-only services that only read data. The read path permits
# these. A definition adds others by name in ``tools.ha.services``
# (``tools/scope.py``).
READ_ALLOWLIST = frozenset(
    {
        "weather.get_forecasts",
        "calendar.get_events",
        "todo.get_items",
        "schedule.get_schedule",
    }
)

MAX_LIST = 500


def _match(pattern: re.Pattern[str], what: str) -> Any:
    def check(value: str) -> str:
        if not pattern.fullmatch(value):
            msg = f"not a valid {what}: {value!r}"
            raise ValueError(msg)
        return value

    return AfterValidator(check)


def _no_duplicates[T](values: tuple[T, ...]) -> tuple[T, ...]:
    if len(set(values)) != len(values):
        msg = "the list contains duplicates"
        raise ValueError(msg)
    return values


def _cron(value: str) -> str:
    parts = value.split()
    if len(parts) != 5 or not all(_CRON_FIELD.fullmatch(p) for p in parts):  # noqa: PLR2004
        msg = f"not a 5-field cron expression: {value!r}"
        raise ValueError(msg)
    return value


def _not_blank(value: str) -> str:
    if not value.strip():
        msg = "the text is blank; use null to clear it"
        raise ValueError(msg)
    return value


EntityId = Annotated[str, _match(_ENTITY_ID, "entity ID")]
Slug = Annotated[str, _match(_SLUG, "identifier")]
RegistryId = Annotated[str, _match(_REGISTRY_ID, "registry ID")]
ServiceName = Annotated[str, _match(_SERVICE, "service name (domain.service)")]
StoreId = Annotated[str, _match(_STORE_ID, "knowledge store ID")]
AgentId = Annotated[str, _match(_AGENT_ID, "agent ID")]
Cron = Annotated[str, AfterValidator(_cron)]
ModelName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


EntityList = Annotated[
    tuple[EntityId, ...], Field(max_length=MAX_LIST), AfterValidator(_no_duplicates)
]
RegistryList = Annotated[
    tuple[RegistryId, ...], Field(max_length=MAX_LIST), AfterValidator(_no_duplicates)
]
SlugList = Annotated[
    tuple[Slug, ...], Field(max_length=MAX_LIST), AfterValidator(_no_duplicates)
]
ServiceList = Annotated[
    tuple[ServiceName, ...], Field(max_length=MAX_LIST), AfterValidator(_no_duplicates)
]
MAX_PEERS = 50
AgentIdList = Annotated[
    tuple[AgentId, ...], Field(max_length=MAX_PEERS), AfterValidator(_no_duplicates)
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


_REMOVED_MODELS_NOTED: list[bool] = []


def _note_removed_models() -> None:
    """Log once per process that a definition held ``guardrails.models``."""
    if not _REMOVED_MODELS_NOTED:
        _REMOVED_MODELS_NOTED.append(True)
        _LOG.info(
            "a definition holds guardrails.models; TASK-157 removed the model "
            "allowlist, so the field is ignored"
        )


# ---------------------------------------------------------------- models


class DecisionModelRef(_Model):
    """A decision model and its provider (design section 10.3).

    It takes no reasoning effort: the decision endpoints have no such
    parameter.
    """

    provider: Literal["openai", "openrouter"]
    model: ModelName


class ModelRef(_Model):
    """A chat model and its provider (design section 16).

    The chat providers include ``anthropic``, the direct Anthropic API
    (TASK-195). It has no decision endpoint, so ``DecisionModelRef`` does
    not take it.

    ``reasoning_effort`` is the reasoning effort of the calls to the model
    (``providers/reasoning.py``). ``None`` sends nothing, so the provider
    default applies.
    """

    provider: Literal["openai", "openrouter", "anthropic"]
    model: ModelName
    reasoning_effort: ReasoningEffort | None = None


# The jobs of a code agent that make model calls of their own (TASK-143),
# in the order of ``ModelJobs``. Each one is a field of ``models.jobs``.
JOB_NAMES = (
    "chat_compaction",
    "advisor",
    "trajectory_judge",
    "smart_search",
    "file_understanding",
    "goal_verify",
)
type ModelJob = Literal[
    "chat_compaction",
    "advisor",
    "trajectory_judge",
    "smart_search",
    "file_understanding",
    "goal_verify",
]


# TASK-174: the removed job. Old definitions and old ``job_models`` settings
# can still name it; the models drop it on load.
REMOVED_JOB = "compaction"


# TASK-168: the keys of the installation setting ``job_models``: each job,
# and ``sub_agent``, the default model of a sub-agent of ``delegate_task``
# (and of a workflow helper) when the agent names no model. A definition
# has no ``sub_agent`` job: the agent chooses a model at each delegation.
SUB_AGENT_JOB: Literal["sub_agent"] = "sub_agent"
type DefaultJob = ModelJob | Literal["sub_agent"]


class ModelJobs(_Model):
    """The model of each job of a code agent (TASK-143).

    A **job** is a part of a code turn that sends model calls of its own.
    Each field is optional. ``None`` uses the installation default of the
    job (the setting ``job_models``, TASK-168), else the chat model
    (``models.chat``) with its reasoning effort. Read a job model with
    ``Models.job``.

    - ``chat_compaction``: the epoch summary of a manual compaction
      (``POST /api/agents/{id}/chat/compact``).
    - ``advisor``: the harness ``Advisor``.
    - ``trajectory_judge``: the harness ``TrajectoryJudge``.
    - ``smart_search``: the harness ``SmartSearch``.
    - ``file_understanding``: Pydantic AI ``FileUnderstanding``.
    - ``goal_verify``: the goal verifier (design-code-first 11.2).

    TASK-174 removed the job ``compaction``: since TASK-167 the turn
    compaction is a reset with no model call, or the provider compaction
    with the chat model. The validator drops the key from old data (an old
    client, an old definition version or an old agent.toml).
    """

    chat_compaction: ModelRef | None = None
    advisor: ModelRef | None = None
    trajectory_judge: ModelRef | None = None
    smart_search: ModelRef | None = None
    file_understanding: ModelRef | None = None
    goal_verify: ModelRef | None = None

    @model_validator(mode="before")
    @classmethod
    def _drop_compaction(cls, data: Any) -> Any:
        """Drop the removed job ``compaction`` (TASK-174) from old data."""
        if isinstance(data, Mapping) and REMOVED_JOB in data:
            return {k: v for k, v in data.items() if k != REMOVED_JOB}
        return data

    def items(self) -> list[tuple[ModelJob, ModelRef]]:
        """Each job that has a model, with the model, in field order."""
        out: list[tuple[ModelJob, ModelRef]] = []
        for name in JOB_NAMES:
            ref = getattr(self, name)
            if ref is not None:
                out.append((name, ref))  # type: ignore[arg-type]
        return out


class Models(_Model):
    """The fallback model, the summary model and the job models.

    ``chat`` is the **fallback model**: the model of each agent turn (design
    section 9.5). The fallback is the part of the core that receives every
    invocation that no handler of the pipeline answers.

    ``summary`` is the low-cost model for compaction summaries of a
    pipeline agent. If it is not set, the runtime uses ``chat`` with its
    reasoning effort. Read it with ``summary_model``. A code agent has no
    summary model (TASK-143): it sets a model for each job in ``jobs``
    instead. A job with no model uses the installation default of the job
    (TASK-168), else ``chat``. Read it with ``job``.

    ``cache_lifetime`` is the prompt cache lifetime of the chat model
    (design section 16). ``None`` uses the default of the settings, else the
    provider default. The summary model uses it where it supports it. The
    agents service checks it against the lifetime table at save, because
    the table can change.

    ``refusal_fallback`` is the **refusal fallback model** of a code agent
    (TASK-90): the model that gets a request of a conversation turn that the
    chat model refuses, after the automatic recovery (``code/refusal.py``).
    ``None`` uses the installation setting ``refusal_fallback_model``.
    ``"off"`` turns it off for the agent. It is not the fallback model of
    the pipeline (``chat``).

    Other models (for example the decision model of rule handlers) are not
    here. The pipeline chooses them (``agents/pipeline.py``). Each model
    call can use each model that the app knows and that the installation
    setting ``allowed_models`` allows (TASK-157).
    """

    chat: ModelRef
    summary: ModelRef | None = None
    cache_lifetime: CacheLifetime | None = None
    refusal_fallback: ModelRef | Literal["off"] | None = None
    jobs: ModelJobs = ModelJobs()

    @property
    def summary_model(self) -> ModelRef:
        """The model for compaction summaries of a pipeline agent."""
        return self.summary or self.chat

    def job(self, name: ModelJob, default: ModelRef | None = None) -> ModelRef:
        """The model of the job ``name`` of a code agent: the job model of
        the definition (TASK-143), else ``default`` (the installation default
        of the job, TASK-168), else the chat model."""
        ref: ModelRef | None = getattr(self.jobs, name)
        if ref is not None:
            return ref
        return default if default is not None else self.chat


class Inputs(_Model):
    """Entities and devices whose current values go into every invocation."""

    entities: EntityList = ()
    devices: RegistryList = ()


class ResultType(_Model):
    """The result type: ``none``, ``text``, or ``structured`` with a schema."""

    type: Literal["none", "text", "structured"] = "text"
    schema_: dict[str, JsonValue] | None = Field(default=None, alias="schema")

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, populate_by_name=True
    )

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.type == "structured":
            if self.schema_ is None:
                msg = "a structured result needs a JSON schema"
                raise ValueError(msg)
            if self.schema_.get("type") != "object":
                msg = 'the result schema must have "type": "object"'
                raise ValueError(msg)
        elif self.schema_ is not None:
            msg = f"a {self.type!r} result takes no schema"
            raise ValueError(msg)
        return self


# The most entities in one scope. A converted old definition adds its
# outputs to the control entities, so the limit is twice ``MAX_LIST``.
MAX_SCOPE_ENTITIES = 2 * MAX_LIST
ScopeEntityList = Annotated[
    tuple[EntityId, ...],
    Field(max_length=MAX_SCOPE_ENTITIES),
    AfterValidator(_no_duplicates),
]


class HAScope(_Model):
    """The targets of a ``read`` or ``control`` scope (design section 8)."""

    all: bool = False
    entities: ScopeEntityList = ()
    devices: RegistryList = ()
    areas: RegistryList = ()
    floors: RegistryList = ()
    labels: RegistryList = ()
    domains: SlugList = ()

    @property
    def empty(self) -> bool:
        """True if the scope permits nothing."""
        return not (
            self.all
            or self.entities
            or self.devices
            or self.areas
            or self.floors
            or self.labels
            or self.domains
        )

    @model_validator(mode="after")
    def _check(self) -> Self:
        lists = (
            self.entities,
            self.devices,
            self.areas,
            self.floors,
            self.labels,
            self.domains,
        )
        if self.all and any(lists):
            msg = "a scope with all=true takes no lists"
            raise ValueError(msg)
        return self


class HAServices(_Model):
    """The services that the agent can call (design section 8).

    ``any`` permits each service that is not indirect. ``allow`` names
    services: ``domain.service`` or ``domain.*``. An indirect service needs
    its exact name in ``allow``; ``any`` and a wildcard never permit one.
    An exact name also permits a call with no target entity, a call on
    entities of another domain, and a response-only service on the read
    path beyond ``READ_ALLOWLIST`` (``tools/scope.py``).
    """

    any_: bool = Field(default=False, alias="any")
    allow: ServiceList = ()

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, populate_by_name=True
    )

    @property
    def empty(self) -> bool:
        """True if the services permit nothing."""
        return not (self.any_ or self.allow)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name in self.allow:
            match = _SERVICE.fullmatch(name)
            assert match is not None  # noqa: S101 - checked by ServiceName
            if match["domain"] in INDIRECT_DOMAINS and match["service"] == "*":
                msg = (
                    f"{name!r}: name each {match['domain']} service; "
                    "a wildcard does not permit indirect services"
                )
                raise ValueError(msg)
        return self


class HATools(_Model):
    """The ``ha`` tool group (design section 8, TASK-248).

    - ``read``: the targets that the agent can read.
    - ``control``: the targets that the agent can control. Control implies
      read.
    - ``services``: the services that a call can name.
    - ``admin``: blanket access to HA with no scope check. It takes no
      scope and no services.

    Old data (``level``, ``scope``, a services list, and the top-level
    ``outputs`` of the definition) converts on load
    (``convert_legacy_ha``).
    """

    read: HAScope = HAScope()
    control: HAScope = HAScope()
    services: HAServices = HAServices()
    admin: bool = False

    @property
    def enabled(self) -> bool:
        """True if the agent has HA access."""
        return self.admin or not (self.read.empty and self.control.empty)

    @property
    def access_level(self) -> Literal["none", "read", "control", "admin"]:
        """The highest access, for the audit log and summaries: ``admin``,
        ``control`` with a control scope, ``read`` with a read scope only,
        else ``none``."""
        if self.admin:
            return "admin"
        if not self.control.empty:
            return "control"
        return "none" if self.read.empty else "read"

    @property
    def targets(self) -> HAScope:
        """The listed targets of the read and the control scope together,
        with no ``all`` (for the text of a read denial)."""
        read, control = self.read, self.control

        def both(one: tuple[str, ...], two: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(dict.fromkeys((*one, *two)))

        # No validation: the two lists together can pass the length limit.
        return HAScope.model_construct(
            entities=both(read.entities, control.entities),
            devices=both(read.devices, control.devices),
            areas=both(read.areas, control.areas),
            floors=both(read.floors, control.floors),
            labels=both(read.labels, control.labels),
            domains=both(read.domains, control.domains),
        )

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.admin:
            if not (self.read.empty and self.control.empty and self.services.empty):
                msg = "admin takes no read scope, no control scope and no services"
                raise ValueError(msg)
            return self
        if self.read.empty and self.control.empty and not self.services.empty:
            msg = "the services need a read or control scope"
            raise ValueError(msg)
        return self


_LEGACY_HA_KEYS = frozenset({"level", "scope"})
_NEW_HA_KEYS = frozenset({"read", "control", "admin"})


def _with_entities(scope: dict[str, Any], entities: Iterable[str]) -> dict[str, Any]:
    """``scope`` with ``entities`` added, unless the scope sets ``all``."""
    if scope.get("all") is True:
        return scope
    found: list[str] = list(scope.get("entities") or ())
    found += [e for e in entities if e not in found]
    return {**scope, "entities": tuple(found)} if found else scope


def _is_set(value: Any) -> bool:
    return value not in (False, None, [], ())


def _old_ha_fields(
    old: dict[str, Any],
) -> tuple[str, Mapping[str, Any], tuple[Any, ...]]:
    """Take the old level, scope and services list out of ``old``, with
    the rules of the old model."""
    level = old.pop("level", "none")
    scope = old.pop("scope", None) or {}
    services = old.pop("services", None) or ()
    if not isinstance(level, str) or level not in {"none", "read", "control", "admin"}:
        msg = f"unknown HA level {level!r}"
        raise ValueError(msg)
    if not isinstance(scope, Mapping) or not isinstance(services, (list, tuple)):
        msg = "tools.ha.scope must be an object and tools.ha.services a list"
        raise ValueError(msg)  # noqa: TRY004 - a validation error
    has_scope = any(_is_set(v) for v in scope.values())
    if level in {"none", "admin"} and (has_scope or services):
        msg = f"level {level!r} takes no scope and no services"
        raise ValueError(msg)
    if level in {"read", "control"} and not has_scope:
        msg = "the scope must set all=true or list at least one target"
        raise ValueError(msg)
    for name in services:
        if level == "read" and isinstance(name, str) and name.endswith(".*"):
            msg = f"{name!r}: at level 'read', name each service exactly"
            raise ValueError(msg)
    return level, scope, tuple(services)


def convert_legacy_ha(data: Any) -> Any:
    """Convert old definition data to the HA model of TASK-248.

    This is a pure function on JSON data. Data in the new form passes
    unchanged. Old data has ``tools.ha.level``, ``tools.ha.scope``, a
    ``tools.ha.services`` list, or the top-level ``outputs``. The rules
    keep each scope decision of the old check, with the exceptions that
    docs/design.md section 8 lists:

    - ``none``: no scope. ``read`` + scope S: ``read`` S. ``control`` +
      scope S: ``control`` S. ``admin``: ``admin`` true.
    - An output of a direct domain goes into ``control.entities``. An
      output of an indirect domain never permitted a call: at ``read`` and
      ``control`` it goes into ``read.entities``; at ``none`` it goes.
    - At ``control``, an empty services list becomes ``any`` true, and a
      list becomes ``allow`` with ``any`` false.
    - At ``read``, the list only named response-only services. It becomes
      ``allow`` with ``any`` true, because the read path permitted the
      built-in data-only services with or without a list. With direct
      outputs the list goes: an exact name in ``allow`` also permits a
      call with no target, which the old outputs never permitted.
    - At ``none`` with direct outputs: ``any`` true.

    An empty top-level ``outputs`` list adds no access. The conversion
    drops it, also next to a ``tools.ha`` in the new form.

    Raise ``ValueError`` for data that mixes the old and the new form.
    """
    if not isinstance(data, Mapping):
        return data
    tools = data.get("tools")
    tools = tools if isinstance(tools, Mapping) else None
    ha = tools.get("ha") if tools is not None else None
    ha = ha if isinstance(ha, Mapping) else None
    legacy_ha = ha is not None and (
        bool(_LEGACY_HA_KEYS & set(ha)) or isinstance(ha.get("services"), (list, tuple))
    )
    if not legacy_ha and "outputs" not in data:
        return data
    if not legacy_ha and data["outputs"] in ([], ()):
        # An empty outputs list adds no access: drop it, also next to a
        # tools.ha in the new form.
        return {k: v for k, v in data.items() if k != "outputs"}
    if ha is not None and _NEW_HA_KEYS & set(ha):
        msg = (
            "tools.ha in the new form (read, control, admin) takes no old "
            "field: level, scope, a services list or the top-level outputs. "
            "Put the outputs into tools.ha.control.entities"
        )
        raise ValueError(msg)
    out = dict(data)
    outputs = out.pop("outputs", None) or ()
    if not isinstance(outputs, (list, tuple)) or not all(
        isinstance(e, str) for e in outputs
    ):
        msg = "outputs must be a list of entity IDs"
        raise ValueError(msg)
    old = dict(ha or {})
    level, scope, services = _old_ha_fields(old)
    direct = [e for e in outputs if e.split(".", 1)[0] not in INDIRECT_DOMAINS]
    indirect = [e for e in outputs if e.split(".", 1)[0] in INDIRECT_DOMAINS]
    new: dict[str, Any] = old
    if level == "admin":
        new["admin"] = True
    elif level == "read":
        new["read"] = _with_entities(dict(scope), indirect)
        new["services"] = {"any": True, "allow": () if direct else tuple(services)}
    elif level == "control":
        new["control"] = dict(scope)
        if indirect:
            new["read"] = _with_entities({}, indirect)
        new["services"] = (
            {"any": False, "allow": tuple(services)} if services else {"any": True}
        )
    if level != "admin" and direct:
        new["control"] = _with_entities(dict(new.get("control") or {}), direct)
        new.setdefault("services", {"any": True})
    return {**out, "tools": {**(tools or {}), "ha": new}}


class Tools(_Model):
    """The tool groups that the agent can use (design section 8).

    ``manage`` reads the management data of the whole installation: every
    agent, the settings and the HA catalogue. It is off by default.

    ``workspace`` turns on the workspace tools and the ``output_file``
    argument of the data tools (design section 13.5). It is off by default.

    ``sandbox`` turns on ``sandbox.run``: bash and Python code in an
    isolated sandbox on the workspace files (design section 19.1). It
    needs ``workspace``. It is off by default.

    ``skill`` turns on ``skill.list``, ``skill.load`` and ``skill.write``
    (design section 13.7). It is off by default. The fallback skills of
    the definition (``AgentDefinition.skills``) load without it.

    ``peer`` turns on ``peer.list`` and ``peer.send``: messages to the
    peer agents of ``AgentDefinition.peers`` (task-55). It is off by
    default. An agent receives messages without it.

    ``radio`` turns on the reads of the radio store (TASK-254.3): the
    scanners, the devices and the RSSI history of the Bluetooth tap, and
    the event triggers on the derived radio events. It is off by default.
    It has no narrower form: the operator decided on 2026-12-18 that the
    radio data has no privacy limit.
    """

    self_: bool = Field(default=False, alias="self")
    knowledge: bool = True
    memory: bool = True
    ha: HATools = HATools()
    manage: bool = False
    workspace: bool = False
    sandbox: bool = False
    skill: bool = False
    peer: bool = False
    radio: bool = False

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, populate_by_name=True
    )

    @model_validator(mode="after")
    def _check_sandbox(self) -> Self:
        if self.sandbox and not self.workspace:
            msg = (
                "the sandbox tool group needs the workspace tool group: the "
                "workspace is the only folder that sandbox code can write"
            )
            raise ValueError(msg)
        return self

    def enabled(self, group: str) -> bool:
        """True if the tool group is on."""
        if group == "self":
            return self.self_
        if group == "ha":
            return self.ha.enabled
        return bool(getattr(self, group))


SkillName = Annotated[str, Field(max_length=64), _match(_SKILL_NAME, "skill name")]
MAX_SKILL_REFS = 20
# The most library skills that one code agent selects (TASK-115).
MAX_LIBRARY_SKILLS = 50


class SkillRef(_Model):
    """A skill that the definition loads into each turn (design section 13.7).

    ``name`` names a skill that the agent can see: a shared skill, a skill
    of a parent agent or a skill of the agent. ``version`` pins one
    version. ``None`` loads the current version. ``enabled`` false keeps
    the skill in the list, but the agent does not get it (TASK-210.29).
    """

    name: SkillName
    version: int | None = Field(default=None, ge=1)
    enabled: bool = True

    @model_serializer(mode="wrap")
    def _leave_out_enabled(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out ``enabled`` when it is true: the data of a definition
        from before the field stays the same."""
        data = handler(self)
        if isinstance(data, dict) and self.enabled:
            data.pop("enabled", None)
        return data


class KnowledgeAttachment(_Model):
    """One attached knowledge store (design section 13.4)."""

    store_id: StoreId
    access: Literal["read", "read_write"] = "read"
    inject_main: bool = False


class Retrieval(_Model):
    """Automatic recall (design section 13.3)."""

    mode: Literal["off", "assist", "all"] = "off"
    result_count: int = Field(default=5, ge=1, le=50)
    token_limit: int = Field(default=1000, ge=100, le=20000)


class WorkspaceConfig(_Model):
    """The analysis workspace of the agent (design section 13.5).

    ``quota_mb`` is the most data in MiB that the workspace can hold.
    ``None`` uses the ``workspace_quota_mb`` setting.

    ``eviction`` (task-50): ``lru`` removes the least recently used files
    before a write that would pass the quota or the entry limit. Pinned
    files and files under ``keep/`` stay. ``off`` refuses such a write.
    """

    quota_mb: int | None = Field(default=None, ge=1, le=100_000)
    eviction: Literal["lru", "off"] = "lru"


class ToolResults(_Model):
    """Large tool results (design section 13.6).

    ``summaries`` turns automatic summaries on. A tool result larger than
    the threshold then goes in full to a file in the agent's workspace, and
    the model receives a summary with the file path. Off: the model
    receives each result in full, up to the hard limit of the app options.
    ``threshold_chars`` is the threshold in characters. ``None`` uses the
    ``tool_result_threshold_chars`` setting. The hard limit caps it.
    ``retention_days``: the runtime deletes result files of turns older than
    this. ``None`` uses the ``tool_result_retention_days`` setting.
    ``collapse`` turns on the early collapse of tool results inside a turn
    (``pipeline/turns/collapse.py``). Each tool result goes in full to the next
    model request. When it is no longer one of the ``keep_full`` newest
    results, later requests carry a fixed compact form instead. Off: each
    request carries every earlier result as the model first received it.
    The runtime skips the collapse for a chat model whose prompt cache form
    is not verified with it (``providers/breakpoints.py``,
    ``collapse_unverified``). ``collapse_unverified_providers`` forces the
    collapse there too, for a live check.
    """

    summaries: bool = True
    threshold_chars: int | None = Field(default=None, ge=500, le=1_000_000)
    retention_days: int | None = Field(default=None, ge=1, le=365)
    collapse: bool = True
    keep_full: int = Field(default=1, ge=1, le=5)
    collapse_unverified_providers: bool = False


class SandboxLimits(_Model):
    """Limits of the code sandbox (design section 19.1).

    The ``sandbox_limits`` setting uses the same model. Its value, or else
    the built-in default (``DEFAULT_SANDBOX_LIMITS`` in
    ``settings/model.py``), is a ceiling: a definition value can only lower
    it. Each ``None`` in the definition uses the ceiling.

    ``memory_mb`` is the address space of each process. ``processes`` is
    the most tasks of a run: RLIMIT_NPROC counts each thread as a task.
    ``run_memory_mb`` bounds the private memory of all processes of one
    run: the launcher samples it and stops the run above it (TASK-187). It
    no longer lowers the process limit.
    """

    cpu_seconds: int | None = Field(default=None, ge=1, le=600)
    wall_seconds: int | None = Field(default=None, ge=1, le=600)
    memory_mb: int | None = Field(default=None, ge=256, le=8192)
    processes: int | None = Field(default=None, ge=1, le=1024)
    run_memory_mb: int | None = Field(default=None, ge=256, le=32_768)
    output_kb: int | None = Field(default=None, ge=1, le=1024)
    runs_per_turn: int | None = Field(default=None, ge=1, le=10_000)


# The stop limits of a code turn that TASK-80.2 removed, and the operator
# goal that TASK-100 removed (the agent distils its goal from the operator
# instructions). An old definition that holds them still loads.
REMOVED_TURN_FIELDS = frozenset(
    {
        "turns_per_day",
        "max_tokens",
        "max_minutes",
        "max_tool_calls",
        "goal",
        # TASK-82.4: fixed internal pacing of the issues turns replaces them
        # (``code/wakes.py``).
        "error_interval_minutes",
        "error_turns_per_day",
        "fix_attempts",
        "fix_quiet_hours",
        "attention_interval_minutes",
        "attention_turns_per_day",
    }
)


# The default of ``turns.commit_reminder_hours`` before TASK-82.1.
_OLD_COMMIT_REMINDER_HOURS = 6


class TurnLimits(_Model):
    """The turn settings of a code agent
    (design-code-first 11.1, 12 and 13). A pipeline agent ignores them.

    The pacing of the issues turns (errors, invalid results, attention
    requests and warnings) has fixed internal values, not settings
    (TASK-82.4, ``code/wakes.py``).

    - ``commit_reminder_hours``: a dirty tree for this time adds the wake
      reason ``commit_reminder``. ``None`` (the default) uses the setting
      ``commit_reminder_hours`` of the code harness (TASK-82.1). The old
      default 6 reads as ``None``, so an agent that kept the old default
      follows the setting, whose default is also 6.
    - ``goal_stall_turns``: the ok turns in a row with an open goal and no
      milestone progress after which the goal escalates (TASK-100): the
      agent must ask the operator through a request instead of going on.
      A turn that a runaway limit ends while the goal verifier rejects its
      answer also counts (TASK-118).
      The agent distils the goal from the operator instructions; the
      operator sets no goal.

    A turn has no stop limit of its own (TASK-80.2): no wall time, token or
    tool call limit, and no limit of the turns of all reasons. The budgets
    and ``DetectLoops`` stop a turn. An old definition with a removed field
    (``REMOVED_TURN_FIELDS``) still loads: the field is dropped, so the
    next save leaves it out.
    """

    commit_reminder_hours: int | None = Field(default=None, ge=1, le=168)
    goal_stall_turns: int = Field(default=6, ge=1, le=100)

    @model_validator(mode="before")
    @classmethod
    def _drop_removed(cls, data: Any) -> Any:
        if isinstance(data, dict) and REMOVED_TURN_FIELDS & data.keys():
            data = {k: v for k, v in data.items() if k not in REMOVED_TURN_FIELDS}
        if (
            isinstance(data, dict)
            and data.get("commit_reminder_hours") == _OLD_COMMIT_REMINDER_HOURS
        ):
            data = {k: v for k, v in data.items() if k != "commit_reminder_hours"}
        return data


class Assist(_Model):
    """Assist exposure (design section 15). Off by default."""

    enabled: bool = False


# The turn limits of the budget (TASK-82.1). They are harness fields
# (``budget.max_tool_calls`` and ``budget.max_tokens``): only a kind that
# takes them has a value. For another kind, the definition drops them, so
# the next save leaves them out.
TURN_LIMIT_FIELDS = ("max_tool_calls", "max_tokens")
DEFAULT_MAX_TOOL_CALLS = 10_000
DEFAULT_MAX_TOKENS = 200_000


class Budget(_Model):
    """The daily cost limit and the limits for one agent turn.

    ``max_tool_calls`` and ``max_tokens`` are harness fields (TASK-82.1):
    a kind that takes them always has a value (the default fills it). A
    kind that does not take them has ``None``, and no dump holds them.

    ``daily_usd`` ``None`` means the default agent budget of the settings
    (USD 0.50 unless the user changes it). ``GET api/agents/defaults`` fills
    in the current settings value for a new agent.
    """

    daily_usd: float | None = Field(default=None, ge=0, le=1000)
    max_tool_calls: int | None = Field(default=None, ge=1, le=1_000_000)
    max_tokens: int | None = Field(default=None, ge=1000, le=10_000_000)

    @model_serializer(mode="wrap")
    def _leave_out_turn_limits(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out a turn limit that the kind does not take (``None``)."""
        data = handler(self)
        if isinstance(data, dict):
            for key in TURN_LIMIT_FIELDS:
                if key in data and data[key] is None:
                    del data[key]
        return data

    @property
    def tool_calls_limit(self) -> int:
        """``max_tool_calls``, or its default when the kind takes no value."""
        return self.max_tool_calls or DEFAULT_MAX_TOOL_CALLS

    @property
    def tokens_limit(self) -> int:
        """``max_tokens``, or its default when the kind takes no value."""
        return self.max_tokens or DEFAULT_MAX_TOKENS


type CoalesceSource = Literal["event", "schedule"]


def _coalesce_default() -> list[CoalesceSource]:
    return ["event", "schedule"]


class Concurrency(_Model):
    """What happens when an invocation arrives while another runs."""

    mode: Literal["queued", "single", "restart", "parallel"] = "queued"
    queue_size: int = Field(default=10, ge=1, le=100)
    # Task-57: in mode queued, merge waiting invocations of these sources
    # into one invocation (design section 9.6). Only ``event`` and
    # ``schedule`` can merge: other sources carry a request that a person
    # or another agent waits for.
    coalesce: bool = True
    coalesce_sources: list[CoalesceSource] = Field(
        default_factory=_coalesce_default, max_length=2
    )
    # The most ``changes`` (and ``events``) entries of one merged
    # invocation. The last change of each entity stays first.
    coalesce_max_changes: int = Field(default=100, ge=10, le=1000)

    @model_validator(mode="after")
    def _unique_sources(self) -> Self:
        if len(set(self.coalesce_sources)) != len(self.coalesce_sources):
            msg = "coalesce_sources lists a source twice"
            raise ValueError(msg)
        return self


class OnFailure(_Model):
    """The result when the fallback cannot give one (design section 9.7).

    The wire value of this path stays ``fallback``, as in the link protocol.
    """

    mode: Literal["last_result", "fixed", "no_change", "error"] = "last_result"
    value: JsonValue = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.mode == "fixed" and self.value is None:
            msg = "a fixed fallback needs a value"
            raise ValueError(msg)
        if self.mode != "fixed" and self.value is not None:
            msg = f"fallback {self.mode!r} takes no value"
            raise ValueError(msg)
        return self


class Scheduling(_Model):
    """Limits for self-scheduled invocations (design section 12)."""

    min_interval_seconds: int = Field(default=60, ge=1, le=86_400)
    max_schedules: int = Field(default=20, ge=0, le=1000)
    debounce_seconds: float = Field(default=5.0, ge=0, le=3600)


PromptText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=MAX_PROMPT_CHARS),
    AfterValidator(_not_blank),
]


class Peers(_Model):
    """Messages between peer agents (task-55, ADR 2026-11-24).

    A **peer** is another top-level agent (not a sub-agent). A message goes
    from a sender to a receiver only when the sender lists the receiver in
    ``send_to`` and the receiver lists the sender in ``accept_from``. The
    lists hold agent IDs; the agents store refuses an ID that names no
    agent, the agent itself or a sub-agent.

    - ``max_depth``: the most messages in one chain. A message that an
      invocation from another source sends has depth 1. A message that a
      peer invocation sends has the depth of that invocation plus 1. The
      app uses the lower limit of the sender and the receiver.
    - ``max_per_hour``: the most messages from one sender to one receiver
      in one hour. The app uses the lower limit of the two agents.
    """

    send_to: AgentIdList = ()
    accept_from: AgentIdList = ()
    max_depth: int = Field(default=3, ge=1, le=10)
    max_per_hour: int = Field(default=12, ge=1, le=120)


class RollbackLimits(_Model):
    """The limits of the automatic pipeline rollback (task-51.4).

    After an agent changes its pipeline, the app compares the invocations
    of the changed pipeline with the invocations before the change. It
    counts only invocations that pass the handler stage (not chat, Assist,
    reviews, wake-ups, tests or dry runs). When a rate rises past its limit,
    the app makes the last good pipeline version current again and tells
    the fallback the reason in its next invocation.

    - ``enabled``: false turns the automatic rollback off.
    - ``window_seconds``: how long the app watches a change. A change that
      passes this time with no rollback is a good version.
    - ``min_invocations``: the fewest invocations after the change, and
      before it, that the comparison needs. The app also waits a quarter of
      the window after a change, and needs the lower confidence bound of
      a rise to pass its limit.
    - ``max_failure_rate_increase``: the largest rise in the share of
      invocations with a failed handler or a failed result (0 to 1).
    - ``max_fallback_rate_increase``: the largest rise in the share of
      invocations that go to the fallback (0 to 1).
    - ``max_cost_ratio``: the largest ratio of the mean cost per invocation
      after the change to the mean cost before it.
    - ``min_cost_increase_usd``: a cost rise smaller than this, per
      invocation, never causes a rollback.
    - ``max_new_cost_usd``: when the mean cost before the change is zero
      (for example a rule-only agent), the ratio does not apply; the rise
      must pass this mean cost per invocation instead.
    """

    enabled: bool = True
    window_seconds: int = Field(default=86_400, ge=600, le=30 * 86_400)
    min_invocations: int = Field(default=30, ge=1, le=1000)
    max_failure_rate_increase: float = Field(default=0.2, ge=0, le=1)
    max_fallback_rate_increase: float = Field(default=0.3, ge=0, le=1)
    max_cost_ratio: float = Field(default=2.0, ge=1, le=100)
    min_cost_increase_usd: float = Field(default=0.001, ge=0, le=10)
    max_new_cost_usd: float = Field(default=0.01, ge=0, le=10)


# A pattern of output keys: the key characters (design-code-first 7.1),
# with ``*`` and ``?``.
_OUTPUT_KEY_PATTERN = re.compile(r"[a-z0-9_*?]{1,64}")
OutputKeyPattern = Annotated[str, _match(_OUTPUT_KEY_PATTERN, "output key pattern")]


class Guardrails(_Model):
    """The limits of the core that the agent cannot change (design 7.1).

    - ``models`` (removed, TASK-157): the old per-agent model allowlist.
      An agent may call each model that the app knows and that the
      installation setting ``allowed_models`` allows. A definition that
      still holds the field loads: the field is dropped with one log line.
    - ``max_chain_depth``: the most handlers that one invocation passes.
    - ``max_model_calls``: the most model calls of handlers in one
      invocation. ``None`` (the default) sets no limit for one invocation:
      the daily budget still applies (task-52).
    - ``max_pipeline_changes_per_day``: the most pipeline versions that the
      agent makes in one day.
    - ``sub_agent_depth``: the nesting depth of sub-agents. 0 means that
      the agent cannot create sub-agents. A depth of 1 or more needs
      ``budget.daily_usd``.
    - ``rollback``: the limits of the automatic pipeline rollback.
    - ``max_outputs``: the most managed outputs that the agent defines with
      the ``self`` tools or in agent.toml (task-64).
    - ``max_output_changes``: the most output values that the agent changes
      in 60 s (TASK-241.5). A write past the bound fails with
      ``rate_limited`` and stores nothing. A confirmation of an unchanged
      value does not count. 0 refuses each change. It is a runaway guard
      only.
    - ``output_keys`` and ``output_platforms``: the outputs allowlist
      (design-code-first 7.1). A new output needs a key that matches one of
      the patterns (``*`` and ``?`` as in shell patterns) and one of the
      platforms. Empty (the default) permits each key or platform.
    - The declared inputs of a code agent (TASK-83) count against
      ``max_outputs`` together with its outputs, and pass the same
      allowlist. The input platforms are ``button``, ``select``,
      ``number``, ``text`` and ``switch``.

    The app enforces the limits outside the agent (task-51.4,
    ``guardrails/``). Task-51.5 enforces ``sub_agent_depth``.
    """

    # Removed (TASK-157). Old data can still hold it: the validator drops it,
    # and no output (data, JSON, schema) shows it.
    models: SkipJsonSchema[Any] = Field(default=None, exclude=True, repr=False)
    max_chain_depth: int = Field(default=10, ge=1, le=50)
    max_model_calls: int | None = Field(default=None, ge=0, le=100_000)
    max_pipeline_changes_per_day: int = Field(default=50, ge=0, le=1000)
    sub_agent_depth: int = Field(default=0, ge=0, le=3)
    rollback: RollbackLimits = RollbackLimits()
    max_outputs: int = Field(default=100, ge=0, le=500)
    max_output_changes: int = Field(default=120, ge=0, le=2000)
    output_keys: Annotated[
        tuple[OutputKeyPattern, ...],
        Field(max_length=50),
        AfterValidator(_no_duplicates),
    ] = ()
    output_platforms: Annotated[
        tuple[
            Literal[
                "sensor",
                "binary_sensor",
                "button",
                "select",
                "number",
                "text",
                "switch",
            ],
            ...,
        ],
        Field(max_length=7),
        AfterValidator(_no_duplicates),
    ] = ()

    def allows_output(self, key: str, platform: str) -> str | None:
        """``None`` when the outputs allowlist permits a new output, else the
        reason."""
        if self.output_keys and not any(
            fnmatch.fnmatchcase(key, p) for p in self.output_keys
        ):
            return f"the key {key!r} matches no pattern of guardrails.output_keys"
        if self.output_platforms and platform not in self.output_platforms:
            return f"the platform {platform} is not in guardrails.output_platforms"
        return None

    @model_validator(mode="after")
    def _drop_models(self) -> Self:
        """Drop the removed model allowlist (TASK-157) from old data: an old
        client, an old definition version or an old agent.toml."""
        if self.models is not None:
            _note_removed_models()
            object.__setattr__(self, "models", None)
        return self


class Summary(_Model):
    """The epoch summary (design section 13.1).

    ``instructions`` replaces the summary instructions of the settings and
    the built-in default for this agent. ``None`` uses them.
    """

    instructions: PromptText | None = None


class History(_Model):
    """The carried reasoning of the agent history (design section 13.1).

    After a turn, the history can keep the final model response of the
    turn with the encrypted reasoning of the provider. Later turns of the
    same epoch get it again after the turn entry, when the fallback model
    is the same. The bounds count the characters of the stored response
    JSON, which holds the encrypted reasoning. Characters are not tokens.

    - ``reasoning_turn_max_chars``: a turn whose response is larger keeps
      no reasoning. 0 turns the carried reasoning off.
    - ``reasoning_epoch_max_chars``: when the stored reasoning of the epoch
      reaches this size, later turns of the epoch keep none. 0 turns the
      carried reasoning off.

    The runtime checks both bounds only when it writes. A stored response
    stays in the prompt until the epoch ends, so the provider prompt cache
    keeps working.
    """

    reasoning_turn_max_chars: int = Field(default=20_000, ge=0, le=1_000_000)
    reasoning_epoch_max_chars: int = Field(default=100_000, ge=0, le=10_000_000)

    @property
    def carries_reasoning(self) -> bool:
        """True when neither bound is 0."""
        return self.reasoning_turn_max_chars > 0 and self.reasoning_epoch_max_chars > 0


Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
Instructions = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]
OperatorInstructions = Annotated[
    str, StringConstraints(min_length=1, max_length=100_000), AfterValidator(_not_blank)
]


def _expected(kinds: tuple[str, ...]) -> str:
    """The kinds as the literal error of Pydantic names them."""
    names = [repr(k) for k in kinds]
    if len(names) < 2:  # noqa: PLR2004 - one name or none
        return "".join(names)
    return f"{', '.join(names[:-1])} or {names[-1]}"


def _harness(kind: str) -> str:
    """The harness of ``kind`` in an error text."""
    return f"the harness of the kind {kind!r}"


def _not_a_field(path: str, kind: str) -> str:
    """The error text of a harness field that the kind does not take
    (TASK-208.3)."""
    return f"{path} is not a field of {_harness(kind)}"


def _known_kind(value: Any) -> Any:
    """Accept the kind of a registered harness (TASK-208.1). The error is
    the literal error of the former ``Literal`` type."""
    if isinstance(value, str) and value in DESCRIPTORS:
        return value
    expected = _expected(DESCRIPTORS.kinds())
    raise PydanticCustomError(
        "literal_error", "Input should be {expected}", {"expected": expected}
    )


# The kinds of agent (design-code-first section 17): the kinds of the
# registered harnesses (ADR 2026-12-08, ``hagent_app.harness``). The JSON
# schema names the built-in kinds.
type AgentKind = Annotated[
    str,
    BeforeValidator(_known_kind),
    WithJsonSchema({"enum": list(DESCRIPTORS.kinds()), "type": "string"}),
]


# The remote of a code agent (TASK-66.11.1): a repository on GitHub, over
# HTTPS. The app pushes only to GitHub (design-code-first 21).
_GITHUB_REPO = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?P<repo>[A-Za-z0-9._-]{1,100}?)(?:\.git)?"
)


def _github_url(text: str) -> str:
    match = _GITHUB_REPO.fullmatch(text)
    if match is None or match["repo"] in {".", ".."}:
        msg = (
            "the remote must be a GitHub repository over HTTPS: "
            "https://github.com/<owner>/<repository>"
        )
        raise PydanticCustomError("github_url", msg)
    return text


class RemoteSettings(_Model):
    """The remote of a code agent (design-code-first 21, TASK-66.11).

    - ``url``: the GitHub repository, ``https://github.com/<owner>/<repo>``.
      The GitHub App of the installation must be installed on it.
    - ``push``: after each commit, the app pushes ``main`` and the brain
      branch (the run history) there.
    - ``allow_public``: the second confirmation of the operator for a public
      repository. Only the operator sets the remote: the app rejects each
      change of ``[core.remote]`` by the agent.
    """

    url: Annotated[str, Field(max_length=300), AfterValidator(_github_url)]
    push: bool = True
    allow_public: bool = False


def _egress_entry(text: str) -> str:
    try:
        return str(parse_entry(text))
    except HostError as err:
        raise ValueError(str(err)) from None


def _no_repeats(items: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


class MachineLimits(_Model):
    """The limits of the machine of one agent (TASK-210.30). ``None`` takes
    the value of the machine settings (design-machine section 6).

    - ``memory_mib``: the memory of the machine (``limits.memory``).
    - ``cpus``: the CPU time, in CPUs (``limits.cpu.allowance``; 0.5 is half
      of one CPU).
    - ``disk_gib``: the root disk, without the image.

    The model holds only the outer bounds. A save also checks each value
    against the machine settings: a value above the setting fails
    (``machine/limits.py``)."""

    memory_mib: Annotated[int, Field(ge=128, le=1_048_576)] | None = None
    cpus: Annotated[float, Field(ge=0.1, le=256)] | None = None
    disk_gib: Annotated[int, Field(ge=1, le=65_536)] | None = None

    @property
    def custom(self) -> bool:
        """True when a value differs from the settings."""
        return any(v is not None for v in (self.memory_mib, self.cpus, self.disk_gib))


# The name of a repository that a machine registers (TASK-241.7): the slug of
# the channel path ``/self/repos/{name}`` (``machine/repos.py``).
MACHINE_REPO_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"
# The most repositories of one machine (a runaway limit).
MAX_MACHINE_REPOS = 16


class MachineRepoSettings(_Model):
    """The settings of one repository that a machine registered
    (design-machine section 21). ``remote`` is the GitHub repository that
    gets ``main`` of the mirror. Only a person sets it: the machine never
    sets or changes it, and a copy of the agent drops it."""

    remote: RemoteSettings | None = None


class MachineFields(_Model):
    """The fields of a machine agent (design-machine section 5.9).

    ``egress`` is the egress allowlist: the hosts that the programs of the
    machine can reach, as ``host:port`` or ``*.domain:port``
    (``common/egress_hosts.py``). The default is empty: no host. Each entry
    loads in its one form, and a repeated entry goes away.

    ``notify_critical`` lets a message of the agent with
    ``notify: "critical"`` go out as a critical notice: it passes Do Not
    Disturb on the phone (section 5.7.5, decision D4). The default is
    off: such a notice then goes out as a normal notice."""

    egress: Annotated[
        tuple[Annotated[str, AfterValidator(_egress_entry)], ...],
        Field(max_length=MAX_ENTRIES),
        AfterValidator(_no_repeats),
    ] = ()
    notify_critical: bool = False
    # TASK-210.30: the limits of the machine. Only a person sets them.
    limits: MachineLimits = MachineLimits()
    # TASK-241.7: the remote of each repository that the machine registers,
    # by its name. Only a person sets it.
    repos: Annotated[
        dict[
            Annotated[str, Field(pattern=MACHINE_REPO_NAME)],
            MachineRepoSettings,
        ],
        Field(max_length=MAX_MACHINE_REPOS),
    ] = Field(default_factory=dict)


class TrajectoryJudgeSwitch(_Model):
    """The operator switch of the trajectory judge of a code agent
    (TASK-242). The trajectory judge is the harness ``TrajectoryJudge``: a
    side model that reviews the turn and can steer the agent.

    ``enabled`` is on by default. Only a person changes it: the field is
    not in the ``[core]`` table of ``agent.toml`` (``repos/render.py``,
    ``NOT_IN_CORE``), and the manage tools refuse a change of it
    (``PERSON_ONLY_FIELDS``, ``manage/writer.py``)."""

    enabled: bool = True


# The modes of a code agent (design-code-first section 16). ``live`` carries
# out each write. ``shadow`` runs the code on real invocations and records
# each write, but carries out none.
type AgentMode = Literal["live", "shadow"]


class AgentDefinition(_Model):
    """One version of the core of an agent (design section 7.1).

    The core is the part of an agent that the user owns and the agent
    cannot change. ``instructions``, ``models.chat`` and ``skills`` are the
    fallback instructions, model and skills. The agent owns its pipeline
    separately (``agents/pipeline.py``).

    ``kind`` is fixed when the agent is made. For a ``code`` agent,
    ``instructions`` is the first text of ``AGENTS.md`` in the agent
    repository, and ``operator_instructions`` is the text of the protected
    file ``OPERATOR.md`` (design-code-first sections 5 and 7). ``mode`` is
    ``live`` or, for a ``code`` agent only, ``shadow`` (design-code-first
    section 16).
    """

    name: Name
    # A definition with no kind is of the removed pipeline harness
    # (TASK-255.3). The default fails the kind check, so such a definition
    # is not valid.
    kind: AgentKind = Field(default=LEGACY_KIND, validate_default=True)
    mode: AgentMode = "live"
    instructions: Instructions
    operator_instructions: OperatorInstructions | None = None
    models: Models
    guardrails: Guardrails = Guardrails()
    inputs: Inputs = Inputs()
    result: ResultType = ResultType()
    tools: Tools = Tools()
    knowledge: Annotated[tuple[KnowledgeAttachment, ...], Field(max_length=100)] = ()
    retrieval: Retrieval = Retrieval()
    # The removed approval rules (TASK-159). Old data (an old client, an old
    # definition version or an old agent.toml ``[core]``) still loads: the
    # field takes any value, and ``_drop_approval`` clears it, so no dump
    # and no JSON schema holds it.
    approval: SkipJsonSchema[Any] = Field(default=None, exclude=True, repr=False)
    assist: Assist = Assist()
    budget: Budget = Budget()
    concurrency: Concurrency = Concurrency()
    on_failure: OnFailure = OnFailure()
    scheduling: Scheduling = Scheduling()
    # Removed by TASK-160: read and dropped (``_drop_wake_up``).
    wake_up: SkipJsonSchema[Any] = Field(default=None, exclude=True, repr=False)
    summary: Summary = Summary()
    history: History = History()
    workspace: WorkspaceConfig = WorkspaceConfig()
    tool_results: ToolResults = ToolResults()
    sandbox: SandboxLimits = SandboxLimits()
    # Removed by TASK-82.1: the fixed internal limits and capabilities of
    # ``code/fixed.py`` replace them. Old data still loads: the fields
    # take any value, and ``_drop_fixed`` clears them.
    worker: SkipJsonSchema[Any] = Field(default=None, exclude=True, repr=False)
    turns: TurnLimits = TurnLimits()
    capabilities: SkipJsonSchema[Any] = Field(default=None, exclude=True, repr=False)
    # TASK-242: the operator switch of the trajectory judge. A migration
    # mapped the old flag ``capabilities.trajectory_judge`` to it once
    # (``20261212045621_trajectory_judge_switch.sql``). The model does not
    # map the old flag: an agent could send it.
    trajectory_judge: TrajectoryJudgeSwitch = TrajectoryJudgeSwitch()
    skills: Annotated[tuple[SkillRef, ...], Field(max_length=MAX_SKILL_REFS)] = ()
    # The library skills of a code agent (TASK-115): names of skills in the
    # skill library of the app. Each turn loads them read-only. ``None`` at
    # a create: the app sets the installation default set. ``None`` after
    # that: no library skill.
    library_skills: (
        Annotated[tuple[SkillName, ...], Field(max_length=MAX_LIBRARY_SKILLS)] | None
    ) = None
    peers: Peers = Peers()
    # The fields of a machine agent (TASK-210.16).
    machine: MachineFields = MachineFields()
    # The remote of a code agent (TASK-66.11.1). ``None``: no push.
    remote: RemoteSettings | None = None

    @model_validator(mode="after")
    def _drop_approval(self) -> Self:
        """Drop the removed approval rules (TASK-159) from old data."""
        if self.approval is not None:
            object.__setattr__(self, "approval", None)
        return self

    @model_validator(mode="after")
    def _drop_wake_up(self) -> Self:
        """Drop the removed minimum wake-up (TASK-160) from old data: an
        old client, an old definition version or an old ``[core]`` table.
        A time trigger with ``deliver = "conversation"`` replaces it."""
        if self.wake_up is not None:
            object.__setattr__(self, "wake_up", None)
        return self

    @model_validator(mode="after")
    def _drop_fixed(self) -> Self:
        """Drop the removed worker limits and capability flags (TASK-82.1)
        from old data."""
        if self.worker is not None:
            object.__setattr__(self, "worker", None)
        if self.capabilities is not None:
            object.__setattr__(self, "capabilities", None)
        return self

    @model_validator(mode="after")
    def _turn_limits(self) -> Self:
        """A kind that takes the turn limits of the budget gets their
        defaults. Another kind drops them (TASK-82.1)."""
        budget = self.budget
        update: dict[str, Any] = {}
        defaults = {
            "max_tool_calls": DEFAULT_MAX_TOOL_CALLS,
            "max_tokens": DEFAULT_MAX_TOKENS,
        }
        for key, default in defaults.items():
            value = getattr(budget, key)
            if DESCRIPTORS.takes(self, f"budget.{key}"):
                if value is None:
                    update[key] = default
            elif value is not None:
                update[key] = None
        if update:
            object.__setattr__(self, "budget", budget.model_copy(update=update))
        return self

    @model_validator(mode="after")
    def _runtime_fields(self) -> Self:
        """A kind that does not take the runtime settings gets their
        defaults (TASK-82.2). A code agent sets them in the ``[runtime]``
        table of its ``agent.toml``. The next save of an old definition
        leaves them out (``_leave_out_runtime``)."""
        for path in RUNTIME_FIELDS:
            if DESCRIPTORS.takes(self, path):
                continue
            if path == "models.cache_lifetime":
                if self.models.cache_lifetime is not None:
                    models = self.models.model_copy(update={"cache_lifetime": None})
                    object.__setattr__(self, "models", models)
                continue
            default = (
                type(self).model_fields[path].get_default(call_default_factory=True)
            )
            if getattr(self, path) != default:
                object.__setattr__(self, path, default)
        return self

    @model_validator(mode="after")
    def _machine_assist(self) -> Self:
        """A machine agent has Assist off (TASK-210.13). The machine
        harness refuses Assist until Assist is designed for machines, so
        HA makes no conversation entity for it. A stored ``true`` loads as
        ``false``."""
        if self.kind == MACHINE.kind and self.assist.enabled:
            object.__setattr__(self, "assist", Assist())
        return self

    @model_serializer(mode="wrap")
    def _leave_out_runtime(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out each runtime setting that the kind does not take
        (TASK-82.2), and the egress allowlist of another kind: the ``[core]``
        table of a code agent must not change (TASK-210.39)."""
        data = handler(self)
        if not isinstance(data, dict):
            return data
        machine = data.get("machine")
        if isinstance(machine, dict) and not DESCRIPTORS.takes(self, "machine.egress"):
            machine.pop("egress", None)
        if isinstance(machine, dict) and not DESCRIPTORS.takes(self, "machine.limits"):
            machine.pop("limits", None)
        # No repository settings: no key, so the dump of each agent with
        # none stays the same (TASK-241.7).
        if isinstance(machine, dict) and not machine.get("repos"):
            machine.pop("repos", None)
        if not DESCRIPTORS.takes(self, "trajectory_judge.enabled"):
            data.pop("trajectory_judge", None)
        # No remote: no key, so the dump of each agent with no remote stays
        # the same (TASK-66.11.1).
        if data.get("remote") is None:
            data.pop("remote", None)
        for path in RUNTIME_FIELDS:
            if DESCRIPTORS.takes(self, path):
                continue
            if path == "models.cache_lifetime":
                models = data.get("models")
                if isinstance(models, dict):
                    models.pop("cache_lifetime", None)
                continue
            data.pop(path, None)
        return data

    @model_validator(mode="after")
    def _check_library(self) -> Self:
        names = self.library_skills or ()
        if names and not DESCRIPTORS.takes(self, "library_skills"):
            msg = _not_a_field("library_skills", self.kind)
            raise ValueError(msg)
        if len(set(names)) != len(names):
            msg = "a library skill is named twice"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_models(self) -> Self:
        """The job models are for code agents, the summary model is for
        pipeline agents (TASK-143)."""
        if self.models.jobs.items() and not DESCRIPTORS.takes(self, "models.jobs"):
            msg = _not_a_field("models.jobs", self.kind)
            raise ValueError(msg)
        if self.models.summary is not None and not DESCRIPTORS.takes(
            self, "models.summary"
        ):
            msg = _not_a_field("models.summary", self.kind)
            if DESCRIPTORS.takes(self, "models.jobs"):
                msg += ": the kind sets a model for each job in models.jobs"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_machine_repos(self) -> Self:
        """The remotes of machine repositories are for machine agents
        (TASK-241.7)."""
        if self.machine.repos and not DESCRIPTORS.takes(self, "machine.repos"):
            msg = _not_a_field("machine.repos", self.kind)
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.operator_instructions is not None and not DESCRIPTORS.takes(
            self, "operator_instructions"
        ):
            msg = _not_a_field("operator_instructions", self.kind)
            raise ValueError(msg)
        if self.machine.notify_critical and not DESCRIPTORS.takes(
            self, "machine.notify_critical"
        ):
            msg = _not_a_field("machine.notify_critical", self.kind)
            raise ValueError(msg)
        if self.machine.egress and not DESCRIPTORS.takes(self, "machine.egress"):
            msg = _not_a_field("machine.egress", self.kind)
            raise ValueError(msg)
        if self.remote is not None and not DESCRIPTORS.takes(self, "remote"):
            msg = _not_a_field("remote", self.kind)
            raise ValueError(msg)
        if self.machine.limits.custom and not DESCRIPTORS.takes(self, "machine.limits"):
            msg = _not_a_field("machine.limits", self.kind)
            raise ValueError(msg)
        if not self.trajectory_judge.enabled and not DESCRIPTORS.takes(
            self, "trajectory_judge.enabled"
        ):
            msg = _not_a_field("trajectory_judge.enabled", self.kind)
            raise ValueError(msg)
        if self.mode == "shadow" and not DESCRIPTORS.has(self, Feature.SHADOW_MODE):
            msg = (
                "mode 'shadow' needs a harness with shadow mode: "
                f"{_harness(self.kind)} has none"
            )
            raise ValueError(msg)
        if self.concurrency.mode == "parallel" and not DESCRIPTORS.has(
            self, Feature.PARALLEL
        ):
            # One worker runs one invocation at a time (design-code-first
            # 9.2).
            msg = (
                "concurrency 'parallel' needs a harness with parallel runs: "
                f"{_harness(self.kind)} has none"
            )
            raise ValueError(msg)
        store_ids = [a.store_id for a in self.knowledge]
        if len(set(store_ids)) != len(store_ids):
            msg = "a knowledge store is attached twice"
            raise ValueError(msg)
        if self.guardrails.sub_agent_depth >= 1 and self.budget.daily_usd is None:
            # The spend of sub-agents counts toward this budget (task-51.5):
            # it must be a value, not the default of the settings.
            msg = "an agent that can have sub-agents needs its own daily budget"
            raise ValueError(msg)
        skill_names = [s.name for s in self.skills]
        if len(set(skill_names)) != len(skill_names):
            msg = "a skill is named twice"
            raise ValueError(msg)
        return self

    def to_json(self) -> str:
        """The canonical JSON text, with field aliases."""
        return self.model_dump_json(by_alias=True)

    def to_data(self) -> dict[str, Any]:
        """The JSON-compatible data, with field aliases."""
        return self.model_dump(mode="json", by_alias=True)

    @classmethod
    def from_json(cls, text: str | bytes) -> AgentDefinition:
        """Parse and validate a definition from JSON text."""
        return cls.model_validate_json(text, by_alias=True)

    # The old HA fields (TASK-248.1) convert before validation, on each
    # path: a stored definition, the API input and the ``[core]`` table of
    # a code agent. A model validator in "before" mode would validate JSON
    # input in Python mode, where a strict tuple refuses a list.

    @classmethod
    def _converted(cls, data: Any) -> Any:
        try:
            return convert_legacy_ha(data)
        except ValueError as err:
            raise ValidationError.from_exception_data(
                cls.__name__,
                [
                    {
                        "type": PydanticCustomError(
                            "legacy_ha", "{reason}", {"reason": str(err)}
                        ),
                        "loc": ("tools", "ha"),
                        "input": data,
                    }
                ],
            ) from None

    @classmethod
    def model_validate(cls, obj: Any, *args: Any, **kwargs: Any) -> Self:
        """Validate Python data, after ``convert_legacy_ha``."""
        return super().model_validate(cls._converted(obj), *args, **kwargs)

    @classmethod
    def model_validate_json(
        cls, json_data: str | bytes | bytearray, *args: Any, **kwargs: Any
    ) -> Self:
        """Validate JSON text, after ``convert_legacy_ha``."""
        try:
            data = json.loads(json_data)
        except ValueError:
            data = None
        converted = cls._converted(data)
        if converted is not data:
            json_data = json.dumps(converted)
        return super().model_validate_json(json_data, *args, **kwargs)


def default_definition_data(kind: str | None = None) -> dict[str, Any]:
    """The defaults of every optional field of a new agent of ``kind`` (no
    kind: the default harness), for a new-agent form."""
    sample = AgentDefinition(
        kind=kind or DESCRIPTORS.default_kind() or "",
        name="New agent",
        instructions="Describe what the agent is for.",
        models=Models(chat=ModelRef(provider="openai", model="gpt-5-mini")),
    )
    return sample.to_data()
