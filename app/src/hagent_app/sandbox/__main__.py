"""The live check of the code sandbox: ``python -m hagent_app.sandbox``.

It runs the start-up probe, the isolation checks (``checks.py``) and one
run that imports pandas, numpy and scipy, in the probe folder of the data
folder. It prints one JSON report and exits with 0 only if every check
passes. Run it inside the app container, for example with
``docker exec <app container> python -m hagent_app.sandbox``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from hagent_app.sandbox.checks import check_code, isolation_report
from hagent_app.sandbox.launcher import ROOTFS, Limits, Runtime, run
from hagent_app.sandbox.service import PROBE_DIR, UID_BASE, Sandbox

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


async def report(data_dir: Path, rootfs: Path) -> dict[str, Any]:
    """The probe, the isolation checks and the science run."""
    runtime = Runtime(rootfs=rootfs)
    sandbox = Sandbox(None, data_dir, runtime)
    status = await sandbox.probe()
    out: dict[str, Any] = {"status": status.to_data()}
    if not status.available:
        return out
    folder = data_dir / PROBE_DIR
    code = check_code(
        absent=[str(data_dir), "/opt/hagent", "/run/s6", "/data/options.json"],
        secret=os.environ.get("SUPERVISOR_TOKEN", ""),
        tcp_host="172.30.32.2",
        tcp_port=80,
        dns_name="supervisor",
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
    return out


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
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
