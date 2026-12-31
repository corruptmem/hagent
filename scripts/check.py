"""Run the full check, then compare its cost with ``check_bounds.json``.

The check fails when its CPU time or the number of test lines is more than 10 %
above the stored value. To accept the growth is a decision: change the value in
``check_bounds.json`` in the same commit, and say why in its message. The first
run in a new worktree has no caches of mypy and cargo and costs about 500 s more.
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
    found = {
        "cpu_seconds": round(used.ru_utime + used.ru_stime),
        "test_lines": test_lines(),
    }
    for name, bound in json.loads(BOUNDS.read_text()).items():
        over = found[name] > bound * 1.1
        print(f"{name}: {found[name]}, stored {bound}{' - TOO HIGH' if over else ''}")
        if over:
            code = code or 1
    return code


if __name__ == "__main__":
    sys.exit(main())
