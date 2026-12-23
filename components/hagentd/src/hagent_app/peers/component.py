"""The peers component: it binds ``PeerService`` at start (task-55)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.peers.service import PeerService

if TYPE_CHECKING:
    from hagent_app.agents import AgentsComponent
    from hagent_app.app import AppContext


class PeersComponent:
    """Owns ``PeerService``: the path of messages between peer agents.
    List it after ``agents`` and ``router``. It serves no routes."""

    name = "peers"

    def __init__(self, agents: AgentsComponent) -> None:
        self._agents = agents
        self.service = PeerService()

    async def start(self, ctx: AppContext) -> None:
        """Bind the service to the database and the agent reader."""
        self.service.bind(ctx.db, self._agents.service().reader)

    async def stop(self) -> None:
        """Drop the binding."""
        self.service.unbind()
