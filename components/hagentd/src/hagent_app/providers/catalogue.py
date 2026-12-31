"""The model catalogue (TASK-156).

The **model catalogue** is the list of the chat models that the app knows
for each provider, with the facts that the app has about each model. It
has no store of its own. It joins three sources:

1. genai-prices, the price library of Pydantic AI. Its data snapshot lists
   the models of the ``openai``, ``openrouter`` and ``anthropic`` providers,
   with the name, the context window and the prices. The ``anthropic``
   provider (TASK-195) lists only the Claude models (``claude-*``). With the setting
   ``genai_prices_auto_update``, genai-prices fetches its newest data once
   an hour; the catalogue reads the snapshot that is active.
2. The OpenRouter model list (``openrouter_prices.py``), fetched once a day
   for the prices. It gives the models that genai-prices does not list
   yet, and the context length, the reasoning support and the first-seen
   time of each model.
3. The Pydantic AI model profiles. They give the reasoning support and the
   reasoning efforts of a model (``openai_model_profile``, the OpenRouter
   profile for an OpenRouter ID, and the Anthropic profile for a direct
   Claude model).

For an OpenRouter model, a fact of the OpenRouter list wins over a fact of
genai-prices, because the list is the newer source.

The catalogue only informs. It never permits a model: the installation
setting ``allowed_models`` does (``allowed_models.py``).

The **twin** of a model is the same model through the other provider:
``openai:<model>`` and ``openrouter:openai/<model>``. A fact that one
source does not give for a model can come from its twin.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from genai_prices.data_snapshot import get_snapshot
from pydantic_ai.profiles.openai import openai_model_profile

from hagent_app.providers.families import NOT_CHAT, chat_capable, openrouter_id, twin
from hagent_app.providers.openrouter_prices import ListFacts
from hagent_app.providers.prices import Rates, genai_rates

if TYPE_CHECKING:
    from genai_prices.types import ModelInfo

    from hagent_app.providers.prices import PriceTable

_LOG = logging.getLogger(__name__)

CATALOGUE_PROVIDERS = ("openai", "openrouter", "anthropic")
# TASK-226: the sort orders of a listing (``api.catalogue_listing``).
# Without one, the catalogue order stays.
type CatalogueSort = Literal["price", "tier"]
CATALOGUE_SORTS: tuple[CatalogueSort, ...] = ("price", "tier")


@dataclass(frozen=True, slots=True)
class CatalogueEntry:
    """One model of one provider. A fact that no source gives is ``None``.

    ``rates`` are the base rates in USD per million tokens (the lowest
    tier). ``sources`` names the sources that list the model.
    """

    provider: str
    model: str
    name: str | None = None
    context_window: int | None = None
    rates: Rates | None = None
    reasoning: bool | None = None
    reasoning_efforts: tuple[str, ...] = ()
    first_seen: str | None = None
    sources: tuple[str, ...] = field(default_factory=tuple)

    def to_data(self) -> dict[str, Any]:
        """The JSON form (management API and the agent tool)."""
        rates = self.rates
        return {
            "provider": self.provider,
            "model": self.model,
            "name": self.name,
            "context_window": self.context_window,
            "prices": None
            if rates is None
            else {
                "input": _num(rates.input),
                "output": _num(rates.output),
                "cache_read": _num(rates.cache_read),
                "cache_write": _num(rates.cache_write),
            },
            "reasoning": self.reasoning,
            "reasoning_efforts": list(self.reasoning_efforts),
            "first_seen": self.first_seen,
            "sources": list(self.sources),
        }


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _openai_reasoning(model: str) -> tuple[bool | None, tuple[str, ...]]:
    """The reasoning support and efforts of an OpenAI model (profile)."""
    profile = openai_model_profile(model)
    raw = profile.get("openai_reasoning_efforts") or ()
    efforts = sorted(str(e) for e in raw) if isinstance(raw, (set, frozenset)) else []
    return bool(profile.get("supports_thinking")), tuple(efforts)


def _openrouter_profile_reasoning(model: str) -> bool | None:
    """The reasoning support of the OpenRouter profile, or ``None``."""
    from pydantic_ai.providers.openrouter import (  # noqa: PLC0415 - heavy import
        OpenRouterProvider,
    )

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            profile = OpenRouterProvider.model_profile(model)
    except Exception:
        return None
    if profile is None:
        return None
    return bool(profile.get("supports_thinking"))


def _anthropic_reasoning(model: str) -> bool | None:
    """The reasoning support of a direct Claude model (Anthropic profile)."""
    from pydantic_ai.providers.anthropic import (  # noqa: PLC0415 - heavy import
        AnthropicProvider,
    )

    profile = AnthropicProvider.model_profile(model)
    return None if profile is None else bool(profile.get("supports_thinking"))


def _genai_models(provider_id: str) -> list[ModelInfo]:
    snapshot = get_snapshot()
    for provider in snapshot.providers:
        if provider.id == provider_id:
            return list(provider.models)
    return []


def _genai_entry_rates(info: ModelInfo, now: datetime) -> Rates | None:
    try:
        return genai_rates(info.get_prices(now), 0)
    except ValueError, TypeError, AttributeError:
        return None


class ModelCatalogue:
    """The catalogue in memory. See the module docstring."""

    def __init__(self, prices: PriceTable | None = None) -> None:
        # The price table of the providers component (set at its start).
        self.prices = prices
        self._facts: dict[str, ListFacts] = {}
        self._built: dict[tuple[str, str], CatalogueEntry] = {}
        # The sources of the last build: the snapshot object itself (an
        # auto-update can free the old one, and a new one can reuse its
        # id), the OpenRouter version and the facts.
        self._built_snapshot: object | None = None
        self._built_for: tuple[str | None, int] | None = None
        self.error: str | None = None
        self.error_at: str | None = None

    def set_openrouter(self, facts: Mapping[str, ListFacts]) -> None:
        """Replace the facts of the OpenRouter list."""
        self._facts = dict(facts)
        self._built_for = None

    @property
    def openrouter_refreshed_at(self) -> str | None:
        """The fetch time of the OpenRouter list, or ``None``."""
        return self.prices.openrouter_version if self.prices else None

    @property
    def genai_prices_version(self) -> str:
        """The time of the genai-prices data snapshot."""
        return get_snapshot().timestamp.isoformat()

    def _entries(self) -> dict[tuple[str, str], CatalogueEntry]:
        """The entries, rebuilt when a source changed."""
        snapshot = get_snapshot()
        key = (
            (self.prices.openrouter_version if self.prices else None),
            id(self._facts),
        )
        if self._built_snapshot is not snapshot or self._built_for != key:
            self._built = self._build()
            self._built_snapshot = snapshot
            self._built_for = key
        return self._built

    def _build(self) -> dict[tuple[str, str], CatalogueEntry]:
        now = datetime.now(UTC)
        out: dict[tuple[str, str], CatalogueEntry] = {}
        for info in _genai_models("openai"):
            if info.deprecated or not chat_capable(info.id):
                continue
            reasoning, efforts = _openai_reasoning(info.id)
            out["openai", info.id] = CatalogueEntry(
                "openai",
                info.id,
                name=info.name,
                context_window=info.context_window,
                rates=_genai_entry_rates(info, now),
                reasoning=reasoning,
                reasoning_efforts=efforts,
                sources=("genai-prices",),
            )
        for info in _genai_models("anthropic"):
            if info.deprecated or not info.id.startswith("claude-"):
                continue
            out["anthropic", info.id] = CatalogueEntry(
                "anthropic",
                info.id,
                name=info.name,
                context_window=info.context_window,
                rates=_genai_entry_rates(info, now),
                reasoning=_anthropic_reasoning(info.id),
                sources=("genai-prices",),
            )
        genai_openrouter = {
            info.id: info
            for info in _genai_models("openrouter")
            if not info.deprecated and not NOT_CHAT.search(info.id)
        }
        for model in sorted(set(genai_openrouter) | set(self._facts)):
            out["openrouter", model] = self._openrouter_entry(
                model, genai_openrouter.get(model), self._facts.get(model), now
            )
        return out

    def _openrouter_entry(
        self,
        model: str,
        info: ModelInfo | None,
        facts: ListFacts | None,
        now: datetime,
    ) -> CatalogueEntry:
        sources: list[str] = []
        rates: Rates | None = None
        window: int | None = None
        if info is not None:
            sources.append("genai-prices")
            rates = _genai_entry_rates(info, now)
            window = info.context_window
        reasoning: bool | None = None
        first_seen: str | None = None
        if facts is not None:
            sources.append("openrouter")
            listed = self.prices.openrouter_price(model) if self.prices else None
            if listed is not None and not listed.dynamic:
                rates = listed.tiers[0]
            window = facts.context_length or window
            reasoning = facts.reasoning
            first_seen = facts.first_seen
        efforts: tuple[str, ...] = ()
        if model.startswith("openai/"):
            profile_reasoning, efforts = _openai_reasoning(
                model.removeprefix("openai/")
            )
            reasoning = profile_reasoning if reasoning is None else reasoning
        if reasoning is None:
            reasoning = _openrouter_profile_reasoning(model)
        return CatalogueEntry(
            "openrouter",
            model,
            name=info.name if info is not None else None,
            context_window=window,
            rates=rates,
            reasoning=reasoning,
            reasoning_efforts=efforts,
            first_seen=first_seen,
            sources=tuple(sources),
        )

    def get(self, provider: str, model: str) -> CatalogueEntry | None:
        """The entry of a model, or ``None``."""
        return self._entries().get((provider, model))

    def entries(self, provider: str | None = None) -> list[CatalogueEntry]:
        """The entries, sorted by provider and model."""
        return [
            e
            for key, e in sorted(self._entries().items())
            if provider in (None, key[0])
        ]

    def listed_without_reasoning(self, model: str) -> bool:
        """True when the OpenRouter list names ``model`` with no reasoning. A
        router (``openrouter/auto``) picks another model, so it does not count."""
        facts = self._facts.get(model)
        return (
            facts is not None
            and facts.reasoning is False
            and not model.startswith("openrouter/")
        )

    def max_output(self, model: str) -> int | None:
        """The highest output limit of an OpenRouter model, when its list has one."""
        facts = self._facts.get(model)
        return None if facts is None else facts.max_output

    def released(self, provider: str, model: str) -> str | None:
        """The release date of a model (ISO), from the OpenRouter list. genai-prices
        has no dates."""
        listed = openrouter_id(provider, model)
        facts = None if listed is None else self._facts.get(listed)
        return None if facts is None else facts.released

    def retired(self, provider: str, model: str) -> bool:
        """True when a source says that the provider does not serve the model any more.
        False also when no source tells it. An end at OpenRouter says nothing about
        the provider itself."""
        if provider == "openrouter":
            if not self._facts:
                return False
            facts = self._facts.get(model)
            today = datetime.now(UTC).date().isoformat()
            return facts is None or bool(facts.expires and facts.expires <= today)
        return any(
            info.id == model
            and (info.deprecated or (info.description or "").startswith("Retired"))
            for info in _genai_models(provider)
        )

    @property
    def knows_released(self) -> bool:
        """False for a list that an older release stored."""
        return any(facts.released for facts in self._facts.values())

    @property
    def knows_max_output(self) -> bool:
        """False for a list that an older release stored."""
        return any(facts.max_output for facts in self._facts.values())

    def context_window(self, provider: str, model: str) -> int | None:
        """The context window of a model, from its entry or its twin."""
        entry = self.get(provider, model)
        if entry is not None and entry.context_window is not None:
            return entry.context_window
        other = twin(provider, model)
        if other is None:
            return None
        twin_entry = self.get(*other)
        return None if twin_entry is None else twin_entry.context_window

    def search(
        self,
        *,
        provider: str | None = None,
        text: str | None = None,
        reasoning: bool | None = None,
    ) -> list[CatalogueEntry]:
        """The entries that match each given filter. ``text`` matches the
        model ID or the name, case ignored."""
        needle = (text or "").strip().lower()
        return [
            e
            for e in self.entries(provider)
            if (
                not needle
                or needle in e.model.lower()
                or needle in (e.name or "").lower()
            )
            and (reasoning is None or bool(e.reasoning) == reasoning)
        ]

    def sources_data(self) -> dict[str, Any]:
        """The refresh state of each source (management API)."""
        return {
            "genai_prices": {"snapshot": self.genai_prices_version},
            "openrouter": {
                "refreshed_at": self.openrouter_refreshed_at,
                "error": self.error,
                "error_at": self.error_at,
            },
        }
