"""The settings component.

``SettingsComponent`` owns the settings store and its management routes
(``api.py``). Put it before ``ProvidersComponent`` in
``default_components()``: the providers read their keys and budgets from it
when they start.

Other areas use these things:

- ``keys``: the ``KeySource`` of the providers (``keys.py``).
- ``providers_config(base)``: ``base`` with the general provider settings
  (price overrides, auto-update choice, routing, cache lifetime table) in
  place of the option values.
- ``harness(kind)``: the harness settings of one harness
  (``HarnessSettings``, TASK-208.4). A harness reads only its own. The
  surface reads them for an agent with ``for_agent(agent_id)``.
- the general settings: ``low_credit_threshold_usd``, ``pin_targets``
  and ``model_labels``.

``subscribe(fn)`` calls ``fn`` after each change.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import DefaultJob, ModelRef
from hagent_app.agents.prompts import PromptName
from hagent_app.common.egress_hosts import HostError, IPNetwork, parse_network
from hagent_app.harness.descriptor import (
    BUDGET_SETTINGS,
    DESCRIPTORS,
    UnknownKindError,
)
from hagent_app.harness.kinds import DEFAULT_KIND
from hagent_app.pins.notify import PinTargets
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS, model_allowed
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.credits import DEFAULT_LOW_CREDIT_THRESHOLD_USD
from hagent_app.settings.api import SettingsApi
from hagent_app.settings.keys import SettingsKeySource
from hagent_app.settings.model import (
    DEFAULT_CODE_RETENTION,
    DEFAULT_COMMIT_REMINDER_HOURS,
    DEFAULT_DATABASE_WARNING_MB,
    DEFAULT_JOB_MODELS,
    DEFAULT_PIPELINE_RETENTION,
    DEFAULT_REFUSAL_FALLBACK_MODEL,
    DEFAULT_REPO_GIT_WARNING_MB,
    DEFAULT_RULE_BACKTEST_CASES,
    DEFAULT_RULE_BACKTEST_SECONDS,
    DEFAULT_SANDBOX_MEMORY_GUARD,
    DEFAULT_STALL_THRESHOLD_MS,
    DEFAULT_TRACE_LIMITS,
    REFUSAL_FALLBACK_OFF,
    scoped,
)
from hagent_app.settings.service import Listener, SettingsService
from hagent_app.skills_library import DEFAULT_LIBRARY_SKILLS, SharedNames

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents


_LOG = logging.getLogger(__name__)


class SettingsNotStartedError(RuntimeError):
    """The settings component is not started."""


class SettingsComponent:
    """The settings store and its routes. See the module docstring."""

    name = "settings"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        self._events = events
        self._env = env
        self._service: SettingsService | None = None
        self._keys: SettingsKeySource | None = None
        self._base: ProvidersConfig | None = None
        self._pending: list[Listener] = []
        # Calls that run once, after the start read the stored values. A
        # component that starts before the settings (the diagnostics) reads
        # its setting there.
        self._loaded: list[Callable[[], None]] = []
        self._ha_token = ""
        self._harnesses: dict[str, HarnessSettings] = {}
        # The kind of an agent (the agents component, TASK-208.4). Unknown
        # agents read as the default kind.
        self.kind_of: Callable[[str], str] = lambda _agent_id: DEFAULT_KIND
        # Whether the app knows a model (the providers component, TASK-157).
        # A save of a model setting refuses a model that it does not know.
        self.model_known: Callable[[str, str], bool] | None = None
        # The names of the shared skills (the skills component, TASK-230).
        self.shared_skills: SharedNames | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes under ``/api/settings``."""
        return SettingsApi(self).routes()

    async def start(self, ctx: AppContext) -> None:
        self._ha_token = ctx.config.ha_token
        self._base = ctx.config.section("providers", ProvidersConfig)
        service = SettingsService(ctx.db)
        await service.load()
        for listener in self._pending:
            service.subscribe(listener)
        self._pending.clear()
        self._keys = SettingsKeySource(service, self._base, self._env)
        self._service = service
        for call in self._loaded:
            try:
                call()
            except Exception:
                _LOG.exception("a settings load call failed")

    async def stop(self) -> None:
        self._service = None

    def service(self) -> SettingsService:
        if self._service is None:
            raise SettingsNotStartedError(self.name)
        return self._service

    def secret_values(self) -> list[str]:
        """The secret values of the installation: the HA access token and
        every API key (stored, environment and options, also shadowed).

        Inspect and the ``manage`` read tools replace each of them in their
        results (task-31.2 review L3). Before start, the list is empty.
        """
        values = [self._ha_token]
        if self._keys is not None:
            values.extend(self._keys.all_values())
        return [v for v in values if v]

    @property
    def keys(self) -> SettingsKeySource:
        if self._keys is None:
            raise SettingsNotStartedError(self.name)
        return self._keys

    @property
    def base(self) -> ProvidersConfig:
        if self._base is None:
            raise SettingsNotStartedError(self.name)
        return self._base

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener`` with the changed names after each change."""
        if self._service is None:
            self._pending.append(listener)
            return lambda: self._pending.remove(listener)
        return self._service.subscribe(listener)

    def when_loaded(self, call: Callable[[], None]) -> None:
        """Run ``call`` after the start read the stored values: at once
        when the settings run."""
        if self._service is not None:
            call()
            return
        self._loaded.append(call)

    def harness(self, kind: str) -> HarnessSettings:
        """The harness settings of ``kind`` (TASK-208.4)."""
        found = self._harnesses.get(kind)
        if found is None:
            found = self._harnesses[kind] = HarnessSettings(self, kind)
        return found

    def for_agent(self, agent_id: str) -> HarnessSettings:
        """The harness settings of the harness of ``agent_id``
        (``kind_of``)."""
        return self.harness(self.kind_of(agent_id))

    def stored(self, name: str) -> Any:
        """The stored value of a setting (scoped or general), or ``None``,
        also before start."""
        return None if self._service is None else self._service.stored(name)

    def low_credit_threshold_usd(self) -> float:
        """The ``low_credit_threshold_usd`` setting (TASK-186), else the
        default (also before start). 0 turns the warning off."""
        value = self.stored("low_credit_threshold_usd")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        return DEFAULT_LOW_CREDIT_THRESHOLD_USD

    def database_warning_mb(self) -> int:
        """The ``database_warning_mb`` setting (TASK-219), else the default
        (also before start). 0 turns the warning off."""
        value = _int(self.stored("database_warning_mb"))
        return DEFAULT_DATABASE_WARNING_MB if value is None else value

    def stall_threshold_ms(self) -> int:
        """The ``stall_threshold_ms`` setting (TASK-231.1), else the
        default (also before start)."""
        value = _int(self.stored("stall_threshold_ms"))
        return DEFAULT_STALL_THRESHOLD_MS if value is None else value

    def sandbox_memory_guard(self) -> dict[str, int]:
        """The ``sandbox_memory_guard`` setting (TASK-189): each field of
        the stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_SANDBOX_MEMORY_GUARD)
        stored = self.stored("sandbox_memory_guard")
        if isinstance(stored, dict):
            for name, value in stored.items():
                if name in values and isinstance(value, int):
                    values[name] = value
        return values

    def model_labels(self) -> dict[str, dict[str, str]]:
        """The ``model_labels`` setting (TASK-223): the operator tier and
        note of each model, by ``<provider>:<model>``. Empty when it is not
        set (also before start). Each label holds only the fields that the
        operator set."""
        stored = self.stored("model_labels")
        if not isinstance(stored, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for key, label in stored.items():
            if isinstance(label, dict):
                out[str(key)] = {
                    k: v
                    for k, v in label.items()
                    if k in {"tier", "note"} and isinstance(v, str)
                }
        return out

    def pin_targets(self) -> PinTargets:
        """The ``pin_notify`` setting (TASK-158): the targets of the notice
        of a new pin. No stored value (also before start): no target."""
        value = self.stored("pin_notify")
        if not isinstance(value, dict):
            return PinTargets()
        return PinTargets(
            users=tuple(str(u) for u in value.get("users") or ()),
            services=tuple(str(s) for s in value.get("services") or ()),
        )

    def providers_config(self, base: ProvidersConfig | None = None) -> ProvidersConfig:
        """``base`` (the option section) with the general provider settings
        applied. The budgets, the decision models and the default cache
        lifetime are harness settings: the providers read them through
        ``harness`` and ``for_agent``. ``decision_models`` holds the extra
        decision models of each harness that has the setting, so that the
        decision client knows each of them. The check of a call of an agent
        reads only the decision models of its own harness
        (``ProvidersComponent.harness_decision_models``)."""
        base = base or self.base
        service = self.service()
        changes: dict[str, Any] = {}
        for name in (
            "price_overrides",
            "genai_prices_auto_update",
            "openrouter_anthropic_first_party",
            "anthropic_max_output_tokens",
            "compaction_max_output_tokens",
            "cache_lifetime_overrides",
        ):
            value = service.stored(name)
            if value is not None:
                changes[name] = value
        models: list[Mapping[str, Any]] = []
        for descriptor in DESCRIPTORS:
            if "decision_models" not in descriptor.setting_names():
                continue
            for entry in self.harness(descriptor.kind).decision_models(base):
                if entry not in models:
                    models.append(entry)
        changes["decision_models"] = models
        return dataclasses.replace(base, **changes)

    def base_or_default(self) -> ProvidersConfig:
        return self._base if self._base is not None else ProvidersConfig()

    def publish_change(self) -> None:
        """Send the ``settings`` / ``updated`` change event (no data)."""
        if self._events is not None:
            self._events.publish("settings", "updated", "settings")


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _usd(value: Any) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    return None


class HarnessSettings:
    """The harness settings of one harness (TASK-208.4), as the harness
    and the surface read them.

    Each read takes the scoped name ``<kind>.<name>``. A setting that the
    descriptor of the kind does not name reads as not stored, so a harness
    reads only its own settings, and the built-in default applies. Before
    start, each read gives the default.
    """

    def __init__(self, component: SettingsComponent, kind: str) -> None:
        self._component = component
        self.kind = kind
        # The last parsed ``egress_refused_networks``: the proxy reads it at
        # each check.
        self._networks_key: tuple[bool, tuple[str, ...]] = (True, ())
        self._networks: tuple[IPNetwork, ...] = ()

    def _names(self) -> tuple[str, ...]:
        try:
            return DESCRIPTORS.get(self.kind).setting_names()
        except UnknownKindError:
            return BUDGET_SETTINGS

    def stored(self, name: str) -> Any:
        """The stored value of the harness setting ``name``, or ``None``."""
        if name not in self._names():
            return None
        return self._component.stored(scoped(self.kind, name))

    def daily_budget_usd(self) -> float:
        """The daily budget of all agents of the harness: the stored value,
        else the option ``installation_daily_budget_usd``."""
        value = _usd(self.stored("daily_budget_usd"))
        if value is not None:
            return value
        return self._component.base_or_default().installation_daily_budget_usd

    def agent_daily_budget_usd(self) -> float:
        """The default daily budget of one agent of the harness: the stored
        value, else the option ``agent_daily_budget_usd``."""
        value = _usd(self.stored("agent_daily_budget_usd"))
        if value is not None:
            return value
        return self._component.base_or_default().agent_daily_budget_usd

    def default_cache_lifetime(self) -> str | None:
        """The prompt cache lifetime of a definition that names none: the
        stored value, else the option ``default_cache_lifetime``."""
        value = self.stored("default_cache_lifetime")
        if isinstance(value, str):
            return value
        return self._component.base_or_default().default_cache_lifetime

    def decision_models(
        self, base: ProvidersConfig | None = None
    ) -> list[Mapping[str, Any]]:
        """The extra decision models: the stored list, else the option."""
        value = self.stored("decision_models")
        if isinstance(value, list):
            return [dict(v) for v in value if isinstance(v, Mapping)]
        base = base or self._component.base_or_default()
        return [dict(m) for m in base.decision_models]

    def prompt_text(self, name: PromptName) -> str | None:
        """The stored text of a prompt (``agents/prompts.py``), or ``None``:
        the built-in default applies."""
        value = self.stored(name)
        return value if isinstance(value, str) else None

    def workspace_quota_mb(self) -> int | None:
        """The stored ``workspace_quota_mb``, or ``None``."""
        return _int(self.stored("workspace_quota_mb"))

    def workspace_max_entries(self) -> int | None:
        """The stored ``workspace_max_entries``, or ``None``."""
        return _int(self.stored("workspace_max_entries"))

    def tool_result_threshold_chars(self) -> int | None:
        """The stored ``tool_result_threshold_chars``, or ``None``."""
        return _int(self.stored("tool_result_threshold_chars"))

    def tool_result_retention_days(self) -> int | None:
        """The stored ``tool_result_retention_days``, or ``None``."""
        return _int(self.stored("tool_result_retention_days"))

    def sandbox_limits(self) -> dict[str, Any]:
        """The stored ``sandbox_limits``, or an empty object."""
        value = self.stored("sandbox_limits")
        return dict(value) if isinstance(value, dict) else {}

    def sandbox_min_free_disk_mb(self) -> int | None:
        """The stored ``sandbox_min_free_disk_mb``, or ``None``."""
        return _int(self.stored("sandbox_min_free_disk_mb"))

    def rule_backtest_limits(self) -> tuple[int, int]:
        """The case limit and the time budget of a python rule backtest:
        the stored settings, else the built-in defaults."""
        cases = _int(self.stored("rule_backtest_cases"))
        seconds = _int(self.stored("rule_backtest_seconds"))
        return (
            DEFAULT_RULE_BACKTEST_CASES if cases is None else cases,
            DEFAULT_RULE_BACKTEST_SECONDS if seconds is None else seconds,
        )

    def repo_git_warning_mb(self) -> int:
        """The ``repo_git_warning_mb`` setting, else the default."""
        value = _int(self.stored("repo_git_warning_mb"))
        return DEFAULT_REPO_GIT_WARNING_MB if value is None else value

    def commit_reminder_hours(self) -> int:
        """The ``commit_reminder_hours`` setting (TASK-82.1), else the
        default."""
        value = _int(self.stored("commit_reminder_hours"))
        return DEFAULT_COMMIT_REMINDER_HOURS if value is None else value

    def code_retention(self) -> dict[str, int]:
        """The ``code_retention`` setting (TASK-66.16): each field of the
        stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_CODE_RETENTION)
        stored = self.stored("code_retention")
        if isinstance(stored, dict):
            for name, value in stored.items():
                if name in values and isinstance(value, int):
                    values[name] = value
        return values

    def pipeline_retention(self) -> dict[str, int]:
        """The ``pipeline_retention`` setting (TASK-219): each field of the
        stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_PIPELINE_RETENTION)
        stored = self.stored("pipeline_retention")
        if isinstance(stored, dict):
            for name, value in stored.items():
                if name in values and isinstance(value, int):
                    values[name] = value
        return values

    def egress_refused_networks(self) -> tuple[IPNetwork, ...]:
        """The ``egress_refused_networks`` setting (TASK-210.40): the stored
        networks, else none. A save checks each network, so a bad stored
        network is rare. The read drops it, keeps the others and logs one
        warning for each change of the stored value."""
        stored = self.stored("egress_refused_networks")
        if stored is None:
            return ()
        listed = isinstance(stored, list)
        key = tuple(str(t) for t in stored) if listed else (repr(stored),)
        if (listed, key) != self._networks_key:
            found: list[IPNetwork] = []
            dropped = 0
            for text in key if listed else ():
                try:
                    found.append(parse_network(text))
                except HostError:
                    dropped += 1
            if not listed:
                _LOG.warning(
                    "the setting egress_refused_networks is not a list: "
                    "the egress proxy refuses no more networks"
                )
            elif dropped:
                _LOG.warning(
                    "the setting egress_refused_networks has %d bad networks: "
                    "the egress proxy ignores them",
                    dropped,
                )
            self._networks_key, self._networks = (listed, key), tuple(found)
        return self._networks

    def trace_limits(self) -> dict[str, int]:
        """The ``trace_limits`` setting (TASK-210.18): each field of the
        stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_TRACE_LIMITS)
        stored = self.stored("trace_limits")
        if isinstance(stored, dict):
            for name, value in stored.items():
                if name in values and isinstance(value, int):
                    values[name] = value
        return values

    def allowed_models(self) -> tuple[str, ...]:
        """The ``allowed_models`` setting (TASK-109): the stored patterns,
        else ``DEFAULT_ALLOWED_MODELS`` (each model)."""
        value = self.stored("allowed_models")
        if isinstance(value, list) and value:
            return tuple(str(v) for v in value)
        return DEFAULT_ALLOWED_MODELS

    def refusal_fallback_model(self) -> ModelRef | None:
        """The ``refusal_fallback_model`` setting (TASK-90): the stored
        model, else the default. ``None`` when the harness has no such
        setting, when the setting is ``off``, or when ``allowed_models``
        does not allow the model."""
        if "refusal_fallback_model" not in self._names():
            return None
        value = self.stored("refusal_fallback_model")
        if value == REFUSAL_FALLBACK_OFF:
            return None
        data = value if isinstance(value, dict) else DEFAULT_REFUSAL_FALLBACK_MODEL
        if not model_allowed(self.allowed_models(), data["provider"], data["model"]):
            # TASK-109: a fallback model out of the allowed models is off, so
            # a narrowed list does not stop each turn.
            return None
        return ModelRef.model_validate(
            {"provider": data["provider"], "model": data["model"]}
        )

    def job_model(self, job: DefaultJob) -> ModelRef | None:
        """The ``job_models`` entry of ``job`` (TASK-168): the stored entry,
        else the built-in default. ``None`` when the entry is ``"chat"``, or
        when the harness has no ``job_models`` setting: the job then uses
        the chat model. ``agents/job_models.py`` checks that the app can use
        the model."""
        if "job_models" not in self._names():
            return None
        stored = self.stored("job_models")
        value = stored.get(job) if isinstance(stored, dict) else None
        if value is None:
            value = DEFAULT_JOB_MODELS.get(job)
        if not isinstance(value, dict):
            return None
        return ModelRef.model_validate(
            {
                "provider": value["provider"],
                "model": value["model"],
                "reasoning_effort": value.get("reasoning_effort"),
            }
        )

    def library_skills_default(self) -> tuple[str, ...]:
        """The ``library_skills_default`` setting (TASK-115): the stored
        names, else ``DEFAULT_LIBRARY_SKILLS``. An empty stored list gives
        no library skill."""
        value = self.stored("library_skills_default")
        if isinstance(value, list):
            return tuple(str(v) for v in value)
        try:
            own = DESCRIPTORS.get(self.kind).setting_defaults
        except UnknownKindError:
            own = {}
        found = own.get("library_skills_default")
        return tuple(found) if found is not None else DEFAULT_LIBRARY_SKILLS
