"""The OpenRouter price lists.

OpenRouter publishes its prices at ``GET /api/v1/models`` (chat models) and
``GET /api/v1/embeddings/models``. Both endpoints are public, so the refresh
sends no API key. The refresh (``refresh.py``) stores each model's
``pricing`` object in the ``openrouter_prices`` table and replaces the
OpenRouter layer of the price table. It also keeps the context window, the
reasoning support and the first-seen time of each chat model, for the model
catalogue (``catalogue.py``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hagent_app.providers.prices import PriceTable
from hagent_app.storage import Database, transaction

CHAT_LIST = "/models"
EMBEDDING_LIST = "/embeddings/models"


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


def table_pricing(kind: str, pricing: Mapping[str, Any]) -> Mapping[str, Any]:
    """The pricing of a model for the price table. An embedding model has
    no output, so the list gives no ``completion`` rate: it is zero. For a
    chat model, a missing rate stays missing, and the price table counts
    the price as unknown (``prices.rates_from_openrouter``)."""
    if kind == "embedding" and "completion" not in pricing:
        return {**pricing, "completion": "0"}
    return pricing


async def load_stored(db: Database) -> tuple[dict[str, Any], str | None]:
    """Return the stored prices and the oldest fetch time."""

    def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None]:
        rows = conn.execute(
            "SELECT model, pricing, fetched_at, kind FROM openrouter_prices"
        ).fetchall()
        prices = {row[0]: table_pricing(row[3], json.loads(row[1])) for row in rows}
        oldest = min((row[2] for row in rows), default=None)
        return prices, oldest

    return await db.run(run)


@dataclass(frozen=True, slots=True)
class ListFacts:
    """The facts of one OpenRouter chat model besides its price."""

    context_length: int | None = None
    reasoning: bool | None = None
    first_seen: str | None = None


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
        length = item.get("context_length")
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            length = None
        params = item.get("supported_parameters")
        reasoning = "reasoning" in params if isinstance(params, list) else None
        out[item["id"]] = ListFacts(length, reasoning)
    return out


async def load_facts(db: Database) -> dict[str, ListFacts]:
    """Return the stored facts of the OpenRouter chat models."""

    def run(conn: sqlite3.Connection) -> dict[str, ListFacts]:
        rows = conn.execute(
            "SELECT model, context_length, reasoning, first_seen"
            " FROM openrouter_prices WHERE kind = 'chat'"
        ).fetchall()
        return {
            row[0]: ListFacts(row[1], None if row[2] is None else bool(row[2]), row[3])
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
                    )
                )
            conn.executemany(
                "INSERT OR REPLACE INTO openrouter_prices (model, kind, pricing,"
                " fetched_at, context_length, reasoning, first_seen)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                values,
            )

    await db.run(run)
    prices.set_openrouter(
        {
            model: table_pricing(kind, json.loads(pricing))
            for model, kind, pricing in rows
        },
        fetched_at,
    )
