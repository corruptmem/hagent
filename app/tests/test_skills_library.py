"""TASK-115 phase 1: the library skills in ``skills-library/``.

Each skill parses with the harness loader, passes the artifact scanner of
the harness, has a description, and names no hagent tool and no hagent
file layout. The README lists each skill.
"""

from __future__ import annotations

import re
from pathlib import Path

from hagent_app.tools.conversation_tools import TURN_TOOL_NAMES
from hagent_app.tools.executor import CODE_TOOL_NAMES
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import ArtifactScanner, Skills

REPO = Path(__file__).resolve().parents[2]
LIBRARY = REPO / "skills-library"

# Words that tie a skill to hagent: the tool names (in both the dotted and
# the model-facing underscore form) and the names of its files and tools.
HAGENT_WORDS = {
    "hagent",
    "set_goal",
    "claim_goal_done",
    "run_command",
    "AGENTS.md",
    "OPERATOR.md",
    "core.toml",
    "agent.toml",
    "knowledge/",
    "state/",
    "requests/",
}
for _name in CODE_TOOL_NAMES | TURN_TOOL_NAMES:
    HAGENT_WORDS |= {_name, _name.replace(".", "_")}


def _skill_dirs() -> set[str]:
    return {p.parent.name for p in LIBRARY.glob("*/SKILL.md")}


async def test_every_library_skill_loads_and_passes_the_scanner() -> None:
    skills = Skills(
        "skills-library",
        workspace=LocalWorkspaceBackend(REPO),
        scanner=ArtifactScanner(),
    )
    catalog = await skills.load(LocalWorkspaceBackend(REPO))
    assert not catalog.skipped, catalog.skipped
    assert not catalog.advice, catalog.advice
    names = {s.name for s in catalog.skills}
    assert names == _skill_dirs()
    assert len(names) >= 9
    for skill in catalog.skills:
        assert skill.description.strip(), skill.name
        assert skill.body.strip(), skill.name


def test_the_readme_lists_each_skill() -> None:
    readme = (LIBRARY / "README.md").read_text(encoding="utf-8")
    for name in _skill_dirs():
        assert f"| `{name}` |" in readme, name


def test_no_library_skill_names_hagent_tools_or_files() -> None:
    for path in LIBRARY.glob("*/SKILL.md"):
        text = path.read_text(encoding="utf-8")
        for word in HAGENT_WORDS:
            pattern = rf"(?<![\w.]){re.escape(word)}(?![\w])"
            assert not re.search(pattern, text, re.IGNORECASE), (path, word)


def test_adapted_skills_carry_their_licence() -> None:
    """Each adapted skill has a ``license`` field and its own LICENSE.txt
    with the copyright line, so the notice travels with the skill."""
    readme = (LIBRARY / "README.md").read_text(encoding="utf-8")
    adapted = set(re.findall(r"^\| `([\w-]+)` \| Adapted from", readme, re.MULTILINE))
    with_field = {
        path.parent.name
        for path in LIBRARY.glob("*/SKILL.md")
        if re.search(r"^license: ", path.read_text(encoding="utf-8"), re.MULTILINE)
    }
    assert len(adapted) == 5
    assert with_field == adapted
    for name in adapted:
        licence = (LIBRARY / name / "LICENSE.txt").read_text(encoding="utf-8")
        assert "MIT License" in licence, name
        assert "Copyright (c)" in licence, name
