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
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from hagent_app.agents.definition import MAX_LIBRARY_SKILLS, SandboxLimits, SkillName
from hagent_app.agents.prompts import MAX_PROMPT_CHARS
from hagent_app.providers.allowed_models import MAX_ENTRIES, AllowedModelEntry
from hagent_app.providers.cache import CacheLifetime, RequestForm, entry_from_data
from hagent_app.skills_library import unknown_names

USER_ID = re.compile(r"[0-9a-f]{32}")
MOBILE_SERVICE = re.compile(r"mobile_app_[a-z0-9_]+")
# A notify service of HA, without the ``notify.`` domain (TASK-158).
NOTIFY_SERVICE = re.compile(r"[a-z0-9_]{1,128}")
PRICE_KEY = re.compile(r"[a-z0-9_-]+:\S+")
MAX_APPROVAL_TIMEOUT = 3600.0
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
    "processes": 8,
    "run_memory_mb": 4096,
    "output_kb": 32,
    "runs_per_turn": 1000,
}
# The least free space of the data folder (MiB) that a sandbox run leaves.
# A run does not start, and a running one stops, below it.
DEFAULT_SANDBOX_MIN_FREE_DISK_MB = 1024
# The most resident workers of code agents (design-code-first 23). The
# least recently used worker stops first.
DEFAULT_MAX_WORKERS = 4
# The git size of an agent repository (MiB) above which the app warns
# (design-code-first 5.3, TASK-66.20).
DEFAULT_REPO_GIT_WARNING_MB = 512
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
# The default judge model of the guarded paths of code agents (TASK-109):
# the first built-in decision model, a low-cost classifier model. Only the
# operator sets ``guard_judge_model``; no agent chooses its own judge.
DEFAULT_GUARD_JUDGE_MODEL: dict[str, str] = {
    "provider": "openai",
    "model": "gpt-6-luna",
}

# The names of the settings in SettingsPatch, in display order.
SETTING_NAMES = (
    "installation_daily_budget_usd",
    "agent_daily_budget_usd",
    "price_overrides",
    "genai_prices_auto_update",
    "decision_models",
    "approvals",
    "default_cache_lifetime",
    "cache_lifetime_overrides",
    "review_prompt",
    "summary_instructions",
    "workspace_quota_mb",
    "tool_result_threshold_chars",
    "tool_result_retention_days",
    "workspace_max_entries",
    "sandbox_limits",
    "sandbox_min_free_disk_mb",
    "rule_backtest_cases",
    "rule_backtest_seconds",
    "code_agents",
    "max_workers",
    "repo_git_warning_mb",
    "refusal_fallback_model",
    "allowed_models",
    "guard_judge_model",
    "library_skills_default",
    "pin_notify",
)
# The settings that only a person changes (design-code-first section 17).
# An agent cannot change them, also with the manage group and approval.
PERSON_ONLY_SETTINGS = frozenset({"code_agents"})
# The backstops of the operator (TASK-109): the installation budget, the
# approvals, the sandbox limits and the allowed models. An agent cannot
# change them, also with the manage group and approval.
OPERATOR_ONLY_SETTINGS = frozenset(
    {
        "installation_daily_budget_usd",
        "approvals",
        "sandbox_limits",
        "allowed_models",
        "guard_judge_model",
        "library_skills_default",
        # TASK-158: the targets of the pin notices.
        "pin_notify",
    }
)

Usd = Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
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


class ApprovalSettings(_Strict):
    """The approvers, their notify services and the time limit.

    The checks match ``ApprovalsConfig`` of the approvals area (task-16):

    - ``approvers``: HA user IDs (32 hexadecimal characters). They get a
      phone notification.
    - ``api_approvers``: the API-only approvers (TASK-144): HA user IDs
      that answer only through the management API. They get no
      notification. A user cannot be in both lists.
    - ``notify_services``: for an approver, an explicit list of mobile app
      notify services (``notify.mobile_app_<device>``). It replaces the
      default notify chain of that approver.
    - ``timeout_seconds``: how long an agent turn waits for an answer.
    """

    approvers: list[str] = Field(default_factory=list, max_length=50)
    api_approvers: list[str] = Field(default_factory=list, max_length=50)
    notify_services: dict[str, list[str]] = Field(default_factory=dict)
    timeout_seconds: Annotated[
        float, Field(gt=0, le=MAX_APPROVAL_TIMEOUT, allow_inf_nan=False)
    ] = 300.0

    @model_validator(mode="after")
    def _check(self) -> ApprovalSettings:
        for user_id in self.approvers:
            if not USER_ID.fullmatch(user_id):
                msg = f"approvers: {user_id!r} is not an HA user ID"
                raise ValueError(msg)
        if len(set(self.approvers)) != len(self.approvers):
            msg = "approvers: each user can appear once"
            raise ValueError(msg)
        self._check_api_approvers()
        cleaned: dict[str, list[str]] = {}
        for user_id, services in self.notify_services.items():
            if user_id in self.api_approvers:
                msg = (
                    f"notify_services: {user_id!r} is an API-only approver. "
                    "It gets no notification"
                )
                raise ValueError(msg)
            if user_id not in self.approvers:
                msg = f"notify_services: {user_id!r} is not an approver"
                raise ValueError(msg)
            if not services:
                msg = "notify_services: each list needs at least one service"
                raise ValueError(msg)
            names = []
            for service in services:
                name = service.removeprefix("notify.")
                if not MOBILE_SERVICE.fullmatch(name):
                    msg = (
                        f"notify_services: {service!r} is not a mobile app notify "
                        "service (notify.mobile_app_<device>)"
                    )
                    raise ValueError(msg)
                names.append(name)
            cleaned[user_id] = names
        object.__setattr__(self, "notify_services", cleaned)
        return self

    def _check_api_approvers(self) -> None:
        for user_id in self.api_approvers:
            if not USER_ID.fullmatch(user_id):
                msg = f"api_approvers: {user_id!r} is not an HA user ID"
                raise ValueError(msg)
            if user_id in self.approvers:
                msg = f"api_approvers: {user_id!r} is also in approvers"
                raise ValueError(msg)
        if len(set(self.api_approvers)) != len(self.api_approvers):
            msg = "api_approvers: each user can appear once"
            raise ValueError(msg)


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


class SettingsPatch(_Strict):
    """A change to the settings. A field set to ``null`` returns to the default."""

    installation_daily_budget_usd: Usd | None = None
    agent_daily_budget_usd: Usd | None = None
    price_overrides: dict[str, PriceOverride] | None = None
    genai_prices_auto_update: bool | None = None
    decision_models: list[DecisionModelEntry] | None = Field(
        default=None, max_length=100
    )
    approvals: ApprovalSettings | None = None
    default_cache_lifetime: CacheLifetime | None = None
    cache_lifetime_overrides: dict[str, CacheLifetimeEntry] | None = None
    review_prompt: PromptText | None = None
    summary_instructions: PromptText | None = None
    workspace_quota_mb: Annotated[int, Field(ge=1, le=100_000)] | None = None
    tool_result_threshold_chars: Annotated[int, Field(ge=500, le=1_000_000)] | None = (
        None
    )
    workspace_max_entries: Annotated[int, Field(ge=100, le=1_000_000)] | None = None
    tool_result_retention_days: Annotated[int, Field(ge=1, le=365)] | None = None
    # The default limits of the code sandbox (design section 19.1). Each
    # field of the object can be null: the built-in default applies.
    sandbox_limits: SandboxLimits | None = None
    sandbox_min_free_disk_mb: Annotated[int, Field(ge=100, le=1_000_000)] | None = None
    # The limits of a backtest of a python rule (design section 10.8).
    rule_backtest_cases: Annotated[int, Field(ge=1, le=1000)] | None = None
    rule_backtest_seconds: Annotated[int, Field(ge=10, le=3600)] | None = None
    # The feature flag of code-first agents (design-code-first section 17).
    # Off by default: the app then makes no code agent.
    code_agents: bool | None = None
    # The most resident workers of code agents (design-code-first 23).
    max_workers: Annotated[int, Field(ge=1, le=32)] | None = None
    # The git size warning of an agent repository (design-code-first 5.3).
    repo_git_warning_mb: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    # The refusal fallback model of code agents (TASK-90): a model, or "off".
    refusal_fallback_model: DecisionModelEntry | Literal["off"] | None = None
    # TASK-109: the judge model of the guarded paths of code agents.
    guard_judge_model: DecisionModelEntry | None = None
    # TASK-109: the models that agents may use, as patterns of
    # ``<provider>/<model>`` (``allowed_models.py``). ``None``: each model.
    allowed_models: (
        Annotated[list[AllowedModelEntry], Field(min_length=1, max_length=MAX_ENTRIES)]
        | None
    ) = None

    # TASK-115: the library skills of a new code agent. ``None``: the
    # built-in default set (``skills_library.DEFAULT_LIBRARY_SKILLS``).
    library_skills_default: (
        Annotated[list[SkillName], Field(max_length=MAX_LIBRARY_SKILLS)] | None
    ) = None
    # TASK-158: the targets of the pin notices. ``None``: no notice.
    pin_notify: PinNotifySettings | None = None

    @model_validator(mode="after")
    def _check(self) -> SettingsPatch:
        for key, entry in (self.cache_lifetime_overrides or {}).items():
            try:
                entry_from_data(key, entry.model_dump(mode="json"))
            except ValueError as err:
                msg = f"cache_lifetime_overrides: {err}"
                raise ValueError(msg) from None
        names = self.library_skills_default or []
        if len(set(names)) != len(names):
            msg = "library_skills_default: a skill is named twice"
            raise ValueError(msg)
        unknown = unknown_names(names)
        if unknown:
            msg = (
                f"library_skills_default: the skill library has no skill {unknown[0]!r}"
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

    def changes(self) -> dict[str, Any]:
        """The fields that the request named, as JSON values (``None`` resets)."""
        data = self.model_dump(mode="json")
        return {name: data[name] for name in self.model_fields_set}


def parse_patch(body: Any) -> SettingsPatch:
    """Validate a change request. Raise ``ValidationError``."""
    return SettingsPatch.model_validate(body)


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


@dataclass(frozen=True, slots=True)
class Approvals:
    """The approval settings in the form that the approvals area reads."""

    approvers: tuple[str, ...]
    timeout_seconds: float
    notify_services: dict[str, list[str]] = field(default_factory=dict)
    api_approvers: tuple[str, ...] = ()
