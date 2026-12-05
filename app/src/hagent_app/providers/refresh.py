"""The daily refresh of the OpenRouter model lists.

The refresh fetches ``GET /api/v1/models`` (chat models) and
``GET /api/v1/embeddings/models``. Both endpoints are public, so the
refresh sends no API key. One fetch of the chat list feeds two users:

- the OpenRouter layer of the price table (``prices.py``);
- the model catalogue (``catalogue.py``): the context length, the
  reasoning support and the first-seen time of each chat model.

The refresher checks once an hour and fetches when the stored copy is older
than one day. It waits before the first check, so that a short app start
(and a test) makes no request. A failed fetch keeps the stored copy: the
refresher logs the failure, records it in the catalogue, and tries again at
the next check. ``refresh`` also runs on request (``POST
/api/models/catalogue/refresh``); a lock keeps two refreshes apart.

The app fetches no OpenAI model list. genai-prices lists the OpenAI models
(``catalogue.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any

import httpx2

from hagent_app.providers.catalogue import ModelCatalogue
from hagent_app.providers.meter import Clock, local_now
from hagent_app.providers.openrouter_prices import (
    CHAT_LIST,
    EMBEDDING_LIST,
    load_facts,
    parse_list_facts,
    parse_price_list,
    store_lists,
)
from hagent_app.providers.prices import PriceTable
from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

MAX_AGE = timedelta(days=1)
CHECK_INTERVAL = 3600.0
FIRST_CHECK_DELAY = 60.0
MAX_ERROR_TEXT = 300


class ModelListRefresher:
    """Keeps the OpenRouter prices and the catalogue facts current."""

    def __init__(  # noqa: PLR0913 - clock and delay are test seams
        self,
        db: Database,
        prices: PriceTable,
        catalogue: ModelCatalogue,
        base_url: str,
        client: httpx2.AsyncClient,
        *,
        clock: Clock = local_now,
        first_delay: float = FIRST_CHECK_DELAY,
    ) -> None:
        self._db = db
        self._prices = prices
        self._catalogue = catalogue
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._clock = clock
        self._first_delay = first_delay
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="model-lists")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(self._first_delay)
        while True:
            await self.refresh_safely(only_stale=True)
            await asyncio.sleep(CHECK_INTERVAL)

    def stale(self) -> bool:
        """True when the stored copy is missing or older than one day."""
        version = self._prices.openrouter_version
        if version is None:
            return True
        return self._clock() - datetime.fromisoformat(version) >= MAX_AGE

    async def refresh_if_stale(self) -> bool:
        """Fetch the lists when the stored copy is too old. Raise on a
        failure."""
        if not self.stale():
            return False
        await self.refresh()
        return True

    async def refresh_safely(self, *, only_stale: bool = False) -> bool:
        """Refresh; log and record a failure instead of raising. Return
        true after a good fetch.

        Each error counts as a failure, also one of the store (for example
        a locked database), so that the refresh loop never stops."""
        try:
            if only_stale:
                return await self.refresh_if_stale()
            await self.refresh()
        except (httpx2.HTTPError, ValueError) as err:
            self._record(err)
            _LOG.warning(
                "OpenRouter model list refresh failed: %s", self._catalogue.error
            )
            return False
        except Exception as err:
            self._record(err)
            _LOG.warning(
                "OpenRouter model list refresh failed: %s",
                self._catalogue.error,
                exc_info=err,
            )
            return False
        return True

    def _record(self, err: Exception) -> None:
        """Record a failed refresh on the catalogue."""
        self._catalogue.error = f"{type(err).__name__}: {err}"[:MAX_ERROR_TEXT]
        self._catalogue.error_at = self._clock().isoformat()

    async def _get(self, path: str) -> Any:
        response = await self._client.get(f"{self._base_url}{path}")
        response.raise_for_status()
        return response.json()

    async def refresh(self) -> int:
        """Fetch both lists, store them, and update the price table and the
        catalogue. Raise on a failure; the stored copy then stays."""
        async with self._lock:
            fetched_at = self._clock().isoformat()
            chat = await self._get(CHAT_LIST)
            embedding = await self._get(EMBEDDING_LIST)
            rows = [
                (model, kind, json.dumps(pricing))
                for kind, body in (("chat", chat), ("embedding", embedding))
                for model, pricing in parse_price_list(body).items()
            ]
            if not rows:
                msg = "OpenRouter returned empty price lists"
                raise ValueError(msg)
            await store_lists(
                self._db, self._prices, rows, parse_list_facts(chat), fetched_at
            )
            self._catalogue.set_openrouter(await load_facts(self._db))
            self._catalogue.error = None
            self._catalogue.error_at = None
            _LOG.info("OpenRouter model lists refreshed: %d models", len(rows))
            return len(rows)
