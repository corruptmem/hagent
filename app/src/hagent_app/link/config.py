"""Options of the integration link (the ``link`` section of ``options.json``)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LinkConfig:
    """Options of the integration link.

    - ``discovery``: send the link address and the secret to the Supervisor,
      so that HA offers the integration set-up. It applies only inside an
      app container (when ``SUPERVISOR_TOKEN`` is set).
    - ``supervisor_url``: the Supervisor API.
    - ``host``: the host name that the integration connects to. An empty
      value selects the host name of the container.
    - ``refresh_seconds``: the interval of the full status refresh (cost
      today, budget state).
    - ``agent_update_seconds``: the shortest interval between two snapshots
      of one agent that the start or the end of an invocation sends
      (TASK-153). 0 sends each snapshot at once.
    """

    discovery: bool = True
    supervisor_url: str = "http://supervisor"
    host: str = ""
    refresh_seconds: float = 300.0
    agent_update_seconds: float = 10.0
