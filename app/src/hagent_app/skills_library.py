"""The skill library of the app (TASK-115, design-code-first section 15).

A **library skill** is advice on how to build and run an agent, in the
Agent Skills format. The library is the folder ``skills-library/`` of the
repository. The image keeps the layout of the repository, so the app finds
the folder next to ``app/``, as it finds ``docs/``.

The library is read-only to each agent: it is outside each agent tree, and
the sandbox does not bind it. A code agent selects library skills with the
definition field ``library_skills`` (in ``[core]`` of ``agent.toml``). Each
turn loads the selected skills with a ``Skills`` source of the harness
(``conversation.turn_skills``).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import Skills

LIBRARY = Path(__file__).resolve().parents[3] / "skills-library"

# The built-in default set of library skills for a new code agent, when the
# installation setting ``library_skills_default`` is unset. The migration
# 20261202120000_library_skills gives this set to each code agent; a test
# keeps both lists the same.
DEFAULT_LIBRARY_SKILLS: tuple[str, ...] = (
    "agent-notes",
    "choosing-a-model",
    "commit-messages",
    "karpathy-guidelines",
    "systematic-debugging",
    "test-driven-development",
    "validating-against-independent-evidence",
    "verification-before-completion",
    "writing-plans",
)


@dataclass(frozen=True)
class LibrarySkill:
    """One skill of the library, for the management UI."""

    name: str
    description: str
    license: str | None

    def to_data(self) -> dict[str, Any]:
        """The JSON data of the skill."""
        return {
            "name": self.name,
            "description": self.description,
            "license": self.license,
        }


def library_source(names: tuple[str, ...] | None) -> Skills[None] | None:
    """The ``Skills`` source of the selected library skills, or ``None``
    for no selection. A selected name that the library does not have is
    skipped, so a renamed skill never stops a turn."""
    if not names:
        return None
    return Skills(
        ".",
        workspace=LocalWorkspaceBackend(LIBRARY),
        include=names,
        missing_directories="skip",
        duplicate_names="keep_first",
        unknown_names="skip",
    )


def _license(path: Path) -> str | None:
    """The ``license`` field of the frontmatter of a ``SKILL.md``."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return None
    head = text[3:].split("\n---", 1)[0]
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() == "license":
            return value.strip().strip("\"'") or None
    return None


async def library_skills() -> list[LibrarySkill]:
    """Each skill of the library, sorted by name. The harness loader reads
    the folder, so the list matches what a turn can load."""
    backend = LocalWorkspaceBackend(LIBRARY)
    catalog = await Skills(".", workspace=backend, missing_directories="skip").load(
        backend
    )
    found: list[LibrarySkill] = []
    for skill in catalog.skills:
        licence = await asyncio.to_thread(_license, LIBRARY / skill.name / "SKILL.md")
        found.append(LibrarySkill(skill.name, skill.description, licence))
    return sorted(found, key=lambda s: s.name)


def library_names() -> frozenset[str]:
    """The names of the skills of the library: the folders with a
    ``SKILL.md``. A cheap check for a save, with no parse."""
    if not LIBRARY.is_dir():
        return frozenset()
    return frozenset(p.parent.name for p in LIBRARY.glob("*/SKILL.md"))


def unknown_names(names: tuple[str, ...] | list[str] | None) -> list[str]:
    """The names in ``names`` that the library does not have."""
    known = library_names()
    return [n for n in names or () if n not in known]
