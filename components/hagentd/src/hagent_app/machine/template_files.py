"""The files that put a template into a new machine (TASK-210.30,
design-machine section 19).

The app writes them with the file API of Incus while the machine is stopped,
before its first start. Then a service of the machine does the rest, inside
the machine only:

1. ``hagent-template.service`` runs ``/usr/local/lib/hagent-template/apply``
   once, before the agent starts. The script unpacks the tar file into
   ``/srv/agent`` and runs the setup script there as root. The setup script
   reaches the web only through the egress proxy and the allowlist of the
   agent (section 10). It writes its state into ``setup-status``. When it
   fails, ``report`` writes the cause and the last output there, also after a
   kill or a time limit. The app reads the file (``setup_status.py``). The
   next start of the machine runs the script again.
2. With an agent entry, ``hagent-template-agent.service`` runs it, and a
   drop-in keeps the default agent off. So only one program reads the inbox.

The allowlist of the outer shell (``check_file``) takes only these paths,
types and modes, and the fixed text of each fixed file. Nothing that the
template holds goes into a path or a unit outside ``/srv/agent``, the tar file
and the values of ``template.env``, which pass ``check_repo_path``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from hagent_app.machine.allowlist import ForbiddenConfigError

STATE_DIR = "/var/lib/hagent-template"
TAR = f"{STATE_DIR}/template.tar"
ENV = f"{STATE_DIR}/template.env"
LIB_DIR = "/usr/local/lib/hagent-template"
APPLY = f"{LIB_DIR}/apply"
REPORT = f"{LIB_DIR}/report"
SETUP_STATUS = f"{STATE_DIR}/setup-status"
UNITS = "/etc/systemd/system"
WANTS = f"{UNITS}/multi-user.target.wants"
SETUP_UNIT = f"{UNITS}/hagent-template.service"
AGENT_UNIT = f"{UNITS}/hagent-template-agent.service"
DEFAULT_AGENT_DIR = f"{UNITS}/hagent-agent.service.d"
DEFAULT_AGENT_OFF = f"{DEFAULT_AGENT_DIR}/50-hagent-template.conf"
TARGET = "/srv/agent"
# The values in ``template.env`` and in the agent unit: the paths of
# ``check_repo_path`` and a commit ID. No quote, no space, no ``$``.
_VALUE = re.compile(r"^[A-Za-z0-9_.\-/]{0,300}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

APPLY_SCRIPT = f"""#!/bin/sh
# Set up this machine from its template repository (hagent, TASK-210.30).
# hagent-template.service runs it as root, inside the machine, until it ends
# without an error. hagent wrote this file; the template did not.
set -eu
state={STATE_DIR}
target={TARGET}
. "$state/template.env"
echo "running - - $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$state/setup-status"
if [ ! -e "$state/unpacked" ]; then
    mkdir -p "$target"
    tar -x -f "$state/template.tar" -C "$target" --no-same-owner
    touch "$state/unpacked"
fi
if [ -n "${{HAGENT_TEMPLATE_SETUP:-}}" ]; then
    cd "$target"
    echo "hagent: the setup script $HAGENT_TEMPLATE_SETUP starts"
    if [ -x "$HAGENT_TEMPLATE_SETUP" ]; then
        "./$HAGENT_TEMPLATE_SETUP"
    else
        /bin/bash "./$HAGENT_TEMPLATE_SETUP"
    fi
fi
rm -f "$state/template.tar"
touch "$state/done"
echo "done - - $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$state/setup-status"
echo "hagent: the machine is set up from commit $HAGENT_TEMPLATE_COMMIT"
"""

REPORT_SCRIPT = f"""#!/bin/sh
# Write why the setup of this machine failed (hagent, TASK-261.2). systemd runs
# it after each end of hagent-template.service.
set -u
[ "${{SERVICE_RESULT:-success}}" != success ] || exit 0
file={SETUP_STATUS}
journalctl --sync || true
{{
    echo "failed $SERVICE_RESULT ${{EXIT_STATUS:--}} $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    journalctl --no-pager --quiet --output=cat --lines=40 \\
        "_SYSTEMD_INVOCATION_ID=$INVOCATION_ID" | tail -c 3000
}} > "$file.new"
mv -f "$file.new" "$file"
"""

SETUP_UNIT_TEXT = f"""[Unit]
Description=Set up the machine from its template repository (hagent)
ConditionPathExists=!{STATE_DIR}/done
Before=hagent-agent.service hagent-template-agent.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={APPLY}
ExecStopPost={REPORT}
TimeoutStartSec=30min

[Install]
WantedBy=multi-user.target
"""

DEFAULT_AGENT_OFF_TEXT = """[Unit]
# The template of this machine brings its own agent (hagent, TASK-210.30), so
# the default agent stays off: only one program reads the inbox. Make the file
# below to run the default agent again.
ConditionPathExists=/etc/hagent-template/run-default-agent
"""


RUN_AGENT = f"{LIB_DIR}/run-agent"
RUN_AGENT_SCRIPT = f"""#!/bin/sh
# Run the agent entry of the template repository (hagent, TASK-210.30). An
# executable file runs as it is; another file runs with python3.
set -eu
entry="{TARGET}/$1"
if [ -x "$entry" ]; then
    exec "$entry"
fi
exec /usr/bin/python3 "$entry"
"""


def agent_unit_text(entry: str) -> str:
    """The unit of the agent entry."""
    if not entry or not _VALUE.match(entry):
        msg = "the agent entry is not a safe path"
        raise ForbiddenConfigError(msg)
    return f"""[Unit]
Description=The agent of the template repository (hagent)
Requires=hagent-template.service
After=hagent-template.service

[Service]
WorkingDirectory={TARGET}
ExecStart={RUN_AGENT} {entry}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def env_text(setup: str | None, entry: str | None, commit: str) -> str:
    """The values of the template for the apply script."""
    for value in (setup or "", entry or ""):
        if not _VALUE.match(value):
            msg = "a template path is not safe"
            raise ForbiddenConfigError(msg)
    if not _COMMIT.match(commit):
        msg = "the commit is not a commit ID"
        raise ForbiddenConfigError(msg)
    return (
        f"HAGENT_TEMPLATE_SETUP='{setup or ''}'\n"
        f"HAGENT_TEMPLATE_ENTRY='{entry or ''}'\n"
        f"HAGENT_TEMPLATE_COMMIT='{commit}'\n"
    )


type Kind = Literal["file", "directory", "symlink"]


@dataclass(frozen=True, slots=True)
class FileWrite:
    """One write of the file API. ``data`` is the text of a file or the
    target of a symlink; ``source`` is a host file to send instead (the tar
    file)."""

    path: str
    kind: Kind
    mode: int
    data: bytes = b""
    source: Path | None = None


def writes(
    tar: Path, *, setup: str | None, entry: str | None, commit: str
) -> list[FileWrite]:
    """The writes of one template, in order: parents first."""
    found = [
        FileWrite(STATE_DIR, "directory", 0o700),
        FileWrite(TAR, "file", 0o600, source=tar),
        FileWrite(ENV, "file", 0o600, env_text(setup, entry, commit).encode()),
        FileWrite(LIB_DIR, "directory", 0o755),
        FileWrite(APPLY, "file", 0o755, APPLY_SCRIPT.encode()),
        FileWrite(REPORT, "file", 0o755, REPORT_SCRIPT.encode()),
        FileWrite(RUN_AGENT, "file", 0o755, RUN_AGENT_SCRIPT.encode()),
        FileWrite(SETUP_UNIT, "file", 0o644, SETUP_UNIT_TEXT.encode()),
        FileWrite(
            f"{WANTS}/hagent-template.service", "symlink", 0o777, SETUP_UNIT.encode()
        ),
    ]
    if entry:
        found += [
            FileWrite(AGENT_UNIT, "file", 0o644, agent_unit_text(entry).encode()),
            FileWrite(
                f"{WANTS}/hagent-template-agent.service",
                "symlink",
                0o777,
                AGENT_UNIT.encode(),
            ),
            FileWrite(DEFAULT_AGENT_DIR, "directory", 0o755),
            FileWrite(
                DEFAULT_AGENT_OFF, "file", 0o644, DEFAULT_AGENT_OFF_TEXT.encode()
            ),
        ]
    return found


# Each path that a template write may name: its type, its mode and, for a
# fixed file or a symlink, its exact data. ``None``: the data is checked
# apart (the tar file, the env file, the agent unit).
_FIXED: dict[str, tuple[Kind, int, bytes | None]] = {
    STATE_DIR: ("directory", 0o700, b""),
    TAR: ("file", 0o600, None),
    ENV: ("file", 0o600, None),
    LIB_DIR: ("directory", 0o755, b""),
    APPLY: ("file", 0o755, APPLY_SCRIPT.encode()),
    REPORT: ("file", 0o755, REPORT_SCRIPT.encode()),
    RUN_AGENT: ("file", 0o755, RUN_AGENT_SCRIPT.encode()),
    SETUP_UNIT: ("file", 0o644, SETUP_UNIT_TEXT.encode()),
    f"{WANTS}/hagent-template.service": ("symlink", 0o777, SETUP_UNIT.encode()),
    AGENT_UNIT: ("file", 0o644, None),
    f"{WANTS}/hagent-template-agent.service": ("symlink", 0o777, AGENT_UNIT.encode()),
    DEFAULT_AGENT_DIR: ("directory", 0o755, b""),
    DEFAULT_AGENT_OFF: ("file", 0o644, DEFAULT_AGENT_OFF_TEXT.encode()),
}
_ENV = re.compile(
    rb"HAGENT_TEMPLATE_SETUP='[A-Za-z0-9_.\-/]{0,300}'\n"
    rb"HAGENT_TEMPLATE_ENTRY='[A-Za-z0-9_.\-/]{0,300}'\n"
    rb"HAGENT_TEMPLATE_COMMIT='[0-9a-f]{40}([0-9a-f]{24})?'\n"
)
_ENTRY = re.compile(
    rb"\nExecStart=" + RUN_AGENT.encode() + rb" ([A-Za-z0-9_.\-/]{1,300})\n"
)


def check_file(write: FileWrite) -> None:
    """Refuse each write but those of ``writes``. No request goes to Incus
    for a refused write."""
    fixed = _FIXED.get(write.path)
    if fixed is None:
        msg = f"the app does not write {write.path!r} into a machine"
        raise ForbiddenConfigError(msg)
    kind, mode, data = fixed
    if write.kind != kind or write.mode != mode:
        msg = f"the type or the mode of {write.path!r} is not allowed"
        raise ForbiddenConfigError(msg)
    if write.path == TAR:
        if write.source is None or write.data:
            msg = "the tar file comes from a host file"
            raise ForbiddenConfigError(msg)
        return
    if write.source is not None:
        msg = f"{write.path!r} takes no host file"
        raise ForbiddenConfigError(msg)
    if write.path == ENV:
        ok = _ENV.fullmatch(write.data) is not None
    elif write.path == AGENT_UNIT:
        found = _ENTRY.search(write.data)
        ok = (
            found is not None
            and write.data == agent_unit_text(found.group(1).decode()).encode()
        )
    else:
        ok = write.data == data
    if not ok:
        msg = f"the content of {write.path!r} is not allowed"
        raise ForbiddenConfigError(msg)
