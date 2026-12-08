"""The live check of the code sandbox: ``python -m hagent_app.sandbox``.

It runs the start-up probe, the isolation checks (``checks.py``), one
run that imports pandas, numpy and scipy, in the probe folder of the data
folder, one scratch run of a rule script with a JSON document on stdin
(design section 10.8), and one run of the CPython 3.14 of code agents
(design-code-first 8.1). It prints one JSON report and exits with 0 only if every check
passes. Run it inside the app container, for example with
``docker exec <app container> python -m hagent_app.sandbox``.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import socket
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hagent_app.sandbox.checks import check_code, isolation_report
from hagent_app.sandbox.launcher import ROOTFS, SANDBOX_PYTHON, Limits, Runtime, run
from hagent_app.sandbox.service import PROBE_DIR, UID_BASE, EffectiveLimits, Sandbox

_SCIENCE = (
    "import ctypes, numpy, pandas, scipy.optimize\n"
    # A ctypes callback: libffi works without memfd_create.
    "cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)(lambda v: v + 1)\n"
    "assert cb(1) == 2\n"
    "df = pandas.DataFrame({'a': [1, 2, 3]})\n"
    "x = scipy.optimize.minimize(lambda v: (v[0] - 2) ** 2, [0]).x[0]\n"
    "print('science', numpy.__version__, pandas.__version__, int(df.a.sum()), "
    "round(float(x)))\n"
)


_SCRATCH = (
    "import json, os, sys\n"
    "doc = json.load(sys.stdin)\n"
    "open('x.txt', 'w').write('x')\n"
    "print(json.dumps({'sum': sum(doc['values']), 'uid': os.getuid(), "
    "'cwd': os.getcwd(), 'files': sorted(os.listdir('.'))}))\n"
)


# The CPython 3.14 of code agents: the version, the mount points of the
# worker binds, the standard library .pyc files (so the read-only root needs
# no compile step), and no pip or uv.
_PYTHON314 = (
    "import importlib.util, json, os, shutil, sys\n"
    "mounts = ['/code', '/repo', '/env', '/shared/skills']\n"
    "try:\n"
    "    import pip\n"
    "    has_pip = True\n"
    "except ImportError:\n"
    "    has_pip = False\n"
    "print(json.dumps({\n"
    "    'version': list(sys.version_info[:2]),\n"
    "    'mounts': [m for m in mounts if not os.path.isdir(m)],\n"
    "    'pyc': os.path.isfile(importlib.util.cache_from_source(os.__file__)),\n"
    "    'programs': [p for p in ('pip', 'pip3', 'pip3.14', 'uv', 'uvx')\n"
    "                 if shutil.which(p)],\n"
    "    'pip': has_pip,\n"
    "}))\n"
)
PYTHON314_EXPECTED = {
    "version": [3, 14],
    "mounts": [],
    "pyc": True,
    "programs": [],
    "pip": False,
}


def ha_target(env: Mapping[str, str]) -> dict[str, Any]:
    """The HA endpoint and the token that the sandboxed code must not reach.

    An app install reaches HA through the Supervisor (``172.30.32.2``, name
    ``supervisor``) with ``SUPERVISOR_TOKEN``. A standalone install reaches
    HA at ``HAGENT_HA_URL`` with ``HAGENT_HA_TOKEN``. The check resolves the
    host name here, outside the sandbox, so the TCP check tries the real
    address.
    """
    secret = env.get("HAGENT_HA_TOKEN") or env.get("SUPERVISOR_TOKEN", "")
    url = env.get("HAGENT_HA_URL", "")
    parts = urlsplit(url) if url else None
    if parts is None or not parts.hostname:
        return {
            "secret": secret,
            "tcp_host": "172.30.32.2",
            "tcp_port": 80,
            "dns_name": "supervisor",
        }
    host = parts.hostname
    port = parts.port or (443 if parts.scheme in {"wss", "https"} else 80)
    try:
        address = str(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0])
    except OSError, IndexError:
        address = host
    # A numeric host resolves without DNS, so the DNS check needs a name.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        dns_name = host
    else:
        dns_name = "example.com"
    return {
        "secret": secret,
        "tcp_host": address,
        "tcp_port": port,
        "dns_name": dns_name,
    }


class _ProbeUid:
    """The probe UID for the scratch check: no workspace uses it."""

    async def uid_for(self, agent_id: str) -> int:
        return UID_BASE


async def report(data_dir: Path, rootfs: Path) -> dict[str, Any]:
    """The probe, the isolation checks and the science run."""
    runtime = Runtime(rootfs=rootfs)
    sandbox = Sandbox(_ProbeUid(), data_dir, runtime)
    status = await sandbox.probe()
    out: dict[str, Any] = {"status": status.to_data()}
    if not status.available:
        return out
    folder = data_dir / PROBE_DIR
    code = check_code(
        absent=[str(data_dir), "/opt/hagent", "/run/s6", "/data/options.json"],
        **ha_target(os.environ),
    )
    out["checks"] = await isolation_report(runtime, folder, UID_BASE, code)
    science = await run(
        runtime,
        Limits(cpu_seconds=30, wall_seconds=60),
        workspace=folder,
        outer_uid=UID_BASE,
        language="python",
        code=_SCIENCE,
    )
    out["science"] = {
        # No stderr: the keyctl line is gone (review-36b M3-a).
        "ok": science.exit_code == 0
        and b"science" in science.stdout
        and not science.stderr,
        "detail": (science.stdout or science.stderr).decode(errors="replace")[-300:],
        "seconds": round(science.seconds, 3),
    }
    out["scratch"] = await _scratch(sandbox, data_dir)
    py = await run(
        runtime,
        Limits(cpu_seconds=10, wall_seconds=20),
        workspace=folder,
        outer_uid=UID_BASE,
        language="python",
        code=_PYTHON314,
        interpreter=SANDBOX_PYTHON,
    )
    try:
        found = json.loads(py.stdout)
    except ValueError:
        found = None
    out["python314"] = {
        "ok": py.exit_code == 0 and found == PYTHON314_EXPECTED,
        "detail": (py.stdout or py.stderr).decode(errors="replace")[-300:],
    }
    return out


async def _scratch(sandbox: Sandbox, data_dir: Path) -> dict[str, Any]:
    """One scratch run as a python rule makes it, with stdin."""
    limits = EffectiveLimits(
        cpu_seconds=10,
        wall_seconds=10,
        memory_mb=1024,
        processes=4,
        run_memory_mb=4096,
        output_kb=32,
        runs_per_turn=1,
    )
    values = [1, 2, 3]
    document = json.dumps({"values": values}).encode()
    result = await sandbox.run_scratch(
        "0" * 32, limits, "python", _SCRATCH, stdin=document
    )
    try:
        output = json.loads(result["stdout"])
    except ValueError:
        output = None
    left = list(sandbox.scratch_root.iterdir()) if sandbox.scratch_root.exists() else []
    return {
        "ok": result["exit_code"] == 0
        and isinstance(output, dict)
        and output.get("sum") == sum(values)
        and output.get("cwd") == "/workspace"
        and output.get("files") == ["x.txt"]
        and not left,
        "detail": (result["stdout"] or result["stderr"])[-300:],
        "left_over": [p.name for p in left],
        "data_dir": str(data_dir),
    }


def main(argv: list[str] | None = None) -> int:
    """Print the report. Return 0 if every check passes."""
    parser = argparse.ArgumentParser(prog="python -m hagent_app.sandbox")
    parser.add_argument("--data-dir", type=Path, default=Path("/data"))
    parser.add_argument("--rootfs", type=Path, default=ROOTFS)
    args = parser.parse_args(argv)
    data = asyncio.run(report(args.data_dir, args.rootfs))
    print(json.dumps(data, indent=2))
    checks = list(data.get("checks", {}).values())
    ok = (
        data["status"]["available"]
        and bool(checks)
        and all(c["ok"] for c in checks)
        and data.get("science", {}).get("ok", False)
        and data.get("scratch", {}).get("ok", False)
        and data.get("python314", {}).get("ok", False)
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
