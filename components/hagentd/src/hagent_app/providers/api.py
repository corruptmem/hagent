"""The model catalogue routes of the management API (``docs/api.md``,
"Models", TASK-156), and the use of an agent today (TASK-162).

The ``IngressGuard`` middleware checks every request first, as for every
other management route.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import ApiError, json_response
from hagent_app.providers.catalogue import (
    CATALOGUE_PROVIDERS,
    CATALOGUE_SORTS,
    CatalogueSort,
)
from hagent_app.providers.spend import KEEP_DAYS
from hagent_app.providers.usage import DEFAULT_WINDOW, UsageWindow

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import CatalogueEntry
    from hagent_app.providers.service import ProvidersComponent

MAX_LIMIT = 5000
MAX_QUERY = 200
_LIMIT = re.compile(r"[0-9]{1,4}")
# A meter purpose, for example code_sub_agent (TASK-222).
_PURPOSE = re.compile(r"[a-z0-9_]{1,64}")
USAGE_WINDOWS: tuple[UsageWindow, ...] = ("none", "7d", "30d")
# The rank of each operator tier for the sort "tier": light first, then no
# tier last.
_TIER_RANK = {"light": 0, "standard": 1, "heavy": 2}


def _price_key(entry: CatalogueEntry) -> tuple[int, Decimal]:
    """The sort key of ``price``: the input rate plus the output rate (USD
    per million tokens), lowest first. A model with no input or no output
    rate goes last."""
    rates = entry.rates
    if rates is None or rates.input is None or rates.output is None:
        return (1, Decimal(0))
    return (0, rates.input + rates.output)


async def catalogue_listing(  # noqa: PLR0913 - keyword-only filters
    providers: ProvidersComponent,
    *,
    provider: str | None = None,
    text: str | None = None,
    reasoning: bool | None = None,
    limit: int | None = None,
    usage: UsageWindow = DEFAULT_WINDOW,
    purpose: str | None = None,
    sort: CatalogueSort | None = None,
) -> dict[str, Any]:
    """The catalogue entries that match the filters, and the state of each
    source. ``total`` counts the matches before the limit. ``sort``
    (TASK-226) orders all matches before the limit: ``price`` by the input
    rate plus the output rate, lowest first, models with no rate last;
    ``tier`` by the operator tier: light, standard, heavy, then no tier.
    The sort is stable, so ties keep the catalogue order. Without ``sort``
    the catalogue order stays. Each entry has:

    - ``allowed``: the list of allowed models of one harness or more allows
      it; ``allowed_kinds`` names those harnesses;
    - ``price_known``: the meter has a price for it. When it is false (no
      price, or a dynamic one), a call fails with ``provider_error``
      (``PriceUnknownError``), unless
      the setting ``unknown_price_reserve_usd`` is set;
    - ``tier`` and ``note`` (TASK-223): the operator label of the model
      (setting ``model_labels``), each ``None`` when not set;
    - ``usage`` (TASK-222, not with ``usage="none"``): the measured use of
      the model in the window, for each purpose (``providers/usage.py``),
      or ``None`` when the window has no call of it. ``purpose`` keeps one
      purpose only. The figures are an aggregate over all agents;
    - ``has_key`` (TASK-229): an API key is set for the provider of the
      model. The app does not call the provider to test the key. The key
      value never appears."""
    entries = providers.catalogue.search(
        provider=provider, text=text, reasoning=reasoning
    )
    if sort == "price":
        entries = sorted(entries, key=_price_key)
    elif sort == "tier":
        entries = sorted(
            entries,
            key=lambda e: _TIER_RANK.get(
                providers.model_label(e.provider, e.model)["tier"] or "",
                len(_TIER_RANK),
            ),
        )
    shown = entries if limit is None else entries[:limit]
    snapshot = await providers.model_usage(usage)
    models: list[dict[str, Any]] = []
    for e in shown:
        data = {
            **e.to_data(),
            "price_known": providers.price_known(e.provider, e.model),
            # TASK-208.4: the harnesses whose allowed models list it.
            "allowed": bool(kinds := providers.allowed_kinds(e.provider, e.model)),
            "allowed_kinds": kinds,
            # TASK-223: the operator tier and note (setting model_labels).
            **providers.model_label(e.provider, e.model),
            # TASK-229: a key is set for the provider. Only a bool: the key
            # value never leaves the key source.
            "has_key": providers.has_key(e.provider),
        }
        if usage != "none":
            data["usage"] = (
                None
                if snapshot is None
                else snapshot.block(e.provider, e.model, purpose)
            )
        models.append(data)
    return {
        "sources": providers.catalogue.sources_data(),
        "refresh_enabled": providers.catalogue_refresh_enabled,
        "total": len(entries),
        "models": models,
    }


class CatalogueApi:
    """The routes of the model catalogue."""

    def __init__(self, providers: ProvidersComponent) -> None:
        self._providers = providers

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get("/api/models/catalogue", self.index),
            web.post("/api/models/catalogue/refresh", self.refresh),
            web.get("/api/models/list-price", self.list_price),
        ]

    async def list_price(self, request: web.Request) -> web.Response:
        """GET: the price that a price override of ``model`` replaces."""
        key = request.query.get("model", "")
        provider, _, model = key.partition(":")
        if not provider or not model or len(key) > MAX_QUERY:
            raise ApiError(400, "invalid_query", "model must be '<provider>:<model>'")
        priced = self._providers.list_price(provider, model)
        rates = None if priced is None else priced.rates
        return json_response(
            {
                "model": key,
                "source": None if priced is None else priced.source,
                "prices": None
                if rates is None
                else {
                    name: None if value is None else float(value)
                    for name, value in (
                        ("input", rates.input),
                        ("output", rates.output),
                        ("cache_read", rates.cache_read),
                        ("cache_write", rates.cache_write),
                    )
                },
            }
        )

    async def index(self, request: web.Request) -> web.Response:
        """GET: the catalogue, filtered by the query parameters."""
        query = request.query
        provider = query.get("provider") or None
        if provider is not None and provider not in CATALOGUE_PROVIDERS:
            raise ApiError(
                400,
                "invalid_query",
                f"provider must be one of {', '.join(CATALOGUE_PROVIDERS)}",
            )
        text = query.get("q") or None
        if text is not None and len(text) > MAX_QUERY:
            raise ApiError(400, "invalid_query", f"q has at most {MAX_QUERY} chars")
        raw_reasoning = query.get("reasoning")
        reasoning: bool | None = None
        if raw_reasoning is not None:
            if raw_reasoning not in {"true", "false"}:
                raise ApiError(400, "invalid_query", "reasoning must be true or false")
            reasoning = raw_reasoning == "true"
        raw_limit = query.get("limit")
        limit: int | None = None
        if raw_limit is not None:
            if not _LIMIT.fullmatch(raw_limit) or not 1 <= int(raw_limit) <= MAX_LIMIT:
                raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
            limit = int(raw_limit)
        raw_usage = query.get("usage", DEFAULT_WINDOW)
        if raw_usage not in USAGE_WINDOWS:
            raise ApiError(
                400, "invalid_query", f"usage must be one of {', '.join(USAGE_WINDOWS)}"
            )
        purpose = query.get("purpose") or None
        if purpose is not None and not _PURPOSE.fullmatch(purpose):
            raise ApiError(400, "invalid_query", "purpose is not a meter purpose")
        raw_sort = query.get("sort") or None
        if raw_sort is not None and raw_sort not in CATALOGUE_SORTS:
            msg = f"sort must be one of {', '.join(CATALOGUE_SORTS)}"
            raise ApiError(400, "invalid_query", msg)
        return json_response(
            await catalogue_listing(
                self._providers,
                provider=provider,
                text=text,
                reasoning=reasoning,
                limit=limit,
                usage=raw_usage,
                purpose=purpose,
                sort=raw_sort,
            )
        )

    async def refresh(self, _request: web.Request) -> web.Response:
        """POST: fetch the OpenRouter model lists now."""
        if not self._providers.catalogue_refresh_enabled:
            raise ApiError(
                409,
                "refresh_disabled",
                "the option refresh_openrouter_prices is off",
            )
        if not await self._providers.refresh_catalogue():
            catalogue = self._providers.catalogue
            raise ApiError(
                502,
                "refresh_failed",
                catalogue.error or "the refresh failed",
            )
        return json_response({"sources": self._providers.catalogue.sources_data()})


class UsageApi:
    """``GET api/agents/{id}/usage/today``: the budgets of an agent and of
    the installation, and the calls and tokens of the agent today
    (TASK-162, ``docs/api.md`` "Use of an agent today").

    ``GET api/agents/{id}/usage/week``: the spend of the last 7 days and the
    sources of the spend of today (TASK-210.23, ``docs/api.md`` "Spend of an
    agent this week").

    ``GET api/usage/today``: the budget of each agent today, for the agent
    list (TASK-182, ``docs/api.md`` "Budgets of all agents today").

    ``GET api/usage/providers``: the spend that each provider reports next to the
    recorded spend (TASK-293.12, ``docs/api.md`` "Provider spend by day")."""

    def __init__(self, providers: ProvidersComponent) -> None:
        self._providers = providers

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get("/api/agents/{agent_id:[a-f0-9]{32}}/usage/today", self.today),
            web.get("/api/agents/{agent_id:[a-f0-9]{32}}/usage/week", self.week),
            web.get("/api/usage/today", self.all_today),
            web.get("/api/usage/providers", self.providers),
        ]

    async def today(self, request: web.Request) -> web.Response:
        """GET: the budgets and the use of today."""
        agent_id = request.match_info["agent_id"]
        data = await self._providers.meter.usage_today(agent_id)
        if data is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        return json_response(data)

    async def week(self, request: web.Request) -> web.Response:
        """GET: the spend of each of the last days, and its sources today."""
        agent_id = request.match_info["agent_id"]
        data = await self._providers.meter.usage_week(agent_id)
        if data is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        return json_response(data)

    async def providers(self, request: web.Request) -> web.Response:
        """GET: the provider spend and the recorded spend of each day."""
        text = request.query.get("days", "7")
        days = int(text) if _LIMIT.fullmatch(text) else 0
        if not 1 <= days <= KEEP_DAYS:
            raise ApiError(400, "invalid_query", f"days must be 1 to {KEEP_DAYS}")
        if self._providers.spend is None:
            raise ApiError(503, "not_ready", "the app is starting")
        return json_response(await self._providers.spend.report(days))

    async def all_today(self, _request: web.Request) -> web.Response:
        """GET: the budget of each agent and of the installation today, and
        the OpenRouter credit balance (TASK-186)."""
        data = await self._providers.meter.budgets_today()
        credits = self._providers.credits
        data["credit"] = None if credits is None else credits.status()
        return json_response(data)
