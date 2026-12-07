"""The ``router`` section of ``options.json``."""

from __future__ import annotations

from dataclasses import dataclass

from hagent_app.config import ConfigError

# The range of ``max_forks_per_agent``.
MAX_FORKS_RANGE = (1, 10)


@dataclass(frozen=True, slots=True)
class RouterConfig:
    """Retry and wait settings of the router.

    - ``retry_attempts``: the maximum attempts of one chat model request,
      the first included (design section 18).
    - ``retry_base_delay``: the wait before the second attempt, in seconds.
      Each later wait doubles. An agent run takes up to half of each wait
      off at random (jitter), so that runs do not retry at the same time.
    - ``retry_max_delay``: the longest wait between two attempts. An agent
      run does not retry an error that asks for a longer wait
      (``retry_after``).
    - ``retry_in_flight_attempts``: the maximum attempts of one chat model
      request that OpenRouter refuses with an HTTP 402 for the cost of the
      other open requests (``in_flight_budget_exhausted``, TASK-186).
    - ``retry_in_flight_max_delay``: the longest wait before a retry of
      such a request. The app waits for the ``Retry-After`` of the error,
      and does not retry when it asks for a longer wait.
    - ``state_wait_seconds``: after an app start, an invocation waits at
      most this long for the first load of the HA state cache before it
      collects its inputs.
    - ``assist_queue_size``: the queue size of one Assist conversation,
      and of the one chat queue of an agent.
    - ``max_forks_per_agent``: the most forks (task-58) that one agent runs
      at the same time. A fork runs outside the queue of the agent. A fork
      over the limit is refused (``fork_limit``). 1 to 10.
    """

    retry_attempts: int = 3
    retry_base_delay: float = 1.0
    retry_max_delay: float = 20.0
    retry_in_flight_attempts: int = 8
    retry_in_flight_max_delay: float = 120.0
    state_wait_seconds: float = 60.0
    assist_queue_size: int = 10
    max_forks_per_agent: int = 2

    def __post_init__(self) -> None:
        attempts: object = self.retry_in_flight_attempts
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            msg = "router.retry_in_flight_attempts must be an integer of 1 or more"
            raise ConfigError(msg)
        if self.retry_in_flight_max_delay < 0:
            msg = "router.retry_in_flight_max_delay must not be negative"
            raise ConfigError(msg)
        low, high = MAX_FORKS_RANGE
        value: object = self.max_forks_per_agent
        if isinstance(value, bool) or not isinstance(value, int):
            msg = "router.max_forks_per_agent must be an integer"
            raise ConfigError(msg)
        if not low <= value <= high:
            msg = f"router.max_forks_per_agent must be {low} to {high}"
            raise ConfigError(msg)


# Router options that an earlier version had. The router ignores them, so
# an old ``options.json`` does not stop the app (task-33).
REMOVED_OPTIONS = frozenset({"chat_max_lanes"})
