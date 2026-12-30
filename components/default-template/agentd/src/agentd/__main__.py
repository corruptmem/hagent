"""Start the main session of the agent."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def command(python: str = sys.executable) -> list[str]:
    """The command of the main session. A file of instructions that is not there must
    not stop the agent: then it uses the one of its package."""
    own = Path(__file__).parents[1] / "agent_cli" / "instructions.md"
    named = os.environ.get("AGENTD_INSTRUCTIONS")
    chosen = Path(named) if named and Path(named).is_file() else own
    session = ["--session", "main", "--inbox", "default"]
    text = ["--instructions", str(chosen)] if chosen.is_file() else []
    return [python, "-m", "agent_cli", *session, *text]


def main() -> None:
    arguments = command()
    os.execv(arguments[0], arguments)  # noqa: S606 - the program of this package


if __name__ == "__main__":
    main()
