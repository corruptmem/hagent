"""The root process with short times. The arguments: the times as JSON, and the command
of the main session. ``slow_look`` in the times makes each look at the processes take
that long, as on a busy host."""

import json
import sys
import time

import agentd.root
from agentd.processes import Process, below

times = json.loads(sys.argv[1])
if slow := times.pop("slow_look", 0):

    def slowly(root: int) -> list[Process]:
        time.sleep(slow)
        return below(root)

    # ``agentd.root`` holds its own name for the function.
    vars(agentd.root)["below"] = slowly
agentd.root.Root(sys.argv[2:], agentd.root.Limits(**times)).run()
