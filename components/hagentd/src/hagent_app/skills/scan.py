"""Check a preview with a separate interpreter and a CPU budget. The argument
is the budget in seconds.

The scanner can hold the interpreter lock for a whole pattern match. A
thread timeout cannot stop that match. The parent also limits wall time.
"""

from __future__ import annotations

import json
import signal
import sys

from pydantic_ai_harness.artifact_scanning import ArtifactScanner


def main() -> None:
    scanner = ArtifactScanner()
    texts = json.load(sys.stdin.buffer)
    signal.setitimer(signal.ITIMER_PROF, float(sys.argv[1]))
    for path, text in texts.items():
        print(json.dumps({"file": path}), flush=True)
        threats = scanner.scan(text).threats
        print(json.dumps({"file": path, "threats": list(threats)}), flush=True)


if __name__ == "__main__":
    main()
