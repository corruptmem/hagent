"""Start the root process, with the main session of the agent below it."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agentd.root import Root


def arguments() -> list[str]:
    """The options of the main session. A file of instructions that is not there must
    not stop the agent: then it uses the one of its package."""
    own = Path(__file__).parents[1] / "agent_cli" / "instructions.md"
    named = os.environ.get("AGENTD_INSTRUCTIONS")
    chosen = Path(named) if named and Path(named).is_file() else own
    text = ["--instructions", str(chosen)] if chosen.is_file() else []
    # stdout is the journal, and that is no place for the text of a turn.
    quiet = ["--default-reply", "none"]
    return ["--session", "main", "--inbox", "default", *quiet, *text]


def main() -> None:
    Root([sys.executable, "-m", "agent_cli", *arguments()]).run()


if __name__ == "__main__":
    main()
