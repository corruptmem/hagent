"""The rule for a push of a connected program (TASK-299.2): it makes, moves or deletes
one branch that is not ``main``. ``repos/wire.py`` reads the push.
"""

from __future__ import annotations

from hagent_app.repos.wire import Push, name_problem

# The agent sees a longer name (``branches.namespace``), and git has a limit for it.
MAX_NAME = 150


def branch_problem(branch: str) -> str | None:
    """Why a program cannot push a branch with this name, or ``None``."""
    problem = name_problem(branch)
    if problem is None and branch.lower().partition("/")[0] in {"main", "head"}:
        return "only the agent changes main; push another branch"
    if problem is None and len(branch) > MAX_NAME:
        return f"a branch name takes at most {MAX_NAME} characters"
    return problem


def rule(push: Push) -> str | None:
    """Why a program cannot make this change, or ``None``."""
    return branch_problem(push.branch)
