"""The way back to the program from before the sessions.

``python -m agent_cli.rollback`` writes the files of that program from the present
state. Run it while the service is stopped, and then install the older program. Nothing
gets deleted here. The next update takes the files again (``Store``).
"""

from __future__ import annotations

import os
import sys

from agent_cli.settings import Settings
from agent_cli.store import Store, StoreError


def main() -> int:
    try:
        paths = Store(Settings.from_env(os.environ).state).give_back()
    except (StoreError, OSError) as err:
        print(f"agent-cli: {err}", file=sys.stderr)
        return 2
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
