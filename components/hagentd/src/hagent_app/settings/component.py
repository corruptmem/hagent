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
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.common.egress_hosts import (
    STANDARD_HOSTS,
    HostError,
    IPNetwork,
    parse_network,
    parse_standard,
)
from hagent_app.harness.descriptor import (
    BUDGET_SETTINGS,
    DESCRIPTORS,
    UnknownKindError,
)
from hagent_app.harness.kinds import UNKNOWN_AGENT_KIND
from hagent_app.pins.notify import PinTargets
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.credits import DEFAULT_LOW_CREDIT_THRESHOLD_USD
from hagent_app.providers.spend import DEFAULT_SPEND_DIFFERENCE_USD
from hagent_app.settings.api import SettingsApi
from hagent_app.settings.keys import SettingsKeySource
from hagent_app.settings.model import (
    DEFAULT_DATABASE_WARNING_MB,
    DEFAULT_RECORD_RETENTION,
    DEFAULT_STALL_THRESHOLD_MS,
    DEFAULT_TRACE_LIMITS,
    scoped,
)
from hagent_app.settings.service import Listener, SettingsService
from hagent_app.skills_library import SharedNames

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
        # agents read as ``UNKNOWN_AGENT_KIND``.
        self.kind_of: Callable[[str], str] = lambda _agent_id: UNKNOWN_AGENT_KIND
        # The names of the shared skills (the skills component, TASK-230).
        self.shared_skills: SharedNames | None = None
        # The option ``machine.image_origins`` (the machine component,
        # TASK-281.2).
        self.image_origins: Callable[[], Collection[str]] = tuple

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

    @property
    def loaded(self) -> bool:
        """The stored values are in memory."""
        return self._service is not None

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

    def spend_difference_usd(self) -> float:
        """The ``spend_difference_usd`` setting (TASK-293.12), else the default (also
        before start). 0 turns the check off."""
        value = self.stored("spend_difference_usd")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        return DEFAULT_SPEND_DIFFERENCE_USD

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

    def true_last_reported(self) -> bool:
        """The ``true_last_reported`` setting (TASK-303). Off when it is not set
        (also before start)."""
        return self.stored("true_last_reported") is True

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
        applied. The budgets are harness settings: the providers read them
        through ``harness`` and ``for_agent``."""
        base = base or self.base
        service = self.service()
        changes: dict[str, Any] = {}
        for name in (
            "price_overrides",
            "genai_prices_auto_update",
            "openrouter_anthropic_first_party",
            "cache_lifetime_overrides",
        ):
            value = service.stored(name)
            if value is not None:
                changes[name] = value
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


def _standard_hosts(stored: Any) -> tuple[str, ...]:
    if not isinstance(stored, list):
        msg = "it is not a list"
        raise HostError(msg)
    return parse_standard(map(str, stored))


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
        # The last checked ``egress_standard_hosts``, for the same reason.
        self._standard_key: object = None
        self._standard: tuple[str, ...] = ()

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

    def record_retention(self) -> dict[str, int]:
        """The ``record_retention`` setting (TASK-66.16): each field of the
        stored object, else its built-in default (also before start)."""
        values = dict(DEFAULT_RECORD_RETENTION)
        stored = self.stored("record_retention")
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

    def egress_standard_hosts(self) -> tuple[str, ...]:
        """The ``egress_standard_hosts`` setting (TASK-321): the stored list, else
        the built-in one. Before the settings load, and for a stored value that the
        app cannot read, it is empty: the list opens hosts, so it fails closed."""
        if not self._component.loaded:
            return ()
        stored = self.stored("egress_standard_hosts")
        if stored is None:
            return STANDARD_HOSTS
        if stored != self._standard_key:
            try:
                self._standard = _standard_hosts(stored)
            except HostError as err:
                _LOG.warning(
                    "the setting egress_standard_hosts is not valid, and the"
                    " standard list is empty: %s",
                    err,
                )
                self._standard = ()
            self._standard_key = stored
        return self._standard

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

    def default_image(self) -> str:
        """The ``default_image`` setting (TASK-264.2): the stored address, else
        the default of the harness."""
        value = self.stored("default_image")
        if not isinstance(value, str) or not value:
            try:
                own = DESCRIPTORS.get(self.kind).setting_defaults
            except UnknownKindError:
                own = {}
            value = own.get("default_image", "")
        return str(value)

    def library_skills_default(self) -> tuple[str, ...]:
        """The ``library_skills_default`` setting (TASK-210.30): the stored
        names, else the default of the harness."""
        value = self.stored("library_skills_default")
        if isinstance(value, list):
            return tuple(str(v) for v in value)
        try:
            own = DESCRIPTORS.get(self.kind).setting_defaults
        except UnknownKindError:
            own = {}
        return tuple(own.get("library_skills_default") or ())
