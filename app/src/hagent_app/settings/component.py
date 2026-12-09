"""The settings component.

``SettingsComponent`` owns the settings store and its management routes
(``api.py``). Put it before ``ProvidersComponent`` in
``default_components()``: the providers read their keys and budgets from it
when they start.

Other areas use three things:

- ``keys``: the ``KeySource`` of the providers (``keys.py``).
- ``providers_config(base)``: ``base`` with the user's budgets, price
  overrides, auto-update choice, decision models and cache lifetime
  settings in place of the option values.
- ``prompt_text(name)``: the stored review prompt or summary instructions,
  or ``None``.

``subscribe(fn)`` calls ``fn`` after each change.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import DefaultJob, ModelRef
from hagent_app.agents.prompts import PromptName
from hagent_app.pins.notify import PinTargets
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS, model_allowed
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.credits import DEFAULT_LOW_CREDIT_THRESHOLD_USD
from hagent_app.settings.api import SettingsApi
from hagent_app.settings.keys import SettingsKeySource
from hagent_app.settings.model import (
    DEFAULT_CODE_RETENTION,
    DEFAULT_JOB_MODELS,
    DEFAULT_MAX_WORKERS,
    DEFAULT_REFUSAL_FALLBACK_MODEL,
    DEFAULT_REPO_GIT_WARNING_MB,
    DEFAULT_RULE_BACKTEST_CASES,
    DEFAULT_RULE_BACKTEST_SECONDS,
)
from hagent_app.settings.service import Listener, SettingsService
from hagent_app.skills_library import DEFAULT_LIBRARY_SKILLS

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents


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
        self._ha_token = ""
        # Whether the app knows a model (the providers component, TASK-157).
        # A save of a model setting refuses a model that it does not know.
        self.model_known: Callable[[str, str], bool] | None = None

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

    def prompt_text(self, name: PromptName) -> str | None:
        """The stored text of a prompt (``agents/prompts.py``), or ``None``.

        It returns ``None`` before start, so that the built-in default
        applies.
        """
        if self._service is None:
            return None
        value = self._service.stored(name)
        return value if isinstance(value, str) else None

    def workspace_quota_mb(self) -> int | None:
        """The stored ``workspace_quota_mb`` setting, or ``None``.

        It returns ``None`` before start, so that the built-in default
        applies.
        """
        if self._service is None:
            return None
        value = self._service.stored("workspace_quota_mb")
        return value if isinstance(value, int) else None

    def workspace_max_entries(self) -> int | None:
        """The stored ``workspace_max_entries`` setting, or ``None``.

        It returns ``None`` before start, so that the built-in default
        applies.
        """
        if self._service is None:
            return None
        value = self._service.stored("workspace_max_entries")
        return value if isinstance(value, int) else None

    def tool_result_retention_days(self) -> int | None:
        """The stored ``tool_result_retention_days`` setting, or ``None``."""
        if self._service is None:
            return None
        value = self._service.stored("tool_result_retention_days")
        return value if isinstance(value, int) else None

    def tool_result_threshold_chars(self) -> int | None:
        """The stored ``tool_result_threshold_chars`` setting, or ``None``.

        It returns ``None`` before start, so that the built-in default
        applies.
        """
        if self._service is None:
            return None
        value = self._service.stored("tool_result_threshold_chars")
        return value if isinstance(value, int) else None

    def sandbox_limits(self) -> dict[str, Any]:
        """The stored ``sandbox_limits`` setting, or an empty object.

        It returns an empty object before start, so that the built-in
        defaults apply.
        """
        if self._service is None:
            return {}
        value = self._service.stored("sandbox_limits")
        return dict(value) if isinstance(value, dict) else {}

    def code_retention(self) -> dict[str, int]:
        """The ``code_retention`` setting (TASK-66.16): each field of the
        stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_CODE_RETENTION)
        stored = (
            None if self._service is None else self._service.stored("code_retention")
        )
        if isinstance(stored, dict):
            for name, value in stored.items():
                if name in values and isinstance(value, int):
                    values[name] = value
        return values

    def sandbox_min_free_disk_mb(self) -> int | None:
        """The stored ``sandbox_min_free_disk_mb`` setting, or ``None``."""
        if self._service is None:
            return None
        value = self._service.stored("sandbox_min_free_disk_mb")
        return value if isinstance(value, int) else None

    def rule_backtest_limits(self) -> tuple[int, int]:
        """The case limit and the time budget of a python rule backtest.

        The stored settings, else the built-in defaults (also before start).
        """
        cases, seconds = DEFAULT_RULE_BACKTEST_CASES, DEFAULT_RULE_BACKTEST_SECONDS
        if self._service is not None:
            stored = self._service.stored("rule_backtest_cases")
            if isinstance(stored, int):
                cases = stored
            stored = self._service.stored("rule_backtest_seconds")
            if isinstance(stored, int):
                seconds = stored
        return cases, seconds

    def max_workers(self) -> int:
        """The ``max_workers`` setting, else the default (also before start)."""
        if self._service is None:
            return DEFAULT_MAX_WORKERS
        value = self._service.stored("max_workers")
        return value if isinstance(value, int) else DEFAULT_MAX_WORKERS

    def low_credit_threshold_usd(self) -> float:
        """The ``low_credit_threshold_usd`` setting (TASK-186), else the
        default (also before start). 0 turns the warning off."""
        if self._service is None:
            return DEFAULT_LOW_CREDIT_THRESHOLD_USD
        value = self._service.stored("low_credit_threshold_usd")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        return DEFAULT_LOW_CREDIT_THRESHOLD_USD

    def repo_git_warning_mb(self) -> int:
        """The ``repo_git_warning_mb`` setting, else the default (also before
        start)."""
        if self._service is None:
            return DEFAULT_REPO_GIT_WARNING_MB
        value = self._service.stored("repo_git_warning_mb")
        return value if isinstance(value, int) else DEFAULT_REPO_GIT_WARNING_MB

    def refusal_fallback_model(self) -> ModelRef | None:
        """The ``refusal_fallback_model`` setting of code agents (TASK-90):
        the stored model, else the default (also before start). ``None``
        when the setting is ``off``, or when the installation list of allowed
        models does not allow the model."""
        value = (
            None
            if self._service is None
            else self._service.stored("refusal_fallback_model")
        )
        if value == "off":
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
        """The ``job_models`` setting of the job ``job`` of code agents
        (TASK-168): the stored entry, else the built-in default (also before
        start). ``None`` when the entry is ``"chat"``: the job then uses the
        chat model. ``agents/job_models.py`` checks that the app can use the
        model."""
        stored = None if self._service is None else self._service.stored("job_models")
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

    def allowed_models(self) -> tuple[str, ...]:
        """The ``allowed_models`` setting (TASK-109): the stored patterns,
        else ``DEFAULT_ALLOWED_MODELS`` (each model, also before start)."""
        service = self._service
        value = None if service is None else service.stored("allowed_models")
        if isinstance(value, list) and value:
            return tuple(str(v) for v in value)
        return DEFAULT_ALLOWED_MODELS

    def pin_targets(self) -> PinTargets:
        """The ``pin_notify`` setting (TASK-158): the targets of the notice
        of a new pin. No stored value (also before start): no target."""
        service = self._service
        value = None if service is None else service.stored("pin_notify")
        if not isinstance(value, dict):
            return PinTargets()
        return PinTargets(
            users=tuple(str(u) for u in value.get("users") or ()),
            services=tuple(str(s) for s in value.get("services") or ()),
        )

    def library_skills_default(self) -> tuple[str, ...]:
        """The ``library_skills_default`` setting (TASK-115): the stored
        names, else ``DEFAULT_LIBRARY_SKILLS`` (also before start). An empty
        stored list gives no library skill."""
        service = self._service
        value = None if service is None else service.stored("library_skills_default")
        if isinstance(value, list):
            return tuple(str(v) for v in value)
        return DEFAULT_LIBRARY_SKILLS

    def code_agents(self) -> bool:
        """The ``code_agents`` setting: False unless the user turned it on.

        It returns False before start.
        """
        if self._service is None:
            return False
        return self._service.stored("code_agents") is True

    def providers_config(self, base: ProvidersConfig | None = None) -> ProvidersConfig:
        """``base`` (the option section) with the stored settings applied."""
        base = base or self.base
        service = self.service()
        changes: dict[str, Any] = {}
        for name in (
            "installation_daily_budget_usd",
            "agent_daily_budget_usd",
            "price_overrides",
            "genai_prices_auto_update",
            "openrouter_anthropic_first_party",
            "decision_models",
            "default_cache_lifetime",
            "cache_lifetime_overrides",
        ):
            value = service.stored(name)
            if value is not None:
                changes[name] = value
        return dataclasses.replace(base, **changes)

    def publish_change(self) -> None:
        """Send the ``settings`` / ``updated`` change event (no data)."""
        if self._events is not None:
            self._events.publish("settings", "updated", "settings")
