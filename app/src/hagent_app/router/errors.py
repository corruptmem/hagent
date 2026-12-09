"""Errors of the router."""


class RouterNotRunningError(RuntimeError):
    """The router has not started, or it stops."""


class ForkError(Exception):
    """A fork that cannot start (task-58). ``code`` is stable.

    ``fork_limit``: the agent runs ``router.max_forks_per_agent`` forks.
    ``fork_nested``: a fork tried to start a fork. ``agent_not_found``,
    ``agent_off``: the agent cannot run. ``not_running``: the router stops.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
