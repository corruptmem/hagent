"""The settings and skills of this template, and the choices of the operator.

``OPTIONS`` below names the settings that the operator can choose. The build of the
image writes them to the manifest with the skills (``image/manifest.py``).

The app writes the choices of the operator to ``template.json`` in ``/hagent/run``. It
holds only what the operator chose. An older app writes no such file.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from agent_cli.journal import log_cause
from agent_cli.settings import METADATA, Settings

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


def _read_choices(folder: Path, *, settings_required: bool = False) -> Choices | None:
    """Read a complete file. None means that it could not be read."""
    try:
        data = json.loads((folder / FILE).read_bytes())
        skills = data.get("skills", {})
        settings = data["settings"] if settings_required else data.get("settings", {})
        if not isinstance(skills, dict) or not isinstance(settings, dict):
            return None
        return Choices(
            {str(k): v for k, v in skills.items() if isinstance(v, bool)},
            {k: _text(v) for k, v in settings.items() if k in KEYS and v is not None},
        )
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as err:
        log.warning("%s of %s: %s", FILE, folder, log_cause(err))
        return None


def choices(folder: Path) -> Choices:
    """The choices of the operator, or the defaults if the file cannot be read."""
    return _read_choices(folder) or Choices()


class TemplateSettings:
    """Read the operator's settings, with the last good values as a fallback."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = dict(env)
        self._folder = Path(env.get("AGENTD_METADATA") or METADATA)
        self._last: dict[str, str] = {}
        self._settings = Settings.from_env(env)
        self._lock = threading.Lock()

    def __call__(self) -> Settings:
        # The turn and the message controls can read in different threads.
        with self._lock:
            found = _read_choices(self._folder, settings_required=True)
            if found is not None and found.settings != self._last:
                chosen = {
                    key: value
                    for key, value in found.settings.items()
                    if not self._env.get(key, "").strip()
                }
                self._settings = Settings.from_env(self._env | chosen)
                self._last = found.settings
            return self._settings


def settings_of(env: Mapping[str, str]) -> Settings:
    """A value of settings.env wins over the operator's choice, then the default."""
    return TemplateSettings(env)()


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
            log.warning("the skill %s: %s", file.parent.name, log_cause(err))
    return found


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
