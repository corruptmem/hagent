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
import logging
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import Skills

_LOG = logging.getLogger(__name__)

LIBRARY = Path(__file__).resolve().parents[3] / "skills-library"

# The app skills (TASK-84): skills of the app, read-only to each agent.
APP_SKILLS = Path(__file__).resolve().parent / "code" / "skills"
# The folder of the private skills in the tree of an agent.
PRIVATE_SKILLS = ".agents/skills"

# The built-in default set of library skills for a new code agent, when the
# installation setting ``library_skills_default`` is unset. The migration
# 20261202120832_library_skills gives this set to each code agent; a test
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


# The names of the shared skills that the operator installed or wrote
# (TASK-230), or ``None`` before the skill store runs.
type SharedNames = Callable[[], frozenset[str] | None]


def unknown_names(
    names: tuple[str, ...] | list[str] | None, shared: SharedNames | None = None
) -> list[str]:
    """The names in ``names`` that are no skill of the library and no shared
    skill. Before the skill store runs, the app cannot tell: no name is
    unknown then. A turn skips a name that no skill has."""
    installed = shared() if shared is not None else frozenset[str]()
    if installed is None:
        return []
    known = library_names() | installed
    return [n for n in names or () if n not in known]


def known_names(
    names: tuple[str, ...] | list[str], shared: SharedNames | None = None
) -> tuple[str, ...]:
    """``names`` without the names that no skill has. Log a
    warning for each dropped name (a stored setting with a removed or
    renamed skill), so that a create never fails on it."""
    unknown = unknown_names(names, shared)
    for name in unknown:
        _LOG.warning("the skill library has no skill %r: it is left out", name)
    return tuple(n for n in names if n not in unknown)


def check_library() -> bool:
    """Log an error when the library folder is missing or lacks a skill of
    the default set. Return True when the folder holds the default set."""
    missing = sorted(set(DEFAULT_LIBRARY_SKILLS) - library_names())
    if missing:
        _LOG.error(
            "the skill library %s lacks the skills %s: each save of a code "
            "agent that selects them fails",
            LIBRARY,
            ", ".join(missing),
        )
        return False
    return True


def _key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold()


def is_reserved(name: str) -> bool:
    """True for the name of a skill that the app ships. No shared skill can
    take it (TASK-230): one name then always means one skill."""
    return _key(name) in reserved_skill_names()


def reserved_skill_names() -> frozenset[str]:
    """The names that no private skill may have: each library skill (also
    the default set, when the folder is missing) and each app skill. The
    keys are normalised and case-folded, so a spelling in another case
    also counts."""
    app = (
        {p.parent.name for p in APP_SKILLS.glob("*/SKILL.md")}
        if APP_SKILLS.is_dir()
        else set()
    )
    names = library_names() | set(DEFAULT_LIBRARY_SKILLS) | app
    return frozenset(_key(n) for n in names)


def _frontmatter_name(data: bytes) -> str | None:
    """The ``name`` of the frontmatter of a ``SKILL.md``, or ``None``."""
    lines = data.decode("utf-8", errors="replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next(
        (i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None
    )
    if end is None:
        return None
    try:
        # BaseLoader, as the harness loader: each value is a string.
        data_ = yaml.load("\n".join(lines[1:end]), Loader=yaml.BaseLoader)  # noqa: S506 - BaseLoader makes no objects
    except yaml.YAMLError:
        return None
    name = data_.get("name") if isinstance(data_, dict) else None
    return name if isinstance(name, str) else None


def shadowed_name(path: str, data: bytes | None) -> str | None:
    """The library or app skill name that a private skill file at ``path``
    takes, or ``None``. ``path`` is a path of the tree, ``data`` the new
    bytes (``None``: removed). A removal is never refused, so the agent can
    clean up. The folder name and the ``name`` of a ``SKILL.md`` count."""
    if data is None:
        return None
    parts = path.split("/")
    prefix = PRIVATE_SKILLS.split("/")
    if len(parts) <= len(prefix) or [_key(p) for p in parts[: len(prefix)]] != [
        _key(p) for p in prefix
    ]:
        return None
    reserved = reserved_skill_names()
    folder = parts[len(prefix)]
    if _key(folder) in reserved:
        return folder
    if _key(parts[-1]) == _key("SKILL.md"):
        name = _frontmatter_name(data)
        if name is not None and _key(name) in reserved:
            return name
    return None
