"""Writes the manifest of this template to the standard output.

The manifest tells hagent which skills and settings an agent of this image has. The
build of the image writes it to ``/etc/hagent-manifest.json`` and beside the image.
This script is not in the image.

The skills come from ``skills/*/SKILL.md``, and the settings from
``agent_cli.options``. So the manifest cannot name a skill or a setting that the agent
does not have.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from agent_cli.options import OPTIONS, skill
from agent_cli.settings import SKILLS


def manifest(folder: Path = SKILLS) -> dict[str, Any]:
    return {
        "manifest": 1,
        "agent_service": "agentd.service",
        "agent_worker": ["-m", "agent_cli", "--session", "main"],
        "image_services": sorted(
            {
                p.name
                for base in ("/etc", "/usr/lib", "/run")
                for p in (Path(base) / "systemd/system").glob("*.service")
            }
        ),
        "name": "Default agent",
        "description": "Works in its own Debian machine with a shell. It can write"
        " programs and services, and it can change itself.",
        "skills": [skill(file) for file in sorted(folder.glob("*/SKILL.md"))],
        "settings": list(OPTIONS),
    }


if __name__ == "__main__":
    json.dump(manifest(), sys.stdout, indent=1, ensure_ascii=False)
    print()
