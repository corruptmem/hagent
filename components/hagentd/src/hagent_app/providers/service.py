"""The providers component.

``ProvidersComponent`` builds the price table, the meter and the adapters on
start. Other components use it for model calls:

- ``relay()`` gives the relay of the model calls of the machines
  (``relay.py``). A read timeout above the request limit is cut to the
  limit, with a warning at start.
- ``cache_table`` is the prompt cache lifetime table (``cache.py``).
- ``catalogue`` is the model catalogue (``catalogue.py``), and ``routes``
  gives its management routes (``api.py``).
- ``decisions.decide(request, agent_id=...)`` sends a decision request.
- ``meter.budget_state(agent_id)`` gives the spend and budget of today.

With a ``SettingsComponent`` (task-20), the component reads the API keys
through the settings key source, and the budgets, price overrides and the
genai-prices auto-update from the settings. A
settings change takes effect without a restart.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

import httpx2
from aiohttp import web
from genai_prices import UpdatePrices

from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.maintenance.gate import RunGate
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
    model_allowed,
)
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.catalogue import ModelCatalogue, load_profiles
from hagent_app.providers.config import (
    PROVIDERS,
    ConfigKeySource,
    KeySource,
    ProvidersConfig,
)
from hagent_app.providers.credits import (
    DEFAULT_LOW_CREDIT_THRESHOLD_USD,
    CreditWatcher,
)
from hagent_app.providers.decisions import (
    DecisionAdapter,
    DecisionModel,
    decision_models,
)
from hagent_app.providers.errors import PriceUnknownError
from hagent_app.providers.http import DEFAULT_TIMEOUT, ProviderHTTP
from hagent_app.providers.meter import (
    BudgetLookup,
    Clock,
    Meter,
    local_now,
)
from hagent_app.providers.openrouter_prices import load_facts, load_stored
from hagent_app.providers.prices import PricedCost, PriceTable, TokenUsage
from hagent_app.providers.refresh import FIRST_CHECK_DELAY, ModelListRefresher
from hagent_app.providers.relay import ModelRelay
from hagent_app.providers.spend import DEFAULT_SPEND_DIFFERENCE_USD, SpendLedger
from hagent_app.providers.usage import ModelUsage, UsageSnapshot, UsageWindow

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.settings import SettingsComponent

_LOG = logging.getLogger(__name__)
# The settings change names of the API keys start with this text
# (``settings/service.py``).
_KEY_SETTING_PREFIX = "api_key."


class NotStartedError(RuntimeError):
    """The component is not started."""


class PriceUpdater(Protocol):
    """The genai-prices background update (``UpdatePrices``)."""

    def start(self) -> object: ...

    def stop(self) -> object: ...


def _genai_updater() -> PriceUpdater:
    """The genai-prices update. It reads ``UpdatePrices`` at each call, so
    that the tests can replace it (``tests/conftest.py``): the auto-update
    is on by default, and no test may fetch from GitHub."""
    return UpdatePrices()


def _vendor_price(source: str) -> bool:
    """True for a genai-prices price of the vendor of an OpenRouter ID
    (``genai-prices:<vendor>``), not of OpenRouter itself."""
    return source.startswith("genai-prices:") and source != "genai-prices:openrouter"


class ProvidersComponent:
    """Provider adapters, price table and budgets."""

    name = "providers"

    def __init__(  # noqa: PLR0913 - keyword-only services
        self,
        *,
        http_client: httpx2.AsyncClient | None = None,
        keys: KeySource | None = None,
        clock: Clock = local_now,
        refresh_delay: float = FIRST_CHECK_DELAY,
        settings: SettingsComponent | None = None,
        price_updater: Callable[[], PriceUpdater] | None = None,
    ) -> None:
        self._external_client = http_client
        self._keys_override = keys
        self._clock = clock
        self._refresh_delay = refresh_delay
        self._client: httpx2.AsyncClient | None = None
        self._refresher: ModelListRefresher | None = None
        # The OpenRouter credit balance (TASK-186). Set at start.
        self.credits: CreditWatcher | None = None
        # The gate of the maintenance mode (TASK-288). The app binds it.
        self.gate = RunGate()
        # Runs when the low state of the credit balance changes (the link).
        self.on_credit_change: Callable[[], None] | None = None
        # The provider spend next to the recorded spend (TASK-293.12). Set at start.
        self.spend: SpendLedger | None = None
        # Runs when the difference of the two changes (the link).
        self.on_spend_change: Callable[[], None] | None = None
        self._config: ProvidersConfig | None = None
        self._meter: Meter | None = None
        # The measured use of each model (TASK-222). Set at start.
        self._usage: ModelUsage | None = None
        self._decisions: DecisionAdapter | None = None
        self._keys: KeySource | None = None
        self.decision_models: list[DecisionModel] = []
        self._settings = settings
        self._make_updater = price_updater or _genai_updater
        self._updater: PriceUpdater | None = None
        self._prices: PriceTable | None = None
        self._base: ProvidersConfig | None = None
        self._unsubscribe: Callable[[], None] | None = None
        # Built-in entries before start, so the agents API can check a
        # definition at any time.
        # The model catalogue (TASK-156). It lists models from genai-prices
        # before start; the OpenRouter part loads at start.
        self.catalogue = ModelCatalogue()
        self.cache_table = CacheTable(catalogue=self.catalogue)

    async def start(self, ctx: AppContext) -> None:
        base = ctx.config.section("providers", ProvidersConfig)
        await asyncio.to_thread(load_profiles)
        self._base = base
        settings = self._settings
        config = settings.providers_config(base) if settings is not None else base
        self._config = config
        self.decision_models = decision_models(config)
        self._set_cache(config)
        if config.chat_read_timeout_seconds > config.chat_request_timeout_seconds:
            _LOG.warning(
                "chat_read_timeout_seconds (%s) is above "
                "chat_request_timeout_seconds (%s); the app uses %s",
                config.chat_read_timeout_seconds,
                config.chat_request_timeout_seconds,
                config.chat_request_timeout_seconds,
            )
        if self._keys_override is not None:
            self._keys = self._keys_override
        elif settings is not None:
            self._keys = settings.keys
        else:
            self._keys = ConfigKeySource(base)
        stored, version = await load_stored(ctx.db)
        prices = PriceTable(config.price_overrides, stored, version)
        self._prices = prices
        self.catalogue.prices = prices
        self.catalogue.set_openrouter(await load_facts(ctx.db))
        self._meter = Meter(ctx.db, config, prices, self._keys, self._clock)
        self._meter.gate = self.gate
        self._meter.budget_lookup = _definition_budgets(ctx)
        self._usage = ModelUsage(ctx.db, self._clock)
        if settings is not None:
            # TASK-208.4: the budgets of each harness are settings.
            self._meter.harness_budget = lambda kind: settings.harness(
                kind
            ).daily_budget_usd()
            self._meter.agent_default = lambda kind: settings.harness(
                kind
            ).agent_daily_budget_usd()
        cleared = await self._meter.clear_reservations()
        if cleared:
            _LOG.info("cleared %d budget reservations from the last run", cleared)
        self._client = self._external_client or httpx2.AsyncClient(
            timeout=DEFAULT_TIMEOUT
        )
        http = ProviderHTTP(config, self._keys, self._client)
        self._decisions = DecisionAdapter(
            http, self._meter, self.check_decision_allowed
        )
        if config.refresh_openrouter_prices:
            self._refresher = ModelListRefresher(
                ctx.db,
                prices,
                self.catalogue,
                config.base_url("openrouter"),
                self._client,
                clock=self._clock,
                first_delay=self._refresh_delay,
            )
            self._refresher.start()
        self._set_auto_update(config.genai_prices_auto_update)
        self.spend = SpendLedger(
            ctx.db,
            settings.spend_difference_usd
            if settings is not None
            else lambda: DEFAULT_SPEND_DIFFERENCE_USD,
            clock=self._clock,
        )
        self.spend.on_change = self._spend_changed
        self._start_credits(config, self.spend)
        if settings is not None:
            self._unsubscribe = settings.subscribe(self._on_settings)

    def _start_credits(self, config: ProvidersConfig, spend: SpendLedger) -> None:
        """Start the credit watcher of OpenRouter (TASK-186)."""
        assert self._client is not None  # noqa: S101 - set by start
        assert self._keys is not None  # noqa: S101
        assert self._meter is not None  # noqa: S101
        settings = self._settings
        watcher = CreditWatcher(
            self._client,
            config.base_url("openrouter"),
            self._keys,
            settings.low_credit_threshold_usd
            if settings is not None
            else lambda: DEFAULT_LOW_CREDIT_THRESHOLD_USD,
            clock=self._clock,
            first_delay=self._refresh_delay,
        )
        watcher.on_change = self._credit_changed
        watcher.on_read = spend.add
        self._meter.on_payment_required = self._payment_required
        self.credits = watcher
        watcher.start()

    def _payment_required(self, provider: str) -> None:
        """Read the OpenRouter balance soon after a payment failure there.
        A provider with no balance endpoint (``openai``, ``anthropic``)
        changes nothing: its failure shows only in the call record."""
        if provider == "openrouter" and self.credits is not None:
            self.credits.kick()

    def _credit_changed(self) -> None:
        if self.on_credit_change is not None:
            self.on_credit_change()

    def _spend_changed(self) -> None:
        if self.on_spend_change is not None:
            self.on_spend_change()

    def spend_status(self) -> dict[str, Any] | None:
        """The spend comparison for the link, or ``None`` with no OpenRouter key."""
        if self.spend is None or self._keys is None:
            return None
        if self._keys.key("openrouter") is None:
            return None
        return self.spend.status()

    def _on_settings(self, names: frozenset[str]) -> None:
        """Apply the stored settings to the budgets, prices and models."""
        if self._settings is None or self._base is None or self._meter is None:
            return
        config = self._settings.providers_config(self._base)
        self._config = config
        self._meter.set_config(config)
        if self._prices is not None:
            self._prices.set_overrides(config.price_overrides)
        self.decision_models = decision_models(config)
        self._set_cache(config)
        self._set_auto_update(config.genai_prices_auto_update)
        self._credits_on_settings(names)

    def _credits_on_settings(self, names: frozenset[str]) -> None:
        """Check the low credit state again with the new threshold. A change
        of the OpenRouter key reads the balance soon, not after 15 minutes.
        The key of another provider does not: only OpenRouter has a balance
        endpoint (TASK-195)."""
        if self.credits is None:
            return
        self.credits.recheck()
        if self.spend is not None:
            self.spend.recheck()
        if f"{_KEY_SETTING_PREFIX}openrouter" in names:
            self.credits.kick()
            # With no key left, the repair issue of the spend goes.
            self._spend_changed()

    def _set_cache(self, config: ProvidersConfig) -> None:
        """Apply the cache lifetime overrides."""
        try:
            self.cache_table.set_overrides(config.cache_lifetime_overrides)
        except ValueError:
            _LOG.exception("the cache lifetime overrides are not valid")

    def _set_auto_update(self, enabled: bool) -> None:
        """Start or stop the genai-prices background update."""
        if enabled and self._updater is None:
            self._updater = self._make_updater()
            self._updater.start()
            _LOG.info("genai-prices auto-update is on")
        elif not enabled and self._updater is not None:
            self._updater.stop()
            self._updater = None
            _LOG.info("genai-prices auto-update is off")

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._set_auto_update(False)
        if self.credits is not None:
            await self.credits.stop()
            self.credits = None
        if self._refresher is not None:
            await self._refresher.stop()
            self._refresher = None
        if self._client is not None and self._external_client is None:
            await self._client.aclose()
        self._client = None

    @property
    def meter(self) -> Meter:
        if self._meter is None:
            raise NotStartedError(self.name)
        return self._meter

    def model_label(self, provider: str, model: str) -> dict[str, str | None]:
        """The operator tier and note of a model (setting ``model_labels``,
        TASK-223), each ``None`` when not set. It reads the settings at each
        call, so a change applies at once. A twin does not share a label."""
        labels = {} if self._settings is None else self._settings.model_labels()
        label = labels.get(f"{provider}:{model}", {})
        return {"tier": label.get("tier"), "note": label.get("note")}

    async def model_usage(self, window: UsageWindow) -> UsageSnapshot | None:
        """The measured use of each model in ``window`` (TASK-222), or
        ``None`` for ``none`` or before start."""
        if self._usage is None:
            return None
        return await self._usage.snapshot(window)

    @property
    def decisions(self) -> DecisionAdapter:
        if self._decisions is None:
            raise NotStartedError(self.name)
        return self._decisions

    async def refresh_catalogue(self) -> bool:
        """Fetch the OpenRouter model lists now. Return false when the
        refresh is off (``refresh_openrouter_prices``) or failed; the
        catalogue then records the failure."""
        if self._refresher is None:
            return False
        return await self._refresher.refresh_safely()

    @property
    def catalogue_refresh_enabled(self) -> bool:
        """True when the app fetches the OpenRouter model lists."""
        return self._refresher is not None

    def model_allowed(self, provider: str, model: str, kind: str) -> bool:
        """True when the list of allowed models of the harness of ``kind``
        allows the model (no list: each model, TASK-208.4)."""
        if self._settings is None:
            return True
        allowed = self._settings.harness(kind).allowed_models()
        return model_allowed(allowed, provider, model)

    def allowed_kinds(self, provider: str, model: str) -> list[str]:
        """The kinds of the harnesses whose list of allowed models allows
        the model."""
        return [
            k for k in DESCRIPTORS.kinds() if self.model_allowed(provider, model, k)
        ]

    def has_key(self, provider: str) -> bool:
        """True when the provider has an API key (TASK-168). False before
        start."""
        keys = self._keys
        if keys is None or provider not in PROVIDERS:
            return False
        return keys.key(provider) is not None

    def routes(self) -> list[web.RouteDef]:
        """The model catalogue routes (``docs/api.md``, "Models") and the
        use of an agent today."""
        from hagent_app.providers.api import CatalogueApi, UsageApi  # noqa: PLC0415

        return [*CatalogueApi(self).routes(), *UsageApi(self).routes()]

    def price_known(self, provider: str, model: str) -> bool:
        """True when the price table prices a chat call to the model (an
        unknown or dynamic price: false)."""
        if self._prices is None:
            return False
        try:
            self._prices.cost(provider, model, TokenUsage())
        except PriceUnknownError:
            return False
        return True

    def list_price(self, provider: str, model: str) -> PricedCost | None:
        """The price that an override of the model replaces, or ``None``."""
        if self._prices is None:
            return None
        try:
            return self._prices.list_price(provider, model)
        except PriceUnknownError:
            return None

    def model_known(
        self,
        provider: str,
        model: str,
        *,
        decision: bool = False,
    ) -> bool:
        """True when the app knows the model (``allowed_models.py``)."""
        if self.catalogue.get(provider, model) is not None:
            return True
        if self.cache_table.has_override(provider, model):
            return True
        if decision and any(
            m.provider == provider and m.model == model for m in self.decision_models
        ):
            return True
        prices = self._prices
        if prices is None:
            return False
        price_providers = [provider]
        if decision and provider == "openai":
            price_providers.insert(0, "openai-decisions")
        for price_provider in price_providers:
            try:
                priced = prices.cost(price_provider, model, TokenUsage())
            except PriceUnknownError:
                continue
            if provider == "openrouter" and _vendor_price(priced.source):
                # genai-prices matches "<vendor>/<model>" under the vendor by
                # a rule, so a near miss ("claude-opus-5.5-typo") gets the
                # price of the vendor model. OpenRouter then has no such ID.
                continue
            return True
        return False

    def check_allowed(
        self,
        provider: str,
        model: str,
        agent_id: str | None,
        *,
        decision: bool = False,
    ) -> None:
        """Check a model call that the app charges to an agent, before any
        request. Raise ``ModelUnknownError`` when the app does not know the
        model (TASK-157), and ``ModelNotAllowedError`` when the list of
        allowed models of the harness of the agent (TASK-109, TASK-208.4)
        does not allow it. A call of no agent passes."""
        if agent_id is None:
            return
        if self._settings is None:
            if not self.model_known(provider, model, decision=decision):
                raise ModelUnknownError(provider, model)
            return
        harness = self._settings.for_agent(agent_id)
        if not self.model_known(provider, model, decision=decision):
            raise ModelUnknownError(provider, model)
        allowed = harness.allowed_models()
        if not model_allowed(allowed, provider, model):
            raise ModelNotAllowedError(provider, model)

    def check_decision_allowed(
        self, provider: str, model: str, agent_id: str | None
    ) -> None:
        """``check_allowed`` for a decision model."""
        self.check_allowed(provider, model, agent_id, decision=True)

    def relay(self) -> ModelRelay:
        """The model relay of the machine channel (``relay.py``). It reads
        the options, the keys and the meter of this component at each call."""
        if self._keys is None or self._client is None:
            raise NotStartedError(self.name)
        settings = self._settings

        def allowed(kind: str) -> tuple[str, ...]:
            if settings is None:
                return ("*",)
            return tuple(settings.harness(kind).allowed_models())

        def config() -> ProvidersConfig:
            if self._config is None:
                raise NotStartedError(self.name)
            return self._config

        return ModelRelay(
            checks=self,
            meter=self.meter,
            keys=self._keys,
            client=self._client,
            config=config,
            catalogue=self.catalogue,
            caches=self.cache_table,
            allowed=allowed,
            pins=lambda provider, agent_id, model: openrouter_pins(
                provider, agent_id, model, config()
            ),
            decisions=lambda: self.decision_models,
        )


# TASK-198: the OpenRouter slug of the first-party Anthropic API.
ANTHROPIC_SLUG = "anthropic"


def openrouter_pins(
    provider: str, agent_id: str, model: str, config: ProvidersConfig
) -> dict[str, Any]:
    """The body fields of a relayed OpenRouter call (design-machine section
    5.1): the session and the upstream route. Other providers get nothing.

    **Session** (TASK-197). OpenRouter serves a model such as
    ``anthropic/claude-opus-5.5`` from more than one upstream provider. Each
    upstream has its own prompt cache, and a thinking block of one upstream
    account is not usable on another one. **Sticky routing** sends the later
    requests of a conversation to the upstream of its first requests. Without
    a session, the sticky key is a hash of the first system message and the
    first other message, and stickiness starts only after a cache hit. The
    session ``hagent-<agent ID>-<model>`` keeps one key for all calls of the
    agent on that model from its first successful request. The model is part
    of the key: the docs do not say that a session is per model, and a helper
    on another model must not pin the chat model to its upstream. The session
    does not stop a fallback to another upstream when the sticky one fails.

    **Route** (TASK-198). With ``openrouter_anthropic_first_party``, each call
    of an ``anthropic/*`` model goes to the first-party Anthropic upstream
    only, with no fallback: a failure of that upstream fails the call. Live
    data showed cache losses between two calls with the same session on the
    same upstream."""
    if provider != "openrouter":
        return {}
    pins: dict[str, Any] = {}
    if agent_id:
        pins["session_id"] = f"hagent-{agent_id}-{model}"
    if config.openrouter_anthropic_first_party and model.startswith("anthropic/"):
        pins["provider"] = {"order": [ANTHROPIC_SLUG], "allow_fallbacks": False}
    return pins


def _definition_budgets(ctx: AppContext) -> BudgetLookup:
    """Read ``budget.daily_usd`` from the current definition of an agent.

    A deleted or unknown agent gives ``None``, so the meter uses the
    default budget.
    """
    from hagent_app.agents import AgentReader  # noqa: PLC0415 - import cycle

    reader = AgentReader(ctx.db)

    async def lookup(agent_id: str) -> float | None:
        agent = await reader.get(agent_id)
        return None if agent is None else agent.definition.budget.daily_usd

    return lookup
