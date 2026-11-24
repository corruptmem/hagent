"""Sub-agents: agents that a parent agent creates and controls (task-51.5)."""

from hagent_app.subagents.component import SubAgentsComponent
from hagent_app.subagents.service import SubAgentError, SubAgentService

__all__ = ["SubAgentError", "SubAgentService", "SubAgentsComponent"]
