"""The ``sandbox`` tool group (design section 19.1).

``sandbox.run`` runs a bash command or a Python script in the isolated
sandbox. The agent's workspace (design section 13.5) is the only writable
folder, at ``/workspace``. The workspace comes from the invocation agent,
never from the arguments.

The tool sets ``writes``, so a test invocation does not run the code, and
approval rules for ``sandbox`` and ``sandbox.run`` apply. It sets
``audited``, so the audit log records each permitted run with its code.

``authorize`` checks the group, the workspace group, the runs of this turn,
the probe result and the quota. It starts nothing.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field

from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError
from hagent_app.workspace.files import WorkspaceError
from hagent_app.workspace.output import workspace_of

# The most characters of code in one run. The launcher copies the code into
# the private /tmp of the sandbox.
MAX_CODE_CHARS = 100_000


def _not_blank(value: str) -> str:
    if not value.strip():
        msg = "the code is empty"
        raise ValueError(msg)
    return value


class SandboxRunArgs(Args):
    """Arguments of ``sandbox.run``."""

    language: Literal["bash", "python"]
    code: Annotated[
        str, Field(min_length=1, max_length=MAX_CODE_CHARS), AfterValidator(_not_blank)
    ]


class SandboxRun(Tool):
    """Run bash or Python code in the sandbox on the workspace files."""

    name = "sandbox.run"
    group = "sandbox"
    description = (
        "Run a bash script or a Python 3 script in an isolated sandbox with "
        "no network. Your workspace is the current folder (/workspace) and "
        "the only folder that you can write; the files stay for later turns "
        "and for the workspace tools. The sandbox has bash, coreutils, "
        "Python, pandas, numpy and scipy. /tmp is private and small. Returns "
        "the exit code, stdout and stderr (clipped at the output limit), the "
        "run time, the limit that stopped the run (if any) and the changed "
        "files. Limits: CPU time, wall time, memory, processes, output and "
        "runs per turn; files count towards the workspace quota. Write large "
        "results and images to files and read them with workspace.read. "
        "multiprocessing works with the 'fork' and 'spawn' start methods, "
        "not with 'forkserver'."
    )
    args_model = SandboxRunArgs
    writes = True
    audited = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SandboxRunArgs
    ) -> Prepared:
        if not ctx.definition.tools.workspace:
            raise ScopeDeniedError(
                "workspace_off",
                "the sandbox needs the workspace tool group, which the "
                "definition does not turn on",
            )
        if env.sandbox is None:
            msg = "the sandbox is not available yet"
            raise ToolUnavailableError(msg)
        sandbox = env.sandbox.service()
        limits = env.sandbox.limits_for(ctx.definition)
        runs = sandbox.runs_in(ctx.invocation_id)
        if runs >= limits.runs_per_turn:
            raise ScopeDeniedError(
                "sandbox_run_limit",
                f"this turn has used its {limits.runs_per_turn} sandbox runs",
            )
        sandbox.require_available()
        workspace = workspace_of(ctx, env)
        used = await workspace.usage()
        if used >= workspace.quota_bytes:
            raise WorkspaceError(
                "workspace_quota",
                f"the workspace uses {used} of {workspace.quota_bytes} bytes, "
                "so the sandbox cannot start. Delete files with "
                "workspace.delete, or ask a person to raise the quota.",
            )
        return Prepared(
            {"language": args.language, "code": args.code, "limits": limits.to_data()},
            (args, limits),
        )

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args, limits = prepared.payload
        if env.sandbox is None:
            msg = "the sandbox is not available yet"
            raise ToolUnavailableError(msg)
        sandbox = env.sandbox.service()
        if sandbox.runs_in(ctx.invocation_id) >= limits.runs_per_turn:
            # Parallel calls of one turn can pass authorize together.
            raise StoreError(
                "sandbox_run_limit",
                f"this turn has used its {limits.runs_per_turn} sandbox runs",
            )
        return await sandbox.run(
            workspace_of(ctx, env),
            limits,
            args.language,
            args.code,
            invocation_id=ctx.invocation_id,
        )


SANDBOX_TOOLS: tuple[Tool, ...] = (SandboxRun(),)
