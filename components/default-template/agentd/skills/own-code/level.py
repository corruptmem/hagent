"""Wake me when a level is low. A usual day costs no model call.

    python3 -u level.py ENTITY_ID LOW GOOD

It tells me one time below LOW, and again only after the level was above GOOD.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

CLI = "/hagent/bin/hagent-cli"
ENTITY, LOW, GOOD = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
# This file is there while the level is low, so a new start does not tell it again.
TOLD = Path(os.environ.get("STATE_DIRECTORY", ".")) / "told"


def states(entity):
    """Each state of the entity. The first one is the present state, so a new start
    misses nothing that still matters."""
    command = json.dumps({"type": "subscribe_entities", "entity_ids": [entity]})
    stream = [CLI, "ha", "send-commands", command]
    with subprocess.Popen(stream, stdout=subprocess.PIPE, text=True) as program:
        for line in program.stdout:
            event = json.loads(line).get("event") or {}
            if "a" in event and entity not in event["a"]:
                sys.exit(f"{entity} is not there, or it is outside my scope")
            added = event.get("a", {}).get(entity, {})
            changed = event.get("c", {}).get(entity, {}).get("+", {})
            # A change of an attribute has no "s".
            if "s" in (added | changed):
                yield (added | changed)["s"]
    # The app can be away for some seconds. systemd starts this program again.
    sys.exit(f"the stream ended with status {program.returncode}")


for state in states(ENTITY):
    try:
        level = float(state)
    except ValueError:  # "unavailable" and "unknown" are no levels.
        print("no number:", state)
        continue
    print("level:", level)
    if level < LOW and not TOLD.exists():
        text = f"{ENTITY} is at {level}. The limit is {LOW}."
        subprocess.run([CLI, "inbox", "add", "level-low", text, "--merge"], check=True)
        TOLD.touch()
    elif level > GOOD:
        TOLD.unlink(missing_ok=True)
