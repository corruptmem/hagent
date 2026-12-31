"""The brief and the skills of ``/hagent/run``, and the skills of this template.

The app replaces the files when a fact changes, so the agent reads them at
each run. A machine can have no ``/hagent/run``: the brief then comes from
``GET /self``, and the run has only the skills of the template.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import Authority
from pydantic_ai_harness import Skills

from agent_cli.journal import log_cause
from agent_cli.template import switched_off, titles

log = logging.getLogger(__name__)


def brief(folder: Path, facts: Mapping[str, Any]) -> str:
    """The text of the operator about the job of this agent."""
    try:
        text = (folder / "brief.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = str(facts.get("operator_instructions") or "")
    return text.strip()


def _trusted(folder: Path) -> tuple[dict[str, Authority], str]:
    """The paths of the skills that the operator wrote, and the note of the
    app about the others. Without a good ``skills.json`` no skill counts as a
    text of the operator.

    The app writes a new set of files and then moves a symlink to it. The
    harness gives a file the lowest level of each symlink on its path and of
    its real path. So the symlink ``skills`` gets a level, and each trusted
    skill gets one at its real path. A set that arrives later has no level
    here, so its skills stay untrusted until the next run."""
    root = (folder / "skills").resolve()
    index = (folder / "skills.json").resolve()
    try:
        data = json.loads(index.read_bytes())
        names = [
            str(s["path"])
            for s in data["skills"]
            if s.get("state") == "ok" and s.get("trusted") is True
        ]
        others = any(s.get("trusted") is False for s in data["skills"])
        note = str(data.get("note") or "") if others else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        log.warning("skills.json of %s: %s", folder, log_cause(err))
        return {}, ""
    if index.parent != root.parent or not names:
        # Two sets: the app changes the files now.
        return {}, note
    levels: dict[str, Authority] = {str(root.parent / n): "operator" for n in names}
    if (folder / "skills").is_symlink():
        levels[str(folder / "skills")] = "operator"
    return levels, note


GUIDE = """\
# Your skills

A skill is a guide for one kind of work. Load it with `load_capability` before you start
such work, also when you think that you know how.
"""
OFF = """\
The operator switched off: {names}. Do not load them, and do not read their files. Do
such work without them.
"""


def _guide(folder: Path, own: Path, off: Collection[str]) -> str:
    """The lines about the skills of the template: the ones that are on, and a line with
    the ones that are off. ``instructions.md`` and the skills name no other skill,
    because the operator can switch each one off."""
    found = {
        name: title
        for name, title in titles(own).items()
        # The operator can install one with the same name, and that one applies.
        if not (folder / "skills" / name).is_dir()
    }
    lines = [f"- `{n}`: {title}" for n, title in found.items() if n not in off]
    parts = ["\n".join([GUIDE, *lines, ""])] if lines else []
    if names := ", ".join(f"`{n}`" for n in found if n in off):
        parts.append(OFF.format(names=names))
    return "\n".join(parts).strip()


def skills(
    folder: Path, own: Path
) -> tuple[list[AbstractCapability[Any]], dict[str, Authority], str, str]:
    """The capabilities that offer the skills of ``folder`` and of the template
    (``own``), the levels of their paths for the workspace of the run, a note for
    the instructions about other sources, and the lines about the skills of the
    template (``_guide``).

    The harness puts a skill of the operator into the instructions. It gives
    each other skill only as tool output (``list_skills``, ``load_skill``), so
    its text never reads as an instruction of the operator. The skills of the template
    are a part of the program of the agent, as ``instructions.md`` is."""
    found: list[AbstractCapability[Any]] = []
    levels: dict[str, Authority] = {}
    note = guide = ""
    # The first one wins: a skill that the operator installed replaces one of the
    # template with the same name.
    if (folder / "skills").is_dir():
        levels, note = _trusted(folder)
        found.append(Skills[Any](str(folder / "skills"), duplicate_names="keep_first"))
    if own.is_dir():
        levels[str(own)] = "operator"
        off = switched_off(folder, own)
        guide = _guide(folder, own, off)
        found.append(
            Skills[Any](
                str(own),
                exclude=off,
                duplicate_names="keep_first",
                unknown_names="skip",
            )
        )
    # One catalogue: two of them with the same name of a skill fail the run.
    return [Skills.combine(found)] if found else [], levels, note, guide
