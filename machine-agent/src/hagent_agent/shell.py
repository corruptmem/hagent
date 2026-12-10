"""The shell tool of the default agent: one command in the machine."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Mapping

# The output of one stream that the model gets. The rest is cut.
MAX_OUTPUT = 16 * 1024
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600


def _cut(data: bytes) -> str:
    text = data.decode(errors="replace")
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n[... {len(text) - MAX_OUTPUT} more characters cut]"


async def run(
    command: str,
    limit_seconds: int = DEFAULT_TIMEOUT,
    env: Mapping[str, str] | None = None,
) -> str:
    """Run ``command`` with ``bash -lc`` (a login shell, so it gets
    ``/opt/hagent/env``). ``env`` adds variables. Return the exit code, stdout
    and stderr as text.

    The command runs in a process group of its own. At the time limit, and
    when the turn ends early, the tool stops the whole group.
    """
    limit = max(1, min(limit_seconds, MAX_TIMEOUT))
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-lc",
        command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, **(env or {})},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), limit)
    except (TimeoutError, asyncio.CancelledError) as stop:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        if isinstance(stop, asyncio.CancelledError):
            raise
        return f"exit code: none (stopped after {limit} s)"
    parts = [f"exit code: {proc.returncode}"]
    if out:
        parts.append(f"stdout:\n{_cut(out)}")
    if err:
        parts.append(f"stderr:\n{_cut(err)}")
    return "\n".join(parts)
