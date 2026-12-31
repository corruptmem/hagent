"""Wake me when a level is low. A usual day costs no model call.

    python3 -u level.py ENTITY_ID LOW GOOD

It tells me one time below LOW, and again only after the level was above GOOD. It also
tells me one time when the entity is gone or outside my scope.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

CLI = "/hagent/bin/hagent-cli"
ENTITY, LOW, GOOD = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
FOLDER = Path(os.environ.get("STATE_DIRECTORY", "."))
# A file is there after I told it, so a new start does not tell it again.
TOLD, LOST = FOLDER / "told", FOLDER / "lost"
LOOK_AGAIN_SECONDS = 60
# The exit statuses for "not found" and "not allowed". Another one says nothing about
# the entity: Home Assistant can be away.
NOT_MINE = (5, 6)


def wake(name, text):
    subprocess.run([CLI, "inbox", "add", name, text, "--merge"], check=True)


def states(entity):
    """Each state of the entity, and None when it has none. The first one is the present
    state, so a new start misses nothing that still matters."""
    command = json.dumps({"type": "subscribe_entities", "entity_ids": [entity]})
    stream = [CLI, "ha", "send-commands", command]
    program = subprocess.Popen(stream, stdout=subprocess.PIPE, text=True)
    first = True
    try:
        for line in program.stdout:
            event = json.loads(line).get("event")
            if event is None:  # The result of the command.
                continue
            if entity in event.get("a", {}):
                yield event["a"][entity]["s"]
            elif first or entity in event.get("r", []):
                yield None
            first = False
        if program.wait() in NOT_MINE:
            yield None
    finally:
        program.kill()


def lost():
    """No state. Home Assistant can be starting, so look again before I hear of it."""
    time.sleep(LOOK_AGAIN_SECONDS)
    command = [CLI, "ha", "get-state", ENTITY]
    look = subprocess.run(command, check=False, stdout=subprocess.DEVNULL)
    if look.returncode in NOT_MINE and not LOST.exists():
        wake("level-lost", f"{ENTITY} is gone or outside my scope. Nobody watches it.")
        LOST.touch()
    sys.exit(f"{ENTITY} has no state")


for state in states(ENTITY):
    if state is None:
        lost()
    LOST.unlink(missing_ok=True)
    try:
        level = float(state)
    except ValueError:  # "unavailable" and "unknown" are no levels.
        print("no number:", state)
        continue
    print("level:", level)
    if level < LOW and not TOLD.exists():
        wake("level-low", f"{ENTITY} is at {level}. The limit is {LOW}.")
        TOLD.touch()
    elif level > GOOD:
        TOLD.unlink(missing_ok=True)
# The app can be away for some seconds. systemd starts this program again.
sys.exit("the stream ended")
