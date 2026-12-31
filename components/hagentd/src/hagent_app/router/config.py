"""The ``router`` section of ``options.json``."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RouterConfig:
    """The settings of the router.

    - ``assist_queue_size``: the queue size of one Assist conversation,
      and of the one chat queue of an agent.
    """

    assist_queue_size: int = 10


# Router options that an earlier version had. The router ignores them, so
# an old ``options.json`` does not stop the app (task-33).
REMOVED_OPTIONS = frozenset(
    {
        "chat_max_lanes",
        "max_forks_per_agent",
        "retry_attempts",
        "retry_base_delay",
        "retry_in_flight_attempts",
        "retry_in_flight_max_delay",
        "retry_max_delay",
        "state_wait_seconds",
    }
)
