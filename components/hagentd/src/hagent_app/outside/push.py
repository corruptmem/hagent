"""The rule for a push of a connected program (TASK-274.4): it makes or moves one
branch that is not ``main``. ``repos/wire.py`` reads the push.
"""

from __future__ import annotations

from hagent_app.repos.wire import ZERO, Push, name_problem


def branch_problem(branch: str) -> str | None:
    """Why a program cannot push a branch with this name, or ``None``."""
    problem = name_problem(branch)
    if problem is None and branch.lower() in {"main", "head"}:
        return "only the agent changes main; push another branch"
    return problem


def rule(push: Push) -> str | None:
    """Why a program cannot make this change, or ``None``."""
    if push.new == ZERO:
        return "hagent deletes no branch; the agent closes a proposal"
    return branch_problem(push.branch)
