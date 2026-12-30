"""Errors of the router."""


class RouterNotRunningError(RuntimeError):
    """The router has not started, or it stops."""


class AlreadySentError(RuntimeError):
    """The claim of a submit found another invocation for the same message."""
