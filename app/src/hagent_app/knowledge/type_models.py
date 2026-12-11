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
estimate, and saves the change only with a confirmation. The confirmation names
the estimate that the operator saw (``SeenEstimate``): a higher cost needs a
new confirmation (TASK-235).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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
from hagent_app.storage import Database, transaction

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SeenEstimate:
    """The estimate that the operator saw and confirmed. ``cost_usd`` is
    ``None`` when the price was unknown."""

    texts: int
    cost_usd: float | None

    def covers(self, estimate: Mapping[str, Any]) -> bool:
        """True when ``estimate`` costs no more than this one. With an unknown
        price, the number of texts is the amount. A price that the operator did
        not see is not covered."""
        cost = estimate["cost_usd"]
        if self.cost_usd is None or cost is None:
            return self.cost_usd is cost and estimate["texts"] <= self.texts
        return bool(cost <= self.cost_usd)


# What a request confirms: an estimate, nothing (``False``), or a cost with no
# amount (``True``, from a client of before TASK-235).
type Confirm = SeenEstimate | bool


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

    async def agent_budget_left(self, agent_id: str) -> Decimal:
        """What an agent can still spend today, in USD."""


def model_setting(kind: str) -> str:
    """The key of the chosen model of a type in ``knowledge_settings``."""
    return f"{kind}.embedding_model"


class TypeModels:
    """The embedders, the chosen models and the estimates of all types."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        db: Database,
        index: SearchIndex,
        client: Callable[[], EmbeddingClient | None],
        *,
        config: KnowledgeConfig,
        costs: Callable[[], EmbeddingCosts | None],
        option_budget_usd: float,
    ) -> None:
        self._db = db
        # The option ``installation_daily_budget_usd``: the old limit of the
        # calls of no agent, when no setting held one.
        self._option_budget = option_budget_usd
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
        """At the first start after the update to one model for each type:
        log what the update did with the limit ``no_agent_daily_budget_usd``.

        With no stored value, the limit was the option. The migration cannot
        read the options, so the rule for the value 0 is here for the option.
        """
        searching = [k for k in self.embedders if (await self._stored(k))[0]]
        found = await self._db.run(
            lambda c: _take_removed_budget(c, self._option_budget, searching)
        )
        if found is None:
            return
        budget, stopped = found
        _LOG.warning(
            "the update removed the setting no_agent_daily_budget_usd (%s). "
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
        self, kind: str, model: EmbeddingModel | None, *, confirm: Confirm
    ) -> None:
        """Change the model of a type for the operator. Raise ``ApiError``
        409 ``reindex_confirm_required`` with the estimate when texts need a
        vector and ``confirm`` does not cover the cost."""
        if model is not None and model != self.embedders[kind].model:
            _require_confirm(await self.estimate(kind, model), confirm)
        await self.select(kind, model)

    async def estimate(self, kind: str, model: EmbeddingModel) -> dict[str, Any]:
        """What a change of the model of a type costs. Raise ``ApiError``
        422 ``no_api_key`` or ``price_unknown`` when the app cannot use the
        model."""
        missing = await self.embedders[kind].missing(model)
        return await self._estimate(kind, model, missing)

    async def confirm_store(
        self, store_id: str, kind: str, *, confirm: Confirm
    ) -> None:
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
            payers: list[dict[str, Any]] = [
                {
                    "agent_id": p.agent_id,
                    "texts": p.texts,
                    "tokens": p.tokens,
                    "cost_usd": cost(p.tokens),
                    "over_budget": False,
                }
                for p in missing
            ]
        except PriceUnknownError as err:
            raise ApiError(
                422, "price_unknown", f"no price is known for {model.model}"
            ) from err
        for payer in payers:
            if payer["agent_id"] is not None:
                left = float(await costs.agent_budget_left(payer["agent_id"]))
                # An unknown price: only an empty budget is sure to refuse.
                payer["over_budget"] = left <= 0 or left < (payer["cost_usd"] or 0)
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


def _require_confirm(estimate: dict[str, Any], confirm: Confirm) -> None:
    if not estimate["texts"]:
        return
    if confirm is True:
        # Another code than the question below: an old client would ask the
        # same question again and again.
        raise ApiError(
            400,
            "confirm_estimate_required",
            "confirm: true does not name the cost that you saw. Reload the page, "
            "or send confirm_estimate with the texts and the cost_usd of the "
            "estimate",
            estimate,
        )
    message = f"{estimate['texts']} texts need a new vector; confirm the cost"
    if isinstance(confirm, SeenEstimate):
        if confirm.covers(estimate):
            return
        message = (
            f"the cost is higher than the confirmed one: {estimate['texts']} texts "
            "need a new vector; confirm the new cost"
        )
    raise ApiError(409, "reindex_confirm_required", message, estimate)


def _take_removed_budget(
    conn: sqlite3.Connection, option: float, searching: Sequence[str]
) -> tuple[str, list[str]] | None:
    """The old limit and the types whose vector search the update turned
    off, the first time only. ``None`` at a later start and in a new install,
    which had no old limit.

    A stored number was the limit, else ``option``. For an option of 0, this
    function does what the migration does for a stored 0: it turns the vector
    search of the types ``searching`` off, and the backup rows let the revert
    file turn it on again.
    """
    with transaction(conn):
        # The marker is a row of its own: the revert file needs the others.
        first = conn.execute(
            "INSERT OR IGNORE INTO knowledge_store_types_backup "
            "(tbl, row_key, old, new) VALUES "
            "('notice', 'no_agent_daily_budget_usd', '', 'logged') RETURNING 1"
        ).fetchone()
        [used] = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM agents) "
            "OR EXISTS (SELECT 1 FROM provider_calls) "
            "OR EXISTS (SELECT 1 FROM search_embeddings) "
            "OR EXISTS (SELECT 1 FROM knowledge_stores WHERE builtin = 0)"
        ).fetchone()
        if first is None or not used:
            return None
        row = conn.execute(
            "SELECT old FROM knowledge_store_types_backup "
            "WHERE tbl = 'app_settings' AND row_key = 'no_agent_daily_budget_usd'"
        ).fetchone()
        stored = None if row is None else json.loads(row[0])
        if isinstance(stored, int | float) and not isinstance(stored, bool):
            budget = f"value {row[0]}"
        else:
            budget = f"value {option} of the option installation_daily_budget_usd"
            if option <= 0:
                _turn_off(conn, searching)
        stopped = conn.execute(
            "SELECT row_key FROM knowledge_store_types_backup "
            "WHERE tbl = 'knowledge_settings' ORDER BY row_key"
        ).fetchall()
    return budget, [str(r[0]).partition(".")[0] for r in stopped]


def _turn_off(conn: sqlite3.Connection, kinds: Sequence[str]) -> None:
    """Turn the vector search of ``kinds`` off, with the backup rows of the
    migration 20261210211643."""
    keys = [(model_setting(kind),) for kind in kinds]
    conn.executemany(
        "INSERT INTO knowledge_store_types_backup (tbl, row_key, old, new) "
        "VALUES ('knowledge_settings', ?1, COALESCE("
        "(SELECT value FROM knowledge_settings WHERE key = ?1), ''), 'null')",
        keys,
    )
    conn.executemany(
        "INSERT OR REPLACE INTO knowledge_settings (key, value) VALUES (?, 'null')",
        keys,
    )


def _parse(raw: str) -> EmbeddingModel | None:
    data = json.loads(raw)
    if data is None:
        return None
    return EmbeddingModel(
        parse_provider(str(data["provider"])),
        str(data["model"]),
        data.get("dimensions"),
    )
