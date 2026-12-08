#!/usr/bin/env python3
"""Write the seccomp profile of the hagent container on a Podman host.

Usage: python3 make-seccomp.py [SOURCE] [TARGET]
SOURCE is the default profile of Podman (/usr/share/containers/seccomp.json).
TARGET is the profile of hagent (/etc/hagent/seccomp.json).

The default profile of Podman allows ``sethostname`` only to a container
with CAP_SYS_ADMIN. The code sandbox (bwrap) sets the host name of its own
UTS namespace, so the sandbox start fails with "Can't set hostname". The
default profile of Docker, which the HA Supervisor uses, allows the call.
This script makes one change to the Podman profile: it allows
``sethostname`` to every process of the container. The kernel still lets
a process change a host name only with CAP_SYS_ADMIN in the user namespace
that owns the UTS namespace. The app container has no CAP_SYS_ADMIN, so it
cannot change its own host name. Only bwrap, in its new user namespace,
can change the host name of the new UTS namespace.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SOURCE = Path("/usr/share/containers/seccomp.json")
TARGET = Path("/etc/hagent/seccomp.json")
NAMES = ("sethostname",)


def allow(profile: dict[str, Any]) -> dict[str, Any]:
    """Remove NAMES from each rule and add one rule that allows them."""
    rules = []
    for rule in profile["syscalls"]:
        names = [n for n in rule["names"] if n not in NAMES]
        if names:
            rules.append({**rule, "names": names})
    rules.append({"names": list(NAMES), "action": "SCMP_ACT_ALLOW"})
    return {**profile, "syscalls": rules}


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else SOURCE
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else TARGET  # noqa: PLR2004
    profile = allow(json.loads(source.read_text(encoding="utf-8")))
    target.write_text(json.dumps(profile, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
