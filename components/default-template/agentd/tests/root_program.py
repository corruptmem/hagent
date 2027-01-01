"""The root process with short times. The arguments: the times as JSON, and the command
of the main session. ``slow_look`` in the times makes each look at the processes take
that long, as on a busy host.

A test run that is killed cleans nothing up. Then this program ends its whole process
group, because it would start its command again for ever."""

import ctypes
import json
import os
import signal
import sys
import time

import agentd.root
from agentd.processes import Process, below

PR_SET_PDEATHSIG = 1
signal.signal(signal.SIGUSR2, lambda *_: os.killpg(0, signal.SIGKILL))
if ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGUSR2, 0, 0, 0) != 0:
    sys.exit("no signal for the end of the test run")

times = json.loads(sys.argv[1])
if slow := times.pop("slow_look", 0):

    def slowly(root: int) -> list[Process]:
        time.sleep(slow)
        return below(root)

    # ``agentd.root`` holds its own name for the function.
    vars(agentd.root)["below"] = slowly
agentd.root.Root(sys.argv[2:], agentd.root.Limits(**times)).run()
