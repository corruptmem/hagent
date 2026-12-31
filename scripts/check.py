"""Run the full check, then compare the number of test lines with its bound.

The check fails when the test lines are more than 10 % above the value in
``check_bounds.json``. To accept the growth is a decision: change the value in
the same commit, and say why in its message. The CPU time is information only,
because the load of the machine and cold caches move it.
"""

from __future__ import annotations

import json
import re
import resource
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
BOUNDS = Path(__file__).with_name("check_bounds.json")
TEST = re.compile(r"(^|/)tests?(_ha\d+)?/|\.test\.tsx?$")


def test_lines() -> int:
    names = subprocess.run(
        ["git", "ls-files", "-z", "components"],  # noqa: S607
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    files = [ROOT / name for name in names if TEST.search(name)]
    return sum(file.read_bytes().count(b"\n") for file in files if file.is_file())


def main() -> int:
    parts = ["mise", "run", "check-parts"]
    code = subprocess.run(parts, cwd=ROOT, check=False).returncode  # noqa: S603
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    print(f"CPU time: {used.ru_utime + used.ru_stime:.0f} s (information only)")
    lines, bound = test_lines(), json.loads(BOUNDS.read_text())["test_lines"]
    over = lines > bound * 1.1
    print(f"test lines: {lines}, stored {bound}{' - TOO HIGH' if over else ''}")
    return code or int(over)


if __name__ == "__main__":
    sys.exit(main())
