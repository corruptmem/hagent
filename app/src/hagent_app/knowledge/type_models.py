"""The embedding model of each agent type (TASK-231.6).

Each agent type with knowledge stores has one ``Embedder`` (``embedder.py``)
and these rows in ``knowledge_settings``:

- ``<kind>.embedding_model``: the model that the operator chose, as JSON.
  ``null`` turns vector search off. With no row, the default of the options
  applies.
- ``<kind>.embedded_model``: the key of the model in use.
- ``<kind>.kept_models``: the keys of the models whose vectors stay, also
  while vector search is off.

Only the operator changes a model. A change can cost money, because each text
of the type needs a vector of the new model. So the app first gives an
estimate, and saves the change only with a confirmation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, Protocol

from hagent_app.harness.descriptor import DESCRIPTORS, Feature
from hagent_app.http.errors import ApiError
from hagent_app.knowledge.config import KnowledgeConfig
from hagent_app.knowledge.embedder import (
    Embedder,
    EmbeddingModel,
    PendingText,
    in_use_setting,
    kept_setting,
    parse_provider,
    store_settings,
)
from hagent_app.knowledge.index import SearchIndex
from hagent_app.providers.embeddings import EmbeddingClient
from hagent_app.providers.errors import PriceUnknownError
from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)


class EmbeddingCosts(Protocol):
    """What the estimate needs from the providers (``ProvidersComponent``)."""

    def has_key(self, provider: str) -> bool:
        """True when the provider has an API key."""

    def embedding_cost(self, provider: str, model: str, tokens: int) -> Decimal | None:
        """The cost in USD, or ``None`` when only
        ``unknown_price_reserve_usd`` gives an amount. Raise
        ``PriceUnknownError`` when the meter would refuse the calls."""

    async def type_budget(self, kind: str) -> tuple[Decimal, Decimal]:
        """The daily budget of an agent type and its rest, in USD."""


def model_setting(kind: str) -> str:
    """The key of the chosen model of a type in ``knowledge_settings``."""
    return f"{kind}.embedding_model"


class TypeModels:
    """The embedders, the chosen models and the estimates of all types."""

    def __init__(
        self,
        db: Database,
        index: SearchIndex,
        client: Callable[[], EmbeddingClient | None],
        *,
        config: KnowledgeConfig,
        costs: Callable[[], EmbeddingCosts | None],
    ) -> None:
        self._db = db
        self._index = index
        self._config = config
        self._costs = costs
        locks: dict[str, asyncio.Lock] = {}
        self.embedders = {
            d.kind: Embedder(
                d.kind,
                db,
                index,
                client,
                used_models=self._used_models,
                locks=locks,
                batch_size=config.embed_batch_size,
                retry_seconds=config.embed_retry_seconds,
            )
            for d in DESCRIPTORS
            if d.has(Feature.KNOWLEDGE_STORES)
        }

    def _used_models(self) -> set[str]:
        return {k for e in self.embedders.values() for k in e.model_keys()}

    async def start(self) -> None:
        """Set the stored model of each type, then start the embedders. Each
        model is set before the first embedder runs: it deletes the vectors
        of the models that no type keeps."""
        await self._report_update()
        for kind, embedder in self.embedders.items():
            embedder.set_model(*await self._stored(kind))
        for embedder in self.embedders.values():
            embedder.start()

    async def stop(self) -> None:
        """Stop the embedders."""
        for embedder in self.embedders.values():
            await embedder.stop()

    def retry_now(self) -> None:
        """End the wait of each embedder after a failed try: the operator
        changed a key or a budget."""
        for embedder in self.embedders.values():
            embedder.retry_now()

    async def _report_update(self) -> None:
        """Log one time what the update to one model for each type did with
        the removed setting ``no_agent_daily_budget_usd``."""
        found = await self._db.run(_take_removed_budget)
        if found is None:
            return
        budget, stopped = found
        _LOG.warning(
            "the update removed the setting no_agent_daily_budget_usd (value %s). "
            "It no longer limits the embeddings of documents: they count in the "
            "daily budget of each agent type",
            budget,
        )
        if stopped:
            _LOG.warning(
                "the removed value allowed no embeddings of documents, so the "
                "update turned vector search off for: %s. The vectors stay. To "
                "turn it on, choose the model in Settings, on the Knowledge page "
                "of the agent type",
                ", ".join(stopped),
            )

    def wake(self) -> None:
        """Tell each embedder that new passages wait."""
        for embedder in self.embedders.values():
            embedder.wake()

    async def _stored(
        self, kind: str
    ) -> tuple[EmbeddingModel | None, EmbeddingModel | None, list[str]]:
        """The chosen model, the model in use and the kept models of a type."""

        def read(conn: sqlite3.Connection) -> dict[str, str]:
            rows = conn.execute(
                "SELECT key, value FROM knowledge_settings WHERE key IN (?, ?, ?)",
                (model_setting(kind), in_use_setting(kind), kept_setting(kind)),
            )
            return {str(r[0]): str(r[1]) for r in rows}

        rows = await self._db.run(read)
        raw, key = rows.get(model_setting(kind)), rows.get(in_use_setting(kind))
        in_use = None
        if key is not None:
            try:
                in_use = EmbeddingModel.from_key(key)
            except ValueError:
                _LOG.warning("cannot read the model in use of %s agents: %s", kind, key)
        model = self._default_model() if raw is None else _parse(raw)
        return model, in_use, json.loads(rows.get(kept_setting(kind), "[]"))

    def _default_model(self) -> EmbeddingModel | None:
        if not self._config.embedding_model:
            return None
        return EmbeddingModel(
            parse_provider(self._config.embedding_provider),
            self._config.embedding_model,
            self._config.embedding_dimensions,
        )

    async def select(self, kind: str, model: EmbeddingModel | None) -> None:
        """Store and use the model of a type, with no check. ``change`` is
        the path of the operator."""
        kept = self.embedders[kind].model_keys()
        if model is not None:
            kept.add(model.key)
        rows = {
            model_setting(kind): json.dumps(model.to_data() if model else None),
            kept_setting(kind): json.dumps(sorted(kept)),
        }
        await self._db.run(lambda c: store_settings(c, rows))
        self.embedders[kind].set_model(model)

    async def change(
        self, kind: str, model: EmbeddingModel | None, *, confirm: bool
    ) -> None:
        """Change the model of a type for the operator. Raise ``ApiError``
        409 ``reindex_confirm_required`` with the estimate when texts need a
        vector and ``confirm`` is false."""
        if model is not None and model != self.embedders[kind].model:
            _require_confirm(await self.estimate(kind, model), confirm)
        await self.select(kind, model)

    async def estimate(self, kind: str, model: EmbeddingModel) -> dict[str, Any]:
        """What a change of the model of a type costs. Raise ``ApiError``
        422 ``no_api_key`` or ``price_unknown`` when the app cannot use the
        model."""
        missing = await self.embedders[kind].missing(model)
        return await self._estimate(kind, model, missing)

    async def confirm_store(self, store_id: str, kind: str, *, confirm: bool) -> None:
        """Check the move of a store to the type ``kind``: its texts with no
        vector of the model of that type have a cost, as in ``change``."""
        embedder = self.embedders[kind]
        if embedder.model is None:
            return
        missing = await embedder.missing_of_store(store_id, embedder.model)
        if missing:
            found = await self._estimate(kind, embedder.model, missing)
            _require_confirm(found, confirm)

    async def _estimate(
        self, kind: str, model: EmbeddingModel, missing: Sequence[PendingText]
    ) -> dict[str, Any]:
        costs = self._costs()
        if costs is None:
            raise ApiError(503, "not_ready", "the providers are not running")
        if not costs.has_key(model.provider):
            raise ApiError(
                422, "no_api_key", f"the provider {model.provider} has no API key"
            )

        def cost(tokens: int) -> float | None:
            usd = costs.embedding_cost(model.provider, model.model, tokens)
            return None if usd is None else float(usd)

        tokens = sum(p.tokens for p in missing)
        try:
            total = cost(tokens)
            payers = [
                {
                    "agent_id": p.agent_id,
                    "texts": p.texts,
                    "tokens": p.tokens,
                    "cost_usd": cost(p.tokens),
                }
                for p in missing
            ]
        except PriceUnknownError as err:
            raise ApiError(
                422, "price_unknown", f"no price is known for {model.model}"
            ) from err
        budget, rest = await costs.type_budget(kind)
        return {
            "embedding": model.to_data(),
            "texts": sum(p.texts for p in missing),
            "tokens": tokens,
            "cost_usd": total,
            "payers": payers,
            "budget_usd": float(budget),
            "budget_left_usd": float(rest),
        }


def _require_confirm(estimate: dict[str, Any], confirm: bool) -> None:
    if estimate["texts"] and not confirm:
        raise ApiError(
            409,
            "reindex_confirm_required",
            f"{estimate['texts']} texts need a new vector; confirm the cost",
            estimate,
        )


def _take_removed_budget(
    conn: sqlite3.Connection,
) -> tuple[str, list[str]] | None:
    """The removed value and the types whose vector search the migration
    turned off, the first time only. ``None`` when there was no value."""
    # The marker is a row of its own: the revert file needs the backup row.
    row = conn.execute(
        "INSERT INTO knowledge_store_types_backup (tbl, row_key, old, new) "
        "SELECT 'notice', row_key, old, 'logged' FROM knowledge_store_types_backup "
        "WHERE tbl = 'app_settings' AND row_key = 'no_agent_daily_budget_usd' "
        "AND NOT EXISTS (SELECT 1 FROM knowledge_store_types_backup "
        "WHERE tbl = 'notice') RETURNING old"
    ).fetchone()
    if row is None:
        return None
    stopped = conn.execute(
        "SELECT row_key FROM knowledge_store_types_backup "
        "WHERE tbl = 'knowledge_settings' ORDER BY row_key"
    ).fetchall()
    return str(row[0]), [str(r[0]).partition(".")[0] for r in stopped]


def _parse(raw: str) -> EmbeddingModel | None:
    data = json.loads(raw)
    if data is None:
        return None
    return EmbeddingModel(
        parse_provider(str(data["provider"])),
        str(data["model"]),
        data.get("dimensions"),
    )
