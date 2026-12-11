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
  cache breakpoints (Anthropic models through OpenRouter, and the direct
  ``anthropic`` provider, TASK-195). Values ``5m`` and ``1h``.

The **lifetime table** says which models support which lifetimes, in
which request form, and what a cache write costs for each lifetime (a
multiple of the input rate). Family rules (``rule_entry``, TASK-156) give
the entry of a model from its ID, so a new model of a known family needs no
code change. A rule applies only to a model of the model catalogue
(``catalogue.py``), or to its twin, so that a typing error in a model ID
gets no entry. Neither genai-prices nor the Pydantic AI profiles state the
request form, so the rules stay app code. The ``cache_lifetime_overrides``
setting adds or replaces entries, keyed by ``"<provider>:<model>"``. An
entry with no lifetimes removes the support of a model.

The ``default`` of an entry is the lifetime that the provider uses when the
request names none. The meter records it, so that it can price the cache
writes of such a call.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from hagent_app.providers.families import chat_capable, twin

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import ModelCatalogue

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
    "anthropic_cache_control": frozenset({"openrouter", "anthropic"}),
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

# The cache writes of 5 minutes in a call that also writes for a longer time
# (``prices.TokenUsage.cache_write_5m_tokens``).
SHORT_WRITE = CacheUse("5m", True, _ANTHROPIC.lifetimes["5m"])

# An OpenAI GPT model ID: "gpt-<major>[.<minor>]" and an optional suffix
# ("-sol", "-mini", "-2025-08-07"). An OpenRouter ID can end in a variant
# (":free").
_GPT = re.compile(r"gpt-(?P<major>[0-9]+)(?:\.(?P<minor>[0-9]+))?(?P<suffix>-.*)?")
# A dated snapshot: "-YYYY-MM-DD" at the end of the ID.
_DATE = re.compile(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# A named tier of GPT-5.6 and later ("sol", "luna", "terra", "astra"): one
# word.
_TIER = re.compile(r"[a-z]+")
_SIZES = frozenset({"mini", "nano"})
# Words that name a variant with other request fields, not a tier. The
# rules give such a model no entry: it may refuse the cache field (HTTP 400).
_NOT_TIERS = frozenset(
    {
        "api",
        "audio",
        "chat",
        "codex",
        "cyber",
        "image",
        "latest",
        "max",
        "oss",
        "preview",
        "pro",
        "realtime",
        "search",
        "transcribe",
        "tts",
        "turbo",
    }
)
_TIERS_FROM = (5, 6)
_TTL_FROM = (5, 6)
_RETENTION_FROM = (5, 0)
_RETENTION_24H_ONLY = (5, 5)
# An Anthropic Claude ID through OpenRouter: "anthropic/claude-" and words,
# with the first number as the version ("claude-opus-5.5", "claude-3-haiku").
_CLAUDE_VERSION = re.compile(r"-(?P<major>[0-9]+)(?:[.-]|$)")
_CLAUDE_FROM = 3


def _known_suffix(version: tuple[int, int], suffix: str) -> bool:
    """True when ``suffix`` (after the version) is a known shape: none, a
    size (``-mini``, ``-nano``), for GPT-5.6 and later a named tier and an
    optional size, each with an optional date (``-YYYY-MM-DD``)."""
    words = [w for w in _DATE.sub("", suffix).split("-") if w]
    if words and words[-1] in _SIZES:
        words.pop()
    if not words:
        return True
    return (
        version >= _TIERS_FROM
        and len(words) == 1
        and bool(_TIER.fullmatch(words[0]))
        and words[0] not in _NOT_TIERS | _SIZES
    )


def _gpt_version(model: str) -> tuple[int, int] | None:
    """The version of an OpenAI GPT chat model of a known shape, as
    integers, or ``None``."""
    match = _GPT.fullmatch(model)
    if match is None or not chat_capable(model):
        return None
    version = int(match["major"]), int(match["minor"] or 0)
    if not _known_suffix(version, match["suffix"] or ""):
        return None
    return version


def _claude_rule(name: str) -> bool:
    """True for an OpenRouter Claude ID of Claude 3 or later."""
    match = _CLAUDE_VERSION.search(name.removeprefix("anthropic/claude"))
    return match is not None and int(match["major"]) >= _CLAUDE_FROM


def rule_entry(provider: str, model: str) -> CacheEntry | None:  # noqa: PLR0911
    """The entry of a model by the family rules, or ``None``.

    - OpenAI GPT-5.6 and later (``gpt-6``, ``gpt-6.2-sol``): ``openai_ttl``,
      directly and through OpenRouter (``openai/<model>``).
    - OpenAI GPT-5 to GPT-5.4: ``openai_retention``, only directly.
    - OpenAI GPT-5.5 (``gpt-5.5``, ``gpt-5.5-mini``): ``openai_retention``
      with ``24h`` only, only directly.
    - Anthropic Claude 3 and later through OpenRouter
      (``anthropic/claude-*``) and directly (``claude-*``, TASK-195):
      ``anthropic_cache_control``.

    An OpenAI rule covers only known shapes of an ID: the base model, the
    ``-mini`` and ``-nano`` sizes, a named tier of GPT-5.6 and later
    (``-sol``, ``-luna``) and a dated snapshot of each (``-2026-01-01``).
    Other variants (``-pro``, ``-codex``, ``-search-api``, ``-chat-latest``,
    ``-realtime``) get no entry: they may refuse the cache field.

    The version is compared as integers, so GPT-5.10 is after GPT-5.6.
    Other models have no rule: they have no lifetime choice.
    """
    name = model
    if provider == "anthropic":
        if not name.startswith("claude-"):
            return None
        return _ANTHROPIC if _claude_rule(f"anthropic/{name}") else None
    if provider == "openrouter":
        name = model.partition(":")[0]
        if name.startswith("anthropic/claude-"):
            return _ANTHROPIC if _claude_rule(name) else None
        if not name.startswith("openai/"):
            return None
        name = name.removeprefix("openai/")
    elif provider != "openai":
        return None
    version = _gpt_version(name)
    if version is None:
        return None
    if version >= _TTL_FROM:
        return _OPENAI_TTL
    if provider != "openai" or version < _RETENTION_FROM:
        return None
    if version[:2] == _RETENTION_24H_ONLY:
        return _OPENAI_RETENTION_24H
    return _OPENAI_RETENTION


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


# The cache lifetime value that asks for no prompt cache (TASK-168). The
# model factories pass it as ``cache_lifetime``. It is not a lifetime of the
# table, and a definition cannot name it.
NO_CACHE = "none"


def no_cache_settings(entry: CacheEntry | None) -> dict[str, Any]:
    """The Pydantic AI model settings of a request that writes no cache.

    OpenAI GPT-5.6 and later (``openai_ttl``) cache each request at an
    implicit breakpoint, and charge each write. ``mode`` ``explicit`` with
    no instruction breakpoint and no ``CachePoint`` caches nothing. The
    other forms write only at markers that the request asks for, or charge
    no write (``openai_retention``), so they need no setting.
    """
    if entry is not None and entry.form == "openai_ttl":
        return {
            "openai_prompt_cache_options": {"mode": "explicit"},
            "openai_cache_instructions": False,
        }
    return {}


def request_settings(entry: CacheEntry, lifetime: str, provider: str) -> dict[str, Any]:
    """The Pydantic AI model settings that send ``lifetime``.

    The settings are provider-specific on purpose: the unified ``cache``
    setting moves an unsupported value to a near lifetime. On OpenAI, a
    provider-specific setting turns off the unified ``cache`` setting of the
    ``Caching`` capability for the request, so the settings also ask for the
    instruction breakpoint that the capability adds. Through OpenRouter, the
    capability adds no breakpoint for OpenAI models, and no source confirms
    that OpenRouter takes one, so only ``prompt_cache_options`` is sent.
    The Anthropic form uses three of the four breakpoints that Anthropic
    allows in one request.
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
    # instructions and on the last message, each with the lifetime. The
    # direct provider takes the Anthropic settings of Pydantic AI, as its
    # unified ``cache`` setting maps them: automatic caching
    # (``anthropic_cache``, a top-level ``cache_control``) for the messages.
    if provider == "anthropic":
        return {
            "anthropic_cache_tool_definitions": lifetime,
            "anthropic_cache_instructions": lifetime,
            "anthropic_cache": lifetime,
        }
    return {
        "openrouter_cache_tool_definitions": lifetime,
        "openrouter_cache_instructions": lifetime,
        "openrouter_cache_messages": lifetime,
    }


class CacheTable:
    """The lifetime table: the family rules with the overrides on top.

    ``catalogue`` (set by the providers component) gives the models that
    ``entries`` and ``to_data`` list. A family rule applies only to a model
    that the catalogue lists (``in_catalogue``, TASK-156 AC #2). An override
    applies to each model.
    """

    def __init__(
        self,
        overrides: Mapping[str, Mapping[str, Any]] | None = None,
        catalogue: ModelCatalogue | None = None,
    ) -> None:
        self._overrides: dict[str, CacheEntry] = {}
        self.catalogue = catalogue
        self.set_overrides(overrides or {})

    def set_overrides(self, overrides: Mapping[str, Mapping[str, Any]]) -> None:
        """Replace the overrides (a settings change). Raise ``ValueError``."""
        self._overrides = {
            key: entry_from_data(key, raw) for key, raw in overrides.items()
        }

    def entries(self) -> dict[str, CacheEntry]:
        """The entry of each catalogue model that a rule covers, and each
        override, keyed by ``"<provider>:<model>"``."""
        out: dict[str, CacheEntry] = {}
        if self.catalogue is not None:
            for item in self.catalogue.entries():
                entry = rule_entry(item.provider, item.model)
                if entry is not None:
                    out[f"{item.provider}:{item.model}"] = entry
        return {**out, **self._overrides}

    def has_override(self, provider: str, model: str) -> bool:
        """True when ``cache_lifetime_overrides`` names the model."""
        return f"{provider}:{model}" in self._overrides

    def entry(self, provider: str, model: str) -> CacheEntry | None:
        """The entry of a model, or ``None``: the override, else the family
        rule for a model of the catalogue (``in_catalogue``)."""
        key = f"{provider}:{model}"
        if key in self._overrides:
            return self._overrides[key]
        rule = rule_entry(provider, model)
        if rule is None or not self.in_catalogue(provider, model):
            return None
        return rule

    def in_catalogue(self, provider: str, model: str) -> bool:
        """True when the catalogue lists the model, its twin, or the model
        without its date (``-YYYY-MM-DD``) or OpenRouter variant
        (``:free``). With no catalogue (a table of its own, in tests), each
        model counts as listed."""
        catalogue = self.catalogue
        if catalogue is None:
            return True
        base = _DATE.sub(
            "", model.partition(":")[0] if provider == "openrouter" else model
        )
        for name in dict.fromkeys((model, base)):
            if catalogue.get(provider, name) is not None:
                return True
            other = twin(provider, name)
            if other is not None and catalogue.get(*other) is not None:
                return True
        return False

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

    def of_request(
        self, provider: str, model: str, *, mark: str | None, named: str | None
    ) -> CacheUse | None:
        """The cache lifetime of a request that the app did not write (the
        relay of the machine channel, TASK-210.37). ``mark`` is the longest
        lifetime of its cache marks (``json_body.cache_mark``), and ``named`` is
        the lifetime that its OpenAI cache field names.

        The provider takes the marks of each Claude model. So a model that the
        table does not know, or an override with fewer lifetimes, has the known
        write rates."""
        entry = self.entry(provider, model) or rule_entry(provider, model)
        if entry is None and provider == "anthropic":
            entry = _ANTHROPIC
        if entry is None or entry.form != "anthropic_cache_control":
            return self.resolve(provider, model, named)
        if mark is None:
            return None
        rate = entry.lifetimes.get(mark, _ANTHROPIC.lifetimes[mark])
        return CacheUse(mark, True, rate)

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
