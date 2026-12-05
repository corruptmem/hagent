"""Prompt cache lifetimes (design section 16).

A **cache lifetime** is how long the provider keeps a prompt cache entry.
Some providers let the caller choose it, and some charge more for a cache
write with a longer lifetime.

A **request form** is the way that a request names the lifetime. It depends
on the provider and on the model generation:

- ``openai_ttl``: ``prompt_cache_options.ttl`` (OpenAI GPT-5.6 and later,
  directly or through OpenRouter). Values ``30m`` (the default) and
  ``12h``.
- ``openai_retention``: ``prompt_cache_retention`` (OpenAI models before
  GPT-5.6, only directly). Values ``in_memory`` and ``24h``. No sources
  confirm that OpenRouter passes this field through, so the form is for
  the ``openai`` provider only.
- ``anthropic_cache_control``: ``cache_control`` with a ``ttl`` on the
  cache breakpoints (Anthropic models through OpenRouter). Values ``5m``
  and ``1h``.

The **lifetime table** says which models support which lifetimes, in
which request form, and what a cache write costs for each lifetime (a
multiple of the input rate). It is data, not a parse of model names:
``BUILT_IN`` holds the known models, keyed by ``"<provider>:<model>"``,
and the ``cache_lifetime_overrides`` setting adds or replaces entries. An
entry with no lifetimes removes the support of a model.

The ``default`` of an entry is the lifetime that the provider uses when the
request names none. The meter records it, so that it can price the cache
writes of such a call.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast, get_args

CacheLifetime = Literal["in_memory", "5m", "30m", "1h", "12h", "24h"]
LIFETIMES: tuple[CacheLifetime, ...] = get_args(CacheLifetime)

RequestForm = Literal["openai_ttl", "openai_retention", "anthropic_cache_control"]

# The lifetimes that each request form can send.
FORM_LIFETIMES: Mapping[str, tuple[CacheLifetime, ...]] = {
    "openai_ttl": ("30m", "12h"),
    "openai_retention": ("in_memory", "24h"),
    "anthropic_cache_control": ("5m", "1h"),
}

# The providers that accept each request form.
FORM_PROVIDERS: Mapping[str, frozenset[str]] = {
    "openai_ttl": frozenset({"openai", "openrouter"}),
    "openai_retention": frozenset({"openai"}),
    "anthropic_cache_control": frozenset({"openrouter"}),
}

LIFETIME_LABELS: Mapping[str, str] = {
    "in_memory": "In memory (5 to 10 minutes)",
    "5m": "5 minutes",
    "30m": "30 minutes",
    "1h": "1 hour",
    "12h": "12 hours",
    "24h": "24 hours",
}
# The length of each lifetime in seconds. "in_memory" keeps an entry for 5
# to 10 minutes; the lower bound applies.
LIFETIME_SECONDS: Mapping[str, int] = {
    "in_memory": 300,
    "5m": 300,
    "30m": 1800,
    "1h": 3600,
    "12h": 43200,
    "24h": 86400,
}


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """The cache lifetimes of one model.

    ``lifetimes`` maps each supported lifetime to the cache-write rate as a
    multiple of the input rate. ``default`` is the lifetime of a request
    that names none, or ``None`` when it is not known or when such a
    request does not cache. ``default_needs_markers`` is true when the
    provider caches with the default only if the request has cache markers
    (Anthropic: ``cache_control`` breakpoints, for example from the
    ``Caching`` capability of an agent turn).
    """

    form: RequestForm
    lifetimes: Mapping[str, Decimal]
    default: str | None = None
    default_needs_markers: bool = False


@dataclass(frozen=True, slots=True)
class CacheUse:
    """The cache lifetime of one call.

    ``sent`` is true when the request named the lifetime. It is false when
    the call used the provider default. ``write_multiplier`` is the
    cache-write rate as a multiple of the input rate, for a lifetime that
    the request named.
    """

    lifetime: str
    sent: bool
    write_multiplier: Decimal | None = None
    # A provider default that applies only to a request with cache markers.
    needs_markers: bool = False


def _entry(
    form: RequestForm,
    default: str | None,
    lifetimes: Mapping[str, str],
    *,
    needs_markers: bool = False,
) -> CacheEntry:
    return CacheEntry(
        form, {k: Decimal(v) for k, v in lifetimes.items()}, default, needs_markers
    )


# Facts from the OpenAI and OpenRouter prompt caching guides (checked
# 2026-11-21). OpenAI GPT-5.6 and later: writes cost 1.25x input (30m) or
# 2.5x (12h). OpenAI before GPT-5.6: no cache-write charge; GPT-5.5 and
# GPT-5.5 Pro support only 24h. Anthropic: writes cost 1.25x (5m) or
# 2x (1h).
_OPENAI_TTL = _entry("openai_ttl", "30m", {"30m": "1.25", "12h": "2.5"})
_OPENAI_RETENTION = _entry("openai_retention", None, {"in_memory": "1", "24h": "1"})
_OPENAI_RETENTION_24H = _entry("openai_retention", None, {"24h": "1"})
# Anthropic caches only at cache markers; then the default is 5 minutes.
_ANTHROPIC = _entry(
    "anthropic_cache_control", "5m", {"5m": "1.25", "1h": "2"}, needs_markers=True
)

_OPENAI_TTL_MODELS = (
    "gpt-5.6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-6-astra",
    "gpt-6-luna",
    "gpt-6-sol",
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6.2-sol",
)
_OPENAI_RETENTION_MODELS = (
    "gpt-5",
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-5.1",
    "gpt-5.2",
    "gpt-5.3",
    "gpt-5.4",
    "gpt-5.4-mini",
    "gpt-5.4-nano",
)
_ANTHROPIC_MODELS = (
    "claude-haiku-4.5",
    "claude-sonnet-4.5",
    "claude-sonnet-4.6",
    "claude-opus-4.5",
    "claude-opus-4.6",
    "claude-opus-4.7",
    "claude-opus-4.8",
    "claude-haiku-5.5",
    "claude-sonnet-5",
    "claude-sonnet-5.5",
    "claude-opus-5",
    "claude-opus-5.5",
    "claude-fable-5",
    "claude-fable-5.1",
)

BUILT_IN: Mapping[str, CacheEntry] = {
    **{f"openai:{m}": _OPENAI_TTL for m in _OPENAI_TTL_MODELS},
    **{f"openai:{m}": _OPENAI_RETENTION for m in _OPENAI_RETENTION_MODELS},
    "openai:gpt-5.5": _OPENAI_RETENTION_24H,
    "openai:gpt-5.5-pro": _OPENAI_RETENTION_24H,
    **{f"openrouter:openai/{m}": _OPENAI_TTL for m in _OPENAI_TTL_MODELS},
    **{f"openrouter:anthropic/{m}": _ANTHROPIC for m in _ANTHROPIC_MODELS},
}


def entry_from_data(key: str, raw: Mapping[str, Any]) -> CacheEntry:
    """Build and check a ``CacheEntry`` from its JSON form.

    The JSON form is ``{"form": ..., "lifetimes": {lifetime: multiplier},
    "default": lifetime or null, "default_needs_markers": bool}``. Raise
    ``ValueError``.
    """
    provider, sep, model = key.partition(":")
    if not sep or not model:
        msg = f"{key!r} must be '<provider>:<model>'"
        raise ValueError(msg)
    raw_form = raw.get("form")
    if not isinstance(raw_form, str) or raw_form not in FORM_LIFETIMES:
        msg = f"{key}: form must be one of {', '.join(FORM_LIFETIMES)}"
        raise ValueError(msg)
    form = cast("RequestForm", raw_form)
    if provider not in FORM_PROVIDERS[form]:
        msg = f"{key}: provider {provider!r} does not take form {form!r}"
        raise ValueError(msg)
    allowed = FORM_LIFETIMES[form]
    lifetimes: dict[str, Decimal] = {}
    for name, multiplier in (raw.get("lifetimes") or {}).items():
        if name not in allowed:
            msg = f"{key}: form {form!r} takes the lifetimes {', '.join(allowed)}"
            raise ValueError(msg)
        lifetimes[name] = Decimal(str(multiplier))
    default = raw.get("default")
    if default is not None and default not in allowed:
        msg = f"{key}: the default must be one of {', '.join(allowed)}"
        raise ValueError(msg)
    needs_markers = raw.get("default_needs_markers", False)
    if not isinstance(needs_markers, bool):
        msg = f"{key}: default_needs_markers must be true or false"
        raise ValueError(msg)  # noqa: TRY004 - the callers catch ValueError
    return CacheEntry(form, lifetimes, default, needs_markers)


def entry_to_data(entry: CacheEntry) -> dict[str, Any]:
    """The JSON form of ``entry``."""
    return {
        "form": entry.form,
        "lifetimes": {k: float(v) for k, v in entry.lifetimes.items()},
        "default": entry.default,
        "default_needs_markers": entry.default_needs_markers,
    }


def price_effect(lifetime: str, multiplier: Decimal) -> str:
    """A short text of the price effect, for example "12 hours: cache
    writes cost 2.5x input"."""
    label = LIFETIME_LABELS.get(lifetime, lifetime)
    if multiplier == 1:
        return f"{label}: no cache-write charge"
    return f"{label}: cache writes cost {multiplier.normalize():f}x input"


def request_settings(entry: CacheEntry, lifetime: str, provider: str) -> dict[str, Any]:
    """The Pydantic AI model settings that send ``lifetime``.

    The settings are provider-specific on purpose: the unified ``cache``
    setting moves an unsupported value to a near lifetime. On OpenAI, a
    provider-specific setting turns off the unified ``cache`` setting of the
    ``Caching`` capability for the request, so the settings also ask for the
    instruction breakpoint that the capability adds. Through OpenRouter, the
    capability adds no breakpoint for OpenAI models, and no source confirms
    that OpenRouter takes one, so only ``prompt_cache_options`` is sent.
    """
    if entry.form == "openai_ttl":
        # mode "implicit" is the OpenAI default and what the Caching
        # capability sends: OpenAI may also place its own breakpoint.
        settings: dict[str, Any] = {
            "openai_prompt_cache_options": {"mode": "implicit", "ttl": lifetime}
        }
        if provider == "openai":
            settings["openai_cache_instructions"] = True
        return settings
    if entry.form == "openai_retention":
        return {"openai_prompt_cache_retention": lifetime}
    # anthropic_cache_control: a breakpoint after the tools, after the
    # instructions and on the last message, each with the lifetime.
    return {
        "openrouter_cache_tool_definitions": lifetime,
        "openrouter_cache_instructions": lifetime,
        "openrouter_cache_messages": lifetime,
    }


class CacheTable:
    """The lifetime table: ``BUILT_IN`` with the overrides on top."""

    def __init__(
        self, overrides: Mapping[str, Mapping[str, Any]] | None = None
    ) -> None:
        self._overrides: dict[str, CacheEntry] = {}
        self.set_overrides(overrides or {})

    def set_overrides(self, overrides: Mapping[str, Mapping[str, Any]]) -> None:
        """Replace the overrides (a settings change). Raise ``ValueError``."""
        self._overrides = {
            key: entry_from_data(key, raw) for key, raw in overrides.items()
        }

    def entries(self) -> dict[str, CacheEntry]:
        """Every entry, overrides included, keyed by ``"<provider>:<model>"``."""
        return {**BUILT_IN, **self._overrides}

    def entry(self, provider: str, model: str) -> CacheEntry | None:
        """The entry of a model, or ``None``."""
        key = f"{provider}:{model}"
        return self._overrides.get(key) or BUILT_IN.get(key)

    def supported(self, provider: str, model: str) -> tuple[str, ...]:
        """The lifetimes that a request to the model can name."""
        entry = self.entry(provider, model)
        return () if entry is None else tuple(entry.lifetimes)

    def refusal(self, provider: str, model: str, lifetime: str | None) -> str | None:
        """Why the model does not take ``lifetime``, or ``None`` if it does."""
        if lifetime is None:
            return None
        supported = self.supported(provider, model)
        if lifetime in supported:
            return None
        label = LIFETIME_LABELS.get(lifetime, lifetime)
        if not supported:
            return (
                f"the cache lifetime {label} is not available: "
                f"{provider}:{model} has no cache lifetime choice"
            )
        names = ", ".join(LIFETIME_LABELS.get(s, s) for s in supported)
        return (
            f"{provider}:{model} does not support the cache lifetime {label}. "
            f"Choose one of: {names}, or the provider default"
        )

    def resolve(
        self, provider: str, model: str, requested: str | None
    ) -> CacheUse | None:
        """The cache lifetime of a call to the model.

        A requested lifetime that the model supports is sent. Otherwise the
        call uses the provider default: the result then names the default of
        the entry, or is ``None`` when that is not known. A default that
        needs cache markers has ``needs_markers`` set: the chat model keeps it
        only for a request with markers (``chat.py``).
        """
        entry = self.entry(provider, model)
        if entry is None:
            return None
        if requested is not None and requested in entry.lifetimes:
            return CacheUse(requested, True, entry.lifetimes[requested])
        if entry.default is not None:
            return CacheUse(
                entry.default, False, needs_markers=entry.default_needs_markers
            )
        return None

    def settings_for(
        self, provider: str, model: str, use: CacheUse | None
    ) -> dict[str, Any]:
        """The model settings of a call with ``use`` (empty when nothing is sent)."""
        entry = self.entry(provider, model)
        if use is None or not use.sent or entry is None:
            return {}
        return request_settings(entry, use.lifetime, provider)

    def to_data(self) -> dict[str, Any]:
        """The JSON form of the effective table, for the management API.

        Each model lists its lifetimes in display order, with the write
        multiplier and the price effect text.
        """
        models: dict[str, Any] = {}
        for key, entry in sorted(self.entries().items()):
            models[key] = {
                "form": entry.form,
                "default": entry.default,
                "default_needs_markers": entry.default_needs_markers,
                "lifetimes": [
                    {
                        "id": lifetime,
                        "write_multiplier": float(entry.lifetimes[lifetime]),
                        "effect": price_effect(lifetime, entry.lifetimes[lifetime]),
                    }
                    for lifetime in LIFETIMES
                    if lifetime in entry.lifetimes
                ],
            }
        return {
            "lifetimes": [{"id": k, "label": LIFETIME_LABELS[k]} for k in LIFETIMES],
            "models": models,
        }


def cache_lifetime_errors(
    table: CacheTable, provider: str, model: str, lifetime: str | None
) -> list[dict[str, Any]]:
    """The definition errors of a chat-model cache lifetime (API format)."""
    reason = table.refusal(provider, model, lifetime)
    if reason is None:
        return []
    return [
        {
            "loc": ["models", "cache_lifetime"],
            "msg": reason,
            "type": "cache_lifetime_unsupported",
        }
    ]
