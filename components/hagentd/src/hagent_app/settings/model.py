"""The settings that the user changes in the management UI.

Design section 7.2 lists them. Each setting is optional. A setting that the
user did not set takes its default from the app options, so an existing
``options.json`` keeps working.

Terms:

- **Stored value**: the value in the ``app_settings`` table, or ``None``.
- **Effective value**: the stored value, or else the option default.

API keys are not part of ``SettingsPatch``. They have their own routes, and
the API never returns their value (see ``keys.py``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from hagent_app.agents.definition import SkillName
from hagent_app.common.egress_hosts import HostError, parse_networks, parse_standard
from hagent_app.harness.descriptor import DESCRIPTORS, UnknownKindError
from hagent_app.providers.allowed_models import (
    DEFAULT_ALLOWED_MODELS,
    MAX_ENTRIES,
    AllowedModelEntry,
)
from hagent_app.providers.cache import CacheLifetime, RequestForm, entry_from_data
from hagent_app.skills.fetch import FetchError, check_source

_LOG = logging.getLogger(__name__)
USER_ID = re.compile(r"[0-9a-f]{32}")
# A notify service of HA, without the ``notify.`` domain (TASK-158).
NOTIFY_SERVICE = re.compile(r"[a-z0-9_]{1,128}")
PRICE_KEY = re.compile(r"[a-z0-9_-]+:\S+")
# The most skills of the default set of a new agent (TASK-210.30).
MAX_DEFAULT_SKILLS = 50
MAX_IMAGE_URL = 500
# The name of the permitted image origins in the validation context.
IMAGE_ORIGINS = "image_origins"
# The retention of the audit rows and of the chat rows (TASK-66.16,
# ``agents/record_retention.py``). Each value is a default of a field of the
# ``record_retention`` setting. The floors of ``RecordRetention`` keep the
# reads of the app.
DEFAULT_RECORD_RETENTION: dict[str, int] = {
    # Permitted reads of agents in tool_audit.
    "audit_read_days": 14,
    "audit_reads_per_agent": 100_000,
    # The chat messages and the chat invocations. The cost report looks back
    # at most 366 days: the age limit keeps that window, the cap does not
    # (the cost of a pruned invocation moves to the path 'none').
    "chat_days": 400,
    "chats_per_agent": 20_000,
}
# The limits of the stored spans of machine agents (TASK-210.18,
# ``machine/traces.py``, design-machine 5.11.3). Each value is a default of
# a field of the ``trace_limits`` setting. The limits only stop a runaway: a
# span past one is dropped and counted.
DEFAULT_TRACE_LIMITS: dict[str, int] = {
    "retention_days": 7,
    "spans_per_request": 5000,
    "spans_per_hour": 50_000,
    "spans_per_day": 200_000,
    # The written spans and messages of one agent, also the ones that a size
    # limit deletes again: it bounds the writes to the disk.
    "mib_per_hour": 256,
    # The spans and the message store together, of one agent and of all.
    "agent_mib": 256,
    "install_mib": 2048,
}
# The used size of the database (MiB) above which HA shows a repair issue
# (TASK-219, setting ``database_warning_mb``). 0 turns the warning off.
DEFAULT_DATABASE_WARNING_MB = 4096
# The stall threshold of the stall watch (TASK-231.1, setting
# ``stall_threshold_ms``, ``diagnostics/loop_watch.py``): a pause of the
# event loop above it is a stall, and the log gets its stack.
DEFAULT_STALL_THRESHOLD_MS = 500
MIN_STALL_THRESHOLD_MS = 500
MAX_STALL_THRESHOLD_MS = 60_000
# TASK-223: the operator label of a model (setting ``model_labels``). The
# key is ``<provider>:<model>``; a twin (the same model through another
# provider) does not share the label. The **tier** is the weight class of
# the model in the judgement of the operator: light, standard or heavy.
MODEL_LABEL_KEY = re.compile(r"(openai|openrouter|anthropic):\S{1,200}")
MODEL_TIERS = ("light", "standard", "heavy")
MAX_MODEL_LABELS = 500
MAX_MODEL_NOTE_CHARS = 200
# The suggested labels of the settings UI. They are suggestions, never
# stored values: the operator adds them.
MODEL_LABEL_SUGGESTIONS: dict[str, dict[str, str]] = {
    "openai:gpt-6-luna": {
        "tier": "light",
        "note": "a model for light work",
    },
    "openrouter:anthropic/claude-opus-5.5": {
        "tier": "heavy",
        "note": "a model for heavy work",
    },
}

# Setting scopes (TASK-208.4). A **general setting** applies to the whole
# installation: the provider settings and the UX settings. A **harness
# setting** applies to the agents of one harness. The descriptor of the
# harness names its harness settings (``HarnessDescriptor.settings``), and
# each harness has the budget settings. The store keeps a harness setting
# under its **scoped name** ``<kind>.<name>``, for example
# ``machine.allowed_models``. A harness reads only its own scoped names.
#
# The general settings, in display order.
GENERAL_SETTINGS = (
    "low_credit_threshold_usd",
    "spend_difference_usd",
    "price_overrides",
    "genai_prices_auto_update",
    "openrouter_anthropic_first_party",
    "cache_lifetime_overrides",
    "pin_notify",
    "database_warning_mb",
    # TASK-231.1: the stall threshold of the stall watch.
    "stall_threshold_ms",
    # TASK-303: read the true ``last_reported`` through the integration.
    "true_last_reported",
    # TASK-223: the operator tier and note of each model.
    "model_labels",
)
# General settings that an earlier version had, and that had no effect
# (TASK-305). A change and a reset ignore them, so that an old request still
# works. ``SettingsService.load`` ignores each unknown stored name.
REMOVED_SETTINGS = ("anthropic_max_output_tokens", "compaction_max_output_tokens")
# The settings that an agent cannot change, also with the manage group
# (TASK-109): the backstops of the operator. A harness setting is named
# without its kind.
OPERATOR_ONLY_SETTINGS = frozenset(
    {
        "daily_budget_usd",
        "allowed_models",
        "library_skills_default",
        # TASK-158: the targets of the pin notices.
        "pin_notify",
        # TASK-186: an agent must not turn off the low credit warning.
        "low_credit_threshold_usd",
        # TASK-293.12: an agent must not turn off the check of its own spend.
        "spend_difference_usd",
        # TASK-66.16: an agent must not shorten its own audit trail.
        "record_retention",
        # TASK-219: an agent must not turn off the database size warning.
        "database_warning_mb",
        # TASK-210.18: an agent must not change what the operator sees of it.
        "trace_limits",
        # TASK-210.40: an agent must not open a network of the home.
        "egress_refused_networks",
        # TASK-321: an agent must not open a host for itself and for others.
        "egress_standard_hosts",
        # TASK-264.2: the image is the code that a new machine runs as root.
        "default_image",
        # TASK-231.1: an agent must not hide the stalls that it causes.
        "stall_threshold_ms",
        # TASK-303: the programs of all agents can depend on the times.
        "true_last_reported",
        # TASK-223: the tier is the judgement of the operator. An agent
        # must not rate the models that it chooses from.
        "model_labels",
    }
)


def scoped(kind: str, name: str) -> str:
    """The scoped name of the harness setting ``name`` of ``kind``."""
    return f"{kind}.{name}"


def split_name(name: str) -> tuple[str | None, str]:
    """The kind and the setting of a scoped name, or ``(None, name)`` for a
    general setting."""
    kind, dot, rest = name.partition(".")
    return (kind, rest) if dot else (None, name)


def setting_names() -> tuple[str, ...]:
    """Every setting name, in display order: the general settings, then the
    scoped names of each registered harness."""
    return GENERAL_SETTINGS + tuple(
        scoped(d.kind, name) for d in DESCRIPTORS for name in d.setting_names()
    )


def operator_only(name: str) -> bool:
    """True if an agent cannot change the setting ``name`` (scoped or
    general)."""
    return split_name(name)[1] in OPERATOR_ONLY_SETTINGS


Usd = Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
Rate = Annotated[float, Field(ge=0, le=100000, allow_inf_nan=False)]
Multiplier = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class PriceOverride(_Strict):
    """A price in USD per million tokens."""

    input: Rate
    output: Rate = 0.0
    cache_read: Rate | None = None
    cache_write: Rate | None = None
    # Cache-write rates for single cache lifetimes (task-29).
    cache_write_lifetimes: dict[CacheLifetime, Rate] | None = None


class CacheLifetimeEntry(_Strict):
    """An entry of the cache lifetime table (``providers/cache.py``).

    ``lifetimes`` maps each supported lifetime to the cache-write rate as a
    multiple of the input rate. ``default`` is the lifetime of a request
    that names none, if known.
    """

    form: RequestForm
    lifetimes: dict[CacheLifetime, Multiplier] = Field(default_factory=dict)
    default: CacheLifetime | None = None
    default_needs_markers: bool = False


class PinNotifySettings(_Strict):
    """The targets of the notice of a new pin (TASK-158).

    - ``users``: HA user IDs (32 hexadecimal characters). The notice goes
      to their phones (the person chain of the phone notifier).
    - ``services``: notify services of HA, with or without the domain
      ``notify.``. The notice goes to each one directly.

    Both lists empty: the app sends no notice.
    """

    users: list[str] = Field(default_factory=list, max_length=50)
    services: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _check(self) -> PinNotifySettings:
        for user_id in self.users:
            if not USER_ID.fullmatch(user_id):
                msg = f"users: {user_id!r} is not an HA user ID"
                raise ValueError(msg)
        if len(set(self.users)) != len(self.users):
            msg = "users: each user can appear once"
            raise ValueError(msg)
        names = []
        for service in self.services:
            name = service.removeprefix("notify.")
            if not NOTIFY_SERVICE.fullmatch(name):
                msg = f"services: {service!r} is not a notify service of HA"
                raise ValueError(msg)
            names.append(name)
        if len(set(names)) != len(names):
            msg = "services: each service can appear once"
            raise ValueError(msg)
        object.__setattr__(self, "services", names)
        return self


class ModelLabel(_Strict):
    """The operator label of one model (TASK-223): a tier, a note, or
    both."""

    tier: Literal["light", "standard", "heavy"] | None = None
    note: (
        Annotated[str, Field(min_length=1, max_length=MAX_MODEL_NOTE_CHARS)] | None
    ) = None

    @model_validator(mode="after")
    def _check(self) -> ModelLabel:
        if self.tier is None and self.note is None:
            msg = "give a tier, a note, or both"
            raise ValueError(msg)
        if self.note is not None and not self.note.strip():
            msg = "the note is blank; leave it out instead"
            raise ValueError(msg)
        return self


class RecordRetention(_Strict):
    """The retention of the audit rows and of the chat rows (TASK-66.16,
    ``agents/record_retention.py``). Each field can be null: the built-in
    default (``DEFAULT_RECORD_RETENTION``) applies. A row goes when it is
    older than the days or past the count of its agent.

    It is a setting of the machine harness: its stored name is
    ``machine.record_retention``.
    """

    audit_read_days: Annotated[int, Field(ge=1, le=3660)] | None = None
    audit_reads_per_agent: Annotated[int, Field(ge=1000, le=100_000_000)] | None = None
    chat_days: Annotated[int, Field(ge=2, le=3660)] | None = None
    chats_per_agent: Annotated[int, Field(ge=100, le=10_000_000)] | None = None


class TraceLimits(_Strict):
    """The limits of the stored spans of machine agents (TASK-210.18,
    ``machine/traces.py``). Each field can be null: the built-in default
    (``DEFAULT_TRACE_LIMITS``) applies.

    It is a setting of the machine harness: its stored name is
    ``machine.trace_limits``.
    """

    retention_days: Annotated[int, Field(ge=1, le=90)] | None = None
    spans_per_request: Annotated[int, Field(ge=100, le=100_000)] | None = None
    spans_per_hour: Annotated[int, Field(ge=1000, le=10_000_000)] | None = None
    spans_per_day: Annotated[int, Field(ge=1000, le=100_000_000)] | None = None
    mib_per_hour: Annotated[int, Field(ge=16, le=1_000_000)] | None = None
    agent_mib: Annotated[int, Field(ge=16, le=1_000_000)] | None = None
    install_mib: Annotated[int, Field(ge=16, le=1_000_000)] | None = None


class GeneralPatch(_Strict):
    """A change to the general settings. ``null`` returns to the default."""

    # TASK-186: the low credit warning of OpenRouter, in USD; 0 is off.
    low_credit_threshold_usd: Usd | None = None
    # TASK-293.12: the provider spend of a day above the recorded one, in USD; 0 is off.
    spend_difference_usd: Usd | None = None
    price_overrides: dict[str, PriceOverride] | None = None
    genai_prices_auto_update: bool | None = None
    # TASK-198: send the OpenRouter calls of anthropic/* models to the
    # first-party Anthropic upstream only.
    openrouter_anthropic_first_party: bool | None = None
    cache_lifetime_overrides: dict[str, CacheLifetimeEntry] | None = None
    # TASK-158: the targets of the pin notices. ``None``: no notice.
    pin_notify: PinNotifySettings | None = None
    # TASK-219: the used size of the database (MiB) above which HA shows a
    # repair issue. 0 turns the warning off.
    database_warning_mb: Annotated[int, Field(ge=0, le=10_000_000)] | None = None
    # TASK-231.1: the stall threshold of the stall watch, in ms.
    stall_threshold_ms: (
        Annotated[int, Field(ge=MIN_STALL_THRESHOLD_MS, le=MAX_STALL_THRESHOLD_MS)]
        | None
    ) = None
    # TASK-303: the true ``last_reported`` of the states; the default is off.
    true_last_reported: bool | None = None
    # TASK-223: the operator tier and note of each model, by
    # ``<provider>:<model>``.
    model_labels: (
        Annotated[dict[str, ModelLabel], Field(max_length=MAX_MODEL_LABELS)] | None
    ) = None

    @model_validator(mode="after")
    def _check(self) -> GeneralPatch:
        for key, entry in (self.cache_lifetime_overrides or {}).items():
            try:
                entry_from_data(key, entry.model_dump(mode="json"))
            except ValueError as err:
                msg = f"cache_lifetime_overrides: {err}"
                raise ValueError(msg) from None
        for key in self.model_labels or {}:
            if not MODEL_LABEL_KEY.fullmatch(key):
                msg = (
                    f"model_labels: {key!r} must be '<provider>:<model>' with "
                    "the provider openai, openrouter or anthropic, for example "
                    "'openai:gpt-6-luna'"
                )
                raise ValueError(msg)
        for key in self.price_overrides or {}:
            if not PRICE_KEY.fullmatch(key):
                msg = (
                    f"price_overrides: {key!r} must be '<price provider>:<model>', "
                    "for example 'openai:gpt-6'"
                )
                raise ValueError(msg)
        return self


class HarnessPatch(_Strict):
    """A change to the harness settings of one harness. ``null`` returns to
    the default. The descriptor of the harness names the fields that it
    takes (``HarnessDescriptor.setting_names``)."""

    # The daily budget of all agents of the harness, and the default daily
    # budget of one agent of it.
    daily_budget_usd: Usd | None = None
    agent_daily_budget_usd: Usd | None = None
    # TASK-109: the models that agents may use, as patterns of
    # ``<provider>/<model>`` (``allowed_models.py``). ``None``: each model.
    # An empty list becomes ``["*"]`` (TASK-231.5).
    allowed_models: (
        Annotated[list[AllowedModelEntry], Field(max_length=MAX_ENTRIES)] | None
    ) = None
    # TASK-210.30: the skills of a new agent. ``None``: the default of the
    # harness (``HarnessDescriptor.setting_defaults``).
    library_skills_default: (
        Annotated[list[SkillName], Field(max_length=MAX_DEFAULT_SKILLS)] | None
    ) = None
    # TASK-66.16: the retention of the audit rows and of the chat rows.
    record_retention: RecordRetention | None = None
    # TASK-210.18: the limits of the stored spans of machine agents.
    trace_limits: TraceLimits | None = None
    # TASK-210.40: more networks that the egress proxy refuses for each machine
    # agent, in CIDR form. A save writes the canonical form of each network.
    egress_refused_networks: list[str] | None = None
    # TASK-321: the standard list of developer hosts. ``None``: the built-in list,
    # also the one of a later version. An empty list is a list with no host.
    egress_standard_hosts: list[str] | None = None
    # TASK-264.2: the https address of the image of a new machine agent. An
    # origin of the option ``machine.image_origins`` can use http too.
    default_image: Annotated[str, Field(max_length=MAX_IMAGE_URL)] | None = None

    @field_validator("default_image", mode="after")
    @classmethod
    def _https_image(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return value
        value = value.strip()
        try:
            check_source(value, (info.context or {}).get(IMAGE_ORIGINS, ()))
        except FetchError as err:
            msg = f"default_image: {err.message}"
            raise ValueError(msg) from None
        return value

    @field_validator("egress_refused_networks", mode="after")
    @classmethod
    def _one_form_of_networks(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        try:
            return [str(n) for n in parse_networks(value)]
        except HostError as err:
            msg = f"egress_refused_networks: {err}"
            raise ValueError(msg) from None

    @field_validator("egress_standard_hosts", mode="after")
    @classmethod
    def _one_form_of_hosts(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        try:
            return list(parse_standard(value))
        except HostError as err:
            msg = f"egress_standard_hosts: {err}"
            raise ValueError(msg) from None

    @field_validator("allowed_models", mode="after")
    @classmethod
    def _empty_allows_each(cls, value: list[str] | None) -> list[str] | None:
        """Change an empty list to ``["*"]``: each model."""
        return list(DEFAULT_ALLOWED_MODELS) if value == [] else value

    @model_validator(mode="after")
    def _check(self) -> HarnessPatch:
        names = self.library_skills_default or []
        if len(set(names)) != len(names):
            msg = "library_skills_default: a skill is named twice"
            raise ValueError(msg)
        # ``settings.api.check_skill_names`` checks that each skill exists:
        # the shared library (TASK-230) is not known here.
        return self


@dataclass(frozen=True, slots=True)
class SettingsPatch:
    """A validated change to the settings, by setting name (scoped or
    general). ``changes`` gives the JSON values; ``None`` resets."""

    values: Mapping[str, Any]

    def changes(self) -> dict[str, Any]:
        """The settings that the request named, as JSON values."""
        return dict(self.values)


def readable(name: str, value: Any) -> Any:
    """A value of the database, as each reader gets it. The list of
    ``egress_standard_hosts`` opens hosts, so a bad one counts as an empty list
    (TASK-321), and the operator can write a new one. The other settings check
    their value at each read."""
    if split_name(name)[1] != "egress_standard_hosts":
        return value
    try:
        if not isinstance(value, list):
            msg = "it is not a list"
            raise HostError(msg)  # noqa: TRY301 - one log line for each bad value
        return list(parse_standard(map(str, value)))
    except HostError as err:
        _LOG.warning("the setting %s is not valid and counts as empty: %s", name, err)
        return []


class SettingsPatchError(ValueError):
    """A change request that is not valid. ``details`` holds the errors in
    the API format (``validation_details``)."""

    def __init__(self, details: list[dict[str, Any]]) -> None:
        self.details = details
        super().__init__(
            "; ".join(
                f"{'.'.join(str(p) for p in d['loc']) or 'settings'}: {d['msg']}"
                for d in details
            )
        )


def _details(err: ValidationError, kind: str | None) -> list[dict[str, Any]]:
    """The errors of ``err`` in the API format, with the first part of each
    location as a scoped name for a harness setting."""
    out = validation_details(err)
    if kind is not None:
        for item in out:
            loc = item["loc"]
            if loc and isinstance(loc[0], str):
                loc[0] = scoped(kind, loc[0])
    return out


def parse_patch(body: Any, *, image_origins: Collection[str] = ()) -> SettingsPatch:
    """Validate a change request: an object of setting names (scoped or
    general) to values. Raise ``SettingsPatchError``.

    A scoped name must name a registered harness and one of its harness
    settings (``HarnessDescriptor.setting_names``). Any other name is an
    error, like an extra field, but a name of ``REMOVED_SETTINGS`` has no
    effect. ``image_origins`` is the option of the machine
    harness with this name.
    """
    if not isinstance(body, Mapping):
        msg = "the body must be a JSON object"
        raise SettingsPatchError([{"loc": [], "msg": msg, "type": "dict_type"}])
    general: dict[str, Any] = {}
    by_kind: dict[str, dict[str, Any]] = {}
    details: list[dict[str, Any]] = []
    for name, value in body.items():
        if name in REMOVED_SETTINGS:
            continue
        kind, setting = split_name(str(name))
        if kind is None:
            general[setting] = value
            continue
        try:
            names = DESCRIPTORS.get(kind).setting_names()
        except UnknownKindError:
            names = ()
        if setting not in names:
            msg = f"{name} is not a setting of a harness"
            details.append({"loc": [str(name)], "msg": msg, "type": "extra_forbidden"})
            continue
        by_kind.setdefault(kind, {})[setting] = value
    values: dict[str, Any] = {}
    try:
        patch = GeneralPatch.model_validate(general)
    except ValidationError as err:
        details.extend(_details(err, None))
    else:
        data = patch.model_dump(mode="json")
        values.update({n: data[n] for n in patch.model_fields_set})
    for kind, raw in by_kind.items():
        try:
            harness = HarnessPatch.model_validate(
                raw, context={IMAGE_ORIGINS: image_origins}
            )
        except ValidationError as err:
            details.extend(_details(err, kind))
            continue
        data = harness.model_dump(mode="json")
        values.update({scoped(kind, n): data[n] for n in harness.model_fields_set})
    if details:
        raise SettingsPatchError(details)
    return SettingsPatch(values)


def validation_details(err: ValidationError) -> list[dict[str, Any]]:
    """The errors of ``err`` in the API format, without the input values."""
    return [
        {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
        for e in err.errors(include_url=False, include_input=False)
    ]


type ActorKind = Literal["person", "agent", "app"]
type HistoryAction = Literal["change", "reset", "restore", "key_set", "key_delete"]


@dataclass(frozen=True, slots=True)
class Actor:
    """Who made a settings change.

    ``kind`` is ``person`` (the management UI), ``agent`` or ``app``.
    ``id`` is the agent ID. A person has ``None``: the management UI has no
    login. An older entry can hold an HA user ID.
    """

    kind: ActorKind
    id: str | None = None


APP_ACTOR = Actor("app")
# A change through the management UI.
OPERATOR = Actor("person")


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One recorded settings change. It never holds an API key value."""

    id: int
    changed_at: str
    actor: Actor
    action: HistoryAction
    names: tuple[str, ...]
    before: dict[str, Any]
    after: dict[str, Any]
    keys_before: dict[str, bool]
    keys_after: dict[str, bool]
    restored_from: int | None
