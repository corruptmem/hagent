"""The wait for the end of an HA outage before a handler runs (TASK-136).

The router waits (``HarnessRun.wait_for_ha``). A harness reads
``HA_WAIT_SECONDS`` for its error text. Read the values as module
attributes, so that a test can change them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent_app.ha.state_cache import OutageView

# The sources of invocations that wait for the end of an HA outage before
# the handler runs. No caller waits for them.
HA_WAIT_SOURCES = frozenset({"event", "schedule", "input"})
# The longest wait for HA. HA Core usually starts again in 1 to 3 minutes.
HA_WAIT_SECONDS = 300.0


def no_wait(states: OutageView) -> bool:
    """True when a handler need not wait for HA: the cache is current, or
    the outage episode expired."""
    return states.current or not states.masking
