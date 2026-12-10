"""Configuration and API keys of the providers area.

The user enters the keys in the management UI settings (task-20,
``hagent_app.settings``). The ``providers`` section of ``options.json`` and
the environment are fallbacks. Code that needs a key asks a ``KeySource``,
so that the source can change without a change to the adapters.

A ``Secret`` holds a key. Its ``repr`` and ``str`` never show the value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Provider = Literal["openai", "openrouter", "anthropic"]
PROVIDERS: tuple[Provider, ...] = ("openai", "openrouter", "anthropic")
# The providers that serve chat models only (TASK-195): no decision models
# and no embeddings.
CHAT_ONLY_PROVIDERS: frozenset[Provider] = frozenset({"anthropic"})

# The Anthropic SDK adds ``/v1/messages`` to its base URL, so the Anthropic
# base URL has no ``/v1``.
DEFAULT_BASE_URLS: Mapping[Provider, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "anthropic": "https://api.anthropic.com",
}
KEY_ENV: Mapping[Provider, str] = {
    "openai": "HAGENT_OPENAI_API_KEY",
    "openrouter": "HAGENT_OPENROUTER_API_KEY",
    "anthropic": "HAGENT_ANTHROPIC_API_KEY",
}


class Secret:
    """A secret string. ``repr`` and ``str`` hide the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the value. Give it only to the HTTP client."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)

    def __bool__(self) -> bool:
        return bool(self._value)


@dataclass(frozen=True)
class ProvidersConfig:
    """The ``providers`` section of ``options.json``.

    - ``openai_api_key``, ``openrouter_api_key``, ``anthropic_api_key``: the
      API keys. The ``anthropic`` provider (TASK-195) is the direct
      Anthropic Messages API. It serves chat models only.
    - ``base_urls``: replace the API base URL of a provider (for tests or a
      proxy).
    - ``decision_models``: extra decision models, as ``{"model": ...,
      "provider": ...}`` objects. They extend ``DEFAULT_DECISION_MODELS``.
    - ``price_overrides``: prices in USD per million tokens, keyed by
      ``"<price provider>:<model>"``. Each value has ``input`` and
      ``output``, and can have ``cache_read`` and ``cache_write``.
    - ``agent_daily_budget_usd``: the default daily budget of each agent.
    - ``agent_budgets_usd``: daily budgets for single agents, keyed by agent
      ID. They apply only when the definition of the agent has
      ``budget.daily_usd`` set to ``null`` (task-20).
    - ``installation_daily_budget_usd``: the default daily budget of
      each agent type. It counts the costs of its agents and of its calls
      of no agent, for example the vectors of a document.
    - ``unknown_price_reserve_usd``: the amount to reserve for a call when no
      price is known. ``None`` refuses such calls.
    - ``chat_max_output_tokens``: the output token limit that the chat
      reservation uses when the model settings set no ``max_tokens``.
    - ``anthropic_max_output_tokens``: the ``max_tokens`` of each request
      of an ``anthropic`` chat model (TASK-195). The reservation of the
      meter uses the same value. Thinking tokens count against it, so the
      default (32,000) leaves room for thinking and the reply. A value
      above the maximum output of the model is cut to that maximum.
    - ``compaction_max_output_tokens``: the ``max_tokens`` of each
      on-demand compaction request of an ``anthropic`` chat model
      (TASK-195). The meter reserves the same value. The default is
      16,000.
    - ``chat_read_timeout_seconds``: the longest wait for the next chunk of
      a streamed chat request (TASK-76). It is the read timeout of the SDK
      client of each chat model; the connect timeout is 10 s. The default
      is 120 s. A value above ``chat_request_timeout_seconds`` is cut to
      that limit, with a warning at start.
    - ``chat_request_timeout_seconds``: the longest time for one chat
      request, all retries and the read of the whole reply included. It is
      900 s (15 minutes). It also limits a native compaction request
      (``/responses/compact``), which does not stream: it is its read
      timeout and its deadline. It is no app option since TASK-82.1 (the
      schema in ``config.yaml`` does not offer it). Tests set it, and an
      old stored option value still loads, so an upgrade does not fail.
    - ``drift_warn_ratio``: log a warning when the reported cost and the
      computed cost differ by more than this ratio.
    - ``refresh_openrouter_prices``: fetch the OpenRouter price lists once a
      day.
    - ``genai_prices_auto_update``: let genai-prices fetch its newest price
      data from GitHub once an hour. On by default (TASK-156), so that the
      model catalogue lists a new OpenAI model without a release.
    - ``openrouter_anthropic_first_party``: send each OpenRouter call of an
      ``anthropic/*`` model to the first-party Anthropic upstream only, with
      no fallback to another upstream (TASK-198, ``service.routing_settings``).
      On by default.
    - ``default_cache_lifetime``: the prompt cache lifetime of chat models
      for agents whose definition sets none (``cache.py``). It applies only
      to models that support it. ``None`` uses the provider default.
    - ``cache_lifetime_overrides``: entries of the lifetime table, keyed by
      ``"<provider>:<model>"``. They add to or replace the built-in entries.

    The settings store (task-20) replaces the budgets, the price overrides,
    the decision models, ``genai_prices_auto_update``,
    ``openrouter_anthropic_first_party``, the two Anthropic output limits
    and the cache lifetime settings with
    the values that the user sets in the management UI.
    """

    openai_api_key: str = field(default="", repr=False)
    openrouter_api_key: str = field(default="", repr=False)
    anthropic_api_key: str = field(default="", repr=False)
    base_urls: Mapping[str, str] = field(default_factory=dict)
    decision_models: list[Mapping[str, Any]] = field(default_factory=list)
    price_overrides: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    agent_daily_budget_usd: float = 0.50
    agent_budgets_usd: Mapping[str, float] = field(default_factory=dict)
    installation_daily_budget_usd: float = 5.00
    unknown_price_reserve_usd: float | None = None
    chat_max_output_tokens: int = 4096
    anthropic_max_output_tokens: int = 32_000
    compaction_max_output_tokens: int = 16_000
    chat_read_timeout_seconds: float = 120.0
    chat_request_timeout_seconds: float = 900.0
    drift_warn_ratio: float = 0.05
    refresh_openrouter_prices: bool = True
    genai_prices_auto_update: bool = True
    openrouter_anthropic_first_party: bool = True
    default_cache_lifetime: str | None = None
    cache_lifetime_overrides: Mapping[str, Mapping[str, Any]] = field(
        default_factory=dict
    )

    def base_url(self, provider: Provider) -> str:
        """The API base URL of ``provider``, without a trailing slash."""
        return self.base_urls.get(provider, DEFAULT_BASE_URLS[provider]).rstrip("/")


def configured_keys(config: ProvidersConfig) -> list[tuple[Provider, str]]:
    """The key of each provider in the options (empty when not set)."""
    return [
        ("openai", config.openai_api_key),
        ("openrouter", config.openrouter_api_key),
        ("anthropic", config.anthropic_api_key),
    ]


class KeySource(Protocol):
    """Gives the API key of a provider."""

    def key(self, provider: Provider) -> Secret | None:
        """Return the key, or ``None`` when no key is set."""


class ConfigKeySource:
    """Reads the keys from ``ProvidersConfig`` and the environment.

    ``HAGENT_OPENAI_API_KEY``, ``HAGENT_OPENROUTER_API_KEY`` and
    ``HAGENT_ANTHROPIC_API_KEY`` override the options, for development.
    """

    def __init__(
        self, config: ProvidersConfig, env: Mapping[str, str] | None = None
    ) -> None:
        env = os.environ if env is None else env
        self._keys: dict[str, Secret] = {}
        for provider, configured in configured_keys(config):
            value = env.get(KEY_ENV[provider]) or configured
            if value:
                self._keys[provider] = Secret(value)

    def key(self, provider: Provider) -> Secret | None:
        return self._keys.get(provider)

    def __repr__(self) -> str:
        return f"ConfigKeySource(providers={sorted(self._keys)})"


def redact(text: str, keys: KeySource) -> str:
    """Replace each known API key in ``text`` with ``***``."""
    for provider in PROVIDERS:
        secret = keys.key(provider)
        if secret:
            text = text.replace(secret.reveal(), "***")
    return text
