"""The background embedding queue of one agent type (design section 13.3).

Each agent type with knowledge stores has its own ``Embedder`` with its own
model (TASK-231.6). A spent budget, a missing key or a provider error of one
type does not stop the other type.

The queue is the set of passages of the type that have no vector for the
model of the type. The passages of a type are:

- the passages of its stores. The built-in reference store counts only while
  the type has a live agent.
- the history passages of its agents.
- the entity catalogue, only while the type has a live agent.

The embedder takes them in batches and calls the embedding provider. It
embeds each content hash once per model: passages with the same text share
one vector, also between types with the same model.

Charges:

- Text that an agent writes counts towards the budget of that agent
  (``charge_agent_id`` of the passage), when the agent is a live agent of
  the type.
- Each other text (a document, the reference store, the entity catalogue)
  counts towards the budget of the type.

**A change of the model.** The type has a chosen model, and a model in use.
The embedder makes the vectors of the chosen model. The search uses the
model in use until each text has a vector of the chosen model. Then the
chosen model becomes the model in use. A text whose agent has no budget does
not stop the change: it gets its vector later. But a refusal that only the
open reservations of other calls cause does stop it: the next try comes soon.

The type keeps the vectors of each model that the operator chose since the
last complete index (``kept_models``): they cost money. So they stay when the
operator turns vector search off, also in the middle of a change. An index is
complete when each text has a vector, also the texts of agents with no
budget. Then the embedder deletes the vectors of the other models that no
type keeps. It also deletes vectors whose text no longer exists.

If the provider fails, the embedder records the reason, waits, and tries
again. Each failed try that cost money (a bad response) makes the next wait
two times longer, up to ``MAX_RETRY_SECONDS``. Another failed try does not.
These events end a wait: a new budget day, ``retry_now`` (a change of the
settings or of the model), and a query of the same model that works. Search
uses keywords only for passages that have no vector.

``search_error`` says if the search can use vectors. It is the only place
that decides this for the status.

If the budget of one agent refuses a batch (``BudgetExceededError`` with
scope ``agent``), the embedder skips the passages of that agent for the
rest of the drain and continues with the other passages. It lists the
skipped agents in ``budget_skipped`` and tries them again after the retry
time. So one agent that spent its budget does not stop the vectors of other
agents, documents and the entity catalogue.

The budget of the type can refuse a batch too. A batch of another payer can be
smaller and still fit, so the drain skips only the texts of this payer
(TASK-235). It does not ask again for a refused payer. Then it ends with the
error of the first refusal: the queue waits for the retry time, and a change of
the model does not complete. A refusal of the queue stores no budget hold
(``providers/meter.py``), so it never stops the turns of the agents.

Each type has its own cache of query vectors, also when two types use one
model. A shared cache would save the cost of an equal query. But a hit makes no
request to the provider. So an agent could measure the time of its search and
find out that the other type asked the same. A hit also adds no call record and
no cost (TASK-235).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hagent_app.knowledge import vectors
from hagent_app.knowledge.index import SearchIndex, content_hash
from hagent_app.providers.config import CHAT_ONLY_PROVIDERS, PROVIDERS, Provider
from hagent_app.providers.embeddings import CHARS_PER_TOKEN, EmbeddingClient
from hagent_app.providers.errors import BudgetExceededError, billed_unknown
from hagent_app.providers.meter import local_now, next_budget_day
from hagent_app.storage import Database, transaction

_LOG = logging.getLogger(__name__)
QUERY_CACHE_SIZE = 256
# The longest wait after failed tries that cost money.
MAX_RETRY_SECONDS = 3600.0


@dataclass(frozen=True, slots=True)
class EmbeddingModel:
    """An embedding model."""

    provider: Provider
    model: str
    dimensions: int | None = None

    @property
    def key(self) -> str:
        """The key of the vectors of this model in ``search_embeddings``."""
        dims = "" if self.dimensions is None else str(self.dimensions)
        return f"{self.provider}:{self.model}:{dims}"

    @classmethod
    def from_key(cls, key: str) -> EmbeddingModel:
        """The model of ``key``. The name of a model can hold a colon."""
        provider, _, rest = key.partition(":")
        model, _, dims = rest.rpartition(":")
        return cls(parse_provider(provider), model, int(dims) if dims else None)

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "provider": self.provider,
            "model": self.model,
            "dimensions": self.dimensions,
        }


def parse_provider(value: str) -> Provider:
    """A provider name, or ``ValueError``. A chat-only provider
    (``anthropic``) has no embeddings."""
    for provider in PROVIDERS:
        if provider == value and provider not in CHAT_ONLY_PROVIDERS:
            return provider
    msg = f"unknown provider {value!r}"
    raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class PendingText:
    """The texts with no vector for a model, for one payer. ``agent_id`` is
    ``None`` for the texts that the agent type pays."""

    agent_id: str | None
    texts: int
    tokens: int


# The passages of one agent type, with the payer of each. The parameter
# ``kind`` is the type.
_PASSAGES = """
FROM search_passages p
LEFT JOIN knowledge_stores s
    ON p.collection = 'knowledge' AND s.id = p.store_id
LEFT JOIN agents o ON o.id = p.agent_id
LEFT JOIN agents c ON c.id = p.charge_agent_id
CROSS JOIN (
    SELECT EXISTS (
        SELECT 1 FROM agents WHERE kind = :kind AND deleted_at IS NULL
    ) AS live
) t
WHERE CASE p.collection
        WHEN 'knowledge' THEN s.agent_kind = :kind AND s.deleted_at IS NULL
            AND (s.builtin = 0 OR t.live)
        WHEN 'entity' THEN t.live
        ELSE o.kind = :kind
    END
    AND NOT EXISTS (
        SELECT 1 FROM search_embeddings e
        WHERE e.content_hash = p.content_hash AND e.model = :model
    )
"""
_PAYER = "CASE WHEN c.kind = :kind AND c.deleted_at IS NULL THEN p.charge_agent_id END"


class Embedder:
    """Fills ``search_embeddings`` for one agent type, from a background
    task."""

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        kind: str,
        db: Database,
        index: SearchIndex,
        client: Callable[[], EmbeddingClient | None],
        *,
        used_models: Callable[[], Iterable[str]],
        locks: dict[str, asyncio.Lock],
        batch_size: int = 64,
        retry_seconds: float = 60.0,
    ) -> None:
        self.kind = kind
        self._db = db
        self._index = index
        self._client = client
        # The model keys that any type uses: their vectors stay.
        self._used_models = used_models
        # One lock for each model key, shared by all types: two types with
        # one model must not both pay for the same text.
        self._locks = locks
        self._batch_size = batch_size
        self._retry = retry_seconds
        self._model: EmbeddingModel | None = None
        self._in_use: EmbeddingModel | None = None
        # The keys of the models chosen since the last complete index.
        self._kept: set[str] = set()
        self._clock = local_now
        # The failed tries in a row that cost money.
        self._failures = 0
        # True from the answer of the provider until its vectors are stored:
        # a failure in this time cost money.
        self._paid = False
        # A query ended a wait, and no batch worked since.
        self._query_retried = False
        self._retry_now = asyncio.Event()
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        # Counts wake calls, so that a drain that started before a wake does
        # not report the queue as idle.
        self._wakes = 0
        self._task: asyncio.Task[None] | None = None
        self._query_cache: dict[tuple[str, str], list[float]] = {}
        self._retry_handle: asyncio.TimerHandle | None = None
        # The last error of the queue for each model key.
        self._queue_errors: dict[str, str] = {}
        # The last query that asked the provider: its model key and error.
        self._last_query: tuple[str, str | None] | None = None
        self.embedded_texts = 0
        # Agents whose budget refused their batch in the last drain.
        self.budget_skipped: tuple[str, ...] = ()

    @property
    def model(self) -> EmbeddingModel | None:
        """The chosen model of the type, or ``None``."""
        return self._model

    @property
    def search_model(self) -> EmbeddingModel | None:
        """The model that the search uses: the model in use until the chosen
        model has each vector. ``None`` when the vector search is off."""
        if self._model is None:
            return None
        return self._in_use or self._model

    @property
    def last_error(self) -> str | None:
        """The error of the queue, for the chosen model."""
        return None if self._model is None else self._queue_errors.get(self._model.key)

    @property
    def search_error(self) -> str | None:
        """Why the search cannot use the vectors of its model, or ``None``.

        The last query of that model decides. With no query, the last error
        of the queue for that model decides. An error of a new model does
        not change the search.
        """
        model = self.search_model
        if model is None:
            return None
        if self._last_query is not None and self._last_query[0] == model.key:
            return self._last_query[1]
        return self._queue_errors.get(model.key)

    def model_keys(self) -> set[str]:
        """The keys of the models whose vectors this type keeps."""
        models = {m.key for m in (self._model, self._in_use) if m is not None}
        return models | self._kept

    def set_model(
        self,
        model: EmbeddingModel | None,
        in_use: EmbeddingModel | None = None,
        kept: Iterable[str] = (),
    ) -> None:
        """Select the model. A change puts each text with no vector of the
        model in the queue. ``in_use`` is the stored model in use and
        ``kept`` the stored models to keep, at the start of the app."""
        if in_use is not None:
            self._in_use = in_use
        self._kept |= {*self.model_keys(), *kept}
        if model is not None:
            self._kept.add(model.key)
        if model != self._model:
            self._model = model
            self._query_cache.clear()
            if model is not None:
                self._queue_errors.pop(model.key, None)
        if model is not None and self._index.vectors_loaded:
            self._index.embed_queries[self.kind] = self.embed_query
        else:
            self._index.embed_queries.pop(self.kind, None)
        self.retry_now()

    def retry_now(self) -> None:
        """Try again at once, also in the wait after a failed try: the
        operator changed something."""
        self._failures = 0
        self._query_retried = False
        self._retry_now.set()
        self.wake()

    def start(self) -> None:
        """Start the background task."""
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name=f"knowledge-embedder-{self.kind}"
            )

    async def stop(self) -> None:
        """Stop the background task."""
        if self._retry_handle is not None:
            self._retry_handle.cancel()
            self._retry_handle = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def wake(self) -> None:
        """Tell the task that new passages wait."""
        self._wakes += 1
        self._idle.clear()
        self._wake.set()

    async def wait_idle(self) -> None:
        """Wait until the queue is empty or the provider failed (for tests)."""
        await self._idle.wait()

    async def embed_query(
        self, text: str, agent_id: str | None = None
    ) -> tuple[str, list[float]] | None:
        """The vector of a search query. Charge it to ``agent_id``, or with
        ``None`` to the type.

        A query that is in the cache costs nothing.
        """
        model = self.search_model
        client = self._client()
        if model is None or client is None or not self._index.vectors_loaded:
            return None
        cache_key = (model.key, content_hash(text))
        cached = self._query_cache.get(cache_key)
        if cached is None:
            try:
                result = await client.embed(
                    model.provider,
                    model.model,
                    [text],
                    agent_id=agent_id,
                    harness=self.kind,
                    dimensions=model.dimensions,
                    purpose="recall",
                )
            except Exception as err:
                # The spent budget of one agent says nothing about the type.
                if not (isinstance(err, BudgetExceededError) and err.scope == "agent"):
                    self._last_query = (model.key, str(err))
                raise
            self._query_worked(model)
            cached = result.vectors[0]
            if len(self._query_cache) >= QUERY_CACHE_SIZE:
                self._query_cache.pop(next(iter(self._query_cache)))
            self._query_cache[cache_key] = cached
        return model.key, cached

    def _query_worked(self, model: EmbeddingModel) -> None:
        """The provider answers for ``model``. So the old error of the queue
        for this model is over, and the queue tries again at once.

        A batch can fail while queries work, and each such try can cost
        money. So only the first query after a batch that worked does this.
        """
        self._last_query = (model.key, None)
        if model.key not in self._queue_errors or self._query_retried:
            return
        del self._queue_errors[model.key]
        if model == self._model:
            self._query_retried = self._failures > 0
            self._retry_now.set()
            self.wake()

    def _batch_worked(self, key: str) -> None:
        """The provider made vectors of the model ``key``, or no text waits."""
        self._queue_errors.pop(key, None)
        self._failures = 0
        self._query_retried = False

    async def pending(self) -> int:
        """The number of texts of the type with no vector for the model."""
        if self._model is None:
            return 0
        return sum(p.texts for p in await self.missing(self._model))

    async def missing(self, model: EmbeddingModel) -> list[PendingText]:
        """The texts of the type with no vector for ``model``, by payer: the
        type first, then each agent. The tokens are the estimate that the
        budget reservation of the calls uses."""
        args = {"kind": self.kind, "model": model.key}

        def count(conn: sqlite3.Connection) -> list[PendingText]:
            rows = conn.execute(
                "SELECT payer, COUNT(*), SUM(chars) FROM ("  # noqa: S608 - fixed SQL
                f"SELECT MIN({_PAYER}) AS payer, LENGTH(MIN(p.text)) AS chars "
                f"{_PASSAGES} GROUP BY p.content_hash) GROUP BY payer ORDER BY payer",
                args,
            ).fetchall()
            return [
                PendingText(r[0], int(r[1]), int(r[2]) // CHARS_PER_TOKEN + int(r[1]))
                for r in rows
            ]

        return await self._db.run(count)

    async def missing_of_store(
        self, store_id: str, model: EmbeddingModel
    ) -> list[PendingText]:
        """The texts of a store of another type with no vector for
        ``model``. After a move of the store, this type pays for each."""

        def count(conn: sqlite3.Connection) -> list[PendingText]:
            texts, chars = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(chars), 0) FROM ("
                "SELECT LENGTH(MIN(p.text)) AS chars FROM search_passages p "
                "WHERE p.collection = 'knowledge' AND p.store_id = ? "
                "AND NOT EXISTS (SELECT 1 FROM search_embeddings e "
                "WHERE e.content_hash = p.content_hash AND e.model = ?) "
                "GROUP BY p.content_hash)",
                (store_id, model.key),
            ).fetchone()
            if not texts:
                return []
            return [PendingText(None, texts, chars // CHARS_PER_TOKEN + texts)]

        return await self._db.run(count)

    async def _loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            self._retry_now.clear()
            wakes = self._wakes
            model = self._model
            self._paid = False
            try:
                skipped, reserved = await self._drain()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                if model is not None:
                    self._queue_errors[model.key] = str(err)
                paid = self._paid or billed_unknown(err)
                wait = self._wait_seconds(paid=paid)
                self._failures += paid
                _LOG.warning(
                    "the embedding for %s agents failed, retry in %ss: %s",
                    self.kind,
                    wait,
                    err,
                )
                self._idle.set()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._retry_now.wait(), wait)
                self._wake.set()
                continue
            if model is not None:
                self._batch_worked(model.key)
            self.budget_skipped = tuple(sorted(skipped))
            if (skipped or reserved) and self._retry_handle is None:
                self._retry_handle = asyncio.get_running_loop().call_later(
                    self._retry, self._retry_skipped
                )
            if wakes == self._wakes:
                self._idle.set()

    def _wait_seconds(self, *, paid: bool) -> float:
        """The wait before the next try. ``paid``: the failed try cost
        money. A new budget day ends each wait."""
        wait = self._retry
        if paid:
            # The limit of the exponent keeps the number small.
            longer = self._retry * 2.0 ** min(self._failures, 30)
            wait = max(min(longer, MAX_RETRY_SECONDS), self._retry)
        now = self._clock()
        # One second more: the timer must not end before the day does.
        return min(wait, (next_budget_day(now) - now).total_seconds() + 1)

    def _retry_skipped(self) -> None:
        self._retry_handle = None
        self.wake()

    def _batch_reader(
        self, key: str, skip: set[str | None]
    ) -> Callable[
        [sqlite3.Connection], tuple[str | None, list[tuple[str, str]]] | None
    ]:
        size = self._batch_size
        skipped = tuple(skip)

        def read(
            conn: sqlite3.Connection,
        ) -> tuple[str | None, list[tuple[str, str]]] | None:
            return _next_batch(conn, self.kind, key, size, skipped)

        return read

    async def _drain(self) -> tuple[set[str], set[str]]:
        """Embed batches until no passage waits. Then delete stale vectors.

        Return the agents whose budget refused their batch, and the agents
        whose batch did not fit only because of open reservations. Raise the
        first refusal of the budget of the type, after the batches of the
        other payers.
        """
        skip: set[str] = set()
        reserved: set[str] = set()
        # The payers whose batch the budget of the type refused.
        refused: dict[str | None, BudgetExceededError] = {}
        model = self._model
        if model is None or not self._index.vectors_loaded:
            return skip, reserved
        client = self._client()
        if client is None:
            return skip, reserved
        key = model.key
        while True:
            if self._model != model:
                # Another model: ``set_model`` woke the task, and the next
                # drain takes it. The old queue must cost nothing more.
                return skip, reserved
            async with self._locks.setdefault(key, asyncio.Lock()):
                batch = await self._db.run(
                    self._batch_reader(key, {*skip, *reserved, *refused})
                )
                if not batch:
                    break
                charge, items = batch
                try:
                    result = await client.embed(
                        model.provider,
                        model.model,
                        [text for _, text in items],
                        agent_id=charge,
                        harness=self.kind,
                        dimensions=model.dimensions,
                    )
                except BudgetExceededError as err:
                    if charge is None or err.scope != "agent":
                        refused[charge] = err
                        continue
                    _LOG.info("agent %s is over budget; skip its embeddings", charge)
                    (reserved if err.reserved else skip).add(charge)
                    continue
                self._paid = True
                rows = [
                    (h, key, len(v), vectors.serialize(v))
                    for (h, _), v in zip(items, result.vectors, strict=True)
                ]
                await self._db.run(_writer(rows))
                self._paid = False
            self.embedded_texts += len(rows)
            self._batch_worked(key)
        if refused:
            self.budget_skipped = tuple(sorted(skip))
            raise next(iter(refused.values()))
        if self._model == model:
            await self._finish(model, skip, reserved)
        return skip, reserved

    async def _finish(
        self, model: EmbeddingModel, skip: set[str], reserved: set[str]
    ) -> None:
        """Each text has a vector of ``model``, apart from the texts of the
        agents in ``skip`` (no budget) and ``reserved`` (the drain can embed
        them soon). Only ``reserved`` stops the change of the search.

        The vectors of the other models go only when each text has one: until
        then, a change back costs nothing. The stored rows come first, so
        that a restart keeps the state.
        """
        key = model.key
        state: dict[str, str] = {}
        switch = not reserved and self._in_use != model
        complete = not reserved and not skip and self._kept != {key}
        if switch:
            state[in_use_setting(self.kind)] = key
        if complete:
            state[kept_setting(self.kind)] = json.dumps([key])
        before = set(self._kept)
        if state:
            await self._db.run(lambda c: store_settings(c, state))
        if switch:
            self._query_cache.clear()
            self._in_use = model
        if complete:
            # The operator can choose one more model during the write.
            self._kept = (self._kept - before) | {key}
        keep = sorted({*self._used_models(), key})
        await self._db.run(lambda c: _prune(c, keep))


def in_use_setting(kind: str) -> str:
    """The key of the model in use of a type in ``knowledge_settings``."""
    return f"{kind}.embedded_model"


def kept_setting(kind: str) -> str:
    """The key of the models that a type keeps in ``knowledge_settings``: a
    JSON array of model keys."""
    return f"{kind}.kept_models"


def store_settings(conn: sqlite3.Connection, rows: dict[str, str]) -> None:
    """Write rows of ``knowledge_settings``."""
    with transaction(conn):
        conn.executemany(
            "INSERT INTO knowledge_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            list(rows.items()),
        )


def _writer(
    rows: list[tuple[str, str, int, bytes]],
) -> Callable[[sqlite3.Connection], None]:
    def write(conn: sqlite3.Connection) -> None:
        _store(conn, rows)

    return write


def _next_batch(
    conn: sqlite3.Connection,
    kind: str,
    key: str,
    size: int,
    skip: Sequence[str | None] = (),
) -> tuple[str | None, list[tuple[str, str]]] | None:
    """The next batch: hashes with no vector, all with the same payer.

    Hashes that a payer in ``skip`` pays are left out. ``None`` is the type.
    """
    rows = conn.execute(
        f"SELECT p.content_hash, MIN(p.text), MIN({_PAYER}) AS payer "  # noqa: S608 - fixed SQL
        f"{_PASSAGES} GROUP BY p.content_hash HAVING NOT EXISTS "
        "(SELECT 1 FROM json_each(:skip) WHERE value IS payer) "
        "ORDER BY MIN(p.id) LIMIT :rows",
        {"kind": kind, "model": key, "skip": json.dumps(list(skip)), "rows": size * 4},
    ).fetchall()
    if not rows:
        return None
    charge = rows[0][2]
    items = [(r[0], r[1]) for r in rows if r[2] == charge][:size]
    return charge, items


def _store(conn: sqlite3.Connection, rows: list[tuple[str, str, int, bytes]]) -> None:
    now = datetime.now(UTC).isoformat()
    with transaction(conn):
        conn.executemany(
            "INSERT OR IGNORE INTO search_embeddings "
            "(content_hash, model, dims, vector, created_at) VALUES (?, ?, ?, ?, ?)",
            [(*row, now) for row in rows],
        )


def _prune(conn: sqlite3.Connection, keep: Sequence[str]) -> None:
    """Delete the vectors of each model that is not in ``keep``, and the
    vectors whose text no longer exists."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM search_embeddings WHERE model NOT IN "
            "(SELECT value FROM json_each(?)) OR content_hash NOT IN "
            "(SELECT content_hash FROM search_passages)",
            (json.dumps(list(keep)),),
        )
