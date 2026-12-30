"""The credit balance of the OpenRouter account (TASK-186).

The credit balance is the amount that the OpenRouter account can still
spend: ``total_credits`` minus ``total_usage`` of ``GET /api/v1/credits``.
The endpoint needs the API key. The watcher reads it only when an
OpenRouter key is set. The read works with the inference key of the app
(checked on 2026-12-07). OpenRouter documents a management key for this
endpoint, so a change on the OpenRouter side can give HTTP 403. The
balance then stays unknown, and the read error names the HTTP status.

The watcher reads the balance every ``CHECK_INTERVAL`` seconds. It also
reads it soon after a provider call fails with an HTTP 402 (``kick``), but
not more often than once in ``KICK_GAP`` seconds. It waits before the
first read, so that a short app start (and a test) sends no request.

It also reads soon after each local midnight, because ``on_read`` gives each good read
to the spend comparison (``spend.py``), and a budget day starts at midnight.

The balance is low when it is below the setting
``low_credit_threshold_usd``. The value 0 turns the warning off. Before
the first good read, the balance is unknown, and an unknown balance is
never low. A failed read keeps the last good read, so that one failure
does not clear the warning. The watcher logs a failure with the error
class and the HTTP status only, never with the key or the request
headers.

``on_change`` runs after each read that changes the low state
(``low_state``: true, false, or unknown), so that the link can raise or
clear the HA repair issue. An unknown state changes no issue. While the
balance is low, ``on_change`` also runs when the balance (to the cent) or
the threshold changes, so that the issue shows the current values.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx2

from hagent_app.providers.config import KeySource
from hagent_app.providers.meter import Clock, local_now, next_budget_day

_LOG = logging.getLogger(__name__)

# The HA repair issue of a low credit balance starts below this balance in
# USD (setting ``low_credit_threshold_usd``). 0 turns the warning off.
DEFAULT_LOW_CREDIT_THRESHOLD_USD = 5.0
CREDITS_PATH = "/credits"
_HTTP_FORBIDDEN = 403
CHECK_INTERVAL = 900.0
KICK_GAP = 60.0
FIRST_CHECK_DELAY = 60.0


@dataclass(frozen=True, slots=True)
class CreditBalance:
    """One read of the OpenRouter credits, in USD."""

    total_usd: float
    used_usd: float
    checked_at: str

    @property
    def balance_usd(self) -> float:
        """The amount that the account can still spend."""
        return self.total_usd - self.used_usd


def parse_credits(body: Any) -> tuple[float, float]:
    """``total_credits`` and ``total_usage`` of a credits response. Raise
    ``ValueError`` on another shape."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        msg = "the credits response has no data object"
        raise ValueError(msg)  # noqa: TRY004 - one error class for a bad shape
    values = []
    for name in ("total_credits", "total_usage"):
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = f"the credits response has no number {name}"
            raise ValueError(msg)  # noqa: TRY004
        if not math.isfinite(value):
            msg = f"the credits response has no finite {name}"
            raise ValueError(msg)
        values.append(float(value))
    return values[0], values[1]


class CreditWatcher:
    """Reads the OpenRouter credit balance and tells when it is low."""

    def __init__(  # noqa: PLR0913 - clock and delays are test seams
        self,
        client: httpx2.AsyncClient,
        base_url: str,
        keys: KeySource,
        threshold: Callable[[], float],
        *,
        clock: Clock = local_now,
        first_delay: float = FIRST_CHECK_DELAY,
        interval: float = CHECK_INTERVAL,
        kick_gap: float = KICK_GAP,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._keys = keys
        self._threshold = threshold
        self._clock = clock
        self._first_delay = first_delay
        self._interval = interval
        self._kick_gap = kick_gap
        self._task: asyncio.Task[None] | None = None
        self._kicked = asyncio.Event()
        self._last_read: float | None = None
        self._lock = asyncio.Lock()
        # The last good read, or None when the balance is unknown.
        self.balance: CreditBalance | None = None
        # The error class (and HTTP status) of the last failed read.
        self.error: str | None = None
        self.on_change: Callable[[], None] | None = None
        # Gets ``total_usage`` and the key of each good read (``spend.SpendLedger``).
        self.on_read: Callable[[float, str], Awaitable[None]] | None = None
        # The low state that ``on_change`` last reported: None while the
        # balance is unknown.
        self._low: bool | None = None
        # The balance and the threshold that ``on_change`` last reported
        # while the balance was low.
        self._shown: tuple[float, float] | None = None

    # ------------------------------------------------------------ state

    @property
    def threshold_usd(self) -> float:
        """The setting ``low_credit_threshold_usd``; 0 is off."""
        return self._threshold()

    @property
    def low(self) -> bool:
        """True when a known balance is below the threshold."""
        threshold = self.threshold_usd
        return (
            self.balance is not None
            and threshold > 0
            and self.balance.balance_usd < threshold
        )

    def status(self) -> dict[str, Any] | None:
        """The balance for the API and the link, or ``None`` when no
        OpenRouter key is set."""
        if self._keys.key("openrouter") is None:
            return None
        balance = self.balance
        return {
            "balance_usd": None if balance is None else round(balance.balance_usd, 4),
            "total_usd": None if balance is None else round(balance.total_usd, 4),
            "used_usd": None if balance is None else round(balance.used_usd, 4),
            "checked_at": None if balance is None else balance.checked_at,
            "threshold_usd": self.threshold_usd,
            "low": self.low,
            "error": self.error,
        }

    @property
    def low_state(self) -> bool | None:
        """``low``, or ``None`` while the balance is unknown (no key, or no
        good read yet). The link sends ``None`` as "no change", so that an
        app start does not clear the repair issue before the first read."""
        return None if self.balance is None else self.low

    def recheck(self) -> None:
        """Run ``on_change`` when the low state changed. The first good read
        always reports its state, so that it clears an issue of a balance
        that a top-up raised while the app was down. While the balance is
        low, run it also when the balance or the threshold changed."""
        low = self.low_state
        shown = self._low_values() if low else None
        if low != self._low or shown != self._shown:
            self._low = low
            self._shown = shown
            self._changed()

    def _low_values(self) -> tuple[float, float] | None:
        """The balance (to the cent) and the threshold that the repair issue
        shows."""
        if self.balance is None:
            return None
        return round(self.balance.balance_usd, 2), self.threshold_usd

    def _changed(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:
            _LOG.exception("the credit balance change handler failed")

    # ------------------------------------------------------------ loop

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="credit-balance")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def kick(self) -> None:
        """Read the balance soon: a provider call failed with HTTP 402."""
        self._kicked.set()

    def wait_seconds(self) -> float:
        """The time to the next read: the interval, or the next budget day."""
        now = self._clock()
        rest = (next_budget_day(now) - now).total_seconds()
        return min(self._interval, max(rest, 0) + 1)

    async def _loop(self) -> None:
        await asyncio.sleep(self._first_delay)
        while True:
            # Clear before the read, so that a kick during the read gives
            # one more read soon.
            self._kicked.clear()
            await self.check_safely()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._kicked.wait(), self.wait_seconds())
            if self._kicked.is_set() and self._last_read is not None:
                # A storm of 402s reads the balance once in ``kick_gap``.
                rest = self._last_read + self._kick_gap - time.monotonic()
                if rest > 0:
                    await asyncio.sleep(rest)

    async def check_safely(self) -> bool:
        """Read the balance. Log a failure instead of raising. Return True
        after a good read."""
        try:
            await self.check()
        except Exception as err:
            error = _error_text(err)
            if error != self.error:
                # One line for each new failure, not one each 15 minutes.
                _LOG.warning("OpenRouter credit balance read failed: %s", error)
            self.error = error
            return False
        return True

    async def check(self) -> None:
        """Read the balance now. Raise on a failure. Without an OpenRouter
        key, the balance is unknown and no request goes out."""
        async with self._lock:
            self._last_read = time.monotonic()
            key = self._keys.key("openrouter")
            if key is None:
                self.balance = None
                self.error = None
                self.recheck()
                return
            response = await self._client.get(
                f"{self._base_url}{CREDITS_PATH}",
                headers={"Authorization": f"Bearer {key.reveal()}"},
            )
            response.raise_for_status()
            total, used = parse_credits(response.json())
            self.balance = CreditBalance(total, used, self._clock().isoformat())
            self.error = None
            if self.low and not self._low:
                _LOG.warning(
                    "the OpenRouter credit balance is low: %.2f USD (threshold %.2f)",
                    self.balance.balance_usd,
                    self.threshold_usd,
                )
            self.recheck()
            if self.on_read is not None:
                try:
                    await self.on_read(used, key.reveal())
                except Exception:
                    _LOG.exception("cannot store the provider spend")


def _error_text(err: Exception) -> str:
    """The error class, with the HTTP status of a status error. It holds no
    URL and no header, so it never holds the key."""
    if isinstance(err, httpx2.HTTPStatusError):
        status = err.response.status_code
        text = f"{type(err).__name__}: HTTP {status}"
        if status == _HTTP_FORBIDDEN:
            text += " (OpenRouter refused the key for the credits endpoint)"
        return text
    return type(err).__name__
