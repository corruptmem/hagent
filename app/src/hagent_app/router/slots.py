"""The slots of the forks of each agent (task-58).

A fork is an invocation with the source ``fork`` that runs outside the
lanes of its agent. The router limits the forks that one agent runs at the
same time (``router.max_forks_per_agent``). The harness of the agent
decides what a fork does.
"""

from __future__ import annotations

from collections.abc import Iterator


class ForkSlots[T]:
    """The running forks of each agent, with the limit per agent."""

    def __init__(self, limit: int = 2) -> None:
        self.limit = limit
        self._jobs: dict[str, set[T]] = {}

    def count(self, agent_id: str) -> int:
        """The number of forks of the agent that run now."""
        return len(self._jobs.get(agent_id, ()))

    def take(self, agent_id: str, job: T) -> bool:
        """Add the job if the agent has a free slot. Return false if not."""
        jobs = self._jobs.setdefault(agent_id, set())
        if len(jobs) >= self.limit:
            if not jobs:
                del self._jobs[agent_id]
            return False
        jobs.add(job)
        return True

    def release(self, agent_id: str, job: T) -> None:
        """Remove the job. Never raises."""
        jobs = self._jobs.get(agent_id)
        if jobs is None:
            return
        jobs.discard(job)
        if not jobs:
            del self._jobs[agent_id]

    def __iter__(self) -> Iterator[T]:
        return iter([job for jobs in self._jobs.values() for job in jobs])

    def clear(self) -> None:
        """Forget every job."""
        self._jobs.clear()
