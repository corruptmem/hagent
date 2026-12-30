"""Check a preview with a separate interpreter and a CPU budget.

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
    signal.setitimer(signal.ITIMER_PROF, 1.0)
    found = []
    for path, text in texts.items():
        threats = scanner.scan(text).threats
        if threats:
            found.append({"file": path, "threats": list(threats)})
    json.dump(found, sys.stdout)


if __name__ == "__main__":
    main()
