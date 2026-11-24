"""The sub-agents component: it binds ``SubAgentService`` at start."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.peers.service import PeerService
from hagent_app.subagents.service import SubAgentService

if TYPE_CHECKING:
    from hagent_app.agents import AgentsComponent
    from hagent_app.app import AppContext


class SubAgentsComponent:
    """Owns ``SubAgentService`` and ``PeerService`` (task-55): the two
    paths of messages between agents. List it after ``agents`` and
    ``router``.

    It serves no routes: the agents API lists sub-agents with their
    ``parent_agent_id``.
    """

    name = "sub_agents"

    def __init__(self, agents: AgentsComponent) -> None:
        self._agents = agents
        self.service = SubAgentService()
        self.peers = PeerService()

    async def start(self, ctx: AppContext) -> None:
        """Bind the service to the database and the agents service."""
        self.service.bind(ctx.db, self._agents.service())
        self.peers.bind(ctx.db, self._agents.service().reader)

    async def stop(self) -> None:
        """Drop the bindings."""
        self.service.unbind()
        self.peers.unbind()
