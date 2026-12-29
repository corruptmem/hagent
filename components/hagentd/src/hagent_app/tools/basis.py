"""What a permission was made with (TASK-277).

A scope check reads three things: the definition of the agent, the view of
the HA registries and the link to HA. Each one can change while the app waits,
for example during the audit write or on a slow socket. A permission from
before the change can then be wrong.

So one rule holds for each place that waits between a check and an act:

1. Take a ``Basis`` before the check (``Grounds.take``).
2. Just before the act, ask if it holds (``Grounds.holds``). Nothing may
   wait between this question and the act.
3. If it does not hold, check again with the original arguments. Refuse when
   the check fails or gives another request.

``holds`` compares a few numbers. An event for another entity changes the
view too, so a new check is normal in a burst of changes.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.ha.client import HAClient
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.tools.registry import HARegistry


@dataclass(frozen=True, slots=True)
class Basis:
    """What a permission was made with.

    ``registry`` is the number of the registry view (``HARegistry.version``),
    or ``None`` for a check that does not read the registries. ``link`` is
    the number of the connection to HA (``HAClient.link``).
    """

    agent_id: str
    definition: int
    registry: int | None
    link: int


class Definitions:
    """The newest version of each definition that a change event named.

    ``AgentService`` publishes the event of each save and each delete at the
    end of its write. An agent with no event since the start of the app has
    the version that a reader gives."""

    def __init__(self, reader: AgentReader, events: ChangeEvents | None) -> None:
        self._reader = reader
        self._newest: dict[str, float] = {}
        if events is not None:
            events.subscribe(self._on_change)

    def _on_change(self, event: ChangeEvent) -> None:
        if event.topic != "agents":
            return
        version = event.data.get("version")
        if event.action == "deleted":
            self._newest[event.id] = math.inf
        elif isinstance(version, int):
            self._newest[event.id] = max(version, self._newest.get(event.id, 0))

    def newest(self, agent_id: str, version: int) -> bool:
        """True if no event named a later version, or a delete."""
        return version >= self._newest.get(agent_id, 0)

    async def current(self, agent: Agent) -> Agent | None:
        """``agent`` when its definition is the newest. Else read it again;
        ``None`` when it is gone."""
        if self.newest(agent.id, agent.version):
            return agent
        return await self._reader.get(agent.id)


class Grounds:
    """Take a ``Basis``, and tell if it still holds."""

    def __init__(
        self,
        definitions: Definitions,
        ha: HAClient,
        registry: Callable[[], HARegistry | None],
    ) -> None:
        self.definitions = definitions
        self._ha = ha
        self._registry = registry

    def _view(self) -> int:
        registry = self._registry()
        return -1 if registry is None else registry.version

    def take(self, agent: Agent, *, registry: bool = True) -> Basis:
        """The basis of a check that starts now, with the definition of
        ``agent``. Without ``registry``, a change of the HA registries does
        not end it."""
        return Basis(
            agent.id, agent.version, self._view() if registry else None, self._ha.link
        )

    def holds(self, basis: Basis) -> bool:
        """True if nothing changed that a check would read."""
        return (
            basis.link == self._ha.link
            and basis.registry in (None, self._view())
            and self.definitions.newest(basis.agent_id, basis.definition)
        )
