"""The brief and the skills of ``/hagent/run``.

The app replaces the files when a fact changes, so the agent reads them at
each run. A machine can have no ``/hagent/run``: the brief then comes from
``GET /self``, and the run has no skills.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import Authority
from pydantic_ai_harness import Skills

from agent_cli.journal import log_cause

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


def skills(
    folder: Path,
) -> tuple[list[AbstractCapability[Any]], dict[str, Authority], str]:
    """The capability that offers the skills of ``folder``, the levels of its
    paths for the workspace of the run, and a note for the instructions.

    The harness puts a skill of the operator into the instructions. It gives
    each other skill only as tool output (``list_skills``, ``load_skill``), so
    its text never reads as an instruction of the operator."""
    if not (folder / "skills").is_dir():
        return [], {}, ""
    levels, note = _trusted(folder)
    found = Skills[Any](str(folder / "skills"), duplicate_names="keep_first")
    return [found], levels, note
