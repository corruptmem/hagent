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

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from hagent_app.agents.definition import (
    MAX_LIBRARY_SKILLS,
    REMOVED_JOB,
    DefaultJob,
    SandboxLimits,
    SkillName,
)
from hagent_app.agents.prompts import MAX_PROMPT_CHARS
from hagent_app.common.egress_hosts import HostError, parse_networks
from hagent_app.harness.descriptor import DESCRIPTORS, UnknownKindError
from hagent_app.providers.allowed_models import (
    DEFAULT_ALLOWED_MODELS,
    MAX_ENTRIES,
    AllowedModelEntry,
)
from hagent_app.providers.cache import CacheLifetime, RequestForm, entry_from_data
from hagent_app.providers.reasoning import ReasoningEffort

USER_ID = re.compile(r"[0-9a-f]{32}")
# A notify service of HA, without the ``notify.`` domain (TASK-158).
NOTIFY_SERVICE = re.compile(r"[a-z0-9_]{1,128}")
PRICE_KEY = re.compile(r"[a-z0-9_-]+:\S+")
# The default quota of an agent workspace in MiB (design section 13.5).
DEFAULT_WORKSPACE_QUOTA_MB = 100
# The default size in characters above which the runtime summarises a tool
# result and keeps the full result in a workspace file (design section 13.6).
DEFAULT_TOOL_RESULT_THRESHOLD_CHARS = 4_000
# The default age in days after which the runtime deletes those files.
DEFAULT_TOOL_RESULT_RETENTION_DAYS = 7
# The default limit of entries (files and folders) in one agent workspace.
DEFAULT_WORKSPACE_MAX_ENTRIES = 10_000
# The built-in limits of the code sandbox (design section 19.1). The
# ``sandbox_limits`` setting and the agent definition replace each one.
DEFAULT_SANDBOX_LIMITS: dict[str, int] = {
    "cpu_seconds": 30,
    "wall_seconds": 60,
    "memory_mb": 1024,
    # Runaway guards only (TASK-187): RLIMIT_NPROC counts threads, and a
    # test runner or rg on 6 CPUs starts dozens of them. The kernel bound of
    # a run is processes x memory_mb of address space (48 GiB), so this
    # value stays low: the memory sampler of the launcher is the real bound.
    "processes": 48,
    # The private memory (RAM and swap) of all processes of one run (the
    # launcher samples it), and the address space of a worker. 2048 MiB is
    # about a third of a host with 6 GB of RAM.
    "run_memory_mb": 2048,
    "output_kb": 32,
    "runs_per_turn": 1000,
}
# The host memory guard of the sandbox (TASK-189, ``sandbox/host_guard.py``).
# The guard stops the largest one-off sandbox run when the available memory
# of the host falls below ``min_available_mb``, or when the memory pressure
# (PSI ``full avg10``, percent) passes ``pressure_percent``. 0 turns a check
# off. At 20 % pressure, all tasks of the host wait for memory for 2 s of
# each 10 s: the host swaps hard.
DEFAULT_SANDBOX_MEMORY_GUARD: dict[str, int] = {
    "min_available_mb": 256,
    "pressure_percent": 20,
}
# The least free space of the data folder (MiB) that a sandbox run leaves.
# A run does not start, and a running one stops, below it.
DEFAULT_SANDBOX_MIN_FREE_DISK_MB = 1024
# The retention of the audit and trace rows of code agents (TASK-66.16,
# ``code/retention.py``). Each value is a default of a field of the
# ``code_retention`` setting. The floors of ``CodeRetention`` keep the reads
# of the app: the rate limits of turns and the shadow overlay look back one
# day.
DEFAULT_CODE_RETENTION: dict[str, int] = {
    # Permitted reads from code in tool_audit.
    "audit_read_days": 14,
    "audit_reads_per_agent": 100_000,
    # Conversation turns: code_turns, code_turn_chats, the turn rows of
    # invocations and the goal outcomes of the turns. The cost report looks
    # back at most 366 days: the age limit keeps that window, the cap does
    # not (the cost of a pruned turn moves to the path 'none'). A cap below
    # the turns of one day changes the pacing of wakes.py, which reads the
    # turns of the last day.
    "turn_days": 400,
    "turns_per_agent": 20_000,
    # The tool call index of a turn (code_turn_tool_calls).
    "trace_days": 30,
    # The would-be writes of shadow mode (code_shadow_writes).
    "shadow_write_days": 30,
}
# The retention of the turns of live pipeline agents (TASK-219,
# ``pipeline/retention.py``). Each value is a default of a field of the
# ``pipeline_retention`` setting. One turn can hold about 1 MB (its model
# messages and tool results). The age limit equals the default window of
# the invocation records and the backtests (30 days). The cap bounds the
# turns of an agent that runs often.
DEFAULT_PIPELINE_RETENTION: dict[str, int] = {
    "turn_days": 30,
    "turns_per_agent": 500,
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
# The default limits of a backtest of a python rule (design section 10.8):
# the most matched cases, and the most clock time of the whole backtest.
DEFAULT_RULE_BACKTEST_CASES = 50
DEFAULT_RULE_BACKTEST_SECONDS = 120
# The default refusal fallback model of code agents (TASK-90): the model
# that gets a turn request that the chat model refuses. "off" turns it off.
DEFAULT_REFUSAL_FALLBACK_MODEL: dict[str, str] = {
    "provider": "openrouter",
    "model": "anthropic/claude-opus-5.5",
}
REFUSAL_FALLBACK_OFF = "off"
# The default model of each job of a code agent that models.jobs leaves
# unset, and of a sub-agent with no named model (TASK-168). "chat" uses
# the chat model of the agent. The goal verifier judges correctness, so it
# keeps the chat model. The advisor is the stronger model that the agent
# asks before a risky change, so it defaults to a model above the chat
# model.
JOB_CHAT = "chat"
_LIGHT_JOB_MODEL: dict[str, str] = {
    "provider": "openai",
    "model": "gpt-6-luna",
    "reasoning_effort": "low",
}
_ADVISOR_MODEL: dict[str, str] = {
    "provider": "openrouter",
    "model": "anthropic/claude-opus-5.5",
    "reasoning_effort": "high",
}
DEFAULT_JOB_MODELS: dict[str, dict[str, str] | str] = {
    "chat_compaction": dict(_LIGHT_JOB_MODEL),
    "advisor": dict(_ADVISOR_MODEL),
    "trajectory_judge": dict(_LIGHT_JOB_MODEL),
    "smart_search": dict(_LIGHT_JOB_MODEL),
    "file_understanding": dict(_LIGHT_JOB_MODEL),
    "goal_verify": JOB_CHAT,
    "sub_agent": dict(_LIGHT_JOB_MODEL),
}
# TASK-223: the operator label of a model (setting ``model_labels``). The
# key is ``<provider>:<model>``; a twin (the same model through another
# provider) does not share the label. The **tier** is the weight class of
# the model in the judgement of the operator: light, standard or heavy.
MODEL_LABEL_KEY = re.compile(r"(openai|openrouter|anthropic):\S{1,200}")
MODEL_TIERS = ("light", "standard", "heavy")
MAX_MODEL_LABELS = 500
MAX_MODEL_NOTE_CHARS = 200
# The suggested labels of the settings UI: the job model defaults of
# TASK-168 state the same judgement (a light model for the light jobs, a
# heavy model for the advisor). They are suggestions, never stored values:
# the operator adds them.
MODEL_LABEL_SUGGESTIONS: dict[str, dict[str, str]] = {
    f"{_LIGHT_JOB_MODEL['provider']}:{_LIGHT_JOB_MODEL['model']}": {
        "tier": "light",
        "note": "the default model of the light jobs and of a sub-agent",
    },
    f"{_ADVISOR_MODEL['provider']}:{_ADVISOR_MODEL['model']}": {
        "tier": "heavy",
        "note": "the default advisor model",
    },
}
# TASK-82.1: the default git size warning is far above normal use.
DEFAULT_REPO_GIT_WARNING_MB = 8192
# The default time (hours) of a dirty working tree of a code agent before
# the waker adds a commit reminder (TASK-82.1).
DEFAULT_COMMIT_REMINDER_HOURS = 6

# Setting scopes (TASK-208.4). A **general setting** applies to the whole
# installation: the provider settings and the UX settings. A **harness
# setting** applies to the agents of one harness. The descriptor of the
# harness names its harness settings (``HarnessDescriptor.settings``), and
# each harness has the budget settings. The store keeps a harness setting
# under its **scoped name** ``<kind>.<name>``, for example
# ``code.job_models``. A harness reads only its own scoped names.
#
# The general settings, in display order.
GENERAL_SETTINGS = (
    "low_credit_threshold_usd",
    "price_overrides",
    "genai_prices_auto_update",
    "openrouter_anthropic_first_party",
    "anthropic_max_output_tokens",
    "compaction_max_output_tokens",
    "cache_lifetime_overrides",
    "pin_notify",
    "database_warning_mb",
    # TASK-189: the memory of the host is one for all harnesses.
    "sandbox_memory_guard",
    # TASK-231.1: the stall threshold of the stall watch.
    "stall_threshold_ms",
    # TASK-223: the operator tier and note of each model.
    "model_labels",
)
# The settings that an agent cannot change, also with the manage group
# (TASK-109): the backstops of the operator. A harness setting is named
# without its kind.
OPERATOR_ONLY_SETTINGS = frozenset(
    {
        "daily_budget_usd",
        "sandbox_limits",
        "allowed_models",
        "library_skills_default",
        # TASK-158: the targets of the pin notices.
        "pin_notify",
        # TASK-186: an agent must not turn off the low credit warning.
        "low_credit_threshold_usd",
        # TASK-66.16: an agent must not shorten its own audit trail.
        "code_retention",
        # TASK-219: an agent must not shorten its own turns, nor turn off
        # the database size warning.
        "pipeline_retention",
        "database_warning_mb",
        # TASK-210.18: an agent must not change what the operator sees of it.
        "trace_limits",
        # TASK-210.40: an agent must not open a network of the home.
        "egress_refused_networks",
        # TASK-189: an agent must not turn off the host memory guard.
        "sandbox_memory_guard",
        # TASK-231.1: an agent must not hide the stalls that it causes.
        "stall_threshold_ms",
        # TASK-223: the tier is the judgement of the operator. An agent
        # must not rate the models that it chooses from.
        "model_labels",
    }
)
# The settings before TASK-208.4, and the scoped names that took their
# values. The migration ``20261209032602_harness_settings`` copies each
# stored value into each of these names, and an old history entry reads
# the same way. An empty tuple: the setting is gone (TASK-82.1, TASK-231.6).
LEGACY_SETTINGS: dict[str, tuple[str, ...]] = {
    "installation_daily_budget_usd": (
        "pipeline.daily_budget_usd",
        "code.daily_budget_usd",
    ),
    # TASK-231.6: each call of no agent pays from the budget of an agent type.
    "no_agent_daily_budget_usd": (),
    "agent_daily_budget_usd": (
        "pipeline.agent_daily_budget_usd",
        "code.agent_daily_budget_usd",
    ),
    "decision_models": ("pipeline.decision_models", "code.decision_models"),
    "default_cache_lifetime": (
        "pipeline.default_cache_lifetime",
        "code.default_cache_lifetime",
    ),
    "review_prompt": ("pipeline.review_prompt",),
    "summary_instructions": (
        "pipeline.summary_instructions",
        "code.summary_instructions",
    ),
    "workspace_quota_mb": ("pipeline.workspace_quota_mb", "code.workspace_quota_mb"),
    "workspace_max_entries": (
        "pipeline.workspace_max_entries",
        "code.workspace_max_entries",
    ),
    "tool_result_threshold_chars": ("pipeline.tool_result_threshold_chars",),
    "tool_result_retention_days": ("pipeline.tool_result_retention_days",),
    "sandbox_limits": ("pipeline.sandbox_limits", "code.sandbox_limits"),
    "sandbox_min_free_disk_mb": (
        "pipeline.sandbox_min_free_disk_mb",
        "code.sandbox_min_free_disk_mb",
    ),
    "rule_backtest_cases": ("pipeline.rule_backtest_cases",),
    "rule_backtest_seconds": ("pipeline.rule_backtest_seconds",),
    "code_agents": (),
    "max_workers": (),
    "repo_git_warning_mb": ("code.repo_git_warning_mb",),
    "refusal_fallback_model": ("code.refusal_fallback_model",),
    "job_models": ("code.job_models",),
    "allowed_models": ("pipeline.allowed_models", "code.allowed_models"),
    "library_skills_default": ("code.library_skills_default",),
    "code_retention": ("code.code_retention",),
}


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


def legacy_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """``values`` with each setting name before TASK-208.4 replaced by its
    scoped names. A scoped name in ``values`` wins over a copied value."""
    out: dict[str, Any] = {}
    for name, value in values.items():
        for target in LEGACY_SETTINGS.get(name, ()):
            out.setdefault(target, value)
    out.update({n: v for n, v in values.items() if n not in LEGACY_SETTINGS})
    return out


def legacy_names(names: Iterable[str]) -> tuple[str, ...]:
    """``names`` with each setting name before TASK-208.4 replaced by its
    scoped names."""
    out: list[str] = []
    for name in names:
        for target in LEGACY_SETTINGS.get(name, (name,)):
            if target not in out:
                out.append(target)
    return tuple(out)


Usd = Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
# TASK-195: an output token limit (``max_tokens``) of a request. Claude
# models give at most 128,000 output tokens.
OutputTokens = Annotated[int, Field(ge=1024, le=128_000)]
Rate = Annotated[float, Field(ge=0, le=100000, allow_inf_nan=False)]
Multiplier = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


def _not_blank(value: str) -> str:
    if not value.strip():
        msg = "the text is blank; use null to clear it"
        raise ValueError(msg)
    return value


PromptText = Annotated[
    str,
    Field(min_length=1, max_length=MAX_PROMPT_CHARS),
    AfterValidator(_not_blank),
]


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


class DecisionModelEntry(_Strict):
    """An extra decision model."""

    provider: Literal["openai", "openrouter"]
    model: Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S+$")]


class JobModelEntry(_Strict):
    """The default model of a job of a code agent (TASK-168)."""

    provider: Literal["openai", "openrouter", "anthropic"]
    model: Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S+$")]
    reasoning_effort: ReasoningEffort | None = None


class PinNotifySettings(_Strict):
    """The targets of the notice of a new pin of a code agent (TASK-158).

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


class SandboxMemoryGuard(_Strict):
    """The host memory guard of the sandbox (TASK-189,
    ``sandbox/host_guard.py``). Each field can be null: the built-in
    default (``DEFAULT_SANDBOX_MEMORY_GUARD``) applies. 0 turns a check off.

    It is a general setting: the memory of the host is one for all
    harnesses.
    """

    min_available_mb: Annotated[int, Field(ge=0, le=1_000_000)] | None = None
    pressure_percent: Annotated[int, Field(ge=0, le=100)] | None = None


class CodeRetention(_Strict):
    """The retention of the audit and trace rows of code agents
    (TASK-66.16, ``code/retention.py``). Each field can be null: the
    built-in default (``DEFAULT_CODE_RETENTION``) applies. A row goes when
    it is older than the days or past the count of its agent.

    It is a setting of the code harness (TASK-208.4): its stored name is
    ``code.code_retention``.
    """

    audit_read_days: Annotated[int, Field(ge=1, le=3660)] | None = None
    audit_reads_per_agent: Annotated[int, Field(ge=1000, le=100_000_000)] | None = None
    turn_days: Annotated[int, Field(ge=2, le=3660)] | None = None
    turns_per_agent: Annotated[int, Field(ge=100, le=10_000_000)] | None = None
    trace_days: Annotated[int, Field(ge=1, le=3660)] | None = None
    shadow_write_days: Annotated[int, Field(ge=2, le=3660)] | None = None


class PipelineRetention(_Strict):
    """The retention of the turns of live pipeline agents (TASK-219,
    ``pipeline/retention.py``). Each field can be null: the built-in
    default (``DEFAULT_PIPELINE_RETENTION``) applies. A turn goes when it is
    older than ``turn_days``, or past the newest ``turns_per_agent`` turns
    of its agent. The cap never deletes a turn of the last day.

    It is a setting of the pipeline harness: its stored name is
    ``pipeline.pipeline_retention``.
    """

    turn_days: Annotated[int, Field(ge=1, le=3660)] | None = None
    turns_per_agent: Annotated[int, Field(ge=10, le=10_000_000)] | None = None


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
    price_overrides: dict[str, PriceOverride] | None = None
    genai_prices_auto_update: bool | None = None
    # TASK-198: send the OpenRouter calls of anthropic/* models to the
    # first-party Anthropic upstream only.
    openrouter_anthropic_first_party: bool | None = None
    # TASK-195: the ``max_tokens`` of the requests of a direct Anthropic
    # chat model, and of its on-demand compaction requests.
    anthropic_max_output_tokens: OutputTokens | None = None
    compaction_max_output_tokens: OutputTokens | None = None
    cache_lifetime_overrides: dict[str, CacheLifetimeEntry] | None = None
    # TASK-158: the targets of the pin notices. ``None``: no notice.
    pin_notify: PinNotifySettings | None = None
    # TASK-219: the used size of the database (MiB) above which HA shows a
    # repair issue. 0 turns the warning off.
    database_warning_mb: Annotated[int, Field(ge=0, le=10_000_000)] | None = None
    # TASK-189: the host memory guard of the sandbox.
    sandbox_memory_guard: SandboxMemoryGuard | None = None
    # TASK-231.1: the stall threshold of the stall watch, in ms.
    stall_threshold_ms: (
        Annotated[int, Field(ge=MIN_STALL_THRESHOLD_MS, le=MAX_STALL_THRESHOLD_MS)]
        | None
    ) = None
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
    # TASK-168: the default model of each job that ``models.jobs`` leaves
    # unset, and of a sub-agent (``sub_agent``): a model, or "chat". A job
    # that the map does not name keeps its built-in default
    # (``DEFAULT_JOB_MODELS``).
    job_models: dict[DefaultJob, JobModelEntry | Literal["chat"]] | None = None
    decision_models: list[DecisionModelEntry] | None = Field(
        default=None, max_length=100
    )
    # The refusal fallback model (TASK-90): a model, or "off".
    refusal_fallback_model: DecisionModelEntry | Literal["off"] | None = None
    default_cache_lifetime: CacheLifetime | None = None
    review_prompt: PromptText | None = None
    summary_instructions: PromptText | None = None
    workspace_quota_mb: Annotated[int, Field(ge=1, le=100_000)] | None = None
    workspace_max_entries: Annotated[int, Field(ge=100, le=1_000_000)] | None = None
    tool_result_threshold_chars: Annotated[int, Field(ge=500, le=1_000_000)] | None = (
        None
    )
    tool_result_retention_days: Annotated[int, Field(ge=1, le=365)] | None = None
    # The default limits of the code sandbox (design section 19.1). Each
    # field of the object can be null: the built-in default applies.
    sandbox_limits: SandboxLimits | None = None
    sandbox_min_free_disk_mb: Annotated[int, Field(ge=100, le=1_000_000)] | None = None
    # The limits of a backtest of a python rule (design section 10.8).
    rule_backtest_cases: Annotated[int, Field(ge=1, le=1000)] | None = None
    rule_backtest_seconds: Annotated[int, Field(ge=10, le=3600)] | None = None
    # The git size warning of an agent repository (design-code-first 5.3).
    repo_git_warning_mb: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    # TASK-82.1: the dirty time of a working tree before a commit reminder.
    commit_reminder_hours: Annotated[int, Field(ge=1, le=168)] | None = None
    # TASK-115: the library skills of a new agent. ``None``: the built-in
    # default set (``skills_library.DEFAULT_LIBRARY_SKILLS``).
    library_skills_default: (
        Annotated[list[SkillName], Field(max_length=MAX_LIBRARY_SKILLS)] | None
    ) = None
    # TASK-66.16: the retention of the audit and trace rows of code agents.
    code_retention: CodeRetention | None = None
    # TASK-219: the retention of the turns of live pipeline agents.
    pipeline_retention: PipelineRetention | None = None
    # TASK-210.18: the limits of the stored spans of machine agents.
    trace_limits: TraceLimits | None = None
    # TASK-210.40: more networks that the egress proxy refuses for each machine
    # agent, in CIDR form. A save writes the canonical form of each network.
    egress_refused_networks: list[str] | None = None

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

    @field_validator("allowed_models", mode="after")
    @classmethod
    def _empty_allows_each(cls, value: list[str] | None) -> list[str] | None:
        """Change an empty list to ``["*"]``: each model."""
        return list(DEFAULT_ALLOWED_MODELS) if value == [] else value

    @field_validator("job_models", mode="before")
    @classmethod
    def _drop_removed_job(cls, value: Any) -> Any:
        """Drop the removed job ``compaction`` (TASK-174): an old client or
        an old stored row can still name it."""
        if isinstance(value, dict) and REMOVED_JOB in value:
            return {k: v for k, v in value.items() if k != REMOVED_JOB}
        return value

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


def parse_patch(body: Any) -> SettingsPatch:
    """Validate a change request: an object of setting names (scoped or
    general) to values. Raise ``SettingsPatchError``.

    A scoped name must name a registered harness and one of its harness
    settings (``HarnessDescriptor.setting_names``). Any other name is an
    error, like an extra field.
    """
    if not isinstance(body, Mapping):
        msg = "the body must be a JSON object"
        raise SettingsPatchError([{"loc": [], "msg": msg, "type": "dict_type"}])
    general: dict[str, Any] = {}
    by_kind: dict[str, dict[str, Any]] = {}
    details: list[dict[str, Any]] = []
    for name, value in body.items():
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
            harness = HarnessPatch.model_validate(raw)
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
    ``id`` is the HA user ID or the agent ID, or ``None`` when the app does
    not know it.
    """

    kind: ActorKind
    id: str | None = None


APP_ACTOR = Actor("app")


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
