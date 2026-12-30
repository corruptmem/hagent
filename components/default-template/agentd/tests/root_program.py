"""The root process with short times. The arguments: the times as JSON, and the command
of the main session."""

import json
import sys

from agentd.root import Limits, Root

Root(sys.argv[2:], Limits(**json.loads(sys.argv[1]))).run()
