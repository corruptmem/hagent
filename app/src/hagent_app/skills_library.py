"""The names of the installed skills (TASK-230).

An **installed skill** is a skill of the shared library (``skills/``): the
operator installed or wrote it. The setting ``library_skills_default`` names
the installed skills that a new machine agent gets.
"""

from __future__ import annotations

from collections.abc import Callable

# The names of the installed skills, or ``None`` before the skill store runs.
type SharedNames = Callable[[], frozenset[str] | None]


def unknown_names(
    names: tuple[str, ...] | list[str] | None, shared: SharedNames | None = None
) -> list[str]:
    """The names in ``names`` that are no installed skill. Before the skill
    store runs, the app cannot tell: no name is unknown then."""
    installed = shared() if shared is not None else frozenset[str]()
    if installed is None:
        return []
    return [n for n in names or () if n not in installed]
