"""The waits of the relay for an in-flight 402 (TASK-186).

An OpenRouter HTTP 402 with the reason ``in_flight_budget_exhausted``
refuses a request only for the cost of the other open requests. The relay
(``relay.py``) sends such a request again. It waits for the ``Retry-After``
of the error plus a random part of up to half of it (``jittered``), or else
for a backoff from ``IN_FLIGHT_BASE_DELAY``. The random part spreads the
retries of agents that got the error at the same moment. Every other
HTTP 402 stays final.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from pydantic_ai.exceptions import ModelHTTPError

from hagent_app.providers.errors import retry_after

# The first wait before a retry of an in-flight 402 without ``Retry-After``,
# in seconds. Each later wait doubles, up to ``in_flight_max_delay``.
IN_FLIGHT_BASE_DELAY = 5.0

Jitter = Callable[[], float]


def _random_jitter() -> float:
    """A number in ``[0, 1)``. It only spreads waits, so it needs no
    cryptographic source."""
    return random.random()  # noqa: S311


def jittered(asked: float, max_delay: float, jitter: float) -> float:
    """The wait for a ``Retry-After`` of ``asked`` seconds: ``asked`` plus
    up to half of it (``jitter`` in ``[0, 1)``), at most ``max_delay``."""
    return min(max_delay, asked * (1 + jitter / 2))


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How often and how long to retry.

    - ``in_flight_attempts``: the maximum number of attempts, the first
      included, of a request that an in-flight 402 refuses (TASK-186).
    - ``in_flight_max_delay``: the longest wait before a retry of an
      in-flight 402, in seconds. An error that asks for a longer wait
      (``Retry-After``) is not retried.

    The limits only stop a runaway. The defaults let a request wait about
    six minutes for the other requests to end.
    """

    in_flight_attempts: int = 8
    in_flight_max_delay: float = 120.0

    def in_flight_delay(
        self, attempt: int, err: ModelHTTPError, jitter: Jitter = _random_jitter
    ) -> float | None:
        """The wait after failed attempt number ``attempt`` (1-based) for
        the in-flight 402 ``err``, or ``None`` when no retry follows: the
        attempts are spent, or ``Retry-After`` asks for more than
        ``in_flight_max_delay``. Both waits have a random part: up to half
        on top of ``Retry-After``, and up to half off the backoff."""
        if attempt >= self.in_flight_attempts:
            return None
        asked = retry_after(err)
        if asked is not None:
            if asked > self.in_flight_max_delay:
                return None
            return jittered(asked, self.in_flight_max_delay, jitter())
        backoff = IN_FLIGHT_BASE_DELAY * 2 ** (attempt - 1)
        return float(min(self.in_flight_max_delay, backoff) * (1 - jitter() / 2))
