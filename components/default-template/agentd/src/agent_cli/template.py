"""The manifest of this template, and the choices that the operator made from it.

The manifest tells hagent which skills and settings an agent of this image has. The
build of the image writes it to ``/etc/hagent-manifest.json`` and beside the image:

    python -m agent_cli.template

The skills come from ``skills/*/SKILL.md``, and the settings from ``OPTIONS`` below. So
the manifest cannot name a skill or a setting that the agent does not have.

The app writes the choices of the operator to ``template.json`` in ``/hagent/run``. It
holds only what the operator chose. An older app writes no such file.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The loader of the skills needs this package too.
import yaml  # type: ignore[import-untyped]

from agent_cli.journal import log_cause
from agent_cli.settings import METADATA, SKILLS, Settings

log = logging.getLogger(__name__)
FILE = "template.json"
SKILL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")

# The settings that the operator can choose. Each key is a variable of ``Settings``, and
# a test compares the defaults with it. ``None``: the agent decides.
OPTIONS: tuple[dict[str, Any], ...] = (
    {
        "key": "AGENTD_MODEL",
        "type": "model",
        "label": "Chat model",
        "help": "The model that does the work. With no choice, the agent takes the"
        " first model that it may use.",
        "default": None,
    },
    {
        "key": "AGENTD_EFFORT",
        "type": "effort",
        "label": "Reasoning effort",
        "help": "How long the chat model thinks before it answers. More effort costs"
        " more. With no choice, the default of the provider applies.",
        "default": None,
    },
    {
        "key": "AGENTD_SMALL_MODEL",
        "type": "model",
        "label": "Small model",
        "help": "This model decides if the agent must read the new messages of a room."
        " With no choice, the agent takes a small model of the same provider.",
        "default": None,
    },
    {
        "key": "AGENTD_HISTORY_TOKENS",
        "type": "choice",
        "label": "Length of the chat history",
        "help": "How much of the chat each model call gets. The agent shortens the"
        " oldest part past it.",
        "default": "auto",
        "choices": [
            {
                "value": "auto",
                "label": "Automatic",
                "hint": "60,000 tokens, or half of what the model can read if that"
                " is less",
            },
            {"value": "30000", "label": "Short", "hint": "30,000 tokens, cheaper"},
            {"value": "60000", "label": "Normal", "hint": "60,000 tokens"},
            {
                "value": "120000",
                "label": "Long",
                "hint": "120,000 tokens, for long work. Each call can cost more",
            },
        ],
    },
    {
        "key": "AGENTD_MAX_TOKENS",
        "type": "number",
        "label": "Longest answer",
        "help": "The most tokens of one answer of an Anthropic model. hagent reserves"
        " their cost from the daily budget before each call.",
        "default": 4096,
        "min": 1024,
        "max": 64000,
        # ``Settings`` takes only whole numbers.
        "integer": True,
    },
    {
        "key": "AGENTD_CACHE",
        "type": "choice",
        "label": "Prompt cache",
        "help": "How long Anthropic keeps the start of the prompt, so that the next"
        " call costs less. It has no effect on other models.",
        "default": "1h",
        "choices": [
            {
                "value": "1h",
                "label": "1 hour",
                "hint": "For an agent that works at least once an hour",
            },
            {
                "value": "5m",
                "label": "5 minutes",
                "hint": "For an agent that works less often",
            },
            {"value": "off", "label": "Off", "hint": "No cache"},
        ],
    },
)
KEYS = frozenset(str(option["key"]) for option in OPTIONS)


def skill(file: Path) -> dict[str, Any]:
    """The entry of one ``SKILL.md``. The model reads its ``description``. The operator
    reads ``title`` and ``summary`` of its ``metadata``."""
    parts = file.read_text(encoding="utf-8").split("---\n", 2)
    if len(parts) != 3 or parts[0]:  # noqa: PLR2004 - before, between and after
        msg = f"{file} has no front matter"
        raise ValueError(msg)
    head = yaml.safe_load(parts[1])
    name, extra = head["name"], head["metadata"]
    if name != file.parent.name or not SKILL_NAME.fullmatch(name):
        msg = f"the name of {file} is not the one of its folder: {name}"
        raise ValueError(msg)
    return {
        "name": name,
        "title": extra["title"],
        "description": extra["summary"],
        # A skill can start switched off: ``default: off`` in ``metadata``.
        "default": extra.get("default", True),
    }


def manifest(folder: Path = SKILLS) -> dict[str, Any]:
    return {
        "manifest": 1,
        "name": "Default agent",
        "description": "Works in its own Debian machine with a shell. It can write"
        " programs and services, and it can change itself.",
        "skills": [skill(file) for file in sorted(folder.glob("*/SKILL.md"))],
        "settings": list(OPTIONS),
    }


@dataclass(frozen=True, slots=True)
class Choices:
    """What the operator chose. A name that is not here has its default."""

    skills: dict[str, bool] = field(default_factory=dict)
    settings: dict[str, str] = field(default_factory=dict)


def _text(value: object) -> str:
    """A choice as a variable of the environment. JSON can write 8192 as 8192.0."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def choices(folder: Path) -> Choices:
    """The choices in the metadata ``folder``. A bad file or a bad entry never stops the
    agent: the default applies then."""
    try:
        data = json.loads((folder / FILE).read_bytes())
        skills, settings = data.get("skills") or {}, data.get("settings") or {}
        return Choices(
            {str(k): v for k, v in skills.items() if isinstance(v, bool)},
            {k: _text(v) for k, v in settings.items() if k in KEYS and v is not None},
        )
    except FileNotFoundError:
        return Choices()
    except (OSError, ValueError, AttributeError) as err:
        log.warning("%s of %s: %s", FILE, folder, log_cause(err))
        return Choices()


def settings_of(env: Mapping[str, str]) -> Settings:
    """The settings of the process. A value of the environment (``settings.env``) wins
    over the choice of the operator, and the choice over the default. An empty value is
    no value."""
    folder = Path(env.get("AGENTD_METADATA") or METADATA)
    chosen = {
        key: value
        for key, value in choices(folder).settings.items()
        if not env.get(key, "").strip()
    }
    return Settings.from_env({**env, **chosen})


def _good(folder: Path) -> list[dict[str, Any]]:
    """The entries of the skills that have no fault. The agent can change its skills."""
    found = []
    for file in sorted(folder.glob("*/SKILL.md")):
        try:
            found.append(skill(file))
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            yaml.YAMLError,
        ) as err:
            # The loader of the skills says more.
            log.warning("the skill %s: %s", file.parent.name, log_cause(err))
    return found


def titles(folder: Path) -> dict[str, str]:
    """The title of each good skill of this template."""
    return {entry["name"]: str(entry["title"]) for entry in _good(folder)}


def switched_off(folder: Path, skills: Path) -> frozenset[str]:
    """The skills of this template that the agent must not offer."""
    chosen = choices(folder).skills
    off = {name for name, on in chosen.items() if not on}
    off |= {
        entry["name"]
        for entry in _good(skills)
        if entry["name"] not in chosen and not entry["default"]
    }
    return frozenset(off)


if __name__ == "__main__":
    json.dump(manifest(), sys.stdout, indent=1, ensure_ascii=False)
    print()
