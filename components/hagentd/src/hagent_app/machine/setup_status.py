"""The setup of a machine from its template: its state for the operator
(TASK-261.2, design-machine section 19).

The apply script and the report script of ``template_files.py`` write
``setup-status`` in the machine. The first line is ``<state> <result> <exit>
<time>``; the last output of a failed setup follows. A machine from an older
app has no such file: then its state is not known, and no problem shows.

The machine controls the text. It is only a hint about the machine itself, and
the UI shows it as plain text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from hagent_app.machine.problems import Problem

type State = Literal["running", "done", "failed"]

MAX_OUTPUT = 1500
# The time from the start of a machine to the first line of its setup.
BOOT = timedelta(minutes=2)
_FIRST = re.compile(
    r"(running|done|failed) ([a-z-]{1,30}) ([A-Za-z0-9-]{1,20})"
    r" (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)",
    re.ASCII,
)
# The results of systemd that need other words than the exit code.
_CAUSE = {
    "timeout": "it ran for too long",
    "oom-kill": "the machine had no free memory",
}


@dataclass(frozen=True, slots=True)
class Setup:
    """``cause`` and ``output`` belong to a failed setup."""

    state: State
    at: datetime | None = None
    cause: str = ""
    output: str = ""


def parse(data: bytes | None) -> Setup | None:
    """The setup of the file, or ``None`` for no file and for a bad one."""
    if data is None:
        return None
    line, _, rest = data.decode("utf-8", "replace").partition("\n")
    found = _FIRST.fullmatch(line)
    if found is None:
        return None
    try:
        at = datetime.strptime(found[4], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    if found[1] == "running":
        return Setup("running", at)
    if found[1] == "done":
        return Setup("done", at)
    kind = "exit code" if found[3].isdigit() else "signal"
    cause = _CAUSE.get(found[2], f"it ended with {kind} {found[3]}")
    return Setup("failed", at, cause, _plain(rest))


def is_new_try(failed: Setup, started: datetime, now: datetime) -> bool:
    """True when the machine started after this failure and still boots. The
    time in the file has no fraction of a second."""
    return (
        failed.at is not None
        and started >= failed.at + timedelta(seconds=1)
        and now - started < BOOT
    )


def _plain(text: str) -> str:
    """The end of the output, with no control or format characters."""
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    text = "".join(
        c for c in text if c == "\n" or unicodedata.category(c) not in {"Cc", "Cf"}
    )
    return text.strip()[-MAX_OUTPUT:]


def setup_problem(setup: Setup) -> Problem | None:
    """The problem of a setup that runs or failed: the agent does not work
    before its end."""
    since = None if setup.at is None else setup.at.isoformat()
    if setup.state == "running":
        return Problem(
            "setup_running",
            "The setup script of the template runs. The agent starts after it.",
            since=since,
        )
    if setup.state == "failed":
        text = f"The setup of the machine from its template failed: {setup.cause}."
        if setup.output:
            text += f"\n{setup.output}"
        return Problem("setup_failed", text, since=since)
    return None
