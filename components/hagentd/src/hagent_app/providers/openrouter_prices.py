"""The OpenRouter price lists.

OpenRouter publishes the prices of its chat models at
``GET /api/v1/models``. The endpoint is public, so the refresh sends no API
key. The refresh (``refresh.py``) stores each model's
``pricing`` object in the ``openrouter_prices`` table and replaces the
OpenRouter layer of the price table. It also keeps the context window, the
reasoning support, the first-seen time and the dates of each chat model, for the model
catalogue (``catalogue.py``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from hagent_app.providers.prices import PriceTable
from hagent_app.storage import Database, transaction

CHAT_LIST = "/models"


def parse_price_list(body: Any) -> dict[str, Mapping[str, Any]]:
    """Return ``{model ID: pricing}`` from an OpenRouter model list."""
    out: dict[str, Mapping[str, Any]] = {}
    data = body.get("data") if isinstance(body, Mapping) else None
    for item in data or []:
        if not isinstance(item, Mapping):
            continue
        model = item.get("id")
        pricing = item.get("pricing")
        if isinstance(model, str) and isinstance(pricing, Mapping):
            out[model] = pricing
    return out


async def load_stored(db: Database) -> tuple[dict[str, Any], str | None]:
    """Return the stored prices and the oldest fetch time."""

    def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None]:
        rows = conn.execute(
            "SELECT model, pricing, fetched_at FROM openrouter_prices"
            " WHERE kind = 'chat'"
        ).fetchall()
        prices = {row[0]: json.loads(row[1]) for row in rows}
        oldest = min((row[2] for row in rows), default=None)
        return prices, oldest

    return await db.run(run)


@dataclass(frozen=True, slots=True)
class ListFacts:
    """The facts of one OpenRouter chat model besides its price."""

    context_length: int | None = None
    reasoning: bool | None = None
    first_seen: str | None = None
    # The highest output limit, or ``None`` when the list does not give one.
    max_output: int | None = None
    # ISO dates: the release of the model, and the day when OpenRouter ends it.
    released: str | None = None
    expires: str | None = None


def parse_list_facts(body: Any) -> dict[str, ListFacts]:
    """Return ``{model ID: facts}`` from the OpenRouter chat model list.

    ``reasoning`` is true when ``supported_parameters`` lists
    ``reasoning``, and ``None`` when the model has no such list.
    """
    out: dict[str, ListFacts] = {}
    data = body.get("data") if isinstance(body, Mapping) else None
    for item in data or []:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
            continue
        length = _count(item.get("context_length"))
        top = item.get("top_provider")
        most = top.get("max_completion_tokens") if isinstance(top, Mapping) else None
        params = item.get("supported_parameters")
        reasoning = "reasoning" in params if isinstance(params, list) else None
        out[item["id"]] = ListFacts(
            length,
            reasoning,
            max_output=_count(most),
            released=_day(item.get("created")),
            expires=_iso_day(item.get("expiration_date")),
        )
    return out


def _count(value: Any) -> int | None:
    """A whole number above 0, or ``None``."""
    return value if type(value) is int and value > 0 else None


def _day(value: Any) -> str | None:
    """The date of a Unix time, or ``None``."""
    seconds = _count(value)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC).date().isoformat()
    except ValueError, OverflowError, OSError:
        return None


def _iso_day(value: Any) -> str | None:
    """The date at the start of an ISO text, or ``None``."""
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except TypeError, ValueError:
        return None


async def load_facts(db: Database) -> dict[str, ListFacts]:
    """Return the stored facts of the OpenRouter chat models."""

    def run(conn: sqlite3.Connection) -> dict[str, ListFacts]:
        rows = conn.execute(
            "SELECT model, context_length, reasoning, first_seen, max_output,"
            " released, expires FROM openrouter_prices WHERE kind = 'chat'"
        ).fetchall()
        return {
            row[0]: ListFacts(
                row[1], None if row[2] is None else bool(row[2]), *row[3:]
            )
            for row in rows
        }

    return await db.run(run)


async def store_lists(
    db: Database,
    prices: PriceTable,
    rows: list[tuple[str, str, str]],
    facts: Mapping[str, ListFacts],
    fetched_at: str,
) -> None:
    """Replace the stored lists and the OpenRouter layer of ``prices``.

    ``rows`` holds ``(model, kind, pricing JSON)``. ``facts`` holds the
    facts of the chat models. A model that the store has already keeps its
    ``first_seen``. A model that the new lists do not have leaves the store.
    """

    def run(conn: sqlite3.Connection) -> None:
        with transaction(conn):
            seen = dict(conn.execute("SELECT model, first_seen FROM openrouter_prices"))
            conn.execute("DELETE FROM openrouter_prices")
            values = []
            for model, kind, pricing in rows:
                fact = facts.get(model, ListFacts()) if kind == "chat" else ListFacts()
                values.append(
                    (
                        model,
                        kind,
                        pricing,
                        fetched_at,
                        fact.context_length,
                        None if fact.reasoning is None else int(fact.reasoning),
                        seen.get(model) or fetched_at,
                        fact.max_output,
                        fact.released,
                        fact.expires,
                    )
                )
            conn.executemany(
                "INSERT OR REPLACE INTO openrouter_prices (model, kind, pricing,"
                " fetched_at, context_length, reasoning, first_seen, max_output,"
                " released, expires) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )

    await db.run(run)
    prices.set_openrouter(
        {model: json.loads(pricing) for model, _kind, pricing in rows},
        fetched_at,
    )
