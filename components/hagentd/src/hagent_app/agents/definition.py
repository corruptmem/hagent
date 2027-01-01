"""The agent definition: the fields of design section 7.1, with validation.

An agent definition is the **core** of an agent: the configuration that the
user owns and the agent cannot change (ADR 2026-11-22). Each change
creates a new version (``agents/store.py``). The models are frozen, and every
collection is a tuple, so that a reader cannot change a definition in place.

Validation checks formats and the rules between fields. It does not check
that HA entities exist, because HA can be down and entities come and go.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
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
from pydantic_core import PydanticCustomError

from hagent_app.common.egress_hosts import (
    MAX_ENTRIES,
    HostError,
    parse_entry,
    reachable,
)
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import LEGACY_KIND, MACHINE
from hagent_app.providers.provider_tools import ProviderTool

_LOG = logging.getLogger(__name__)

# How much a reasoning model thinks before it answers.
ReasoningEffort = Literal["minimal", "low", "medium", "high"]

# Patterns. HA object IDs use lower-case letters, digits and underscores.
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_SLUG = re.compile(r"^[a-z0-9_]+$")
_SERVICE = re.compile(r"^(?P<domain>[a-z0-9_]+)\.(?P<service>[a-z0-9_]+|\*)$")
_REGISTRY_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_CRON_FIELD = re.compile(r"^[0-9*/,-]+$")
_SKILL_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_AGENT_ID = re.compile(r"^[a-f0-9]{32}$")

TOOL_GROUPS = (
    "self",
    "ha",
    "peer",
    "radio",
    "notes",
    "config_files",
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


# ---------------------------------------------------------------- models


class ModelRef(_Model):
    """A chat model and its provider (design section 16).

    The chat providers include ``anthropic``, the direct Anthropic API
    (TASK-195). It has no decision endpoint.

    ``reasoning_effort`` is the reasoning effort of the calls to the model.
    ``None`` names no effort, so the provider default applies.
    """

    provider: Literal["openai", "openrouter", "anthropic"]
    model: ModelName
    reasoning_effort: ReasoningEffort | None = None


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


class HAExceptions(_Model):
    """Targets to subtract from one HA scope."""

    entities: ScopeEntityList = ()
    devices: RegistryList = ()
    labels: RegistryList = ()
    domains: SlugList = ()

    @property
    def by_registry(self) -> bool:
        return bool(self.devices or self.labels)

    @property
    def empty(self) -> bool:
        return not (self.entities or self.domains or self.by_registry)


class HAScope(_Model):
    """The targets of a ``read`` or ``control`` scope (design section 8)."""

    all: bool = False
    entities: ScopeEntityList = ()
    devices: RegistryList = ()
    areas: RegistryList = ()
    floors: RegistryList = ()
    labels: RegistryList = ()
    domains: SlugList = ()
    except_: HAExceptions = Field(
        default=HAExceptions(), alias="except", exclude_if=lambda value: value.empty
    )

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


_AUTOMATION = "automation."


def _automations_only(values: tuple[str, ...]) -> tuple[str, ...]:
    for value in values:
        if not value.startswith(_AUTOMATION):
            msg = f"not an automation: {value!r}"
            raise ValueError(msg)
    return values


class AutomationRun(_Model):
    """The automations that the agent can start, switch on and switch off:
    ``all``, or each one by its entity ID."""

    all: bool = False
    entities: Annotated[EntityList, AfterValidator(_automations_only)] = ()

    @property
    def empty(self) -> bool:
        """True if the agent can run no automation."""
        return not (self.all or self.entities)

    def covers(self, entity_id: str) -> bool:
        """True if the agent can run this automation."""
        return self.all or entity_id in self.entities


class Automations(_Model):
    """The rights on the automations of HA (design section 8, TASK-290).

    - ``view``: read each automation and its last runs.
    - ``run``: start, switch on and switch off.
    - ``propose``: send a new or changed automation. A person approves each
      one.
    - ``change``: write a new or changed automation with no question.

    HA runs an automation with full rights. So ``run``, ``propose`` and
    ``change`` can reach entities outside the scope of the agent. The app
    does not compare the content with the scope: that would be a false limit
    (docs/decisions, TASK-290).
    """

    view: bool = False
    run: AutomationRun = AutomationRun()
    propose: bool = False
    change: bool = False

    @property
    def empty(self) -> bool:
        """True if the agent has no right."""
        return not (self.view or self.propose or self.change) and self.run.empty


ALL_AUTOMATIONS = Automations(
    view=True, run=AutomationRun(all=True), propose=True, change=True
)


class HATools(_Model):
    """The ``ha`` tool group (design section 8, TASK-248).

    - ``read``: the targets that the agent can read.
    - ``control``: the targets that the agent can control. Control implies
      read.
    - ``services``: the services that a call can name.
    - ``admin``: blanket access to HA with no scope check. It takes no
      scope, no services and no ``automations``.
    - ``automations``: the rights on the automations (TASK-290). They need no
      scope, and they give none.

    Old data (``level``, ``scope``, a services list, and the top-level
    ``outputs`` of the definition) converts on load
    (``convert_legacy_ha``).
    """

    read: HAScope = HAScope()
    control: HAScope = HAScope()
    services: HAServices = HAServices()
    admin: bool = False
    automations: Automations = Automations()

    @model_serializer(mode="wrap")
    def _leave_out_automations(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out ``automations`` with no right: the data of a definition
        from before the field stays the same."""
        data = handler(self)
        if isinstance(data, dict) and self.automations.empty:
            data.pop("automations", None)
        return data

    @property
    def automation_rights(self) -> Automations:
        """The rights on the automations. ``admin`` has each one."""
        return ALL_AUTOMATIONS if self.admin else self.automations

    @property
    def enabled(self) -> bool:
        """True if the agent has a read or control scope, or ``admin``. The
        rights on the automations do not count."""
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
            if not (
                self.read.empty
                and self.control.empty
                and self.services.empty
                and self.read.except_.empty
                and self.control.except_.empty
            ):
                msg = "admin takes no read scope, no control scope and no services"
                raise ValueError(msg)
            if not self.automations.empty:
                msg = "admin takes no automations: it has each right already"
                raise ValueError(msg)
            return self
        if self.read.empty and self.control.empty and not self.services.empty:
            msg = "the services need a read or control scope"
            raise ValueError(msg)
        return self


_LEGACY_HA_KEYS = frozenset({"level", "scope"})
_NEW_HA_KEYS = frozenset({"read", "control", "admin", "automations"})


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
            "tools.ha in the new form (read, control, admin, automations) takes no old "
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

    ``peer`` turns on ``peer.list`` and ``peer.send``: messages to the
    peer agents of ``AgentDefinition.peers`` (task-55). It is off by
    default. An agent receives messages without it.

    ``radio`` turns on the reads of the radio store (TASK-254.3): the
    scanners, the devices and the RSSI history of the Bluetooth tap, and
    the event triggers on the derived radio events. It is off by default.
    It has no narrower form: the operator decided on 2026-12-18 that the
    radio data has no privacy limit.

    ``notes`` lets the agent write and delete the notes of all entities and
    devices (TASK-291). It is off by default. Each agent reads the notes in
    the directory without it.

    ``config_files`` lets the agent read the config files of HA and propose
    changes (TASK-300). A person approves each change. It is off by default.
    ``ha.admin`` does not have it.
    """

    self_: bool = Field(default=False, alias="self")
    ha: HATools = HATools()
    peer: bool = False
    radio: bool = False
    notes: bool = False
    config_files: bool = False

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, populate_by_name=True
    )

    def enabled(self, group: str) -> bool:
        """True if the tool group is on."""
        if group == "self":
            return self.self_
        if group == "ha":
            return self.ha.enabled
        return bool(getattr(self, group))


SkillName = Annotated[str, Field(max_length=64), _match(_SKILL_NAME, "skill name")]
MAX_SKILL_REFS = 20


class SkillRef(_Model):
    """A skill that the definition loads into each turn (design section 13.7).

    ``name`` names a skill that the agent can see: a shared skill, a skill
    of a parent agent or a skill of the agent. ``version`` pins one
    version. ``None`` loads the current version. ``enabled`` false keeps
    the skill in the list, but the agent does not get it (TASK-210.29).
    """

    name: SkillName
    version: int | None = Field(default=None, ge=1, le=1_000_000)
    enabled: bool = True

    @model_serializer(mode="wrap")
    def _leave_out_enabled(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out ``enabled`` when it is true: the data of a definition
        from before the field stays the same."""
        data = handler(self)
        if isinstance(data, dict) and self.enabled:
            data.pop("enabled", None)
        return data


class Assist(_Model):
    """Assist exposure (design section 15). Off by default."""

    enabled: bool = False


class Budget(_Model):
    """The daily cost limit.

    ``daily_usd`` ``None`` means the default agent budget of the settings
    (USD 0.50 unless the user changes it). ``GET api/agents/defaults`` fills
    in the current settings value for a new agent.
    """

    daily_usd: float | None = Field(default=None, ge=0, le=1000)


class Concurrency(_Model):
    """The limit of the unanswered items of each inbox (design section 9.6)."""

    # The most invocations that have no answer yet.
    max_unanswered: int = Field(default=10, ge=1, le=100)
    # What happens to one more: the router refuses it, or it takes the place of
    # the oldest one.
    when_full: Literal["refuse", "replace_oldest"] = "refuse"


# The fields before TASK-292.24 that set a merge. The inbox always merges the
# triggers (``machine/inbox.py``), so nothing takes their place.
_OLD_MERGE_FIELDS: Mapping[str, Any] = {
    "coalesce": True,
    "coalesce_sources": ["event", "schedule"],
    "coalesce_max_changes": 100,
}


def convert_legacy_concurrency(data: Any) -> Any:
    """``data`` with the limit and the rule in the place of the fields before
    TASK-292.24 (``mode``, ``queue_size`` and the merge fields). This is a pure
    function on JSON data. A value that the old fields did not permit stays, so
    the validation names it."""
    old = data.get("concurrency") if isinstance(data, Mapping) else None
    if not isinstance(old, Mapping) or not (
        old.keys() & {"mode", "queue_size", *_OLD_MERGE_FIELDS}
    ):
        return data
    new = {k: v for k, v in old.items() if k not in _OLD_MERGE_FIELDS}
    mode, size = new.get("mode", "queued"), new.get("queue_size", 10)
    if (
        not new.keys() & {"max_unanswered", "when_full"}
        and mode in ("queued", "single", "restart")
        and type(size) is int
        and 1 <= size <= 100  # noqa: PLR2004 - the old range
    ):
        new = {
            # A field that the app does not know stays, so the validation names it.
            **{k: v for k, v in new.items() if k not in {"mode", "queue_size"}},
            "max_unanswered": size if mode == "queued" else 1,
            "when_full": "replace_oldest" if mode == "restart" else "refuse",
        }
    return {**data, "concurrency": new}


def refused_merge_fields(data: Mapping[str, Any]) -> list[str]:
    """The old merge fields of ``data`` that ask for something that the app does
    not do. A stored definition loads without them, but a client that sends one
    must learn that it has no effect."""
    old = data.get("concurrency")
    if not isinstance(old, Mapping):
        return []
    # In Python, 1 is equal to True and to 1.0.
    return [
        k
        for k, v in _OLD_MERGE_FIELDS.items()
        if k in old and (type(old[k]) is not type(v) or old[k] != v)
    ]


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


class Peers(_Model):
    """Messages between peer agents (task-55, ADR 2026-11-24).

    A **peer** is another agent. A message goes
    from a sender to a receiver only when the sender lists the receiver in
    ``send_to`` and the receiver lists the sender in ``accept_from``. The
    lists hold agent IDs; the agents store refuses an ID that names no
    agent or the agent itself.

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
    max_per_hour: int = Field(default=60, ge=1, le=120)


# A pattern of output keys: the key characters (design-code-first 7.1),
# with ``*`` and ``?``.
_OUTPUT_KEY_PATTERN = re.compile(r"[a-z0-9_*?]{1,64}")
OutputKeyPattern = Annotated[str, _match(_OUTPUT_KEY_PATTERN, "output key pattern")]


class Guardrails(_Model):
    """The limits of the core that the agent cannot change (design 7.1).

    - ``max_outputs``: the most managed outputs that the agent defines with
      the ``/outputs`` routes (task-64).
    - ``max_ha_changes``: the most HA service and admin changes in 60 s.
      None disables this guard. Zero refuses every such change.
    - ``max_output_changes``: the most output values that the agent changes
      in 60 s (TASK-241.5). A write past the bound fails with
      ``rate_limited`` and stores nothing. A confirmation of an unchanged
      value does not count. 0 refuses each change. It is a runaway guard
      only.
    - ``output_keys`` and ``output_platforms``: the outputs allowlist
      (design-code-first 7.1). A new output needs a key that matches one of
      the patterns (``*`` and ``?`` as in shell patterns) and one of the
      platforms. Empty (the default) permits each key or platform.
    """

    max_outputs: int = Field(default=100, ge=0, le=500)
    max_ha_changes: int | None = Field(
        default=None, ge=0, le=600, exclude_if=lambda value: value is None
    )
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
                "date",
                "time",
                "datetime",
                "climate",
                "fan",
                "light",
                "todo",
                "event",
                "image",
                "device_tracker",
            ],
            ...,
        ],
        Field(max_length=17),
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


# The kinds of agent: the kinds of the registered harnesses (ADR 2026-12-08,
# ``hagent_app.harness``). The JSON schema names the built-in kinds.
type AgentKind = Annotated[
    str,
    BeforeValidator(_known_kind),
    WithJsonSchema({"enum": list(DESCRIPTORS.kinds()), "type": "string"}),
]

# The remote of a repository (TASK-66.11.1): a repository on GitHub, over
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
    """The remote of a machine repository (design-machine 21, TASK-66.11).

    - ``url``: the GitHub repository, ``https://github.com/<owner>/<repo>``.
      The GitHub App of the installation must be installed on it.
    - ``push``: after each sync that moves ``main``, the app pushes it
      there.
    - ``allow_public``: the second confirmation of the operator for a public
      repository. Only the operator sets the remote.
    """

    url: Annotated[str, Field(max_length=300), AfterValidator(_github_url)]
    push: bool = True
    allow_public: bool = False


def _egress_entry(text: str) -> str:
    try:
        return str(parse_entry(text))
    except HostError as err:
        raise ValueError(str(err)) from None


def _end_time(value: object) -> object:
    """The end of an egress entry, from the ISO text of a JSON body. A stored end has
    whole seconds in UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            msg = "the end must be an ISO 8601 time, for example 2026-12-31T18:00:00Z"
            raise ValueError(msg) from None
    if not isinstance(value, datetime) or value.tzinfo is None:
        msg = "the end must be an ISO 8601 time with its offset from UTC"
        raise ValueError(msg)
    try:
        return value.astimezone(UTC).replace(microsecond=0)
    except OverflowError:
        msg = "the end is too far away"
        raise ValueError(msg) from None


def _no_repeats(items: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


class MachineLimits(_Model):
    """The limits of the machine of one agent (TASK-210.30). ``None`` takes
    the value of the machine settings (design-machine section 6).

    - ``memory_mib``: the memory of the machine (``limits.memory``).
    - ``cpus``: the CPU time, in CPUs (``limits.cpu.allowance``; 0.5 is half
      of one CPU).
    - ``disk_gib``: the root disk, without the image.
    - ``processes``: the processes and threads (``limits.processes``, TASK-301).

    The model holds only the outer bounds. A save also checks each value
    against the machine settings: a value above the setting fails
    (``machine/limits.py``)."""

    memory_mib: Annotated[int, Field(ge=128, le=1_048_576)] | None = None
    cpus: Annotated[float, Field(ge=0.1, le=256)] | None = None
    disk_gib: Annotated[int, Field(ge=1, le=65_536)] | None = None
    processes: Annotated[int, Field(ge=100, le=1_000_000)] | None = None

    @property
    def custom(self) -> bool:
        """True when a value differs from the settings."""
        values = (self.memory_mib, self.cpus, self.disk_gib, self.processes)
        return any(v is not None for v in values)


# The name of a repository that a machine registers (TASK-241.7): the slug of
# the channel path ``/self/repos/{name}`` (``machine/repos.py``).
MACHINE_REPO_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"
# The most repositories of one machine (a runaway limit).
MAX_MACHINE_REPOS = 16


# The most skills and the most settings that a definition can choose: the limits of
# the manifest of an image (``machine/manifest.py``).
MAX_TEMPLATE_CHOICES = 50
# A number of a setting. The bound keeps each one exact in JSON.
_CHOICE_NUMBER = Field(ge=-1e15, le=1e15)
type TemplateValue = (
    Annotated[str, Field(max_length=1000)]
    | bool
    | Annotated[int, _CHOICE_NUMBER]
    | Annotated[float, _CHOICE_NUMBER]
    | None
)


class MachineTemplate(_Model):
    """What the operator chose for the template of the machine (TASK-297.1,
    design-machine section 3.5.1): the skills that are on or off, and the values
    of the settings. An entry that is missing has the default of the manifest of
    the image. The model holds only the outer bounds: ``machine/manifest.py``
    checks the names and the values. Only a person changes it."""

    skills: Annotated[dict[SkillName, bool], Field(max_length=MAX_TEMPLATE_CHOICES)] = (
        Field(default_factory=dict)
    )
    settings: Annotated[
        dict[
            Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")],
            TemplateValue,
        ],
        Field(max_length=MAX_TEMPLATE_CHOICES),
    ] = Field(default_factory=dict)

    @property
    def custom(self) -> bool:
        """True when the operator chose something."""
        return bool(self.skills or self.settings)


class MachineRepoSettings(_Model):
    """The settings of one repository that a machine registered
    (design-machine section 21). ``remote`` is the GitHub repository that
    gets ``main`` of the mirror. ``way`` says how ``main`` gets to hagent
    (section 21.11): ``copy`` is the automatic copy from the machine, and ``origin``
    the git push of the agent. Only a person sets them: the machine never
    sets or changes them, and a copy of the agent drops them."""

    remote: RemoteSettings | None = None
    way: Literal["copy", "origin"] = "copy"

    @model_serializer(mode="wrap")
    def _leave_out_copy(self, handler: SerializerFunctionWrapHandler) -> Any:
        """The default is no key: an older release refuses a key that it does not
        know."""
        data = handler(self)
        if isinstance(data, dict) and data.get("way") == "copy":
            data.pop("way")
        return data


class MachineFields(_Model):
    """The fields of a machine agent (design-machine section 5.9).

    ``egress`` is the egress allowlist: the hosts that the programs of the
    machine can reach, as ``host:port`` or ``*.domain:port``
    (``common/egress_hosts.py``). The default is empty: no host. Each entry
    loads in its one form, and a repeated entry goes away.

    ``egress_ends`` holds the end of each entry that ends by itself (TASK-293.16): an
    entry with no end stays open. An ended entry stays in the list, so that the
    operator can renew it, but it opens nothing. So each reader that decides uses
    ``open_egress``. The end of an entry goes away with the entry.

    ``egress_standard`` is the switch for the standard list of developer hosts
    (TASK-321). It is a reference: the hosts are in a setting, and no definition holds
    a copy. ``reach`` gives all hosts that the machine can reach.

    ``notify_critical`` lets a message of the agent with
    ``notify: "critical"`` go out as a critical notice: it passes Do Not
    Disturb on the phone (section 5.7.5, decision D4). The default is
    off: such a notice then goes out as a normal notice.

    ``provider_tools`` has the tools of the model provider that the programs of the
    machine can use in a model call (``providers/provider_tools.py``). The default is
    empty: none."""

    egress: Annotated[
        tuple[Annotated[str, AfterValidator(_egress_entry)], ...],
        Field(max_length=MAX_ENTRIES),
        AfterValidator(_no_repeats),
    ] = ()
    egress_ends: Annotated[
        dict[
            Annotated[str, AfterValidator(_egress_entry)],
            Annotated[datetime, BeforeValidator(_end_time)],
        ],
        Field(max_length=MAX_ENTRIES),
    ] = Field(default_factory=dict)
    egress_standard: bool = False
    notify_critical: bool = False
    provider_tools: Annotated[
        tuple[ProviderTool, ...],
        Field(max_length=MAX_LIST),
        AfterValidator(_no_repeats),
    ] = ()
    # Exact keys only. A cap cannot allow a model.
    effort_caps: Annotated[
        dict[
            Annotated[
                str,
                Field(pattern=r"^(openai|openrouter|anthropic)/[^\s*?\[\]]{1,200}$"),
            ],
            ReasoningEffort,
        ],
        Field(max_length=MAX_LIST),
    ] = Field(default_factory=dict)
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
    # TASK-297.1: the skills and the settings of the template. Only a person sets it.
    template: MachineTemplate = MachineTemplate()

    @model_validator(mode="after")
    def _drop_other_ends(self) -> Self:
        ends = {k: v for k, v in self.egress_ends.items() if k in self.egress}
        if len(ends) != len(self.egress_ends):
            object.__setattr__(self, "egress_ends", ends)
        return self

    def open_egress(self, now: datetime) -> tuple[str, ...]:
        """The entries of ``egress`` that did not end."""
        ends = self.egress_ends
        return tuple(e for e in self.egress if e not in ends or ends[e] > now)

    def reach(self, now: datetime, standard: Sequence[str]) -> tuple[str, ...]:
        """The entries that the machine can reach now. ``standard``: the standard
        list of the setting."""
        return reachable(
            self.open_egress(now),
            use_standard=self.egress_standard,
            standard=standard,
        )


# The definition fields that the app removed. Stored definitions, old
# versions, copies and API clients can hold them. Each path is
# dropped before the validation (``drop_removed_fields``), so such data
# still loads, and the next save leaves the field out.
REMOVED_FIELDS = (
    # TASK-247: programs choose their models in the machine.
    "models.chat",
    # TASK-255.5: the knowledge stores.
    "knowledge",
    "tools.knowledge",
    # TASK-255.4: the fields of the code harness.
    "mode",
    "library_skills",
    "models.cache_lifetime",
    "models.jobs",
    "models.refusal_fallback",
    "remote",
    "sandbox",
    "scheduling",
    "trajectory_judge",
    "turns",
    "workspace",
    "budget.max_tokens",
    "budget.max_tool_calls",
    # TASK-255.4: the fields that only the pipeline harness read.
    "guardrails.max_pipeline_changes_per_day",
    "guardrails.rollback",
    # TASK-255.3: nothing makes a sub-agent in the app.
    "guardrails.sub_agent_depth",
    # TASK-255.3: the limits of the pipeline handlers.
    "guardrails.max_chain_depth",
    "guardrails.max_model_calls",
    "history",
    "models.summary",
    "retrieval",
    "summary",
    "tool_results",
    "tools.manage",
    "tools.memory",
    "tools.sandbox",
    "tools.skill",
    "tools.workspace",
    # TASK-82.1, TASK-157, TASK-159, TASK-160.
    "approval",
    "capabilities",
    "guardrails.models",
    "wake_up",
    "worker",
)


def drop_removed_fields(data: Any) -> Any:
    """``data`` with no field of ``REMOVED_FIELDS``. This is a pure function
    on JSON data. Data with no such field passes unchanged."""
    if not isinstance(data, Mapping):
        return data
    out: Mapping[str, Any] = data
    for path in REMOVED_FIELDS:
        head, _, key = path.partition(".")
        if head not in out:
            continue
        if not key:
            out = {k: v for k, v in out.items() if k != head}
            continue
        part = out[head]
        if isinstance(part, Mapping) and key in part:
            kept = {k: v for k, v in part.items() if k != key}
            out = {**out, head: kept}
    if out.get("models") == {}:
        out = {k: v for k, v in out.items() if k != "models"}
    return out


class AgentDefinition(_Model):
    """One version of the core of an agent (design section 7.1).

    The core is the part of an agent that the user owns and the agent
    cannot change.

    ``kind`` is fixed when the agent is made.
    """

    name: Name
    # A definition with no kind is of the removed pipeline harness
    # (TASK-255.3). The default fails the kind check, so such a definition
    # is not valid.
    kind: AgentKind = Field(default=LEGACY_KIND, validate_default=True)
    instructions: Instructions
    operator_instructions: OperatorInstructions | None = None
    guardrails: Guardrails = Guardrails()
    inputs: Inputs = Inputs()
    result: ResultType = ResultType()
    tools: Tools = Tools()
    assist: Assist = Assist()
    budget: Budget = Budget()
    concurrency: Concurrency = Concurrency()
    on_failure: OnFailure = OnFailure()
    skills: Annotated[tuple[SkillRef, ...], Field(max_length=MAX_SKILL_REFS)] = ()
    peers: Peers = Peers()
    # The fields of a machine agent (TASK-210.16).
    machine: MachineFields = MachineFields()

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
    def _leave_out_machine(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out each field of ``machine`` that the kind does not take,
        and the repository settings of an agent with none."""
        data = handler(self)
        if not isinstance(data, dict):
            return data
        machine = data.get("machine")
        if isinstance(machine, dict) and not DESCRIPTORS.takes(self, "machine.egress"):
            machine.pop("egress", None)
        # No end: no key, so the dump of each agent with none stays the same.
        if isinstance(machine, dict) and not machine.get("egress_ends"):
            machine.pop("egress_ends", None)
        # Off: no key, for the same reason.
        if isinstance(machine, dict) and not machine.get("egress_standard"):
            machine.pop("egress_standard", None)
        if isinstance(machine, dict) and not DESCRIPTORS.takes(self, "machine.limits"):
            machine.pop("limits", None)
        # No repository settings: no key, so the dump of each agent with
        # none stays the same (TASK-241.7).
        if isinstance(machine, dict) and not machine.get("effort_caps"):
            machine.pop("effort_caps", None)
        if isinstance(machine, dict) and not machine.get("provider_tools"):
            machine.pop("provider_tools", None)
        if isinstance(machine, dict) and not machine.get("repos"):
            machine.pop("repos", None)
        if isinstance(machine, dict) and not self.machine.template.custom:
            machine.pop("template", None)
        return data

    @model_validator(mode="after")
    def _check_machine_repos(self) -> Self:
        """The remotes of machine repositories are for machine agents
        (TASK-241.7)."""
        if self.machine.effort_caps and not DESCRIPTORS.takes(
            self, "machine.effort_caps"
        ):
            msg = _not_a_field("machine.effort_caps", self.kind)
            raise ValueError(msg)
        if self.machine.provider_tools and not DESCRIPTORS.takes(
            self, "machine.provider_tools"
        ):
            msg = _not_a_field("machine.provider_tools", self.kind)
            raise ValueError(msg)
        if self.machine.repos and not DESCRIPTORS.takes(self, "machine.repos"):
            msg = _not_a_field("machine.repos", self.kind)
            raise ValueError(msg)
        if self.machine.template.custom and not DESCRIPTORS.takes(
            self, "machine.template"
        ):
            msg = _not_a_field("machine.template", self.kind)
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
        if self.machine.egress_standard and not DESCRIPTORS.takes(
            self, "machine.egress_standard"
        ):
            msg = _not_a_field("machine.egress_standard", self.kind)
            raise ValueError(msg)
        if self.machine.limits.custom and not DESCRIPTORS.takes(self, "machine.limits"):
            msg = _not_a_field("machine.limits", self.kind)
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

    # The removed fields go, and the old HA fields (TASK-248.1) and the old
    # concurrency fields (TASK-292.24) convert, before the validation, on each
    # path: a stored definition and the API input. A model validator in "before"
    # mode would validate JSON input in Python mode, where a strict tuple refuses
    # a list.

    @classmethod
    def _converted(cls, data: Any) -> Any:
        try:
            return convert_legacy_ha(
                convert_legacy_concurrency(drop_removed_fields(data))
            )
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
        """Validate Python data, after ``_converted``."""
        return super().model_validate(cls._converted(obj), *args, **kwargs)

    @classmethod
    def model_validate_json(
        cls, json_data: str | bytes | bytearray, *args: Any, **kwargs: Any
    ) -> Self:
        """Validate JSON text, after ``_converted``."""
        try:
            data = json.loads(json_data)
        except ValueError:
            data = None
        converted = cls._converted(data)
        if converted is not data:
            json_data = json.dumps(converted)
        return super().model_validate_json(json_data, *args, **kwargs)


def fill_new_agent(raw: dict[str, Any]) -> dict[str, Any]:
    """``raw``, the definition data of a new agent, with the standard list of
    developer hosts on (TASK-321). Data that names hosts or the switch stays as it is:
    the person chose. The field default is off, so a stored definition never gets the
    list."""
    kind = raw.get("kind")
    machine = raw.get("machine", {})
    if (
        not isinstance(kind, str)
        or kind not in DESCRIPTORS
        or not isinstance(machine, dict)
        or "egress" in machine
        or "egress_standard" in machine
        or not DESCRIPTORS.get(kind).takes("machine.egress_standard")
    ):
        return raw
    return {**raw, "machine": {**machine, "egress_standard": True}}


def default_definition_data(kind: str | None = None) -> dict[str, Any]:
    """The defaults of every optional field of a new agent of ``kind`` (no
    kind: the default harness), for a new-agent form."""
    sample = AgentDefinition(
        kind=kind or DESCRIPTORS.default_kind() or "",
        name="New agent",
        instructions="Describe what the agent is for.",
    )
    return sample.to_data()
