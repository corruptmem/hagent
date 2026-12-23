"""Options of the integration link (the ``link`` section of ``options.json``)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LinkConfig:
    """Options of the integration link.

    - ``host``: the host name that the integration connects to. An empty
      value selects the host name of the container.
    - ``refresh_seconds``: the interval of the full status refresh (cost
      today, budget state).
    - ``agent_update_seconds``: the shortest interval between two reads of
      the run durations of one agent for its snapshot (TASK-153). Status
      changes still send the snapshot at once. 0 reads the durations for
      each snapshot.
    - ``discovery`` and ``supervisor_url``: not in use since TASK-255.6. The
      ``options.json`` of an older install can hold them, and
      ``Config.section`` refuses an unknown key.
    """

    discovery: bool | None = None
    supervisor_url: str | None = None
    host: str = ""
    refresh_seconds: float = 300.0
    agent_update_seconds: float = 10.0
