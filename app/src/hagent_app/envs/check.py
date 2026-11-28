"""The import check of a new build (design-code-first 8.3, step 4).

The check runs in the sandbox, as a scratch run of the agent: an outer
UID of its own (not the UID of the worker of the agent), no network, and
the new build bound read-only at ``/env``. It uses the CPython 3.14 of the
sandbox root. It imports each top-level module of the direct dependencies.
The app switches to the new build only when each import works.

The check code comes from the app. The module names go to its standard
input as JSON. The check prints one JSON line last: the Python version and
the failed imports.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from hagent_app.sandbox.launcher import ENV_MOUNT, SANDBOX_PYTHON
from hagent_app.sandbox.service import EffectiveLimits, Sandbox

# The template imports use about 892 MiB of address space (spike
# task-66.1), and polars and pyarrow start thread pools.
CHECK_LIMITS = EffectiveLimits(
    cpu_seconds=300,
    wall_seconds=600,
    memory_mb=4096,
    processes=64,
    run_memory_mb=4096 * 64,
    output_kb=64,
    runs_per_turn=1,
)
MARKER = "hagent-import-check:"

CHECK_CODE = f"""\
import importlib, json, site, sys
site.addsitedir({ENV_MOUNT + "/lib/python3.14/site-packages"!r})
failed = {{}}
for name in json.loads(sys.stdin.read()):
    try:
        importlib.import_module(name)
    except BaseException as err:
        failed[name] = (type(err).__name__ + ": " + str(err))[:500]
print()
result = {{"version": list(sys.version_info[:2]), "failed": failed}}
print({MARKER!r} + json.dumps(result))
"""


def check_uid_key(agent_id: str) -> str:
    """The ``sandbox_uids`` key of the outer UID of the import check."""
    return f"{agent_id}/check"


class SandboxImportCheck:
    """The import check through the sandbox service."""

    def __init__(
        self,
        sandbox: Callable[[], Sandbox | None],
        *,
        interpreter: str = SANDBOX_PYTHON,
        limits: EffectiveLimits = CHECK_LIMITS,
    ) -> None:
        self._sandbox = sandbox
        self._interpreter = interpreter
        self._limits = limits

    async def __call__(
        self, agent_id: str, build: Path, modules: tuple[str, ...]
    ) -> str | None:
        """The error text, or ``None`` when each module imports."""
        sandbox = self._sandbox()
        if sandbox is None or not sandbox.status.available:
            reason = sandbox.status.reason if sandbox is not None else "not started"
            return (
                "the sandbox is not available, so the import check cannot run: "
                f"{reason}"
            )
        try:
            data = await sandbox.run_scratch(
                agent_id,
                self._limits,
                "python",
                CHECK_CODE,
                stdin=json.dumps(list(modules)).encode(),
                ro_binds=((build, ENV_MOUNT),),
                interpreter=self._interpreter,
                # Not the UID of the worker: the check must not use the
                # thread limit of a running worker (design-code-first 9.5).
                uid_key=check_uid_key(agent_id),
            )
        except Exception as err:
            return f"the import check did not run: {err}"
        return _verdict(data)


def _verdict(data: dict[str, object]) -> str | None:
    stdout = str(data.get("stdout", ""))
    line = next(
        (x for x in reversed(stdout.splitlines()) if x.startswith(MARKER)), None
    )
    if data.get("exit_code") != 0 or line is None:
        stderr = str(data.get("stderr", "")).strip()
        limit = data.get("limit")
        extra = f", limit {limit}" if limit else ""
        return (
            f"the import check failed (exit code {data.get('exit_code')}{extra}): "
            f"{stderr[-2000:]}"
        )
    try:
        result = json.loads(line.removeprefix(MARKER))
    except ValueError:
        result = None
    if not isinstance(result, dict):
        return "the import check printed no valid result"
    if result.get("version") != [3, 14]:
        return f"the import check ran Python {result.get('version')}, not 3.14"
    failed = result.get("failed") or {}
    if isinstance(failed, dict) and failed:
        items = "; ".join(f"{k}: {v}" for k, v in sorted(failed.items()))
        return f"these modules do not import: {items}"
    return None
